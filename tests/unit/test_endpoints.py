'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: Unit tests for the endpoints the listener registers with the bus.

An endpoint owns its own transport and its own translation; the bus only calls
`deliver`. These tests pin the two endpoints the listener registers today and
the wiring that makes the listener route its inbound message through the bus
instead of appending to the queue directly.
'''

import asyncio

import pytest

import config as listener_config
from agent_endpoint import AgentEndpoint, QueueFull
from user_wechat_endpoint import UserWechatEndpoint
from im_bridge import (
    DESTINATION_AGENT,
    SOURCE_USER_WECHAT,
    BridgeMessage,
    ImBridge,
)
from rotating_log import RotatingLog
from weixin_adapter import InboundMessage
from weixin_listener import Listener

SENDER = "operator@im.wechat"
NOW = 1_700_000_000_000


class RecordingSupervisor:
    """A supervisor that never touches the CLI or the WeChat API."""

    def __init__(self) -> None:
        """Create an empty recorder."""
        self.delivered = []
        self.stopped = False
        self._progress = None

    def set_progress(self, progress) -> None:
        """Accept the listener's stage reporter."""
        self._progress = progress

    async def deliver(self, text: str) -> bool:
        """Record one delivery."""
        self.delivered.append(text)
        return True

    def stop(self) -> None:
        """Record that the listener released the agent."""
        self.stopped = True

    async def observe_status(self) -> tuple:
        """Report no recorded session, so `/status` stays local."""
        return [], "", ""

    async def observe_session_detail(self, session_id: str) -> tuple:
        """Report no stopped-session document."""
        return None, ""


def _listener(tmp_path, queue_max: int = 100) -> Listener:
    """Build a listener that never binds a socket or polls WeChat.

    Args:
        tmp_path: The pytest temporary directory.
        queue_max (int): The delivery queue bound.

    Returns:
        Listener: A listener whose adapter send is replaced by a recorder.
    """
    resolved = listener_config.ListenerConfig(
        state_dir=str(tmp_path),
        socket_path=str(tmp_path / "bridge.sock"),
        token_path=str(tmp_path / "credentials.json"),
        log_path=str(tmp_path / "listener.log"),
        log_max_bytes=1024 * 1024,
        log_backups=2,
        allowed_users=(),
        base_url="",
        queue_max=queue_max,
    )
    log = RotatingLog(resolved.log_path, resolved.log_max_bytes, resolved.log_backups)
    listener = Listener(resolved, log, RecordingSupervisor())
    listener.sent = []

    async def record_send(user_id: str, context_token: str, text: str) -> None:
        listener.sent.append((user_id, text))

    listener._adapter.send_text = record_send
    return listener


def _inbound(text: str, user_id: str = SENDER) -> InboundMessage:
    """Build one inbound message."""
    return InboundMessage(
        user_id=user_id,
        text=text,
        kind="text",
        timestamp_ms=NOW,
        context_token="ctx-1",
    )


def test_agent_endpoint_hands_the_message_to_the_queue_callback():
    """The agent endpoint calls the enqueue callback with the message fields."""
    calls = []
    endpoint = AgentEndpoint(lambda user_id, text: calls.append((user_id, text)))
    message = BridgeMessage(source=SOURCE_USER_WECHAT, text="hello", user_id=SENDER)

    asyncio.run(endpoint.deliver(message))

    assert endpoint.name == DESTINATION_AGENT
    assert calls == [(SENDER, "hello")]


def test_agent_endpoint_reports_a_full_queue():
    """A full queue is reported as QueueFull, so the bus records the failure."""

    def refuse(user_id, text):
        raise QueueFull("delivery queue full (1)")

    endpoint = AgentEndpoint(refuse)
    message = BridgeMessage(source=SOURCE_USER_WECHAT, text="hello", user_id=SENDER)

    with pytest.raises(QueueFull):
        asyncio.run(endpoint.deliver(message))


def test_user_wechat_endpoint_awaits_the_send_callback():
    """The WeChat endpoint forwards the persisted row id with the message."""
    calls = []

    async def send(user_id, text, source="agent", row_id=None):
        calls.append((user_id, text, source, row_id))

    endpoint = UserWechatEndpoint(send)
    message = BridgeMessage(
        source="agent", text="reply", user_id=SENDER, row_id=42
    )

    asyncio.run(endpoint.deliver(message))

    assert endpoint.name == SOURCE_USER_WECHAT
    assert calls == [(SENDER, "reply", "agent", 42)]


def test_user_wechat_endpoint_passes_the_message_source():
    """The message's own source reaches the send callback, not a default."""
    calls = []

    async def send(user_id, text, source="agent", row_id=None):
        calls.append((user_id, text, source, row_id))

    endpoint = UserWechatEndpoint(send)
    message = BridgeMessage(source="command", text="reply", user_id=SENDER)

    asyncio.run(endpoint.deliver(message))

    assert calls == [(SENDER, "reply", "command", None)]


def test_listener_registers_the_agent_and_wechat_endpoints(tmp_path):
    """The listener registers both endpoints it owns on its bus."""
    listener = _listener(tmp_path)

    assert listener._bridge_bus.names() == (DESTINATION_AGENT, SOURCE_USER_WECHAT)


def test_listener_routes_an_inbound_message_through_the_bus(tmp_path):
    """An inbound message reaches the agent endpoint through the bus."""
    listener = _listener(tmp_path)

    asyncio.run(listener._handle_inbound(_inbound("hello agent")))

    assert list(listener._pending) == [(SENDER, "hello agent")]
    assert listener._state.peek_pending_reply() == SENDER


def test_listener_keeps_the_queue_full_log_wording(tmp_path):
    """A full queue still logs the documented line and drops the message."""
    listener = _listener(tmp_path, queue_max=1)

    asyncio.run(listener._handle_inbound(_inbound("first message please")))
    asyncio.run(listener._handle_inbound(_inbound("second message please")))

    assert list(listener._pending) == [(SENDER, "first message please")]
    log_text = (tmp_path / "listener.log").read_text(encoding="utf-8")
    assert "delivery queue full" in log_text


def test_listener_bus_dispatch_reaches_a_newly_registered_endpoint(tmp_path):
    """A new endpoint registered on the listener's bus needs no listener edit."""
    listener = _listener(tmp_path)
    received = []

    class PageEndpoint:
        name = "im_web"

        async def deliver(self, message):
            received.append(message)

    listener._bridge_bus.register(PageEndpoint())
    message = BridgeMessage(
        source="agent", text="reply", user_id=SENDER, destination="im_web"
    )

    result = asyncio.run(listener._bridge_bus.dispatch(message))

    assert result.delivered == ("im_web",)
    assert received == [message]


def test_a_declared_notice_dispatched_to_wechat_is_enqueued_non_retryable(tmp_path):
    """A message the sender declared a notice reaches the WeChat queue once.

    The listener's WeChat endpoint reads the declared `subkind` instead of
    inspecting the text, so a notice is enqueued for one delivery and a
    provable refusal drops it rather than replaying it later.
    """
    import reply_cache

    listener = _listener(tmp_path)
    listener._state.remember_context(SENDER, "ctx-1")
    message = BridgeMessage(
        source="agent_hook",
        text="[manager] [Tool call] Dispatched a task to wx-dev: do the thing",
        user_id=SENDER,
        destination=SOURCE_USER_WECHAT,
        subkind="notice",
    )

    result = asyncio.run(listener._bridge_bus.dispatch(message))

    assert result.delivered == (SOURCE_USER_WECHAT,)
    cache = listener._state.reply_cache(reply_cache.DIRECTION_WECHAT)
    assert cache.entries_with_retryable() == [
        (
            SENDER,
            "[manager] [Tool call] Dispatched a task to wx-dev: do the thing",
            "agent_hook",
            result.row_id,
            False,
            "",
        )
    ]


def test_a_body_message_that_looks_like_a_notice_tag_stays_retryable(tmp_path):
    """The text shape decides nothing: a declared body keeps its retry."""
    import reply_cache

    listener = _listener(tmp_path)
    listener._state.remember_context(SENDER, "ctx-1")
    message = BridgeMessage(
        source="agent_hook",
        text="[manager] [Tool call] Dispatched a task to wx-dev: do the thing",
        user_id=SENDER,
        destination=SOURCE_USER_WECHAT,
        subkind="body",
    )

    result = asyncio.run(listener._bridge_bus.dispatch(message))

    cache = listener._state.reply_cache(reply_cache.DIRECTION_WECHAT)
    assert cache.entries_with_retryable() == [
        (
            SENDER,
            "[manager] [Tool call] Dispatched a task to wx-dev: do the thing",
            "agent_hook",
            result.row_id,
            True,
            "",
        )
    ]


def test_a_body_reply_dispatched_to_wechat_stays_retryable(tmp_path):
    """Body content keeps the retry behaviour the hint filter must not change."""
    import reply_cache

    listener = _listener(tmp_path)
    listener._state.remember_context(SENDER, "ctx-1")
    message = BridgeMessage(
        source="agent", text="the real answer", user_id=SENDER,
        destination=SOURCE_USER_WECHAT,
    )

    result = asyncio.run(listener._bridge_bus.dispatch(message))

    cache = listener._state.reply_cache(reply_cache.DIRECTION_WECHAT)
    assert cache.entries_with_retryable() == [
        (SENDER, "the real answer", "agent", result.row_id, True, "")
    ]
