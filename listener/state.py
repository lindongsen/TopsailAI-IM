'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-11-24
Purpose: Generic in-memory state shared by the listener and the bridge core.

This module holds only channel-neutral state: login status, the error slot, and
the two bounded recent-message buffers. Channel-specific state such as context
tokens, pending-reply markers, and failed-reply caches lives in the channel's
own state object, so the bridge core never depends on a channel.

The recent-message buffers are bounded. Traffic is unbounded, so an unbounded
list would grow until the process is killed.

Both directions are kept in separate buffers. Inbound messages are what the
agent tool reads to learn who is talking to the bridge; outbound messages are
the bridge's delivery records, which diagnostic readers may observe. They are
separate because a shared bound would let a burst of progress notices evict the
inbound messages the tool needs.
'''

import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from im_bridge import DELIVERY_SENT, DESTINATION_AGENT, source_kind_for

MAX_RECENT_MESSAGES = 200

# Direction labels carried by a message record. `in` is a message the listener
# received from a channel; `out` is one the bridge sent to a channel.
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
    # The family `source` belongs to, derived by `im_bridge.source_kind_for` when
    # the record is built. It sits after `source` so every existing positional
    # construction keeps its meaning, and it is opt-in on the read for the same
    # reason the other provenance fields are.
    source_kind: str = ""
    destination: str = DESTINATION_AGENT
    delivery: str = DELIVERY_SENT
    # The session that served the conversation, empty in single-user mode. It
    # sits after the provenance fields so every existing positional
    # construction keeps its meaning, and it is opt-in on the read for the same
    # reason the provenance fields are: the documented inbound-only shape must
    # not grow a key.
    session_id: str = ""
    # The id of the persisted im_bridge row this record describes, or 0 when the
    # message was never persisted. It sits after `session_id` so every existing
    # positional construction keeps its meaning, and it is opt-in on the read
    # for the same reason the provenance fields are.
    id: int = 0
    # The business side's own label on the message, carried verbatim from the
    # bridge request. It sits last so every existing positional construction
    # keeps its meaning, and it is opt-in on the read: a message with no marker
    # carries no key, so the documented shape does not grow for callers that
    # never set one.
    marker: str = ""

    def __post_init__(self) -> None:
        """Fill the derived source family when the caller named none.

        The family is derived from `source` so every construction site stays
        correct without repeating the mapping, and a caller that sets it
        explicitly keeps its value.
        """
        if not self.source_kind:
            self.source_kind = source_kind_for(self.source)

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
            with_meta (bool): Whether to include the source, destination,
                delivery and session labels, and the persisted row id when
                there is one.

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
            payload["source_kind"] = self.source_kind
            payload["destination"] = self.destination
            payload["delivery"] = self.delivery
            if self.session_id:
                payload["session_id"] = self.session_id
            if self.id:
                payload["id"] = self.id
            if self.marker:
                payload["marker"] = self.marker
        return payload


@dataclass
class ListenerState:
    """Shared, thread-safe view of the listener's runtime state."""

    logged_in: bool = False
    account_id: str = ""
    last_error: str = ""
    _recent: deque = field(default_factory=lambda: deque(maxlen=MAX_RECENT_MESSAGES))
    _outbound: deque = field(default_factory=lambda: deque(maxlen=MAX_RECENT_MESSAGES))
    _lock: threading.Lock = field(default_factory=threading.Lock)
    # Arrival counter shared by both buffers. Inbound timestamps come from the
    # channel server clock and outbound ones from the local clock, so the two
    # cannot be compared; this counter is what orders the merged view.
    _recent_seq: int = 0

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
        """Append one message the bridge sent to a channel.

        The record goes to its own bounded buffer, so a burst of outbound
        notices cannot evict the inbound messages the agent tool reads. The
        record is written before the send is attempted, so the caller keeps the
        returned message and marks its delivery outcome afterwards.

        A record that names a persisted row already in the buffer is updated in
        place instead of appended, so a retry of the same message does not show
        it twice.

        Args:
            message (RecentMessage): The message to keep.

        Returns:
            RecentMessage: The same message, now carrying its arrival order, or
                the buffered record of the same persisted row.
        """
        with self._lock:
            if message.id:
                for existing in self._outbound:
                    if existing.id == message.id:
                        existing.text = message.text
                        existing.kind = message.kind
                        existing.source = message.source
                        existing.source_kind = message.source_kind
                        existing.destination = message.destination
                        existing.delivery = message.delivery
                        existing.session_id = message.session_id
                        existing.marker = message.marker
                        return existing
            self._recent_seq += 1
            message.seq = self._recent_seq
            message.direction = DIRECTION_OUT
            self._outbound.append(message)
        return message

    def seed_outbound(self, messages: list[RecentMessage]) -> int:
        """Append stored outbound records the listener did not see live.

        A message written while the listener was down lives only in the durable
        store, so the in-memory buffer would not show it after a restart. The
        seed keeps the buffer bounded and skips a record already present, so a
        row the listener wrote itself is never duplicated.

        Args:
            messages (list[RecentMessage]): Records to seed, oldest first.

        Returns:
            int: How many records were appended.
        """
        added = 0
        with self._lock:
            known = {
                (message.text, message.timestamp_ms, message.destination)
                for message in self._outbound
            }
            for message in messages:
                key = (message.text, message.timestamp_ms, message.destination)
                if key in known:
                    continue
                known.add(key)
                self._recent_seq += 1
                message.seq = self._recent_seq
                message.direction = DIRECTION_OUT
                self._outbound.append(message)
                added += 1
        return added

    def mark_outbound_delivery(self, message: RecentMessage, delivery: str) -> None:
        """Write the delivery outcome on one outbound record.

        The record is written before the send is attempted, so a failed send
        still appears to a diagnostic reader; this label is what tells the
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
        session_id: str = "",
        destination: str = "",
    ) -> list[dict[str, Any]]:
        """Return the newest messages, oldest first.

        `session_id` is an optional filter: a non-empty value selects only the
        records that belong to that session, so a reader can show one session's
        conversation. `destination` is the same kind of optional filter for the
        destination a record was written for, so a reader can show one
        destination's records. Both filters are applied before the limit, so a
        filtered read still returns up to `limit` matching messages.

        Args:
            limit (int): Maximum number of messages to return.
            include_outbound (bool): Whether to merge the outbound buffer into
                the result and label each message with its direction.
            include_meta (bool): Whether to label each message with its source,
                destination, delivery outcome and session.
            session_id (str): Optional session filter; empty keeps every
                session, which is the global view.
            destination (str): Optional destination filter; empty keeps every
                destination, which is the global view.

        Returns:
            list[dict[str, Any]]: The selected messages in JSON-ready form.
        """
        if limit <= 0:
            return []
        with self._lock:
            if include_outbound:
                merged = list(self._recent) + list(self._outbound)
                merged.sort(key=lambda message: message.seq)
                candidates = merged
            else:
                candidates = list(self._recent)
            if session_id:
                candidates = [
                    message
                    for message in candidates
                    if message.session_id == session_id
                ]
            if destination:
                candidates = [
                    message
                    for message in candidates
                    if message.destination == destination
                ]
            selected = candidates[-limit:]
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
        """Return the channel-neutral status fields the bridge reports.

        Returns:
            dict[str, Any]: Login state, account id, and last error.
        """
        with self._lock:
            return {
                "logged_in": self.logged_in,
                "account_id": self.account_id,
                "last_error": self.last_error,
            }
