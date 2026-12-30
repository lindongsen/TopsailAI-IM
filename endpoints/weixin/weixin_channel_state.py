'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-28
Purpose: WeChat-owned conversation state for the channel-neutral bridge core.

The bridge socket core reads only generic listener state: login status, recent
messages, and the error slot. Everything that depends on WeChat's transport
lives here: the per-conversation context tokens, the pending-reply marker, and
the failed-reply caches. The listener constructs this object and hands it to the
WeChat channel policy; the bridge core never imports this module.
'''

import asyncio
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from reply_cache import DIRECTION_WECHAT, ReplyCache, ReplyCacheSet
from state import ListenerState

MAX_CONTEXT_TOKENS = 200
# The pending-reply slots kept in multi-user mode. WeChat traffic is unbounded,
# so one slot per session would grow until the process is killed. The least
# recently used slot is evicted at the limit, which only costs a reply to a
# user who has been silent for a long time.
MAX_PENDING_SESSIONS = 200


@dataclass
class WeixinChannelState(ListenerState):
    """Listener state plus the WeChat conversation state."""

    _context_tokens: OrderedDict = field(default_factory=OrderedDict)
    _pending_reply: str = ""
    # The per-session pending-reply slots of multi-user mode. An empty session
    # id keeps the single shared slot above, so single-user mode and every
    # existing caller stay unchanged.
    _pending_by_session: OrderedDict = field(default_factory=OrderedDict)
    # Optional durable sink for the reply tokens. It is None by default so the
    # many existing constructions keep working unchanged, and a store that is
    # present only ever observes writes: the in-memory map stays the authority
    # for a lookup, so a broken file cannot change behaviour.
    _token_store: Any = None
    # The outbound queue and duplicate-send claims. Each delivery direction
    # owns its own queue, so a failure on one direction never evicts, replays,
    # or dedupes a message of another. The adaptor drains its queue and retries
    # a provably refused send; the bridge and the listener only enqueue.
    _reply_caches: ReplyCacheSet = field(default_factory=ReplyCacheSet)
    # Wakes the adaptor's drain worker when a reply is enqueued, so a queued
    # reply is sent without waiting for the next poll tick. It is created
    # outside a running loop on purpose: asyncio.Event is loop-agnostic at
    # construction, so a state built in a test needs no event loop.
    _outbound_event: Any = field(default_factory=asyncio.Event)

    def wake_outbound(self) -> None:
        """Wake the adaptor's drain worker after a reply is enqueued."""
        self._outbound_event.set()

    def outbound_event(self):
        """Return the event the drain worker waits on.

        Returns:
            asyncio.Event: The event set when a reply is enqueued.
        """
        return self._outbound_event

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

    def mark_pending_reply(self, user_id: str, session_id: str = "") -> None:
        """Record that the next final answer belongs to one WeChat conversation.

        The reply hook runs after every final answer, including turns that have
        nothing to do with WeChat. Without this marker the hook would send every
        answer to whoever last messaged the bot, so the listener records the
        conversation that is actually waiting for a reply.

        In multi-user mode the marker is kept per session, so two users who are
        both waiting for an answer never overwrite each other's slot. An empty
        session id keeps the single shared slot, which is what single-user mode
        and every existing caller use.

        Args:
            user_id (str): The WeChat user id that just sent a message.
            session_id (str): The session that serves this user, or an empty
                string for the shared single-user slot.
        """
        if not user_id:
            return
        with self._lock:
            if not session_id:
                self._pending_reply = user_id
                return
            self._pending_by_session[session_id] = user_id
            self._pending_by_session.move_to_end(session_id)
            while len(self._pending_by_session) > MAX_PENDING_SESSIONS:
                self._pending_by_session.popitem(last=False)

    def take_pending_reply(self, session_id: str = "") -> str:
        """Consume the pending reply target, if any.

        Consuming is atomic so two concurrent hook runs cannot both claim the
        same conversation and send the same answer twice.

        Args:
            session_id (str): The session whose slot is claimed, or an empty
                string for the shared single-user slot.

        Returns:
            str: The WeChat user id awaiting a reply, or an empty string.
        """
        with self._lock:
            if not session_id:
                user_id = self._pending_reply
                self._pending_reply = ""
                return user_id
            return self._pending_by_session.pop(session_id, "")

    def restore_pending_reply(self, user_id: str, session_id: str = "") -> None:
        """Put back a claimed reply target.

        The claim is taken before the send so two concurrent hook runs cannot
        both deliver the same answer. A failed send is final and no live path
        restores the marker; this helper remains for callers that explicitly
        need to return a claim.

        Restoring only into an empty slot keeps a newer inbound message
        authoritative: if the operator sent another message while the send was
        in flight, that conversation is the one now waiting.

        Args:
            user_id (str): The WeChat user id to put back.
            session_id (str): The session whose slot is restored, or an empty
                string for the shared single-user slot.
        """
        if not user_id:
            return
        with self._lock:
            if not session_id:
                if not self._pending_reply:
                    self._pending_reply = user_id
                return
            if session_id not in self._pending_by_session:
                self._pending_by_session[session_id] = user_id
                self._pending_by_session.move_to_end(session_id)
                while len(self._pending_by_session) > MAX_PENDING_SESSIONS:
                    self._pending_by_session.popitem(last=False)

    def peek_pending_reply(self, session_id: str = "") -> str:
        """Return the pending reply target without consuming it.

        The before-input hook fires before the agent reads a message, which is
        earlier than the final answer. It must not consume the marker, or the
        answer hook would find nothing and the reply would be lost.

        Args:
            session_id (str): The session whose slot is inspected, or an empty
                string for the shared single-user slot.

        Returns:
            str: The WeChat user id awaiting a reply, or an empty string.
        """
        with self._lock:
            if not session_id:
                return self._pending_reply
            return self._pending_by_session.get(session_id, "")

    def cache_failed_reply(
        self,
        user_id: str,
        text: str,
        direction: str = DIRECTION_WECHAT,
        source: str = "agent",
    ) -> int:
        """Keep one entry in the dormant failed-reply cache.

        A failed outbound send is final and is never resent; the cache is
        retained for compatibility and `/clearcache`. The queue belongs to the
        delivery direction, so a failure on one direction never evicts a
        message of another. The oldest entry of that direction is dropped when
        its bound is exceeded.

        Args:
            user_id (str): The WeChat user the reply was addressed to.
            text (str): The reply text that could not be sent.
            direction (str): The delivery direction whose queue keeps the reply.
            source (str): The provenance the reply carried when it failed, so a
                retry records the same source.

        Returns:
            int: How many oldest entries were dropped to make room.
        """
        with self._lock:
            return self._reply_caches.cache(direction).add(user_id, text, source)

    def note_reply_delivered(
        self, user_id: str, text: str, direction: str = DIRECTION_WECHAT
    ) -> bool:
        """Drop a cached reply whose text was just delivered.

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

    def snapshot(self) -> dict[str, Any]:
        """Return the generic status fields plus the WeChat channel fields.

        The pending-reply marker has no other observable outlet, so a diagnosis
        of "the reply tool refuses" can only be inferred from logs. Reporting
        whether a marker exists makes that state checkable. Only presence is
        reported: the user id stays private, because a status read must not
        disclose who is talking to the bot.

        Returns:
            dict[str, Any]: Login state, account id, last error, and the
                channel's pending and cache counts.
        """
        payload = super().snapshot()
        with self._lock:
            payload.update(
                {
                    "has_pending_reply": bool(self._pending_reply)
                    or bool(self._pending_by_session),
                    # Only the count is reported: the session ids and user ids
                    # stay private, because a status read must not disclose who
                    # is talking to the bot.
                    "pending_reply_sessions": len(self._pending_by_session),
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
            )
        return payload
