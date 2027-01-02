'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2027-01-02
Purpose: Pin that consuming the failed-reply cache writes one record, not two.

The adaptor caches a reply the platform refused and delivers it when the
operator's own message arrives. That consumption is a retry of the same
message, so it must reuse the row the first attempt wrote: a second row would
show the same message twice on the im_web page, which reads the same store the
adaptor writes. The queued entry also carries the business side's marker, so
the drain must forward it instead of failing on an unexpected keyword.
'''

import asyncio

import config as listener_config
import im_bridge
import reply_cache
from rotating_log import RotatingLog
from weixin_listener import Listener

SENDER = "human-user@im.wechat"


class RecordingSupervisor:
    """Stand-in agent client that records delivery instead of writing a FIFO."""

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


def _listener(tmp_path) -> Listener:
    """Build a listener whose WeChat send is refused while the switch is on."""
    resolved = listener_config.ListenerConfig(
        state_dir=str(tmp_path),
        socket_path=str(tmp_path / "bridge.sock"),
        token_path=str(tmp_path / "credentials.json"),
        log_path=str(tmp_path / "listener.log"),
        log_max_bytes=1024 * 1024,
        log_backups=2,
        allowed_users=(),
        base_url="",
    )
    log = RotatingLog(resolved.log_path, resolved.log_max_bytes, resolved.log_backups)
    listener = Listener(resolved, log, RecordingSupervisor())
    listener._state.remember_context(SENDER, "ctx-1")
    listener.sent = []
    listener.refuse = True

    async def send_text(user_id: str, context_token: str, text: str) -> None:
        """Record one send and refuse it while the refusal switch is on."""
        listener.sent.append((user_id, text))
        if listener.refuse:
            raise RuntimeError("prepare failed")

    listener._adapter.send_text = send_text
    return listener


def _drain(listener: Listener) -> int:
    """Run one drain pass over the listener's WeChat outbound queue."""
    return asyncio.run(
        reply_cache.flush_pending_replies(
            listener._state.reply_cache(reply_cache.DIRECTION_WECHAT),
            listener._drain_send,
            lambda user_id: bool(listener._state.context_token_for(user_id)),
            on_error=listener._record_outbound_error,
        )
    )


def _rows(listener: Listener) -> list:
    """Return the persisted rows, newest first."""
    return listener._message_store.recent(limit=20)


def _outbound(listener: Listener) -> list:
    """Return the in-memory outbound records, oldest first."""
    return listener._state.recent(20, include_outbound=True, include_meta=True)


def test_a_retried_reply_keeps_one_row_and_flips_its_delivery(tmp_path):
    """Consuming the cache must reuse the row the refused attempt wrote."""
    listener = _listener(tmp_path)
    asyncio.run(
        listener._bridge._channel.deliver(
            listener._send_text, SENDER, "answer", source=im_bridge.SOURCE_AGENT_HOOK
        )
    )

    assert _drain(listener) == 0
    refused = _rows(listener)
    assert len(refused) == 1
    assert refused[0].delivery == im_bridge.DELIVERY_FAILED

    listener.refuse = False
    assert _drain(listener) == 1

    rows = _rows(listener)
    assert len(rows) == 1
    assert rows[0].id == refused[0].id
    assert rows[0].delivery == im_bridge.DELIVERY_SENT
    assert rows[0].text == "answer"
    assert rows[0].source == im_bridge.SOURCE_AGENT_HOOK
    listener._message_store.close()


def test_a_retried_reply_appears_once_in_the_in_memory_read(tmp_path):
    """The page reads the outbound buffer too, so it must hold one record."""
    listener = _listener(tmp_path)
    asyncio.run(
        listener._bridge._channel.deliver(
            listener._send_text, SENDER, "answer", source=im_bridge.SOURCE_AGENT_HOOK
        )
    )

    _drain(listener)
    listener.refuse = False
    _drain(listener)

    messages = _outbound(listener)
    assert [message["text"] for message in messages] == ["answer"]
    assert messages[0]["delivery"] == im_bridge.DELIVERY_SENT
    assert messages[0]["id"] == _rows(listener)[0].id
    listener._message_store.close()


def test_a_bridge_dispatched_retry_appears_once_in_both_reads(tmp_path):
    """A bridge row is reused by the retry and must not be buffered twice."""
    listener = _listener(tmp_path)
    message = im_bridge.BridgeMessage(
        source=im_bridge.SOURCE_AGENT,
        text="mid-turn",
        user_id=SENDER,
        destination=im_bridge.SOURCE_USER_WECHAT,
        direction=im_bridge.DIRECTION_OUT,
        delivery=im_bridge.DELIVERY_PENDING,
    )

    result = asyncio.run(listener._bridge_bus.dispatch(message))
    _drain(listener)
    listener.refuse = False
    _drain(listener)

    rows = _rows(listener)
    assert len(rows) == 1
    assert rows[0].id == result.row_id
    assert rows[0].delivery == im_bridge.DELIVERY_SENT
    messages = _outbound(listener)
    assert [m["id"] for m in messages] == [result.row_id]
    assert messages[0]["delivery"] == im_bridge.DELIVERY_SENT
    listener._message_store.close()


def test_a_queued_entry_carrying_a_marker_is_delivered_with_its_marker(tmp_path):
    """The drain must forward the marker instead of failing on it."""
    listener = _listener(tmp_path)
    listener.refuse = False
    asyncio.run(
        listener._bridge._channel.deliver(
            listener._send_text,
            SENDER,
            "marked answer",
            source=im_bridge.SOURCE_AGENT_HOOK,
            marker="billing/Invoice-42",
        )
    )

    assert _drain(listener) == 1

    assert listener.sent == [(SENDER, "marked answer")]
    assert listener._state.reply_cache(reply_cache.DIRECTION_WECHAT).entries() == []
    messages = _outbound(listener)
    assert messages[0]["marker"] == "billing/Invoice-42"
    listener._message_store.close()


def test_note_row_id_stamps_only_an_entry_without_one():
    """A queued entry gains the row id once and keeps it afterwards."""
    cache = reply_cache.ReplyCache()
    cache.add("user-a", "answer", "agent_hook")

    assert cache.note_row_id("user-a", "answer", 7) is True
    assert cache.entries_with_meta() == [("user-a", "answer", "agent_hook", 7)]
    assert cache.note_row_id("user-a", "answer", 9) is False
    assert cache.entries_with_meta() == [("user-a", "answer", "agent_hook", 7)]
    assert cache.note_row_id("user-a", "answer", None) is False
