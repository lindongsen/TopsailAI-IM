'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-31
Purpose: Pin the flush-on-inbound switch and its stop-at-first-error drain.

The operator's own message is the signal that the conversation is reachable
again, so a reply the platform refused earlier is retried then instead of on a
timer. The switch is independent of `TOPSAILAI_WEIXIN_OUTBOUND_RETRY_S`, whose
default stays zero: with the switch on, a refused retryable reply stays queued
and stops the pass, and the worker waits for the next wake instead of polling.
'''

import asyncio
import os

import config as listener_config
import inbound_validation
import reply_cache
import weixin_channel_state
import weixin_listener
from rotating_log import RotatingLog
from weixin_adapter import InboundMessage
from weixin_listener import Listener

SENDER = "operator@im.wechat"
NOW = 1_700_000_000_000


def _run(coro):
    """Run one coroutine to completion."""
    return asyncio.run(coro)


class Recorder:
    """Capture sends and refuse the send at one 1-based call index."""

    def __init__(self, fail_at: int | None = None) -> None:
        """Create a recorder that refuses the send at `fail_at`, if given."""
        self.calls = []
        self._fail_at = fail_at

    async def __call__(self, user_id: str, text: str, source: str = "agent") -> None:
        """Record one send and refuse it when its index is `fail_at`."""
        self.calls.append((user_id, text))
        if self._fail_at is not None and len(self.calls) == self._fail_at:
            raise RuntimeError("prepare failed")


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


def _listener(tmp_path, flush_on_inbound: bool = True) -> Listener:
    """Build a listener that never binds a socket or polls WeChat."""
    resolved = listener_config.ListenerConfig(
        state_dir=str(tmp_path),
        socket_path=str(tmp_path / "bridge.sock"),
        token_path=str(tmp_path / "credentials.json"),
        log_path=str(tmp_path / "listener.log"),
        log_max_bytes=1024 * 1024,
        log_backups=2,
        allowed_users=(),
        base_url="",
        short_message_guard=True,
        short_message_reply=inbound_validation.DEFAULT_REJECTION_REPLY,
        blocked_texts=inbound_validation.DEFAULT_BLOCKED_TEXTS,
        blocked_text_reply=inbound_validation.DEFAULT_BLOCKED_TEXT_REPLY,
        outbound_flush_on_inbound=flush_on_inbound,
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


def _bare_listener(tmp_path, retry_s: int, flush_on_inbound: bool) -> Listener:
    """Build a listener with only the fields the drain worker reads."""
    resolved = listener_config.ListenerConfig(
        state_dir=str(tmp_path),
        socket_path=str(tmp_path / "bridge.sock"),
        token_path=str(tmp_path / "credentials.json"),
        log_path=str(tmp_path / "listener.log"),
        log_max_bytes=1024 * 1024,
        log_backups=2,
        allowed_users=(),
        base_url="",
        outbound_retry_s=retry_s,
        outbound_flush_on_inbound=flush_on_inbound,
    )
    log = RotatingLog(resolved.log_path, resolved.log_max_bytes, resolved.log_backups)
    listener = object.__new__(Listener)
    listener._config = resolved
    listener._log = log
    listener._state = weixin_channel_state.WeixinChannelState()
    listener._stopped = asyncio.Event()
    return listener


def test_the_flush_on_inbound_defaults_to_on(monkeypatch):
    """An unset deployment gets the inbound-triggered flush."""
    monkeypatch.delenv("TOPSAILAI_WEIXIN_OUTBOUND_FLUSH_ON_INBOUND", raising=False)
    assert listener_config.DEFAULT_OUTBOUND_FLUSH_ON_INBOUND is True
    assert listener_config.load_config().outbound_flush_on_inbound is True


def test_the_flush_on_inbound_reads_a_false_spelling(monkeypatch):
    """An explicit false spelling turns the wake off."""
    monkeypatch.setenv("TOPSAILAI_WEIXIN_OUTBOUND_FLUSH_ON_INBOUND", "0")
    assert listener_config.load_config().outbound_flush_on_inbound is False


def test_weixin_env_template_declares_the_flush_on_inbound():
    """The template carries the key with its default, so operators can find it."""
    project_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    env_path = os.path.join(project_dir, "config", "weixin.env")
    with open(env_path, "r", encoding="utf-8") as handle:
        env_file = handle.read()
    assert (
        'TOPSAILAI_WEIXIN_OUTBOUND_FLUSH_ON_INBOUND="${TOPSAILAI_WEIXIN_OUTBOUND_FLUSH_ON_INBOUND:-1}"'
    ) in env_file


def test_an_inbound_message_wakes_the_drain_when_the_queue_is_not_empty(tmp_path):
    """The operator's message is the retry signal for a queued reply."""
    listener = _listener(tmp_path)
    listener._state.reply_cache(reply_cache.DIRECTION_WECHAT).add(
        "user-a", "the refused answer"
    )
    listener._state.outbound_event().clear()

    _run(listener._handle_inbound(_inbound("hello there")))

    assert listener._state.outbound_event().is_set()


def test_an_inbound_message_does_not_wake_the_drain_when_the_queue_is_empty(tmp_path):
    """An empty queue costs nothing and sets no wake."""
    listener = _listener(tmp_path)
    listener._state.outbound_event().clear()

    _run(listener._handle_inbound(_inbound("hello there")))

    assert not listener._state.outbound_event().is_set()


def test_an_inbound_message_does_not_wake_the_drain_when_the_switch_is_off(tmp_path):
    """With the switch off, an inbound message leaves the queue alone."""
    listener = _listener(tmp_path, flush_on_inbound=False)
    listener._state.reply_cache(reply_cache.DIRECTION_WECHAT).add(
        "user-a", "the refused answer"
    )
    listener._state.outbound_event().clear()

    _run(listener._handle_inbound(_inbound("hello there")))

    assert not listener._state.outbound_event().is_set()


def test_the_drain_keeps_a_refused_reply_and_waits_for_the_next_wake(tmp_path, monkeypatch):
    """With the switch on and no timer retry, the worker waits for the wake."""
    listener = _bare_listener(tmp_path, 0, True)
    listener._state.remember_context("user-a", "ctx-1")
    listener._state.reply_cache(reply_cache.DIRECTION_WECHAT).add("user-a", "answer")
    seen = []
    sleeps = []
    flushed = asyncio.Event()

    async def fake_flush(cache, send, has_token, on_error=None, retry=True):
        seen.append(retry)
        flushed.set()
        return 0

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(weixin_listener, "flush_pending_replies", fake_flush)
    listener._sleep = fake_sleep

    async def scenario():
        task = asyncio.create_task(listener._drain_outbound_forever())
        await flushed.wait()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        listener.request_stop()
        listener._state.wake_outbound()
        await task

    _run(scenario())

    assert seen == [True]
    assert sleeps == []


def test_the_drain_stops_at_the_first_refusal_and_keeps_the_rest():
    """A refused reply stops the pass; the entries behind it keep their order."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    recorder = Recorder(fail_at=2)
    errors = []

    for text in ("first", "second", "third"):
        _run(
            reply_cache.deliver_or_cache(
                shared, "user-a", text, reply_cache.DIRECTION_WECHAT
            )
        )
    delivered = _run(
        reply_cache.flush_pending_replies(
            shared.reply_cache(reply_cache.DIRECTION_WECHAT),
            recorder,
            lambda uid: True,
            on_error=errors.append,
            retry=True,
        )
    )

    assert delivered == 1
    assert recorder.calls == [("user-a", "first"), ("user-a", "second")]
    assert shared.reply_cache(reply_cache.DIRECTION_WECHAT).entries() == [
        ("user-a", "second"),
        ("user-a", "third"),
    ]
    assert errors == ["outbound send refused, entry kept: prepare failed"]


def test_a_second_inbound_message_during_a_flush_does_not_send_twice():
    """A wake that lands while a pass is running is ignored, not duplicated."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    cache = shared.reply_cache(reply_cache.DIRECTION_WECHAT)
    _run(reply_cache.deliver_or_cache(shared, "user-a", "answer", reply_cache.DIRECTION_WECHAT))
    recorder = Recorder()
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_send(user_id: str, text: str, source: str = "agent") -> None:
        started.set()
        await release.wait()
        await recorder(user_id, text, source=source)

    async def scenario():
        first = asyncio.create_task(
            reply_cache.flush_pending_replies(cache, slow_send, lambda uid: True)
        )
        await started.wait()
        second = await reply_cache.flush_pending_replies(
            cache, recorder, lambda uid: True
        )
        release.set()
        delivered = await first
        return second, delivered

    second, delivered = _run(scenario())

    assert second == 0
    assert delivered == 1
    assert recorder.calls == [("user-a", "answer")]
    assert cache.entries() == []
