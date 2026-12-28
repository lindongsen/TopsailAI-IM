'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-11-24
Purpose: In-memory state owned by the weixin listener process.

The listener is the single owner of three things: the bot token, the getupdates
cursor, and the per-conversation context tokens. This module holds the parts
that the bridge server reads and writes, so the poll loop and the bridge share
one consistent view without touching each other's internals.

The recent-message buffers are bounded. WeChat traffic is unbounded, so an
unbounded list would grow until the process is killed.

Both directions are kept in separate buffers. Inbound messages are what the
agent tool reads to learn who is talking to the bot; outbound messages are the
bridge's WeChat delivery records, which diagnostic readers such as im_web may
observe. They are separate because a shared bound would let a burst of progress
notices evict the inbound messages the tool needs.
'''

import threading
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any

from reply_cache import DIRECTION_WECHAT, ReplyCache, ReplyCacheSet
from im_bridge import DELIVERY_SENT, DESTINATION_AGENT

MAX_RECENT_MESSAGES = 200
MAX_CONTEXT_TOKENS = 200

# Direction labels carried by a message record. `in` is a message the listener
# received from WeChat; `out` is one the bridge sent to WeChat.
DIRECTION_IN = "in"
DIRECTION_OUT = "out"


@dataclass
class RecentMessage:
    """One message kept for the recent-message read."""

    user_id: str
    text: str
    kind: str
    timestamp_ms: int
    direction: str = DIRECTION_IN
    # Arrival order assigned by ListenerState when the message is kept. The
    # two directions carry timestamps from different clocks, so this counter is
    # what orders the merged view.
    seq: int = 0
    # Provenance and destination of the message, as the im_bridge bus records
    # them. They sit after `seq` so every existing positional construction keeps
    # its meaning, and they are opt-in on the read for the same reason the
    # direction is: the documented inbound-only shape must not grow a key.
    source: str = ""
    destination: str = DESTINATION_AGENT
    delivery: str = DELIVERY_SENT
    # The id of the persisted im_bridge row this record describes, or 0 when the
    # message was never persisted. It sits after `delivery` so every existing
    # positional construction keeps its meaning, and it is opt-in on the read
    # for the same reason the provenance fields are.
    id: int = 0

    def as_dict(
        self, with_direction: bool = False, with_meta: bool = False
    ) -> dict[str, Any]:
        """Return the JSON-ready form consumed by the tool.

        The direction is opt-in: the inbound-only read keeps its documented
        shape, so a caller that never asked for the outbound half sees no new
        key. The provenance fields are opt-in for the same reason, and the
        persisted row id rides with them: a message that was never persisted
        carries no id, so the key is absent rather than zero.

        Args:
            with_direction (bool): Whether to include the direction label.
            with_meta (bool): Whether to include the source, destination and
                delivery labels, and the persisted row id when there is one.

        Returns:
            dict[str, Any]: The message fields expected by the tool module.
        """
        payload = {
            "user_id": self.user_id,
            "text": self.text,
            "kind": self.kind,
            "timestamp_ms": self.timestamp_ms,
        }
        if with_direction:
            payload["direction"] = self.direction
        if with_meta:
            payload["source"] = self.source
            payload["destination"] = self.destination
            payload["delivery"] = self.delivery
            if self.id:
                payload["id"] = self.id
        return payload


@dataclass
class ListenerState:
    """Shared, thread-safe view of the listener's runtime state."""

    logged_in: bool = False
    account_id: str = ""
    last_error: str = ""
    _recent: deque = field(default_factory=lambda: deque(maxlen=MAX_RECENT_MESSAGES))
    _outbound: deque = field(default_factory=lambda: deque(maxlen=MAX_RECENT_MESSAGES))
    _context_tokens: OrderedDict = field(default_factory=OrderedDict)
    _pending_reply: str = ""
    _lock: threading.Lock = field(default_factory=threading.Lock)
    # Arrival counter shared by both buffers. Inbound timestamps come from the
    # WeChat server clock and outbound ones from the local clock, so the two
    # cannot be compared; this counter is what orders the merged view.
    _recent_seq: int = 0
    # Optional durable sink for the reply tokens. It is None by default so the
    # many existing ListenerState() constructions keep working unchanged, and a
    # store that is present only ever observes writes: the in-memory map stays
    # the authority for a lookup, so a broken file cannot change behaviour.
    _token_store: Any = None
    # Replies that a transient send failure would otherwise lose. It lives on
    # the shared state because the bridge and the listener both send replies
    # and must see the same queues: a failure recorded by the bridge is retried
    # by whichever path next proves the channel works. Each delivery direction
    # owns its own queue, so a failure on one direction never evicts, replays,
    # or dedupes a message of another.
    _reply_caches: ReplyCacheSet = field(default_factory=ReplyCacheSet)

    def remember_context(self, user_id: str, context_token: str) -> None:
        """Cache the reply token for one conversation.

        The map is bounded. WeChat traffic is unbounded, so one entry per
        distinct user would grow until the process is killed. The least
        recently used conversation is evicted at the limit, which only costs a
        reply to a user who has been silent for a long time.

        A durable store, when one is attached, mirrors the write so the token
        survives a restart. The mirror is written outside the lock: it touches
        the disk, and holding the state lock across a write would stall the
        poll loop and the bridge for the duration of the I/O.

        Args:
            user_id (str): The WeChat user id of the conversation.
            context_token (str): The token echoed from an inbound message.
        """
        if not user_id or not context_token:
            return
        with self._lock:
            self._context_tokens[user_id] = context_token
            self._context_tokens.move_to_end(user_id)
            while len(self._context_tokens) > MAX_CONTEXT_TOKENS:
                self._context_tokens.popitem(last=False)
            store = self._token_store
        if store is not None:
            store.remember(user_id, context_token)

    def restore_context(self, tokens) -> int:
        """Seed the cache from a durable store at startup.

        Restoring is what makes a restart invisible: without it the reply
        channel stays dead until the operator happens to send a message, even
        though the tokens are still valid. An existing entry wins, because a
        token seen by this process is newer than one read from disk.

        Args:
            tokens: Mapping of user id to token, oldest first.

        Returns:
            int: How many conversations were restored.
        """
        restored = 0
        with self._lock:
            for user_id, context_token in dict(tokens).items():
                if not user_id or not context_token:
                    continue
                if user_id in self._context_tokens:
                    continue
                self._context_tokens[user_id] = context_token
                self._context_tokens.move_to_end(user_id)
                restored += 1
            while len(self._context_tokens) > MAX_CONTEXT_TOKENS:
                self._context_tokens.popitem(last=False)
        return restored

    def context_token_for(self, user_id: str) -> str:
        """Return the cached reply token for a conversation, or an empty string.

        A successful lookup counts as use, so an active conversation is not
        evicted while a silent one is.

        Args:
            user_id (str): The WeChat user id of the conversation.

        Returns:
            str: The cached token, or an empty string when none is known.
        """
        with self._lock:
            token = self._context_tokens.get(user_id, "")
            if token:
                self._context_tokens.move_to_end(user_id)
            return token

    def mark_pending_reply(self, user_id: str) -> None:
        """Record that the next final answer belongs to one WeChat conversation.

        The reply hook runs after every final answer, including turns that have
        nothing to do with WeChat. Without this marker the hook would send every
        answer to whoever last messaged the bot, so the listener records the
        conversation that is actually waiting for a reply.

        Args:
            user_id (str): The WeChat user id that just sent a message.
        """
        if not user_id:
            return
        with self._lock:
            self._pending_reply = user_id

    def take_pending_reply(self) -> str:
        """Consume the pending reply target, if any.

        Consuming is atomic so two concurrent hook runs cannot both claim the
        same conversation and send the same answer twice.

        Returns:
            str: The WeChat user id awaiting a reply, or an empty string.
        """
        with self._lock:
            user_id = self._pending_reply
            self._pending_reply = ""
            return user_id

    def restore_pending_reply(self, user_id: str) -> None:
        """Put back a claimed reply target that could not be delivered.

        The claim is taken before the send so two concurrent hook runs cannot
        both deliver the same answer. When the send fails the conversation is
        still waiting, so the marker has to return: otherwise the next hook in
        the same turn finds nothing and the answer is silently dropped. That is
        what happens in ai_team mode, where the Manager and every member share
        one marker and one hook, and the first hook to finish claims it.

        Restoring only into an empty slot keeps a newer inbound message
        authoritative: if the operator sent another message while the send was
        in flight, that conversation is the one now waiting.

        Args:
            user_id (str): The WeChat user id to put back.
        """
        if not user_id:
            return
        with self._lock:
            if not self._pending_reply:
                self._pending_reply = user_id

    def peek_pending_reply(self) -> str:
        """Return the pending reply target without consuming it.

        The before-input hook fires before the agent reads a message, which is
        earlier than the final answer. It must not consume the marker, or the
        answer hook would find nothing and the reply would be lost.

        Returns:
            str: The WeChat user id awaiting a reply, or an empty string.
        """
        with self._lock:
            return self._pending_reply

    def cache_failed_reply(
        self, user_id: str, text: str, direction: str = DIRECTION_WECHAT
    ) -> int:
        """Keep one reply that a transient send failure would otherwise lose.

        The queue belongs to the delivery direction, so a failure on one
        direction never evicts a message of another. The oldest entry of that
        direction is dropped when its bound is exceeded.

        Args:
            user_id (str): The WeChat user the reply was addressed to.
            text (str): The reply text that could not be sent.
            direction (str): The delivery direction whose queue keeps the reply.

        Returns:
            int: How many oldest entries were dropped to make room.
        """
        with self._lock:
            return self._reply_caches.cache(direction).add(user_id, text)

    def note_reply_delivered(
        self, user_id: str, text: str, direction: str = DIRECTION_WECHAT
    ) -> bool:
        """Drop a cached reply whose text was just delivered by a retry.

        Args:
            user_id (str): The WeChat user the reply was addressed to.
            text (str): The reply text that was just delivered.
            direction (str): The delivery direction whose queue holds the entry.

        Returns:
            bool: True when a matching cached entry was removed.
        """
        with self._lock:
            return self._reply_caches.cache(direction).note_delivered(
                user_id, text
            )

    def reply_cache(self, direction: str = DIRECTION_WECHAT) -> ReplyCache:
        """Return the failed-reply cache of one delivery direction.

        Args:
            direction (str): The delivery direction whose queue is requested.

        Returns:
            ReplyCache: The queue the bridge and the listener both use for that
                direction.
        """
        return self._reply_caches.cache(direction)

    def clear_failed_replies(self, direction: str = DIRECTION_WECHAT) -> int:
        """Drop every cached reply of one delivery direction.

        The operator asks for this when the queued replies are no longer worth
        resending. Only the named direction is cleared: the two directions are
        separate channels, so clearing the WeChat queue must not discard a
        message the web page has not read yet.

        Args:
            direction (str): The delivery direction whose queue is cleared.

        Returns:
            int: How many cached replies of that direction were dropped.
        """
        with self._lock:
            return self._reply_caches.clear(direction)

    def add_recent(self, message: RecentMessage) -> RecentMessage:
        """Append one inbound message, dropping the oldest when full.

        The record is returned so the caller can stamp the persisted row id on
        it after the bus writes the message, the same way `add_outbound`
        returns the record whose delivery outcome is marked afterwards.

        Args:
            message (RecentMessage): The message to keep.

        Returns:
            RecentMessage: The same message, now carrying its arrival order.
        """
        with self._lock:
            self._recent_seq += 1
            message.seq = self._recent_seq
            self._recent.append(message)
        return message

    def add_outbound(self, message: RecentMessage) -> RecentMessage:
        """Append one message the bridge sent to WeChat.

        The record goes to its own bounded buffer, so a burst of outbound
        notices cannot evict the inbound messages the agent tool reads. The
        record is written before the send is attempted, so the caller keeps the
        returned message and marks its delivery outcome afterwards.

        Args:
            message (RecentMessage): The message to keep.

        Returns:
            RecentMessage: The same message, now carrying its arrival order.
        """
        with self._lock:
            self._recent_seq += 1
            message.seq = self._recent_seq
            message.direction = DIRECTION_OUT
            self._outbound.append(message)
        return message

    def mark_outbound_delivery(self, message: RecentMessage, delivery: str) -> None:
        """Write the delivery outcome on one outbound record.

        The record is written before the send is attempted, so a failed WeChat
        send still appears on the im_web page; this label is what tells the
        reader which channel received the message and which one failed.

        Args:
            message (RecentMessage): The record returned by `add_outbound`.
            delivery (str): The outcome label, `sent` or `failed`.
        """
        with self._lock:
            message.delivery = delivery

    def recent(
        self,
        limit: int,
        include_outbound: bool = False,
        include_meta: bool = False,
    ) -> list[dict[str, Any]]:
        """Return the newest messages, oldest first.

        Args:
            limit (int): Maximum number of messages to return.
            include_outbound (bool): Whether to merge the outbound buffer into
                the result and label each message with its direction.
            include_meta (bool): Whether to label each message with its source,
                destination and delivery outcome.

        Returns:
            list[dict[str, Any]]: The selected messages in JSON-ready form.
        """
        if limit <= 0:
            return []
        with self._lock:
            if include_outbound:
                merged = list(self._recent) + list(self._outbound)
                merged.sort(key=lambda message: message.seq)
                selected = merged[-limit:]
            else:
                selected = list(self._recent)[-limit:]
        return [
            message.as_dict(
                with_direction=include_outbound, with_meta=include_meta
            )
            for message in selected
        ]

    def set_logged_in(self, account_id: str) -> None:
        """Record a successful login and clear the previous error.

        Args:
            account_id (str): The bot account id returned by the login.
        """
        with self._lock:
            self.logged_in = True
            self.account_id = account_id
            self.last_error = ""

    def set_logged_out(self, reason: str) -> None:
        """Record that the session is no longer usable.

        Args:
            reason (str): A short, operator-readable cause.
        """
        with self._lock:
            self.logged_in = False
            self.last_error = reason

    def set_error(self, reason: str) -> None:
        """Record a non-fatal error without changing the login state.

        Args:
            reason (str): A short, operator-readable cause.
        """
        with self._lock:
            self.last_error = reason

    def snapshot(self) -> dict[str, Any]:
        """Return the fields the weixin_tool-status tool reports.

        The pending-reply marker has no other observable outlet, so a diagnosis
        of "the reply tool refuses" can only be inferred from logs. Reporting
        whether a marker exists makes that state checkable. Only presence is
        reported: the user id stays private, because a status read must not
        disclose who is talking to the bot.

        Returns:
            dict[str, Any]: Login state, account id, last error, and whether a
                pending reply marker exists.
        """
        with self._lock:
            return {
                "logged_in": self.logged_in,
                "account_id": self.account_id,
                "last_error": self.last_error,
                "has_pending_reply": bool(self._pending_reply),
                # Only the counts are reported: the cached text is the
                # operator's own conversation, and a status read must not
                # disclose it. The expired count makes a TTL cleanup visible
                # instead of silently shrinking the cache. The per-direction
                # counts show which delivery direction holds the pending
                # replies, because each direction owns its own queue.
                "failed_replies": self._reply_caches.total(),
                "failed_replies_by_direction": self._reply_caches.counts(),
                "expired_replies": self._reply_caches.expired(),
            }
