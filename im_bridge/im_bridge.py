'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: The im_bridge message bus: source vocabulary, endpoint registry, routing.

The architecture is `endpoints <-> IM_BRIDGE`. `im_bridge` is the core: it
coordinates messages, owns where a message came from and where it goes, and
persists the record. An endpoint is a logical concept, not a transport: it is a
message source and a message receiver at once, and each endpoint owns its own
send and receive mechanism, so one endpoint can be maintained without touching
another. Endpoints never talk to each other directly: every message between two
endpoints, and every message between an endpoint and the agent, passes through
the bridge.

An endpoint is any party that can send or receive a message: an external user's
WeChat, the local im_web page, a scheduled task, a script-triggered hook, or the
agent's own hook. The agent is itself an endpoint.

Adding an endpoint type is registering one endpoint, not editing this module.
The core owns the source vocabulary, the endpoint registry, the routing decision,
the persistence and the delivery call; an endpoint owns its own transport and its
own translation. That is the whole point of the refactor.

Delivery endpoints are independent. A failure on one endpoint never suppresses
another. `dispatch` therefore attempts every resolved endpoint and reports the
outcome per endpoint instead of stopping at the first failure. The im_web page
is an observer of records, not a delivery endpoint.
'''

from dataclasses import dataclass, field, replace
from typing import Any, Protocol

# The closed source vocabulary. A message names the endpoint that produced it,
# and a value outside this set is refused rather than stored, because an
# unattributed message cannot be routed or diagnosed. `source` is the concrete
# value; `source_kind` below names its open-ended family.
SOURCE_USER_WECHAT = "user_wechat"
SOURCE_IM_WEB = "im_web"
SOURCE_SCHEDULER = "scheduler"
SOURCE_HOOK = "hook"
SOURCE_AGENT = "agent"
SOURCE_AGENT_TOOL = "agent_tool"
SOURCE_AGENT_HOOK = "agent_hook"
SOURCE_SYSTEM = "system"
SOURCE_COMMAND = "command"

SOURCES = frozenset({
    SOURCE_USER_WECHAT,
    SOURCE_IM_WEB,
    SOURCE_SCHEDULER,
    SOURCE_HOOK,
    SOURCE_AGENT,
    SOURCE_AGENT_TOOL,
    SOURCE_AGENT_HOOK,
    SOURCE_SYSTEM,
    SOURCE_COMMAND,
})

# The family a concrete source belongs to. `agent` stays a valid concrete value
# for records written before the split, and it maps to the `agent` family.
SOURCE_KIND_AGENT = "agent"
SOURCE_KIND_USER = "user"
SOURCE_KIND_SCHEDULER = "scheduler"
SOURCE_KIND_HOOK = "hook"
SOURCE_KIND_SYSTEM = "system"

SOURCE_KINDS = frozenset({
    SOURCE_KIND_AGENT,
    SOURCE_KIND_USER,
    SOURCE_KIND_SCHEDULER,
    SOURCE_KIND_HOOK,
    SOURCE_KIND_SYSTEM,
})

SOURCE_KIND_BY_SOURCE = {
    SOURCE_AGENT: SOURCE_KIND_AGENT,
    SOURCE_AGENT_TOOL: SOURCE_KIND_AGENT,
    SOURCE_AGENT_HOOK: SOURCE_KIND_AGENT,
    SOURCE_USER_WECHAT: SOURCE_KIND_USER,
    SOURCE_IM_WEB: SOURCE_KIND_USER,
    SOURCE_SCHEDULER: SOURCE_KIND_SCHEDULER,
    SOURCE_HOOK: SOURCE_KIND_HOOK,
    SOURCE_SYSTEM: SOURCE_KIND_SYSTEM,
    SOURCE_COMMAND: SOURCE_KIND_SYSTEM,
}

# The sub-classification of `kind`. `kind` says what a message is made of
# (`text`, `image`, `voice`, `file`, `video`, `unknown`); `subkind` says what
# sort of message it is within that kind, and the sender declares it. The
# receiver decides retryability from this field instead of guessing from the
# text shape, because a text classifier cannot tell a notice from a human's
# prose that happens to look like one.
SUBKIND_BODY = "body"
SUBKIND_NOTICE = "notice"
SUBKINDS = frozenset({SUBKIND_BODY, SUBKIND_NOTICE})


def normalize_subkind(value: Any) -> str:
    """Return a usable sub-kind, or an empty string when the caller named none.

    The vocabulary is closed: a value outside it is refused rather than
    silently replaced, because a typo that turned a notice into body content
    would bring back the replay flood the field exists to stop.

    Args:
        value: The candidate sub-kind, as received from a caller.

    Returns:
        str: One of `SUBKINDS`, or an empty string when the caller named none.

    Raises:
        ValueError: When the value is present but outside the vocabulary.
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"subkind must be a string, got {type(value).__name__}")
    candidate = value.strip()
    if not candidate:
        return ""
    if candidate not in SUBKINDS:
        known = ", ".join(sorted(SUBKINDS))
        raise ValueError(f"unknown subkind {candidate!r}; expected one of: {known}")
    return candidate


def retryable_for_subkind(subkind: Any) -> bool:
    """Return whether a message with this sub-kind may be retried.

    A notice is delivered once: a provable refusal drops it instead of keeping
    it queued for replay, because replaying a stale notice after channel
    recovery would re-deliver noise. Body content, and a message whose sender
    declared no sub-kind, stays retryable so a transient refusal is retried.

    Args:
        subkind: The declared sub-kind, as received from a caller or a record.

    Returns:
        bool: True when the message may be retried.
    """
    if not isinstance(subkind, str):
        return True
    return subkind.strip() != SUBKIND_NOTICE

# The destination that means "the agent". A message that names no destination
# goes here, which keeps every existing caller working unchanged.
DESTINATION_AGENT = "agent"
# The delivery outcome recorded for one message. `pending` is the state of a
# message that is persisted before its delivery is attempted, so a delivery that
# never completes is still attributable.
DELIVERY_PENDING = "pending"
DELIVERY_SENT = "sent"
DELIVERY_FAILED = "failed"

# Direction labels, matching the in-memory recent-message buffers.
DIRECTION_IN = "in"
DIRECTION_OUT = "out"
# The WeChat side keeps its own delivery queue, and a message that reached that
# queue is delivered even when the answer never came back. Only an error that
# proves the platform refused the message may be recorded as a delivery
# failure; an error that merely lost the answer must not be.
#
# The classification is duck-typed on purpose: the core owns the outcome
# vocabulary and must not import a transport, so an error is recognised by the
# attributes it carries rather than by its class.
_AMBIGUOUS_ERROR_NAMES = frozenset(
    {
        "TimeoutError",
        "ConnectionError",
        "ConnectionResetError",
        "ServerDisconnectedError",
        "ClientConnectorError",
        "ClientOSError",
        "ClientPayloadError",
        "ServerTimeoutError",
        "SocketTimeoutError",
    }
)


def is_ambiguous_delivery(error: BaseException) -> bool:
    """Return whether an error leaves the delivery outcome unknown.

    A message the WeChat platform accepted into its own queue is delivered, so
    an error that cannot prove a refusal must not be recorded as a delivery
    failure. A transport timeout, a broken connection, a server error, or an
    unparseable answer all leave the outcome unknown: the request may already
    have been queued. A refusal is proved by the platform itself, either by a
    client error status or by a business error code in the answer, and then the
    message never entered the queue.

    Args:
        error (BaseException): The error one delivery attempt raised.

    Returns:
        bool: True when the outcome is unknown, False when the platform
            provably refused the message.
    """
    if isinstance(error, (TimeoutError, OSError)):
        return True
    if type(error).__name__ in _AMBIGUOUS_ERROR_NAMES:
        return True
    # A business error code is the platform's own verdict on the message, and
    # it outranks the transport status: a 200 answer carrying `ret != 0` is a
    # refusal, not a lost answer.
    code = getattr(error, "code", None)
    if isinstance(code, int) and code != 0:
        return False
    status = getattr(error, "status", None)
    if isinstance(status, int):
        # A 4xx status is the platform's own refusal. A 5xx, or no usable
        # status at all, says nothing about whether the message was queued.
        return status < 400 or status >= 500
    return False


def normalize_source(value: Any, default: str = SOURCE_HOOK) -> str:
    """Return a usable source identifier.

    A caller that names no source is attributed to the endpoint that delivered
    the message, never left unattributed. A value outside the vocabulary is
    refused rather than silently replaced, because a wrong source is worse than
    a missing one.

    Args:
        value: The candidate source, as received from a caller.
        default (str): The source used when the caller named none.

    Returns:
        str: A source identifier from `SOURCES`.

    Raises:
        ValueError: When the value is present but outside the vocabulary.
    """
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"source must be a string, got {type(value).__name__}")
    candidate = value.strip()
    if not candidate:
        return default
    if candidate not in SOURCES:
        known = ", ".join(sorted(SOURCES))
        raise ValueError(f"unknown source {candidate!r}; expected one of: {known}")
    return candidate


def source_kind_for(source: Any) -> str:
    """Return the family a concrete source belongs to.

    The family is derived, never stored as a separate decision, so a consumer
    that groups by family does not have to know every concrete value. A source
    outside the vocabulary keeps its own name as its family, which is what makes
    the family set open-ended: a new source is usable before anyone names a
    family for it.

    Args:
        source: The concrete source, as received from a caller or a record.

    Returns:
        str: The family name for that source.
    """
    if not isinstance(source, str):
        return SOURCE_KIND_SYSTEM
    candidate = source.strip()
    if not candidate:
        return SOURCE_KIND_SYSTEM
    return SOURCE_KIND_BY_SOURCE.get(candidate, candidate)


@dataclass
class BridgeMessage:
    """One message carried by the bus.

    The record makes provenance and destination unambiguous: `source` names the
    endpoint that produced the message, `destination` names the endpoint the
    message is addressed to, and `delivery` names the outcome of the delivery.

    `session_id` names the agent session the message belongs to. It is optional
    and empty by default, which is the single-session mode every existing caller
    uses: one shared agent serves every conversation. In multi-user mode the
    listener records one session per user and stamps it here, so a record, a
    queue entry and a reply can all be attributed to the session that owns them.
    """

    source: str
    text: str
    user_id: str = ""
    kind: str = "text"
    timestamp_ms: int = 0
    destination: str = DESTINATION_AGENT
    direction: str = DIRECTION_IN
    delivery: str = DELIVERY_SENT
    session_id: str = ""
    # The family `source` belongs to. It is derived from `source` by
    # `source_kind_for` and is never an independent decision, so a consumer that
    # groups by family reads one field instead of knowing every concrete value.
    source_kind: str = ""
    # The persisted row id, stamped by `dispatch` before delivery so an endpoint
    # that records the message names the same row. None means the message was
    # never persisted.
    row_id: int | None = None
    # An opaque marker the business side attaches to the message. The bridge
    # carries it verbatim, records it, and hands it back on a read; it never
    # interprets the value, never whitelists it, and never derives behaviour
    # from it. Empty means no marker, which is what every existing caller has.
    marker: str = ""
    # The sub-classification of `kind`, declared by the sender. The receiver
    # decides retryability from this field instead of guessing from the text
    # shape. Empty means the sender declared nothing, which is body content.
    subkind: str = ""

    def __post_init__(self) -> None:
        """Fill the derived family when the caller named none.

        A caller that sets `source_kind` explicitly keeps its value, so a record
        read back from a store is not recomputed and a caller that names a family
        for a source outside the vocabulary is not overridden.
        """
        if not self.source_kind:
            self.source_kind = source_kind_for(self.source)


class Endpoint(Protocol):
    """One party the bus can deliver to.

    An endpoint owns its own transport and its own translation between its wire
    format and a bridge message. The bus only calls `deliver`.
    """

    name: str

    async def deliver(self, message: BridgeMessage) -> None:
        """Deliver one message to this endpoint.

        Args:
            message (BridgeMessage): The message to deliver.

        Raises:
            Exception: When the delivery failed, so the bus can report it.
        """


@dataclass
class DispatchResult:
    """The persistence and per-endpoint outcome of one dispatch.

    A failure on one endpoint never suppresses another, so the result names both
    the endpoints that received the message and the ones that failed. `row_id`
    identifies the local record written before any endpoint was attempted.
    """

    row_id: int | None = None
    delivered: tuple[str, ...] = ()
    failed: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """Return whether every resolved endpoint received the message.

        Returns:
            bool: True when nothing failed.
        """
        return not self.failed

    @property
    def accepted(self) -> bool:
        """Return whether the message was persisted before delivery.

        Returns:
            bool: True when the store returned a positive local row id.
        """
        return isinstance(self.row_id, int) and self.row_id > 0


class UnknownDestination(Exception):
    """Raised when a message names a destination that is not registered."""


class ImBridge:
    """The message bus: an endpoint registry plus the routing decision."""

    def __init__(self, log=None, store=None) -> None:
        """Create an empty bus.

        Args:
            log: Callable sink receiving one diagnostic line, or None.
            store: The message store that persists every message the bus
                carries, or None when persistence is unavailable. The store is
                an observation, never a delivery guarantee, so a missing store
                never blocks a delivery.
        """
        self._endpoints: dict[str, Endpoint] = {}
        self._log = log or (lambda message: None)
        self._store = store

    def register(self, endpoint: Endpoint) -> None:
        """Register one endpoint under its own name.

        Registering is the only step a new endpoint type needs: the routing code
        is not edited, which is what makes the bus extensible.

        Args:
            endpoint (Endpoint): The endpoint to register.

        Raises:
            ValueError: When the endpoint has no usable name.
        """
        name = getattr(endpoint, "name", "")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("an endpoint must have a non-empty name")
        self._endpoints[name.strip()] = endpoint

    def names(self) -> tuple[str, ...]:
        """Return the registered endpoint names, sorted.

        Returns:
            tuple[str, ...]: The registered names.
        """
        return tuple(sorted(self._endpoints))

    def resolve(self, destination: str) -> list[Endpoint]:
        """Resolve a destination to the endpoints that own it.

        A destination may name one endpoint or several, separated by commas. A
        destination that is not registered is refused, because a message
        delivered to a guessed destination is worse than a refused one.

        Args:
            destination (str): The destination named by the message.

        Returns:
            list[Endpoint]: The endpoints to deliver to, in the named order.

        Raises:
            UnknownDestination: When any named endpoint is not registered.
        """
        raw = destination if isinstance(destination, str) else ""
        names = [part.strip() for part in raw.split(",") if part.strip()]
        if not names:
            names = [DESTINATION_AGENT]
        missing = [name for name in names if name not in self._endpoints]
        if missing:
            known = ", ".join(self.names()) or "none"
            raise UnknownDestination(
                f"unregistered destination: {', '.join(missing)}; "
                f"registered endpoints: {known}"
            )
        return [self._endpoints[name] for name in names]

    def record(self, message: BridgeMessage, delivery: str | None = None) -> int | None:
        """Persist one message the bus carried.

        The store is an observation, never a delivery guarantee, so a missing or
        failing store returns None and never raises.

        Args:
            message (BridgeMessage): The message to persist.
            delivery (str | None): The outcome label to store, or None to keep
                the label the message already carries.

        Returns:
            int | None: The row id, or None when the message was not persisted.
        """
        if self._store is None:
            return None
        stored = message if delivery is None else replace(message, delivery=delivery)
        return self._store.record_id(stored)

    def mark_delivery(self, row_id: int | None, delivery: str) -> None:
        """Write the delivery outcome of one persisted message.

        Args:
            row_id (int | None): The row id returned by `record`, or None.
            delivery (str): The outcome label, `sent` or `failed`.
        """
        if row_id is None or self._store is None:
            return
        self._store.mark_delivery(row_id, delivery)

    def history(
        self,
        limit: int,
        after_id: int | None = None,
        before_id: int | None = None,
        session_id: str | None = None,
        destination: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return persisted messages as JSON-ready cursor rows.

        `session_id` is an optional filter: when it is a non-empty string only
        the rows that belong to that session are returned, so a reader can show
        one session's conversation. `destination` is the same kind of optional
        filter for the destination a row was written for. A caller that omits
        both keeps the whole history, which is the global view.

        Args:
            limit (int): Maximum rows to return.
            after_id (int | None): Select rows newer than this id.
            before_id (int | None): Select rows older than this id.
            session_id (str | None): Optional session filter.
            destination (str | None): Optional destination filter.

        Returns:
            list[dict[str, Any]]: The selected rows, oldest first.
        """
        if self._store is None or not hasattr(self._store, "history"):
            return []
        rows = []
        for row in self._store.history(
            limit,
            after_id=after_id,
            before_id=before_id,
            session_id=session_id,
            destination=destination,
        ):
            entry = {
                "id": row.id, "source": row.source,
                "source_kind": getattr(row, "source_kind", "")
                or source_kind_for(row.source),
                "destination": row.destination,
                "user_id": row.user_id, "text": row.text, "kind": row.kind,
                "timestamp_ms": row.timestamp_ms or row.created_at_ms, "direction": row.direction,
                "delivery": row.delivery, "session_id": row.session_id,
            }
            # The marker is reported only when the row carries one, so a reader
            # that never sets it sees exactly the shape it saw before.
            marker = getattr(row, "marker", "")
            if marker:
                entry["marker"] = marker
            rows.append(entry)
        return rows

    async def dispatch(
        self, message: BridgeMessage, require_persistence: bool = False
    ) -> DispatchResult:
        """Deliver one message to every endpoint its destination names.

        Every resolved endpoint is attempted even when an earlier one fails, so
        one channel's failure never suppresses another. The message is persisted
        before delivery is attempted, so a failed delivery is still attributable
        and still visible, and the outcome is written on the same row afterwards.

        Args:
            message (BridgeMessage): The message to deliver.
            require_persistence (bool): Refuse delivery when the store cannot
                write the message. Most observation-only paths keep the legacy
                best-effort behavior; acceptance-sensitive callers set this.

        Returns:
            DispatchResult: The local row id plus endpoints that received the
                message and endpoints that failed, with each failure reason.

        Raises:
            UnknownDestination: When the destination is not registered, so
                nothing is delivered.
        """
        endpoints = self.resolve(message.destination)
        row_id = self.record(message, delivery=DELIVERY_PENDING)
        if require_persistence and row_id is None:
            return DispatchResult()
        # The row id is stamped on the message before delivery, so an endpoint
        # that records the message names the same persisted row instead of
        # writing a second one.
        message.row_id = row_id
        delivered: list[str] = []
        failed: dict[str, str] = {}
        for endpoint in endpoints:
            try:
                await endpoint.deliver(message)
            except Exception as error:
                reason = f"{type(error).__name__}: {error}"
                if is_ambiguous_delivery(error):
                    # The platform may already have queued this message, so the
                    # outcome is unknown rather than refused. Recording a
                    # failure here would report a delivered message as lost.
                    delivered.append(endpoint.name)
                    self._log(
                        f"message {row_id} delivery to {endpoint.name} outcome "
                        f"unknown, counted as delivered into the queue: {reason}"
                    )
                    continue
                failed[endpoint.name] = reason
                self._log(
                    f"message {row_id} delivery to {endpoint.name} failed: {reason}"
                )
                continue
            delivered.append(endpoint.name)
        self.mark_delivery(row_id, DELIVERY_FAILED if failed else DELIVERY_SENT)
        return DispatchResult(row_id=row_id, delivered=tuple(delivered), failed=failed)
