'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-25
Purpose: The adaptor-owned outbound queue: enqueue-first, drain-with-retry.

Every outbound adaptor owns its own cache queue. The bridge and the listener
only enqueue into it: `deliver_or_cache` claims the text, appends it to the
queue, and returns, so a successful enqueue is the delivery success the caller
sees. The adaptor's drain worker (`flush_pending_replies`, driven by the
listener) then consumes the queue oldest-first and sends each entry. A send
that the platform provably refuses keeps its entry in the queue and is retried
on the next drain pass; an ambiguous outcome is counted as delivered, because
the platform may already hold the message in its own queue and a resend would
risk a duplicate.

The queue is a bounded FIFO of (user id, text, source, row id) entries. The
oldest entry is dropped when the bound is exceeded, and an entry whose
conversation has no context token is kept and skipped rather than blocking
every other conversation.

Two duplicate paths exist because the bridge serves one asyncio task per
connection and the listener shares the same queue:

- a text a drain delivered inside the dedupe window is refused, so the same
  text is not enqueued or sent again;
- a reply that arrives while a drain is sending the same text, or two callers
  that enqueue the same text at once, would both pass the queue check. A text
  is therefore claimed before it is enqueued and released afterwards, so a
  second caller sees it in flight and does not enqueue it again.

The window bounds the flushed record so it cannot grow without limit; zero
disables the record.

