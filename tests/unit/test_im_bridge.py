'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: Unit tests for the im_bridge message bus core.
'''

import asyncio

import pytest

import im_bridge


class RecordingEndpoint:
    """An endpoint that records what it received."""

    def __init__(self, name, fail=False):
        self.name = name
        self.fail = fail
        self.received = []

    async def deliver(self, message):
        if self.fail:
            # A supplied exception instance is raised as-is, so a test can name
            # the exact failure class the delivery outcome depends on.
            if isinstance(self.fail, BaseException):
                raise self.fail
            raise RuntimeError(f"{self.name} is down")
        self.received.append(message)


def test_source_vocabulary_is_closed():
    assert im_bridge.SOURCES == frozenset(
        {
            "user_wechat",
            "im_web",
            "scheduler",
            "hook",
            "agent",
            "agent_tool",
            "agent_hook",
            "system",
            "command",
        }
    )


def test_source_kind_names_the_family_of_every_source():
    """Every source maps to one open-ended family, and the two agent paths
    share the agent family while keeping their own concrete source."""
    assert im_bridge.source_kind_for("agent") == "agent"
    assert im_bridge.source_kind_for("agent_tool") == "agent"
    assert im_bridge.source_kind_for("agent_hook") == "agent"
    assert im_bridge.source_kind_for("user_wechat") == "user"
    assert im_bridge.source_kind_for("im_web") == "user"
    assert im_bridge.source_kind_for("scheduler") == "scheduler"
    assert im_bridge.source_kind_for("hook") == "hook"
    assert im_bridge.source_kind_for("system") == "system"
    assert im_bridge.source_kind_for("command") == "system"
    assert im_bridge.source_kind_for("something_new") == "something_new"
    assert im_bridge.source_kind_for("") == "system"
    assert im_bridge.source_kind_for(None) == "system"
    assert im_bridge.SOURCE_KINDS == frozenset(
        {"agent", "user", "scheduler", "hook", "system"}
    )

def test_normalize_source_defaults_when_missing():
    assert im_bridge.normalize_source(None) == im_bridge.SOURCE_HOOK
    assert im_bridge.normalize_source("") == im_bridge.SOURCE_HOOK
    assert im_bridge.normalize_source("   ") == im_bridge.SOURCE_HOOK


def test_normalize_source_accepts_a_known_value():
    assert im_bridge.normalize_source("user_wechat") == "user_wechat"
    assert im_bridge.normalize_source(" im_web ") == "im_web"


def test_normalize_source_refuses_an_unknown_value():
    with pytest.raises(ValueError):
        im_bridge.normalize_source("carrier_pigeon")


def test_normalize_source_refuses_a_non_string():
    with pytest.raises(ValueError):
        im_bridge.normalize_source(7)


def test_register_refuses_an_endpoint_without_a_name():
    bus = im_bridge.ImBridge()
    with pytest.raises(ValueError):
        bus.register(RecordingEndpoint(""))


def test_register_lists_the_endpoint():
    bus = im_bridge.ImBridge()
    bus.register(RecordingEndpoint("agent"))
    bus.register(RecordingEndpoint("im_web"))
    assert bus.names() == ("agent", "im_web")


def test_resolve_defaults_to_the_agent():
    bus = im_bridge.ImBridge()
    agent = RecordingEndpoint("agent")
    bus.register(agent)
    assert bus.resolve("") == [agent]
    assert bus.resolve(im_bridge.DESTINATION_AGENT) == [agent]


def test_resolve_accepts_several_endpoints():
    bus = im_bridge.ImBridge()
    agent = RecordingEndpoint("agent")
    page = RecordingEndpoint("im_web")
    bus.register(agent)
    bus.register(page)
    assert bus.resolve("agent, im_web") == [agent, page]


def test_resolve_refuses_an_unregistered_destination():
    bus = im_bridge.ImBridge()
    bus.register(RecordingEndpoint("agent"))
    with pytest.raises(im_bridge.UnknownDestination):
        bus.resolve("telegram")


def test_dispatch_delivers_to_the_named_endpoint():
    bus = im_bridge.ImBridge()
    agent = RecordingEndpoint("agent")
    bus.register(agent)
    message = im_bridge.BridgeMessage(source="user_wechat", text="hello")
    result = asyncio.run(bus.dispatch(message))
    assert result.ok
    assert result.delivered == ("agent",)
    assert agent.received == [message]


def test_dispatch_attempts_every_endpoint_when_one_fails():
    bus = im_bridge.ImBridge()
    wechat = RecordingEndpoint("user_wechat", fail=True)
    page = RecordingEndpoint("im_web")
    bus.register(wechat)
    bus.register(page)
    message = im_bridge.BridgeMessage(
        source="agent", text="reply", destination="user_wechat, im_web"
    )
    result = asyncio.run(bus.dispatch(message))
    assert not result.ok
    assert result.delivered == ("im_web",)
    assert "user_wechat" in result.failed
    assert page.received == [message]


def test_dispatch_refuses_an_unregistered_destination():
    bus = im_bridge.ImBridge()
    bus.register(RecordingEndpoint("agent"))
    message = im_bridge.BridgeMessage(
        source="agent", text="reply", destination="telegram"
    )
    with pytest.raises(im_bridge.UnknownDestination):
        asyncio.run(bus.dispatch(message))


def test_a_new_endpoint_needs_no_core_change():
    bus = im_bridge.ImBridge()
    bus.register(RecordingEndpoint("agent"))
    telegram = RecordingEndpoint("telegram")
    bus.register(telegram)
    message = im_bridge.BridgeMessage(
        source="scheduler", text="tick", destination="telegram"
    )
    result = asyncio.run(bus.dispatch(message))
    assert result.delivered == ("telegram",)
    assert telegram.received == [message]


def test_bridge_message_defaults():
    message = im_bridge.BridgeMessage(source="hook", text="hi")
    assert message.destination == im_bridge.DESTINATION_AGENT
    assert message.direction == im_bridge.DIRECTION_IN
    assert message.delivery == im_bridge.DELIVERY_SENT
    assert message.kind == "text"


class RecordingStore:
    """A store double that records what the bus persisted."""

    def __init__(self):
        self.rows = []
        self.updates = []

    def record_id(self, message, now_ms=None):
        self.rows.append(message)
        return len(self.rows)

    def mark_delivery(self, row_id, delivery):
        self.updates.append((row_id, delivery))
        return True


def test_record_returns_none_without_a_store():
    bus = im_bridge.ImBridge()
    message = im_bridge.BridgeMessage(source="hook", text="hi")
    assert bus.record(message) is None
    bus.mark_delivery(None, im_bridge.DELIVERY_SENT)


def test_record_persists_the_message_with_the_named_delivery():
    store = RecordingStore()
    bus = im_bridge.ImBridge(store=store)
    message = im_bridge.BridgeMessage(source="hook", text="hi")
    row_id = bus.record(message, delivery=im_bridge.DELIVERY_PENDING)
    assert row_id == 1
    assert store.rows[0].delivery == im_bridge.DELIVERY_PENDING
    assert store.rows[0].text == "hi"


def test_dispatch_persists_before_delivery_and_marks_the_outcome():
    store = RecordingStore()
    bus = im_bridge.ImBridge(store=store)
    agent = RecordingEndpoint("agent")
    bus.register(agent)
    message = im_bridge.BridgeMessage(source="user_wechat", text="hello")
    result = asyncio.run(bus.dispatch(message))
    assert result.ok
    assert store.rows[0].delivery == im_bridge.DELIVERY_PENDING
    assert store.updates == [(1, im_bridge.DELIVERY_SENT)]


def test_dispatch_marks_a_failed_delivery_on_the_same_row():
    store = RecordingStore()
    bus = im_bridge.ImBridge(store=store)
    bus.register(RecordingEndpoint("agent", fail=True))
    message = im_bridge.BridgeMessage(source="user_wechat", text="hello")
    result = asyncio.run(bus.dispatch(message))
    assert not result.ok
    assert store.updates == [(1, im_bridge.DELIVERY_FAILED)]



class _StatusError(Exception):
    """An error that carries an HTTP-like status, as the transport does."""

    def __init__(self, status, code=None):
        super().__init__(f"status {status}")
        self.status = status
        self.code = code


def test_an_ambiguous_error_leaves_the_delivery_outcome_unknown():
    """A lost answer is not a refusal: the platform may have queued it."""
    assert im_bridge.is_ambiguous_delivery(TimeoutError("timed out")) is True
    assert im_bridge.is_ambiguous_delivery(OSError("connection reset")) is True
    assert im_bridge.is_ambiguous_delivery(_StatusError(503)) is True
    assert im_bridge.is_ambiguous_delivery(_StatusError(0)) is True


def test_a_provable_refusal_is_not_ambiguous():
    """Only an error that proves refusal may be recorded as a failure."""
    assert im_bridge.is_ambiguous_delivery(RuntimeError("transport down")) is False
    assert im_bridge.is_ambiguous_delivery(_StatusError(400)) is False
    assert im_bridge.is_ambiguous_delivery(_StatusError(404)) is False


def test_a_business_error_code_outranks_a_successful_transport_status():
    """A 200 answer carrying `ret != 0` is a refusal, not a lost answer."""
    assert im_bridge.is_ambiguous_delivery(_StatusError(200, code=-1)) is False
    assert im_bridge.is_ambiguous_delivery(_StatusError(200, code=0)) is True


def test_dispatch_counts_an_ambiguous_failure_as_delivered_into_the_queue():
    """A message the platform may have queued is not a delivery failure."""
    store = RecordingStore()
    bus = im_bridge.ImBridge(store=store)
    bus.register(RecordingEndpoint("agent", fail=TimeoutError("timed out")))
    message = im_bridge.BridgeMessage(source="user_wechat", text="hello")
    result = asyncio.run(bus.dispatch(message))
    assert result.ok
    assert store.updates == [(1, im_bridge.DELIVERY_SENT)]


def test_dispatch_still_fails_on_a_provable_refusal():
    """A refusal is recorded as a failure, so the diagnostic stays visible."""
    store = RecordingStore()
    bus = im_bridge.ImBridge(store=store)
    bus.register(RecordingEndpoint("agent", fail=_StatusError(200, code=-1)))
    message = im_bridge.BridgeMessage(source="user_wechat", text="hello")
    result = asyncio.run(bus.dispatch(message))
    assert not result.ok
    assert store.updates == [(1, im_bridge.DELIVERY_FAILED)]

class _HistoryRow:
    """One persisted row as the store returns it."""

    def __init__(self, timestamp_ms, created_at_ms):
        self.id = 1
        self.source = "agent"
        self.destination = "im_web"
        self.user_id = "user-a"
        self.text = "reply"
        self.kind = "text"
        self.timestamp_ms = timestamp_ms
        self.direction = "out"
        self.delivery = "sent"
        self.created_at_ms = created_at_ms
        self.session_id = ""


class _HistoryStore:
    """A store double whose history returns one supplied row."""

    def __init__(self, row):
        self._row = row

    def history(self, limit, after_id=None, before_id=None, session_id=None, destination=None):
        return [self._row]


def test_history_falls_back_to_created_at_when_timestamp_is_zero():
    """A row written without a timestamp still shows the time it was stored."""
    bus = im_bridge.ImBridge(store=_HistoryStore(_HistoryRow(0, 1700000000000)))
    messages = bus.history(10)
    assert messages[0]["timestamp_ms"] == 1700000000000


def test_history_keeps_the_message_timestamp_when_present():
    """A row that carries its own timestamp is unchanged."""
    bus = im_bridge.ImBridge(store=_HistoryStore(_HistoryRow(1234, 1700000000000)))
    messages = bus.history(10)
    assert messages[0]["timestamp_ms"] == 1234


def test_dispatch_stamps_the_persisted_row_id_on_the_message():
    """The endpoint receives the id of the row the bus just wrote."""
    store = RecordingStore()
    bus = im_bridge.ImBridge(store=store)
    agent = RecordingEndpoint("agent")
    bus.register(agent)
    message = im_bridge.BridgeMessage(source="user_wechat", text="hello")

    result = asyncio.run(bus.dispatch(message))

    assert result.row_id == 1
    assert message.row_id == 1
    assert agent.received[0].row_id == 1


def test_dispatch_leaves_the_row_id_unset_without_a_store():
    """A bus with no store never invents an id."""
    bus = im_bridge.ImBridge()
    agent = RecordingEndpoint("agent")
    bus.register(agent)
    message = im_bridge.BridgeMessage(source="user_wechat", text="hello")

    asyncio.run(bus.dispatch(message))

    assert message.row_id is None


def test_subkind_vocabulary_is_closed():
    """The sub-kind vocabulary is a closed set, so a typo cannot pass silently."""
    assert im_bridge.SUBKINDS == frozenset({"body", "notice"})


def test_normalize_subkind_accepts_a_known_value():
    """A declared sub-kind is returned unchanged."""
    assert im_bridge.normalize_subkind("notice") == "notice"
    assert im_bridge.normalize_subkind("body") == "body"


def test_normalize_subkind_reads_an_absent_value_as_empty():
    """An absent or blank value means the sender declared nothing."""
    assert im_bridge.normalize_subkind(None) == ""
    assert im_bridge.normalize_subkind("") == ""
    assert im_bridge.normalize_subkind("   ") == ""


def test_normalize_subkind_refuses_an_unknown_value():
    """A value outside the vocabulary is refused instead of silently replaced."""
    with pytest.raises(ValueError) as error:
        im_bridge.normalize_subkind("notce")
    assert "notce" in str(error.value)
    assert "notice" in str(error.value)


def test_normalize_subkind_refuses_a_non_string_value():
    """Only a string can be a sub-kind; a number is refused, not coerced."""
    with pytest.raises(ValueError):
        im_bridge.normalize_subkind(42)


def test_retryable_for_subkind_reads_the_declared_field_only():
    """A notice is not retried; body content and an absent field are."""
    assert im_bridge.retryable_for_subkind("notice") is False
    assert im_bridge.retryable_for_subkind("body") is True
    assert im_bridge.retryable_for_subkind("") is True
    assert im_bridge.retryable_for_subkind(None) is True


def test_bridge_message_carries_the_declared_subkind():
    """The message object keeps the sub-kind the sender declared."""
    message = im_bridge.BridgeMessage(
        source="agent_hook", text="hello", subkind="notice"
    )
    assert message.subkind == "notice"


def test_bridge_message_defaults_to_no_subkind():
    """An existing caller that names no sub-kind keeps an empty field."""
    message = im_bridge.BridgeMessage(source="agent", text="hello")
    assert message.subkind == ""
