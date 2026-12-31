'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-26
Purpose: Verify that the listener records an outbound message before the WeChat send is attempted.

The listener keeps a bounded record of what it sent to WeChat. The record is
written before the adapter is called and carries the delivery outcome, so a
failed WeChat send remains observable by readers such as im_web without becoming
a second delivery. A send the connect marker refuses never reaches the adapter,
so it is never recorded at all.
'''

import asyncio
import tempfile

import config
from state import ListenerState
import weixin_channel_state
from weixin_listener import Listener


class AdapterRecorder:
    """Record outbound calls and optionally fail them."""

    def __init__(self, fail: bool = False) -> None:
        """Store the failure switch.

        Args:
            fail (bool): Whether every send raises.
        """
        self.calls = []
        self.fail = fail

    async def send_text(self, user_id, context_token, text):
        """Record one text send."""
        self.calls.append(("text", user_id, context_token, text))
        if self.fail:
            raise RuntimeError("text send failed")

    async def send_image(self, user_id, context_token, media_path):
        """Record one image send."""
        self.calls.append(("image", user_id, context_token, media_path))
        if self.fail:
            raise RuntimeError("image send failed")

    async def send_video(self, user_id, context_token, media_path):
        """Record one video send."""
        self.calls.append(("video", user_id, context_token, media_path))
        if self.fail:
            raise RuntimeError("video send failed")

    async def send_file(self, user_id, context_token, media_path):
        """Record one file send."""
        self.calls.append(("file", user_id, context_token, media_path))
        if self.fail:
            raise RuntimeError("file send failed")

    async def send_voice_as_file(self, user_id, context_token, media_path):
        """Record one voice-as-file send."""
        self.calls.append(("voice-file", user_id, context_token, media_path))
        if self.fail:
            raise RuntimeError("voice send failed")


class _LogStub:
    """Accept log writes without touching the disk."""

    def write(self, message: str) -> None:
        """Discard one log line."""


def _listener(adapter, marker_path: str) -> Listener:
    """Build only the state the outbound-send methods need.

    Args:
        adapter (AdapterRecorder): The adapter stand-in.
        marker_path (str): Connect marker path; absent means the gate is open.

    Returns:
        Listener: A listener with config, log, state and adapter only.
    """
    listener = object.__new__(Listener)
    listener._adapter = adapter
    listener._state = weixin_channel_state.WeixinChannelState()
    listener._state.remember_context("user-a", "ctx-a")
    listener._config = config.ListenerConfig(
        state_dir=tempfile.gettempdir(),
        socket_path="/tmp/weixin-outbound-record-test.sock",
        token_path="/tmp/weixin-outbound-record-test.json",
        log_path="/tmp/weixin-outbound-record-test.log",
        log_max_bytes=1024 * 1024,
        log_backups=2,
        allowed_users=(),
        base_url="",
        connect_marker_path=marker_path,
    )
    listener._log = _LogStub()
    return listener


def _outbound(listener: Listener) -> list:
    """Return the outbound records the listener kept.

    Args:
        listener (Listener): The listener under test.

    Returns:
        list: The outbound messages, oldest first.
    """
    return listener._state.recent(50, include_outbound=True)


def test_send_text_records_the_message_after_it_is_sent(tmp_path):
    """A delivered text must appear in the merged read, labelled as sent."""
    adapter = AdapterRecorder()
    listener = _listener(adapter, str(tmp_path / "connect.enabled"))

    asyncio.run(listener._send_text("user-a", "hello"))

    messages = _outbound(listener)
    assert [message["text"] for message in messages] == ["hello"]
    assert messages[0]["direction"] == "out"
    assert messages[0]["kind"] == "text"


def test_send_text_records_the_message_as_failed_when_the_send_fails(tmp_path):
    """A failed WeChat send must still appear on the page, labelled failed."""
    adapter = AdapterRecorder(fail=True)
    listener = _listener(adapter, str(tmp_path / "connect.enabled"))

    try:
        asyncio.run(listener._send_text("user-a", "hello"))
        raised = None
    except RuntimeError as error:
        raised = error

    assert raised is not None
    messages = _outbound(listener)
    assert [message["text"] for message in messages] == ["hello"]
    assert messages[0]["direction"] == "out"
    meta = listener._state.recent(50, include_outbound=True, include_meta=True)
    assert meta[0]["delivery"] == "failed"
    assert meta[0]["source"] == "agent"
    assert meta[0]["destination"] == "user_wechat"


def test_send_text_records_nothing_when_the_marker_refuses_the_send(tmp_path):
    """A send refused by the connect marker must not appear on the page."""
    adapter = AdapterRecorder()
    marker = tmp_path / "connect.enabled"
    marker.write_text("", encoding="utf-8")
    listener = _listener(adapter, str(marker))

    try:
        asyncio.run(listener._send_text("user-a", "hello"))
        raised = None
    except RuntimeError as error:
        raised = error

    assert raised is not None
    assert adapter.calls == []
    assert _outbound(listener) == []


def test_send_media_records_one_placeholder_after_the_file_is_sent(tmp_path):
    """A delivered image must appear with the same placeholder an inbound one has."""
    adapter = AdapterRecorder()
    listener = _listener(adapter, str(tmp_path / "connect.enabled"))

    asyncio.run(listener._send_media("user-a", "/media/a.jpg", "image", True))

    messages = _outbound(listener)
    assert [message["text"] for message in messages] == ["[image message]"]
    assert messages[0]["kind"] == "image"
    assert messages[0]["direction"] == "out"


def test_send_media_records_the_message_as_failed_when_the_send_fails(tmp_path):
    """A failed media send must still appear on the page, labelled failed."""
    adapter = AdapterRecorder(fail=True)
    listener = _listener(adapter, str(tmp_path / "connect.enabled"))

    result = asyncio.run(
        listener._send_media("user-a", "/media/a.jpg", "image", False)
    )

    assert result.sent is False
    messages = _outbound(listener)
    assert [message["text"] for message in messages] == ["[image message]"]
    meta = listener._state.recent(50, include_outbound=True, include_meta=True)
    assert meta[0]["delivery"] == "failed"


def test_send_media_failure_records_one_failed_message_without_fallback(tmp_path):
    """A native failure is recorded once as failed and never retried as a file."""
    adapter = AdapterRecorder(fail=True)
    listener = _listener(adapter, str(tmp_path / "connect.enabled"))

    async def send_image_then_file(user_id, context_token, media_path):
        """Fail the native image send; a file fallback must never run."""
        adapter.calls.append(("image", user_id, context_token, media_path))
        raise RuntimeError("native image failed")

    adapter.send_image = send_image_then_file
    adapter.fail = False

    result = asyncio.run(
        listener._send_media("user-a", "/media/a.jpg", "image", True)
    )

    assert result.sent is False
    assert result.reason == "RuntimeError: native image failed"
    assert [call[0] for call in adapter.calls] == ["image"]
    messages = _outbound(listener)
    assert [message["text"] for message in messages] == ["[image message]"]
    meta = listener._state.recent(50, include_outbound=True, include_meta=True)
    assert meta[0]["delivery"] == "failed"


def test_outbound_record_is_hidden_from_the_default_read(tmp_path):
    """The documented inbound read must not gain the outbound half."""
    adapter = AdapterRecorder()
    listener = _listener(adapter, str(tmp_path / "connect.enabled"))

    asyncio.run(listener._send_text("user-a", "hello"))

    assert listener._state.recent(50) == []


def test_send_text_records_the_source_it_was_given(tmp_path):
    """A caller-supplied source must reach the outbound record, not the default."""
    adapter = AdapterRecorder()
    listener = _listener(adapter, str(tmp_path / "connect.enabled"))

    asyncio.run(listener._send_text("user-a", "hello", source="command"))

    meta = listener._state.recent(50, include_outbound=True, include_meta=True)
    assert meta[0]["source"] == "command"


def test_send_system_text_records_the_system_source(tmp_path):
    """A listener status line must be recorded as system, not as an agent answer."""
    adapter = AdapterRecorder()
    listener = _listener(adapter, str(tmp_path / "connect.enabled"))

    asyncio.run(listener._send_system_text("user-a", "working"))

    meta = listener._state.recent(50, include_outbound=True, include_meta=True)
    assert meta[0]["source"] == "system"
    assert meta[0]["text"] == "working"


def test_send_text_records_the_marker_on_the_outbound_message(tmp_path):
    """The business side's marker must survive into the outbound record."""
    adapter = AdapterRecorder()
    listener = _listener(adapter, str(tmp_path / "connect.enabled"))

    asyncio.run(listener._send_text("user-a", "hello", marker="billing/Invoice-42"))

    meta = listener._state.recent(50, include_outbound=True, include_meta=True)
    assert meta[0]["marker"] == "billing/Invoice-42"


def test_send_text_without_a_marker_keeps_the_record_shape(tmp_path):
    """An absent marker must not add a key to the outbound record."""
    adapter = AdapterRecorder()
    listener = _listener(adapter, str(tmp_path / "connect.enabled"))

    asyncio.run(listener._send_text("user-a", "hello"))

    meta = listener._state.recent(50, include_outbound=True, include_meta=True)
    assert "marker" not in meta[0]
