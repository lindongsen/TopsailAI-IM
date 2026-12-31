'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-31
Purpose: Pin im_web and WeChat as sibling channels, each judged on its own facts.

im_web and WeChat are two independent channels beside each other. A WeChat
precondition — a closed connect marker, missing credentials, a logged-out
listener, or a conversation with no cached context token — is a WeChat fact and
decides only the WeChat leg. It must never gate the im_web leg, and the im_web
leg must never gate the WeChat leg.
'''

import asyncio
import json

import bridge_server
import channels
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

    def record_id(self, message, now_ms=None):
        """Record one message and return its row id."""
        if self.fail:
            return None
        self.rows.append(message)
        return len(self.rows)

    def mark_delivery(self, row_id, delivery):
        """Record one delivery outcome."""
        return True


class DecliningImWebChannel:
    """A sibling channel that declines on its own facts."""

    name = "im_web"

    def __init__(self, available: bool = True, refusal: str = "") -> None:
        """Store the facts this channel reports about itself."""
        self._available = available
        self._refusal = refusal

    def available(self) -> bool:
        """Report this channel's own availability."""
        return self._available

    def refusal(self, recipient: str) -> str:
        """Report this channel's own refusal for one recipient."""
        return self._refusal

    def record(self, bus, message):
        """Never reached: a declining channel persists nothing."""
        raise AssertionError("a declining channel must not persist a record")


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


def _server(tmp_path, shared, sender, store, policy, im_web=None):
    """Build a bridge server with a message bus and the supplied channels."""
    socket_path = str(tmp_path / "bridge.sock")
    bus = im_bridge.ImBridge(store=store)
    bus.register(_endpoint("user_wechat", sender))
    server = bridge_server.BridgeServer(
        socket_path,
        shared,
        sender,
        message_bus=bus,
        channel_policy=policy,
        im_web_channel=im_web,
    )
    return socket_path, server


def _connected_state():
    """Build a WeChat state that is logged in with a pending conversation."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.set_logged_in("bot-1")
    shared.remember_context("user-a", "ctx-1")
    shared.mark_pending_reply("user-a")
    return shared


def _reply_agent(socket_path, text="final answer", agent_id="manager"):
    """Build the reply_agent request used by every case here."""
    return {"action": "reply_agent", "text": text, "agent_id": agent_id}


def test_im_web_channel_is_always_available():
    """The local channel has no transport precondition of its own."""
    channel = channels.ImWebChannel()

    assert channel.available() is True
    assert channel.refusal("anyone") == ""
    assert channel.name == "im_web"


def test_im_web_channel_records_through_the_bus():
    """The channel owns the persist act and the delivery label it writes."""
    store = RecordingStore()
    bus = im_bridge.ImBridge(store=store)
    message = im_bridge.BridgeMessage(
        source="agent",
        text="answer",
        user_id="user-a",
        timestamp_ms=1,
        destination="im_web",
        direction="out",
        delivery="pending",
    )

    row_id = channels.ImWebChannel().record(bus, message)

    assert row_id == 1
    assert store.rows[0].delivery == "sent"


def test_im_web_channel_without_a_bus_records_nothing():
    """A server with no message bus cannot claim a persisted record."""
    assert channels.ImWebChannel().record(None, object()) is None


def test_reply_agent_reaches_im_web_when_wechat_has_no_context_token(tmp_path):
    """A missing WeChat token is a WeChat fact and never gates the im_web leg."""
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
            return await _request(socket_path, _reply_agent(socket_path))
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert reply["accepted"] is True
    assert reply["sent"] is True
    assert reply["destination"] == "im_web"
    assert sender.calls == []
    assert len(store.rows) == 1
    assert store.rows[0].destination == "im_web"


def test_reply_agent_reaches_im_web_when_wechat_is_not_logged_in(tmp_path):
    """A logged-out WeChat channel does not block the im_web sibling."""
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
            return await _request(socket_path, _reply_agent(socket_path))
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert reply["destination"] == "im_web"
    assert sender.calls == []
    assert store.rows[0].destination == "im_web"


def test_reply_agent_reaches_im_web_when_the_connect_marker_is_closed(tmp_path):
    """A marker-closed WeChat channel does not block the im_web sibling."""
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
            return await _request(socket_path, _reply_agent(socket_path))
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert reply["destination"] == "im_web"
    assert sender.calls == []
    assert store.rows[0].destination == "im_web"


def test_reply_agent_still_reaches_wechat_when_the_token_is_cached(tmp_path):
    """The WeChat sibling keeps its own delivery when it can take the answer."""
    shared = _connected_state()
    sender = Recorder()
    store = RecordingStore()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)
    socket_path, server = _server(tmp_path, shared, sender, store, policy)

    async def scenario():
        await server.start()
        try:
            return await _request(socket_path, _reply_agent(socket_path))
        finally:
            await server.stop()

    reply = _run(scenario())
    _drain(shared, sender)
    assert reply["ok"] is True
    assert reply["sent"] is True
    assert reply["to"] == "user-a"
    assert sender.calls == [("user-a", "final answer")]
    assert store.rows == []


def test_reply_agent_reports_the_im_web_channels_own_refusal(tmp_path):
    """A declining im_web sibling is reported as im_web, never as WeChat."""
    shared = _connected_state()
    sender = Recorder()
    store = RecordingStore()
    policy = weixin_channel_policy.WeixinChannelPolicy(
        shared, connect_enabled=lambda: False
    )
    im_web = DecliningImWebChannel(available=False)
    socket_path, server = _server(
        tmp_path, shared, sender, store, policy, im_web=im_web
    )

    async def scenario():
        await server.start()
        try:
            return await _request(socket_path, _reply_agent(socket_path))
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert reply["sent"] is False
    assert reply["reason"] == "im_web channel unavailable"
    assert sender.calls == []
    assert store.rows == []


def test_reply_agent_reports_a_recipient_the_im_web_channel_refuses(tmp_path):
    """The im_web sibling's own recipient refusal is carried through."""
    shared = _connected_state()
    sender = Recorder()
    store = RecordingStore()
    policy = weixin_channel_policy.WeixinChannelPolicy(
        shared, connect_enabled=lambda: False
    )
    im_web = DecliningImWebChannel(refusal="im_web refuses this recipient")
    socket_path, server = _server(
        tmp_path, shared, sender, store, policy, im_web=im_web
    )

    async def scenario():
        await server.start()
        try:
            return await _request(socket_path, _reply_agent(socket_path))
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert reply["sent"] is False
    assert reply["reason"] == "im_web refuses this recipient"
    assert store.rows == []


def test_reply_now_reaches_im_web_when_wechat_is_unavailable(tmp_path):
    """The mid-turn reply follows the same sibling rule as the final answer."""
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
    assert sender.calls == []
    assert store.rows[0].destination == "im_web"


def test_dispatch_table_still_has_eleven_actions():
    """The sibling restructure adds no bridge action."""
    source = (bridge_server.__file__).replace(".pyc", ".py")
    with open(source, encoding="utf-8") as handle:
        text = handle.read()
    actions = [
        line.split('"')[1]
        for line in text.splitlines()
        if line.strip().startswith('if action == "')
    ]

    assert len(actions) == 11
    assert "reply_agent" in actions
    assert "reply_now" in actions
