'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-25
Purpose: Hold duplicate-send claims and the dormant failed-reply cache.

A failed outbound WeChat send is final: the caller receives the failure and the
text is not cached, queued, flushed, or replayed by a later message. The
historical cache structures remain for compatibility and `/clearcache`, but no
live path flushes them.

The cache is a bounded FIFO of (user id, text) pairs. The oldest entry is
dropped when the bound is exceeded, and an entry whose conversation has no
context token is kept and skipped rather than blocking every other
conversation.

Two duplicate paths exist because the bridge serves one asyncio task per
connection and the listener shares the same cache:

- a text a flush delivered inside the dedupe window is refused, so the same
  text is not sent again;
- a reply that arrives while a flush is sending the same text, or two callers
  that send the same text at once, would both pass the cache check. A text is
  therefore claimed before it is sent and released afterwards, so a second
  caller sees it in flight and does not send it.

The window bounds the flushed record so it cannot grow without limit; zero
disables the record.

The cache is in memory only, deliberately. It is not durable state: a restart
drops it on purpose, and the pending-reply marker plus the per-agent digest
suppression cover the same-turn duplicate.
'''

import time
from collections import OrderedDict, deque

from hint_messages import is_hint_message

DEFAULT_MAX_ENTRIES = 100
# Seconds a cached reply stays before it is dropped as stale. A failed outbound
# send is final and is not resent; the cache is dormant. The default is 24
# hours; a non-positive value falls back to the default so the cache can never
# keep entries forever.
DEFAULT_TTL_S = 86400.0
# Seconds during which a text delivered by a flush is not sent again. Zero
# disables the record.
DEFAULT_DEDUPE_WINDOW_S = 300.0
# Bound of the flushed record, so a burst of distinct texts inside one window
# cannot grow it without limit. The oldest entry is dropped beyond it.
MAX_FLUSHED_RECORDS = 200

# Delivery directions. Each direction owns its own dormant cache and dedupe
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

    def add(self, user_id: str, text: str, source: str = "agent") -> int:
        """Append one entry to the dormant cache, dropping the oldest when full.

        An identical (user id, text) pair already cached is not queued twice.

        A hint or notification message is not cached at all: a status line, a
        tool-call notice, a summary notice, or an input-needed notice reports a
        stage rather than an answer. Only body content is kept.

        Entries older than the configured TTL are dropped first, so a stale
        reply can never occupy a slot the new one needs.

        Args:
            user_id (str): The WeChat user the reply was addressed to.
            text (str): The reply text that could not be sent.
            source (str): The provenance the reply carried when it failed, so a
                retry records the same source instead of the default.

        Returns:
            int: How many oldest entries were dropped to make room; zero when
                the reply fit, was invalid, was a hint message, or was already
                cached.
        """
        if not isinstance(user_id, str) or not user_id.strip():
            return 0
        if not isinstance(text, str) or not text.strip():
            return 0
        if is_hint_message(text):
            return 0
        self._prune_expired()
        if any(entry[:2] == (user_id, text) for entry in self._entries):
            return 0
        self._entries.append((user_id, text, self._clock(), source))
        dropped = 0
        while len(self._entries) > self._max_entries:
            self._entries.popleft()
            dropped += 1
        self._dropped += dropped
        return dropped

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
        """Return the cached replies with their provenance, oldest first.

        A flush needs the source the reply carried when it failed, so a retry
        records the same provenance instead of the default.

        Returns:
            list[tuple[str, str, str]]: A snapshot of (user id, text, source)
                triples, so a caller cannot mutate the cache through it.
        """
        self._prune_expired()
        return [(entry[0], entry[1], entry[3]) for entry in self._entries]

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


async def flush_pending_replies(cache, send, has_token) -> int:
    """Flush cached replies in order until one fails or the cache is empty.

    Delivery is oldest first. An entry whose conversation has no context token
    cannot be reached, so it is kept and skipped rather than blocking every
    other conversation. A send failure stops the flush: the channel is down, so
    the remaining entries stay in order for the next attempt.

    The flush is skipped while another flush is running. Each entry is claimed
    before it is sent, so a reply that arrives while the flush is sending the
    same text cannot send it a second time, and a delivered entry is recorded
    as flushed so a later duplicate is suppressed. No live path calls this
    function; a failed outbound send is final.

    Each entry carries the provenance it had when it failed, so the retry
    records the same source instead of the default.

    Args:
        cache (ReplyCache): The shared failed-reply cache.
        send: Coroutine that sends one text to one user; raises on failure.
        has_token: Callable returning whether a conversation has a context
            token. A conversation without one cannot be reached, so its entry
            is retained and skipped.

    Returns:
        int: How many cached replies were delivered.
    """
    if cache.is_flushing():
        return 0
    cache._flushing = True
    delivered = 0
    try:
        for user_id, text, source in cache.entries_with_source():
            if not has_token(user_id):
                continue
            # A concurrent caller may have delivered this entry and removed it
            # while the flush was sending an earlier one, so the snapshot is
            # re-checked before the send: sending it again would duplicate it.
            if (user_id, text) not in cache.entries():
                continue
            if not cache.claim(user_id, text):
                continue
            try:
                await send(user_id, text, source=source)
            except Exception:
                cache.release(user_id, text)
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
    send,
    user_id: str,
    text: str,
    direction: str = DIRECTION_WECHAT,
    source: str = "agent",
    reachable=None,
    row_id: int | None = None,
    marker: str = "",
) -> None:
    """Send one reply once and report any failure without scheduling a retry.

    The historical function name remains for caller compatibility. A claim
    still suppresses simultaneous duplicate sends, but a completed failure is
    final: the text is not cached, queued, flushed, or replayed by a later
    message. Any stale matching cache entry is removed only after a successful
    direct send; this cleanup never initiates delivery.

    The source is carried into the send, so the outbound record keeps the
    provenance the reply originally had.

    Args:
        state (ListenerState): Shared state holding duplicate-send claims.
        send: Coroutine that sends one text to one user; raises on failure. When
            `row_id` is present, the direct send receives it as a keyword.
        user_id (str): The WeChat user the reply is addressed to.
        text (str): The reply text.
        direction (str): The delivery direction whose queue this send belongs
            to; one of `DELIVERY_DIRECTIONS`.
        source (str): The provenance of the reply, recorded on the outbound
            message.
        reachable (callable, optional): Predicate taking a user id and
            reporting whether that conversation can be reached now. A channel
            whose transport needs a per-conversation token supplies its own
            test, so this module never has to know the channel. None falls back
            to the built-in direction test.
        row_id (int | None): Id of a row already persisted by im_bridge. It is
            forwarded only to this direct send; a later cache retry has no row
            ownership and records a new attempt.
        marker (str): The business side's own label on the message. It is
            forwarded to the send only when non-empty, and it never changes
            whether, when, or how the text is delivered.

    Raises:
        Exception: The send failure, unchanged, so the caller still reports it.
    """
    cache = state.reply_cache(direction)
    if not cache.claim(user_id, text):
        return
    # Optional keywords are forwarded only when the caller supplied them, so a
    # transport that takes the plain three-argument signature keeps working.
    extra: dict = {"source": source}
    if row_id is not None:
        extra["row_id"] = row_id
    if marker:
        extra["marker"] = marker
    try:
        await send(user_id, text, **extra)
    finally:
        cache.release(user_id, text)
    state.note_reply_delivered(user_id, text, direction)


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