The queue is in memory only, deliberately. It is not durable state: a restart
drops it on purpose, and the pending-reply marker plus the per-agent digest
suppression cover the same-turn duplicate.
'''

import time
from collections import OrderedDict, deque

DEFAULT_MAX_ENTRIES = 100
# Seconds a queued reply stays before it is dropped as stale. A reply the
# platform provably refuses stays queued and is retried on the next drain pass;
# the TTL bounds how long a poison entry can block the queue. The default is 24
# hours; a non-positive value falls back to the default so the queue can never
# keep entries forever.
DEFAULT_TTL_S = 86400.0
# Seconds during which a text delivered by a drain is not enqueued or sent
# again. Zero disables the record.
DEFAULT_DEDUPE_WINDOW_S = 300.0
# Bound of the flushed record, so a burst of distinct texts inside one window
# cannot grow it without limit. The oldest entry is dropped beyond it.
MAX_FLUSHED_RECORDS = 200

# Delivery directions. Each direction owns its own outbound queue and dedupe
# record, so a failure on one direction never evicts, replays, or dedupes a
# message of another. `wechat` is a message sent to the user's WeChat; `web` is
# a message sent to the WeChat web page.
DIRECTION_WECHAT = "wechat"
DIRECTION_WEB = "web"
DELIVERY_DIRECTIONS = (DIRECTION_WECHAT, DIRECTION_WEB)

class ReplyCache:
    """Bounded FIFO of replies that failed to send, oldest first."""

    def __init__(
        self,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        dedupe_window_s: float = DEFAULT_DEDUPE_WINDOW_S,
        ttl_s: float = DEFAULT_TTL_S,
        clock=None,
        log=None,
    ) -> None:
        """Create an empty cache with the given bound and expiry.

        Args:
            max_entries (int): Maximum number of retained replies; a
                non-positive value falls back to the default so an invalid
                configuration can never make the cache unbounded.
            dedupe_window_s (float): Seconds during which a text delivered by a
                flush is not sent again. Zero disables the record; a negative
                value falls back to the default.
            ttl_s (float): Seconds a cached reply stays before it is dropped as
                stale; a non-positive value falls back to the default so an
                invalid configuration can never keep entries forever.
            clock (callable, optional): Monotonic time source, injectable so a
                test can advance the window without sleeping.
            log (callable, optional): Sink receiving one diagnostic line when
                expired entries are dropped, or None.
        """
        self._max_entries = (
            max_entries if max_entries > 0 else DEFAULT_MAX_ENTRIES
        )
        self._entries: deque = deque()
        self._dropped = 0
        self._expired = 0
        # One flush at a time. The flush is dormant, but the guard remains so
        # two overlapping flushes could never deliver the same entry twice.
        self._flushing = False
        self._dedupe_window_s = (
            dedupe_window_s if dedupe_window_s >= 0 else DEFAULT_DEDUPE_WINDOW_S
        )
        self._ttl_s = ttl_s if ttl_s > 0 else DEFAULT_TTL_S
        self._clock = clock or time.monotonic
        self._log = log or (lambda message: None)
        # Texts currently being sent, so a second caller that sends the same
        # text at the same time does not send it again.
        self._in_flight: set = set()
        # Texts a flush delivered, oldest first, with the time of delivery.
        self._flushed: OrderedDict = OrderedDict()

    def add(
        self,
        user_id: str,
        text: str,
        source: str = "agent",
        row_id: int | None = None,
        retryable: bool = True,
        marker: str = "",
    ) -> int:
        """Append one entry to the outbound queue, dropping the oldest when full.

        An identical (user id, text) pair already queued is not queued twice.

        A stage notice — a tool-call notice, a summary notice, or an
        input-needed notice — is enqueued like any other entry so it is
        delivered once, but it is marked non-retryable: a provable refusal
        drops it instead of keeping it queued for replay, because a notice
        reports a stage rather than an answer and replaying it after channel
        recovery would re-deliver stale noise. Body content stays retryable.

        Entries older than the configured TTL are dropped first, so a stale
        reply can never occupy a slot the new one needs.

        Args:
            user_id (str): The WeChat user the reply was addressed to.
            text (str): The reply text to deliver.
            source (str): The provenance the reply carried, so a drain records
                the same source instead of the default.
            row_id (int | None): Id of a row already persisted by im_bridge. It
                rides with the entry so the drain reuses that row instead of
                writing a second record; None means the drain records its own.
            retryable (bool): False for a stage notice, which is delivered once
                and dropped on a provable refusal instead of being kept queued
                for replay.
            marker (str): The business side's own label on the message. It
                rides with the entry and is forwarded to the send only when
                non-empty; it never changes the delivery decision.

        Returns:
            int: How many oldest entries were dropped to make room; zero when
                the reply fit, was invalid, or was already queued.
        """
        if not isinstance(user_id, str) or not user_id.strip():
            return 0
        if not isinstance(text, str) or not text.strip():
            return 0
        self._prune_expired()
        if any(entry[:2] == (user_id, text) for entry in self._entries):
            return 0
        self._entries.append(
            (user_id, text, self._clock(), source, row_id, retryable, marker)
        )
        dropped = 0
        while len(self._entries) > self._max_entries:
            self._entries.popleft()
            dropped += 1
        self._dropped += dropped
        return dropped

    def note_row_id(self, user_id: str, text: str, row_id: int | None) -> bool:
        """Stamp a persisted row id onto a queued entry that has none.

        An entry enqueued without a row id is sent through the path that writes
        its own record. Stamping that record's id back onto the entry makes the
        retry reuse the row instead of writing a second one, so a message that
        failed once and was delivered later appears once.

        Args:
            user_id (str): The WeChat user the reply was addressed to.
            text (str): The reply text.
            row_id (int | None): The persisted row id, or None when the message
                was never persisted.

        Returns:
            bool: True when a matching queued entry was stamped.
        """
        if row_id is None or not isinstance(user_id, str) or not isinstance(text, str):
            return False
        stamped = False
        entries = []
        for entry in self._entries:
            if entry[:2] == (user_id, text) and entry[4] is None:
                entry = (
                    entry[0],
                    entry[1],
                    entry[2],
                    entry[3],
                    row_id,
                    entry[5],
                    entry[6],
                )
                stamped = True
            entries.append(entry)
        if stamped:
            self._entries = deque(entries)
        return stamped

    def note_delivered(self, user_id: str, text: str) -> bool:
        """Drop a cached entry whose text was just delivered.

        Leaving the entry cached would make a later flush send it a second
        time.

        Args:
            user_id (str): The WeChat user the reply was addressed to.
            text (str): The reply text that was just delivered.

        Returns:
            bool: True when a matching cached entry was removed.
        """
        if not isinstance(user_id, str) or not isinstance(text, str):
            return False
        remaining = [
            entry for entry in self._entries if entry[:2] != (user_id, text)
        ]
        removed = len(remaining) != len(self._entries)
        if removed:
            self._entries = deque(remaining)
        return removed

    def clear(self) -> int:
        """Drop every cached reply and report how many were dropped.

        The operator asks for this when the dormant cache holds entries that
        are no longer useful. The cleanup is logged with the count and never
        the text, because the cached text is the operator's own conversation.

        The flushed record and the in-flight claims are kept: they stop a
        duplicate send, and clearing the queue does not make a text that was
        already delivered safe to send again.

        Returns:
            int: How many cached replies were dropped.
        """
        cleared = len(self._entries)
        self._entries.clear()
        if cleared:
            self._log(f"cleared {cleared} cached replies")
        return cleared

    def claim(self, user_id: str, text: str) -> bool:
        """Reserve one text for sending, or report that it is already handled.

        The bridge serves one asyncio task per connection and the listener
        shares the same cache, so two callers can send the same text at the
        same time. A text is claimed before the send and released afterwards,
        so the second caller sees it in flight and does not send it again. A
        text a flush delivered inside the dedupe window is refused too, because
        the text that arrives after the flush would otherwise be sent twice.

        Args:
            user_id (str): The WeChat user the reply is addressed to.
            text (str): The reply text.

        Returns:
            bool: True when the caller now owns the send; False when the text
                is already in flight or was delivered by a flush inside the
                dedupe window.
        """
        key = (user_id, text)
        if key in self._in_flight:
            return False
        if self.was_flushed(user_id, text):
            return False
        self._in_flight.add(key)
        return True

    def release(self, user_id: str, text: str) -> None:
        """Release a claim taken by `claim`.

        Args:
            user_id (str): The WeChat user the reply is addressed to.
            text (str): The reply text.
        """
        self._in_flight.discard((user_id, text))

    def note_flushed(self, user_id: str, text: str) -> None:
        """Record that a flush delivered one text, for the dedupe window.

        The record is bounded and time-limited: an entry older than the window
        is dropped on the next access, and the oldest entry is dropped when the
        bound is exceeded, so a burst of distinct texts cannot grow it without
        limit. A window of zero disables the record.

        Args:
            user_id (str): The WeChat user the reply was addressed to.
            text (str): The reply text that was just delivered.
        """
        if self._dedupe_window_s <= 0:
            return
        key = (user_id, text)
        self._prune_flushed()
        self._flushed.pop(key, None)
        self._flushed[key] = self._clock()
        while len(self._flushed) > MAX_FLUSHED_RECORDS:
            self._flushed.popitem(last=False)

    def was_flushed(self, user_id: str, text: str) -> bool:
        """Report whether a flush delivered this text inside the window.

        Args:
            user_id (str): The WeChat user the reply was addressed to.
            text (str): The reply text.

        Returns:
            bool: True when the text was delivered by a flush and the dedupe
                window has not expired.
        """
        if self._dedupe_window_s <= 0:
            return False
        self._prune_flushed()
        return (user_id, text) in self._flushed

    def _prune_flushed(self) -> None:
        """Drop flushed records whose dedupe window has expired."""
        if not self._flushed:
            return
        now = self._clock()
        while self._flushed:
            key, delivered_at = next(iter(self._flushed.items()))
            if now - delivered_at < self._dedupe_window_s:
                break
            self._flushed.popitem(last=False)

    def _prune_expired(self) -> int:
        """Drop cached replies whose TTL has passed.

        Entries are appended oldest first and every entry carries its own
        timestamp, so the expired ones are always at the front. A cleanup is
        logged once per call with the count, never the text, because the cached
        text is the operator's own conversation.

        Returns:
            int: How many expired entries were dropped.
        """
        if not self._entries:
            return 0
        now = self._clock()
        expired = 0
        while self._entries:
            added_at = self._entries[0][2]
            if now - added_at < self._ttl_s:
                break
            self._entries.popleft()
            expired += 1
        if expired:
            self._expired += expired
            self._log(
                f"dropped {expired} expired cached replies "
                f"(ttl {self._ttl_s:g}s, remaining {len(self._entries)})"
            )
        return expired

    def first(self) -> tuple[str, str] | None:
        """Return the oldest cached reply without removing it.

        Returns:
            tuple[str, str] | None: The (user id, text) pair, or None when the
                cache is empty.
        """
        self._prune_expired()
        if not self._entries:
            return None
        return self._entries[0][:2]

    def pop_first(self) -> tuple[str, str] | None:
        """Remove and return the oldest cached reply.

        Returns:
            tuple[str, str] | None: The (user id, text) pair, or None when the
                cache is empty.
        """
        self._prune_expired()
        if not self._entries:
            return None
        return self._entries.popleft()[:2]

    def entries(self) -> list[tuple[str, str]]:
        """Return the cached replies, oldest first.

        Returns:
            list[tuple[str, str]]: A snapshot, so a caller cannot mutate the
                cache through it.
        """
        self._prune_expired()
        return [entry[:2] for entry in self._entries]

    def entries_with_source(self) -> list[tuple[str, str, str]]:
        """Return the queued replies with their provenance, oldest first.

        A drain needs the source the reply carried, so it records the same
        provenance instead of the default.

        Returns:
            list[tuple[str, str, str]]: A snapshot of (user id, text, source)
                triples, so a caller cannot mutate the queue through it.
        """
        self._prune_expired()
        return [(entry[0], entry[1], entry[3]) for entry in self._entries]

    def entries_with_meta(self) -> list[tuple[str, str, str, int | None]]:
        """Return the queued replies with provenance and row id, oldest first.

        A drain needs the source and the persisted row id, so it records the
        same provenance and reuses the same row instead of writing a second
        record.

        Returns:
            list[tuple[str, str, str, int | None]]: A snapshot of
                (user id, text, source, row id) tuples, so a caller cannot
                mutate the queue through it.
        """
        self._prune_expired()
        return [
            (entry[0], entry[1], entry[3], entry[4]) for entry in self._entries
        ]

    def entries_with_retryable(self) -> list[tuple[str, str, str, int | None, bool, str]]:
        """Return the queued replies with provenance, row id, retryability, and marker.

        A drain needs to know whether a provable refusal should drop the entry
        (a stage notice, delivered once) or keep it queued for replay (body
        content), so it reads the retryability flag alongside the provenance and
        the persisted row id.

        Returns:
            list[tuple[str, str, str, int | None, bool, str]]: A snapshot of
                (user id, text, source, row id, retryable, marker) tuples, so a
                caller cannot mutate the queue through it.
        """
        self._prune_expired()
        return [
            (entry[0], entry[1], entry[3], entry[4], entry[5], entry[6])
            for entry in self._entries
        ]

    def count(self) -> int:
        """Return how many replies are cached.

        Returns:
            int: The number of retained replies.
        """
        self._prune_expired()
        return len(self._entries)

    def dropped(self) -> int:
        """Return how many replies have been dropped by the bound so far.

        Returns:
            int: Cumulative number of dropped oldest entries.
        """
        return self._dropped

    def expired(self) -> int:
        """Return how many replies have been dropped by the TTL so far.

        Returns:
            int: Cumulative number of expired entries.
        """
        return self._expired

    def is_flushing(self) -> bool:
        """Report whether a flush is currently running.

        Returns:
            bool: True while one caller is flushing cached replies.
        """
        return self._flushing


class ReplyCacheSet:
    """One dormant failed-reply cache per delivery direction.

    A message that fails to reach the user's WeChat and a message that fails to
    reach the WeChat web are two delivery directions, so each owns its queue:
    its own bound and its own dedupe record. A failure on one direction
    therefore never evicts, replays, or dedupes a message of the other.
    """

    def __init__(
        self,
        bounds: dict | None = None,
        dedupe_window_s: float = DEFAULT_DEDUPE_WINDOW_S,
        ttl_s: float = DEFAULT_TTL_S,
        clock=None,
        log=None,
        directions: tuple[str, ...] | None = None,
    ) -> None:
        """Create one empty cache per delivery direction.

        Args:
            bounds (dict | None): Per-direction entry bound, keyed by direction
                label. A direction absent from the mapping uses the default
                bound, so a caller that configures only one direction still gets
                a bounded queue for the other.
            dedupe_window_s (float): Seconds during which a text delivered by a
                flush is not sent again, applied to every direction.
            ttl_s (float): Seconds a cached reply stays before it is dropped as
                stale, applied to every direction.
            clock (callable, optional): Monotonic time source, injectable so a
                test can advance the window without sleeping.
            log (callable, optional): Sink receiving one diagnostic line when
                expired entries are dropped, or None.
            directions (tuple[str, ...] | None): The delivery direction labels
                this set owns. A channel that needs its own queue passes its
                label here, so the cache module never has to know the channel.
                None keeps the built-in directions.
        """
        resolved = dict(bounds or {})
        labels = DELIVERY_DIRECTIONS if directions is None else tuple(directions)
        self._caches = {
            direction: ReplyCache(
                max_entries=resolved.get(direction, DEFAULT_MAX_ENTRIES),
                dedupe_window_s=dedupe_window_s,
                ttl_s=ttl_s,
                clock=clock,
                log=log,
            )
            for direction in labels
        }

    def cache(self, direction: str = DIRECTION_WECHAT) -> ReplyCache:
        """Return the cache that owns one delivery direction.

        Args:
            direction (str): One of `DELIVERY_DIRECTIONS`.

        Returns:
            ReplyCache: The queue for that direction.

        Raises:
            ValueError: When the direction is not a known delivery direction,
                because silently falling back to another queue would put a
                message in the wrong one.
        """
        if direction not in self._caches:
            raise ValueError(f"unknown delivery direction: {direction!r}")
        return self._caches[direction]

    def counts(self) -> dict[str, int]:
        """Return how many replies are cached per direction.

        Returns:
            dict[str, int]: The cached count keyed by direction label.
        """
        return {
            direction: cache.count()
            for direction, cache in self._caches.items()
        }

    def total(self) -> int:
        """Return how many replies are cached across every direction.

        Returns:
            int: The sum of the per-direction counts.
        """
        return sum(cache.count() for cache in self._caches.values())

    def expired(self) -> int:
        """Return how many replies every direction has dropped by the TTL.

        Returns:
            int: The sum of the per-direction expired counts.
        """
        return sum(cache.expired() for cache in self._caches.values())

    def clear(self, direction: str = DIRECTION_WECHAT) -> int:
        """Drop every cached reply of one delivery direction.

        Only the named direction is cleared. The other direction keeps its
        queue, because the two are separate channels: the operator clearing the
        WeChat queue must not discard a message the web page has not read yet.

        Args:
            direction (str): One of `DELIVERY_DIRECTIONS`.

        Returns:
            int: How many cached replies of that direction were dropped.

        Raises:
            ValueError: When the direction is not a known delivery direction,
                because silently clearing another queue would drop the wrong
                messages.
        """
        return self.cache(direction).clear()


async def flush_pending_replies(
    cache, send, has_token, on_error=None, retry: bool = True
) -> int:
    """Drain the outbound queue oldest-first until one fails or it is empty.

    Delivery is oldest first. An entry whose conversation has no context token
    cannot be reached, so it is kept and skipped rather than blocking every
    other conversation. A send the platform provably refuses stops the drain
    when `retry` is True: the entry stays in the queue and is retried on the
    next pass, so the remaining entries keep their order. When `retry` is
    False, a refused entry is dropped instead of being kept queued forever, and
    the pass continues with the next entry. An ambiguous outcome is raised by
    the send callback only when the platform proved a refusal; the callback
    counts an ambiguous outcome as delivered, so it never reaches this break.

    The drain is skipped while another drain is running. Each entry is claimed
    before it is sent, so a reply that arrives while the drain is sending the
    same text cannot send it a second time, and a delivered entry is recorded
    as flushed so a later duplicate is suppressed.

    Each entry carries the provenance and the persisted row id it was enqueued
    with, so the drain records the same source and reuses the same row instead
    of writing a second record.

    A provable refusal is never swallowed: when `on_error` is given, the drain
    reports the cause through it before it stops or drops the entry, so the
    operator sees why the queue is not draining instead of a silent stall.

    Args:
        cache (ReplyCache): The outbound queue this direction owns.
        send: Coroutine that sends one text to one user; raises only on a
            provable refusal. When the entry carries a row id, the send
            receives it as a keyword so the persisted row is reused.
        has_token: Callable returning whether a conversation has a context
            token. A conversation without one cannot be reached, so its entry
            is retained and skipped.
        on_error (callable, optional): Sink receiving one short, operator-
            readable cause when a send is provably refused, or None.
        retry (bool): True keeps a refused retryable entry queued for the next
            pass; False drops it and continues with the next entry. The
            listener passes the configured retry interval's own switch, so a
            deployment that disabled the retry never keeps a refused reply
            queued forever.

    Returns:
        int: How many queued replies were delivered.
    """
    if cache.is_flushing():
        return 0
    cache._flushing = True
    delivered = 0
    try:
        for user_id, text, source, row_id, retryable, marker in cache.entries_with_retryable():
            if not has_token(user_id):
                continue
            # A concurrent caller may have delivered this entry and removed it
            # while the drain was sending an earlier one, so the snapshot is
            # re-checked before the send: sending it again would duplicate it.
            if (user_id, text) not in cache.entries():
                continue
            if not cache.claim(user_id, text):
                continue
            extra: dict = {"source": source}
            if row_id is not None:
                extra["row_id"] = row_id
            if marker:
                extra["marker"] = marker
            try:
                await send(user_id, text, **extra)
            except Exception as exc:
                cache.release(user_id, text)
                if not retryable:
                    # A stage notice is delivered once: a provable refusal drops
                    # it instead of keeping it queued for replay, because a
                    # notice reports a stage rather than an answer and replaying
                    # it after channel recovery would re-deliver stale noise.
                    cache.note_delivered(user_id, text)
                    if on_error is not None:
                        on_error(f"outbound send refused, notice dropped: {exc}")
                    continue
                if not retry:
                    # The retry is disabled by configuration: a refused reply is
                    # dropped instead of being kept queued forever, so the drain
                    # does not spin on a poison entry and the log does not repeat
                    # the same refusal on every pass.
                    cache.note_delivered(user_id, text)
                    if on_error is not None:
                        on_error(f"outbound send refused, entry dropped: {exc}")
                    continue
                if on_error is not None:
                    on_error(f"outbound send refused, entry kept: {exc}")
                break
            cache.note_delivered(user_id, text)
            cache.note_flushed(user_id, text)
            cache.release(user_id, text)
            delivered += 1
    finally:
        cache._flushing = False
    return delivered


async def deliver_or_cache(
    state,
    user_id: str,
    text: str,
    direction: str = DIRECTION_WECHAT,
    source: str = "agent",
    row_id: int | None = None,
    retryable: bool = True,
    marker: str = "",
) -> None:
    """Enqueue one reply into the adaptor's outbound queue.

    The historical function name remains for caller compatibility, but the
    semantics are enqueue-first: the text is claimed, appended to the queue the
    adaptor owns, and the call returns, so a successful enqueue is the delivery
    success the caller sees. The adaptor's drain worker sends the entry later;
    a send the platform provably refuses keeps the entry queued and is retried,
    and an ambiguous outcome is counted as delivered.

    The claim suppresses a simultaneous duplicate enqueue and a text a drain
    delivered inside the dedupe window. The source and the persisted row id
    ride with the entry, so the drain records the same provenance and reuses
    the same row instead of writing a second record.

    Args:
        state (ListenerState): Shared state holding the queue and the wake
            event the drain worker waits on.
        user_id (str): The WeChat user the reply is addressed to.
        text (str): The reply text.
        direction (str): The delivery direction whose queue this reply belongs
            to; one of `DELIVERY_DIRECTIONS`.
        source (str): The provenance of the reply, recorded on the outbound
            message.
        row_id (int | None): Id of a row already persisted by im_bridge. It
            rides with the entry so the drain reuses that row.
        retryable (bool): False for a stage notice, which is delivered once and
            dropped on a provable refusal instead of being kept queued for
            replay. The caller classifies the text, because only the caller
            knows whether it is a stage notice or body content.
        marker (str): The business side's own label on the message. It rides
            with the entry and is forwarded to the send only when non-empty; it
            never changes whether, when, or how the text is delivered.
    """
    cache = state.reply_cache(direction)
    if not cache.claim(user_id, text):
        return
    try:
        cache.add(user_id, text, source, row_id, retryable, marker)
    finally:
        cache.release(user_id, text)
    wake = getattr(state, "wake_outbound", None)
    if wake is not None:
        wake()


def _reachable(state, direction: str):
    """Return the reachability test for one delivery direction.

    A WeChat conversation is reachable only while it has a cached context token,
    because WeChat allows a reply only after that user messaged the bot. The web
    page is a local channel with no per-conversation token, so its queue is
    always reachable.

    Args:
        state (ListenerState): Shared state holding the context tokens.
        direction (str): The delivery direction.

    Returns:
        callable: A predicate taking a user id and reporting reachability.
    """
    if direction == DIRECTION_WEB:
        return lambda uid: True
    return lambda uid: bool(state.context_token_for(uid))
