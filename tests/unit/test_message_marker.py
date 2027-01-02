'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-31
Purpose: Unit tests for the business-side message marker on the bridge.

The marker is the caller's own label on a message. The bridge carries it
verbatim, stores it, and hands it back on a read; it never interprets it. These
tests pin the three properties that make that safe: the value reaches the
transport and the record unchanged, an absent marker leaves every existing call
shape untouched, and only the type and the length are validated.
'''

import asyncio
import json

import bridge_server
import im_bridge
import message_store
import reply_cache
import state
import weixin_channel_policy
import weixin_channel_state
import weixin_direct_store


class MarkerRecorder:
    """Capture the text and the marker the bridge asks to send."""

    def __init__(self) -> None:
        self.calls = []

    async def __call__(
        self, user_id: str, text: str, source: str = "agent", marker: str = ""
    ) -> None:
        self.calls.append((user_id, text, marker))


class StrictRecorder:
    """A transport that takes only the original three arguments.

    It exists to prove the marker keyword is forwarded only when it is set: a
    transport written before the marker existed must keep working.
    """

    def __init__(self) -> None:
        self.calls = []

    async def __call__(self, user_id: str, text: str, source: str = "agent") -> None:
        self.calls.append((user_id, text))


class MediaMarkerRecorder:
    """Capture the media path and the marker the bridge asks to send."""

    def __init__(self) -> None:
        self.calls = []

    async def __call__(
        self,
        user_id: str,
        media_path: str,
        kind: str,
        fallback_as_file: bool,
        *,
        marker: str = "",
    ) -> int | None:
        self.calls.append((user_id, media_path, kind, marker))
        return 1


class IntakeMarkerRecorder:
    """Capture the synthetic inbound message and its marker."""

    def __init__(self) -> None:
        self.calls = []

    async def __call__(
        self, user_id: str, text: str, kind: str, *, marker: str = ""
    ) -> dict:
        self.calls.append((user_id, text, kind, marker))
        return {"accepted": True}


class BtwRecorder:
    """Capture the btw injection the bridge asks for."""

    def __init__(self) -> None:
        self.calls = []

    async def __call__(self, text: str, session_id=None) -> None:
        self.calls.append((text, session_id))


async def _request(socket_path: str, payload: dict) -> dict:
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


def _weixin_policy(shared):
    """Build the WeChat channel policy for one test server."""
    shared.set_logged_in("bot-1")
    return weixin_channel_policy.WeixinChannelPolicy(shared)


def _server(tmp_path, shared, send_text, **kwargs):
    """Build one bridge server on a private socket in the temp directory."""
    socket_path = str(tmp_path / "bridge.sock")
    server = bridge_server.BridgeServer(
        socket_path,
        shared,
        send_text,
        channel_policy=_weixin_policy(shared),
        **kwargs,
    )
    return socket_path, server


def test_send_carries_the_marker_to_the_transport(tmp_path):
    """The marker reaches the transport unchanged, with no interpretation."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    recorder = MarkerRecorder()
    socket_path, server = _server(tmp_path, shared, recorder)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {
                    "action": "send",
                    "to": "user-a",
                    "text": "hi",
                    "marker": "billing/Invoice-42",
                },
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    _drain(shared, recorder)
    assert reply["ok"] is True
    assert recorder.calls == [("user-a", "hi", "billing/Invoice-42")]


def test_send_without_a_marker_keeps_the_three_argument_call(tmp_path):
    """An absent marker must not add a keyword to the transport call."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    recorder = StrictRecorder()
    socket_path, server = _server(tmp_path, shared, recorder)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path, {"action": "send", "to": "user-a", "text": "hi"}
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    _drain(shared, recorder)
    assert reply["ok"] is True
    assert recorder.calls == [("user-a", "hi")]


def test_send_refuses_a_non_string_marker(tmp_path):
    """Only a string can be a marker; a number is refused, not coerced."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    recorder = MarkerRecorder()
    socket_path, server = _server(tmp_path, shared, recorder)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {"action": "send", "to": "user-a", "text": "hi", "marker": 42},
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is False
    assert "marker" in reply["error"]
    assert recorder.calls == []


def test_send_refuses_an_over_long_marker(tmp_path):
    """The stored column is bounded, so an over-long marker is refused."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    recorder = MarkerRecorder()
    socket_path, server = _server(tmp_path, shared, recorder)
    too_long = "x" * (bridge_server.MAX_MARKER_CHARS + 1)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {"action": "send", "to": "user-a", "text": "hi", "marker": too_long},
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is False
    assert "marker" in reply["error"]
    assert recorder.calls == []


def test_send_accepts_a_marker_at_the_length_limit(tmp_path):
    """The limit is inclusive, so a marker of exactly the cap is accepted."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    recorder = MarkerRecorder()
    socket_path, server = _server(tmp_path, shared, recorder)
    at_limit = "x" * bridge_server.MAX_MARKER_CHARS

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {"action": "send", "to": "user-a", "text": "hi", "marker": at_limit},
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    _drain(shared, recorder)
    assert reply["ok"] is True
    assert recorder.calls == [("user-a", "hi", at_limit)]


def test_send_media_carries_the_marker(tmp_path):
    """A media send carries the marker the same way a text send does."""
    root = tmp_path / "approved"
    root.mkdir()
    media = root / "photo.jpg"
    media.write_bytes(b"jpeg")
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    recorder = MediaMarkerRecorder()
    socket_path, server = _server(
        tmp_path,
        shared,
        MarkerRecorder(),
        send_media=recorder,
        outbound_media_dirs=(str(root),),
    )

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {
                    "action": "send_media",
                    "to": "user-a",
                    "media_path": str(media),
                    "kind": "image",
                    "marker": "receipt",
                },
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert recorder.calls == [
        ("user-a", str(media.resolve()), "image", "receipt")
    ]


def test_inject_inbound_carries_the_marker(tmp_path):
    """A synthetic inbound message keeps the marker the producer set."""
    shared = weixin_channel_state.WeixinChannelState()
    intake = IntakeMarkerRecorder()
    socket_path, server = _server(tmp_path, shared, MarkerRecorder(), inject_inbound=intake)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {
                    "action": "inject_inbound",
                    "user_id": "operator@im.wechat",
                    "text": "pipeline 123 failed in CI/",
                    "kind": "text",
                    "marker": "ci-failure",
                },
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert intake.calls == [
        ("operator@im.wechat", "pipeline 123 failed in CI/", "text", "ci-failure")
    ]


def test_inject_btw_refuses_a_marker(tmp_path):
    """A btw injection writes no message record, so a marker is refused."""
    shared = weixin_channel_state.WeixinChannelState()
    btw = BtwRecorder()
    socket_path, server = _server(tmp_path, shared, MarkerRecorder(), inject_btw=btw)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {
                    "action": "inject_btw",
                    "text": "pipeline 123 failed in CI/",
                    "marker": "ci-failure",
                },
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is False
    assert "marker" in reply["error"]
    assert btw.calls == []


def test_recent_reports_the_marker_only_with_include_meta(tmp_path):
    """The marker rides with the provenance labels, not the default shape."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.add_outbound(
        state.RecentMessage(
            "user-a", "hello", "text", 2, marker="billing/Invoice-42"
        )
    )
    socket_path, server = _server(tmp_path, shared, MarkerRecorder())

    async def scenario():
        await server.start()
        try:
            plain = await _request(
                socket_path,
                {"action": "recent", "limit": 5, "include_outbound": True},
            )
            labelled = await _request(
                socket_path,
                {
                    "action": "recent",
                    "limit": 5,
                    "include_outbound": True,
                    "include_meta": True,
                },
            )
            return plain, labelled
        finally:
            await server.stop()

    plain, labelled = _run(scenario())
    assert "marker" not in plain["messages"][0]
    assert labelled["messages"][0]["marker"] == "billing/Invoice-42"


def test_recent_omits_the_marker_key_when_unset(tmp_path):
    """A message with no marker carries no key, so the shape does not grow."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.add_outbound(state.RecentMessage("user-a", "hello", "text", 2))
    socket_path, server = _server(tmp_path, shared, MarkerRecorder())

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {
                    "action": "recent",
                    "limit": 5,
                    "include_outbound": True,
                    "include_meta": True,
                },
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert "marker" not in reply["messages"][0]


def test_persisted_recent_reports_the_marker(tmp_path):
    """The durable read hands the marker back the same way the live read does."""
    store = message_store.MessageStore(
        url=message_store.default_store_url(str(tmp_path))
    )
    bus = im_bridge.ImBridge(store=store)
    bus.record(
        im_bridge.BridgeMessage(
            source=im_bridge.SOURCE_USER_WECHAT,
            text="message 1",
            user_id="user-a",
            timestamp_ms=1,
            marker="billing/Invoice-42",
        )
    )
    shared = state.ListenerState()
    socket_path, server = _server(tmp_path, shared, MarkerRecorder(), message_bus=bus)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path, {"action": "recent", "limit": 5, "persisted": True}
            )
        finally:
            await server.stop()

    try:
        reply = _run(scenario())
    finally:
        store.close()
    assert reply["messages"][0]["marker"] == "billing/Invoice-42"


def test_history_reports_the_marker_only_when_set():
    """A row without a marker keeps the fixed history shape."""

    class _Row:
        def __init__(self, marker):
            self.id = 1
            self.source = "agent"
            self.destination = "im_web"
            self.user_id = "user-a"
            self.text = "reply"
            self.kind = "text"
            self.timestamp_ms = 1234
            self.direction = "out"
            self.delivery = "sent"
            self.created_at_ms = 1700000000000
            self.session_id = ""
            self.marker = marker

    class _Store:
        def __init__(self, row):
            self._row = row

        def history(self, limit, after_id=None, before_id=None, session_id=None, destination=None):
            return [self._row]

    marked = im_bridge.ImBridge(store=_Store(_Row("billing/Invoice-42"))).history(10)
    plain = im_bridge.ImBridge(store=_Store(_Row(""))).history(10)
    assert marked[0]["marker"] == "billing/Invoice-42"
    assert "marker" not in plain[0]


def test_direct_store_round_trips_the_marker(tmp_path):
    """The stdlib store writes and reads the marker the same way the ORM does."""
    store_url = weixin_direct_store.default_store_url(str(tmp_path))
    weixin_direct_store.record_im_web_message(
        store_url, "the answer", marker="billing/Invoice-42"
    )
    weixin_direct_store.record_im_web_message(store_url, "plain answer")

    messages = weixin_direct_store.read_recent(store_url, limit=10)

    assert messages[0]["marker"] == "billing/Invoice-42"
    assert "marker" not in messages[1]


def test_reply_now_carries_the_marker(tmp_path):
    """A mid-turn reply carries the marker and keeps the pending recipient."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    shared.mark_pending_reply("user-a")
    recorder = MarkerRecorder()
    socket_path, server = _server(tmp_path, shared, recorder)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {
                    "action": "reply_now",
                    "text": "still working",
                    "marker": "interim",
                },
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    _drain(shared, recorder)
    assert reply["ok"] is True
    assert reply["sent"] is True
    assert recorder.calls == [
        ("user-a", f"{weixin_channel_policy.REPLY_PREFIX}still working", "interim")
    ]
    assert shared.peek_pending_reply() == "user-a"


def test_reply_pending_carries_the_marker(tmp_path):
    """The final answer carries the marker and consumes the pending recipient."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    shared.mark_pending_reply("user-a")
    recorder = MarkerRecorder()
    socket_path, server = _server(tmp_path, shared, recorder)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {"action": "reply_pending", "text": "the answer", "marker": "final"},
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    _drain(shared, recorder)
    assert reply["ok"] is True
    assert reply["sent"] is True
    assert recorder.calls == [("user-a", "the answer", "final")]
    assert shared.peek_pending_reply() == ""


def test_reply_agent_carries_the_marker(tmp_path):
    """A member answer carries the marker and leaves the recipient intact."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    shared.mark_pending_reply("user-a")
    recorder = MarkerRecorder()
    socket_path, server = _server(tmp_path, shared, recorder)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {
                    "action": "reply_agent",
                    "text": "member answer",
                    "agent_id": "wx-ops:1",
                    "marker": "member",
                },
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    _drain(shared, recorder)
    assert reply["ok"] is True
    assert reply["sent"] is True
    assert recorder.calls == [("user-a", "member answer", "member")]
    assert shared.peek_pending_reply() == "user-a"


def test_notify_pending_carries_the_marker(tmp_path):
    """A notice carries the marker and leaves the recipient intact."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    shared.mark_pending_reply("user-a")
    recorder = MarkerRecorder()
    socket_path, server = _server(tmp_path, shared, recorder)

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {
                    "action": "notify_pending",
                    "text": "waiting for input",
                    "marker": "notice",
                },
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    _drain(shared, recorder)
    assert reply["ok"] is True
    assert reply["sent"] is True
    assert recorder.calls == [("user-a", "waiting for input", "notice")]
    assert shared.peek_pending_reply() == "user-a"


def test_send_media_now_carries_the_marker(tmp_path):
    """A media send to the waiting conversation carries the marker."""
    root = tmp_path / "approved"
    root.mkdir()
    media = root / "photo.jpg"
    media.write_bytes(b"jpeg")
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    shared.mark_pending_reply("user-a")
    recorder = MediaMarkerRecorder()
    socket_path, server = _server(
        tmp_path,
        shared,
        MarkerRecorder(),
        send_media=recorder,
        outbound_media_dirs=(str(root),),
    )

    async def scenario():
        await server.start()
        try:
            return await _request(
                socket_path,
                {
                    "action": "send_media_now",
                    "media_path": str(media),
                    "kind": "image",
                    "marker": "receipt",
                },
            )
        finally:
            await server.stop()

    reply = _run(scenario())
    assert reply["ok"] is True
    assert recorder.calls == [
        ("user-a", str(media.resolve()), "image", "receipt")
    ]
