'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-29
Purpose: Pin im_web-only routing when the WeChat channel is unavailable.

When WeChat is not configured, not connected, or the connect marker closed the
connection, the bridge must not call the WeChat transport. The agent answer is
persisted as an `agent -> im_web` record instead, so the im_web page can still
observe it.
'''

import asyncio
import json

import bridge_server
import im_bridge
import reply_cache
import weixin_channel_policy
import weixin_channel_state


class Recorder:
    """Capture the text the bridge asks to send to WeChat."""

    def __init__(self) -> None:
        """Create an empty recorder."""
        self.calls = []

    async def __call__(
        self, user_id: str, text: str, source: str = "agent", marker: str = ""
    ) -> None:
        """Record one WeChat delivery attempt."""
        self.calls.append((user_id, text))


class RecordingStore:
    """Persist bridge messages in memory and expose the recorded rows."""

    def __init__(self, fail: bool = False) -> None:
        """Create a store that can simulate a failed local write."""
        self.fail = fail
        self.rows = []
        self.updates = []

    def record_id(self, message, now_ms=None):
        """Record one message and return its row id."""
        if self.fail:
            return None
        self.rows.append(message)
        return len(self.rows)

    def mark_delivery(self, row_id, delivery):
        """Record one delivery outcome."""
        self.updates.append((row_id, delivery))
        return True


def _endpoint(name, sender):
    """Build one endpoint double around a send recorder."""

    class Endpoint:
        """Forward bridge messages to the supplied recorder."""

        async def deliver(self, message):
            await sender(message.user_id, message.text)

    endpoint = Endpoint()
    endpoint.name = name
    return endpoint


async def _request(socket_path: str, payload: dict) -> dict:
    """Send one JSON request to the bridge and return its reply."""
    reader, writer = await asyncio.open_unix_connection(socket_path)
    try:
        writer.write(json.dumps(payload).encode("utf-8") + b"\n")
        await writer.drain()
        raw = await reader.readline()
    finally:
        writer.close()
        await writer.wait_closed()
    return json.loads(raw.decode("utf-8"))


def _run(coro):
    """Run one coroutine to completion."""
    return asyncio.run(coro)


def _drain(shared, send):
    """Run one drain pass over the WeChat outbound queue.

    The bridge only enqueues, so a test that wants to see the text reach the
    transport must drain the queue the way the listener's worker does.

    Args:
        shared (WeixinChannelState): State owning the outbound queue.
        send: Coroutine called with one queued entry.

    Returns:
        int: How many entries the drain delivered.
    """
    return _run(
        reply_cache.flush_pending_replies(
            shared.reply_cache(reply_cache.DIRECTION_WECHAT),
            send,
            lambda uid: True,
            on_error=shared.set_error,
        )
    )


def _server(tmp_path, shared, sender, store, policy):
    """Build a bridge server with a message bus and the supplied policy."""
    socket_path = str(tmp_path / "bridge.sock")
    bus = im_bridge.ImBridge(store=store)
    bus.register(_endpoint("user_wechat", sender))
    server = bridge_server.BridgeServer(
        socket_path,
        shared,
        sender,
        message_bus=bus,
        channel_policy=policy,
    )
    return socket_path, server


def _connected_state():
    """Build a WeChat state that is logged in with a pending conversation."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.set_logged_in("bot-1")
    shared.remember_context("user-a", "ctx-1")
    shared.mark_pending_reply("user-a")
    return shared


def test_reply_now_records_im_web_only_when_wechat_is_not_connected(tmp_path):
    """A logged-out channel must not be called; the answer goes to im_web."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    shared.mark_pending_reply("user-a")
    sender = Recorder()
    store = RecordingStore()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)
    socket_path, server = _server(tmp_path, shared, sender, store, policy)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path, {"action": "reply_now", "text": "still working"}
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert reply["accepted"] is True
    assert reply["sent"] is True
    assert reply["destination"] == "im_web"
    assert reply["message_id"] == 1
    assert sender.calls == []
    assert len(store.rows) == 1
    assert store.rows[0].source == "agent_tool"
    assert store.rows[0].source_kind == "agent"
    assert store.rows[0].destination == "im_web"
    assert store.rows[0].delivery == "sent"
    assert store.rows[0].timestamp_ms > 0


def test_reply_now_records_im_web_only_when_wechat_is_not_configured(tmp_path):
    """A deployment with no credentials file must not be called."""
    shared = _connected_state()
    sender = Recorder()
    store = RecordingStore()
    policy = weixin_channel_policy.WeixinChannelPolicy(
        shared, configured=lambda: False
    )
    socket_path, server = _server(tmp_path, shared, sender, store, policy)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path, {"action": "reply_now", "text": "still working"}
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert reply["destination"] == "im_web"
    assert sender.calls == []
    assert store.rows[0].destination == "im_web"


def test_reply_now_records_im_web_only_when_the_connect_marker_is_closed(tmp_path):
    """A marker-closed listener must not talk to WeChat at all."""
    shared = _connected_state()
    sender = Recorder()
    store = RecordingStore()
    policy = weixin_channel_policy.WeixinChannelPolicy(
        shared, connect_enabled=lambda: False
    )
    socket_path, server = _server(tmp_path, shared, sender, store, policy)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path, {"action": "reply_now", "text": "still working"}
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert reply["destination"] == "im_web"
    assert sender.calls == []
    assert store.rows[0].destination == "im_web"


def test_reply_agent_records_im_web_only_when_wechat_is_unavailable(tmp_path):
    """The final answer must reach im_web when WeChat cannot be called."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    shared.mark_pending_reply("user-a")
    sender = Recorder()
    store = RecordingStore()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)
    socket_path, server = _server(tmp_path, shared, sender, store, policy)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {"action": "reply_agent", "text": "final answer", "agent_id": "manager"},
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert reply["accepted"] is True
    assert reply["sent"] is True
    assert reply["destination"] == "im_web"
    assert reply["agent_id"] == "manager"
    assert sender.calls == []
    assert len(store.rows) == 1
    assert store.rows[0].source == "agent_hook"
    assert store.rows[0].source_kind == "agent"
    assert store.rows[0].destination == "im_web"
    assert store.rows[0].delivery == "sent"
    assert store.rows[0].timestamp_ms > 0


def test_reply_agent_im_web_only_fails_when_persistence_fails(tmp_path):
    """A failed local write must be reported, not claimed as accepted."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    shared.mark_pending_reply("user-a")
    sender = Recorder()
    store = RecordingStore(fail=True)
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)
    socket_path, server = _server(tmp_path, shared, sender, store, policy)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {"action": "reply_agent", "text": "final answer", "agent_id": "manager"},
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is False
    assert reply["accepted"] is False
    assert "persistence failed" in reply["error"]
    assert sender.calls == []


def test_notify_pending_fails_closed_when_wechat_is_unavailable(tmp_path):
    """A stage notice is not an answer and must not become an im_web record."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    shared.mark_pending_reply("user-a")
    sender = Recorder()
    store = RecordingStore()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)
    socket_path, server = _server(tmp_path, shared, sender, store, policy)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path, {"action": "notify_pending", "text": "stage notice"}
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is False
    assert "channel unavailable" in reply["error"]
    assert sender.calls == []
    assert store.rows == []


def test_reply_now_still_delivers_to_wechat_when_the_channel_is_available(tmp_path):
    """An available channel keeps the existing WeChat delivery behaviour."""
    shared = _connected_state()
    sender = Recorder()
    store = RecordingStore()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)
    socket_path, server = _server(tmp_path, shared, sender, store, policy)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path, {"action": "reply_now", "text": "still working"}
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert reply["sent"] is True
    assert reply["destination"] == "user_wechat"
    assert sender.calls == [
        ("user-a", f"{weixin_channel_policy.REPLY_PREFIX}still working")
    ]
    assert store.rows[0].destination == "user_wechat"


def test_available_is_false_when_the_connect_marker_is_closed():
    """The marker fact alone makes the channel unavailable."""
    shared = _connected_state()
    policy = weixin_channel_policy.WeixinChannelPolicy(
        shared, connect_enabled=lambda: False
    )

    assert policy.available() is False


def test_available_is_false_when_credentials_are_missing():
    """A deployment with no credentials file is not configured."""
    shared = _connected_state()
    policy = weixin_channel_policy.WeixinChannelPolicy(
        shared, configured=lambda: False
    )

    assert policy.available() is False


def test_available_is_false_when_the_listener_is_not_logged_in():
    """A listener that never logged in cannot deliver to WeChat."""
    shared = weixin_channel_state.WeixinChannelState()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)

    assert policy.available() is False


def test_available_is_true_when_configured_connected_and_marker_open():
    """All three facts true means WeChat may receive a delivery."""
    shared = _connected_state()
    policy = weixin_channel_policy.WeixinChannelPolicy(
        shared, connect_enabled=lambda: True, configured=lambda: True
    )

    assert policy.available() is True


def test_reply_agent_records_im_web_only_when_the_conversation_has_no_context_token(
    tmp_path,
):
    """An im_web-originated conversation has no WeChat token; the answer is kept.

    A synthetic im_web inbound carries an empty context token, so WeChat can
    never deliver the answer. im_web is an independent delivery target, so the
    answer must be persisted as an `agent -> im_web` record instead of being
    refused with `no context token`.
    """
    shared = weixin_channel_state.WeixinChannelState()
    shared.set_logged_in("bot-1")
    shared.mark_pending_reply("test-operator")
    sender = Recorder()
    store = RecordingStore()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)
    socket_path, server = _server(tmp_path, shared, sender, store, policy)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {"action": "reply_agent", "text": "final answer", "agent_id": "manager"},
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert reply["accepted"] is True
    assert reply["sent"] is True
    assert reply["destination"] == "im_web"
    assert reply["to"] == "test-operator"
    assert sender.calls == []
    assert len(store.rows) == 1
    assert store.rows[0].source == "agent_hook"
    assert store.rows[0].source_kind == "agent"
    assert store.rows[0].destination == "im_web"
    assert store.rows[0].delivery == "sent"


def test_reply_agent_still_delivers_to_wechat_when_the_token_is_cached(tmp_path):
    """A real WeChat conversation with a token keeps the WeChat delivery."""
    shared = _connected_state()
    sender = Recorder()
    store = RecordingStore()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)
    socket_path, server = _server(tmp_path, shared, sender, store, policy)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {"action": "reply_agent", "text": "final answer", "agent_id": "manager"},
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    _drain(shared, sender)
    assert reply["ok"] is True
    assert reply["sent"] is True
    assert reply["to"] == "user-a"
    assert sender.calls == [("user-a", "final answer")]


def test_reply_agent_without_a_recipient_records_nothing(tmp_path):
    """No recipient is still refused: the bridge must never guess one."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.set_logged_in("bot-1")
    sender = Recorder()
    store = RecordingStore()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)
    socket_path, server = _server(tmp_path, shared, sender, store, policy)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {"action": "reply_agent", "text": "final answer", "agent_id": "manager"},
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert reply["sent"] is False
    assert reply["reason"] == "no pending weixin reply"
    assert sender.calls == []
    assert store.rows == []
