'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-30
Purpose: Pin the configurable outbound flush retry and its no-retry default.

A body reply the platform provably refuses used to stay queued and be retried
every two seconds forever, which only repeated the same refusal in the log. The
retry is now driven by `TOPSAILAI_WEIXIN_OUTBOUND_RETRY_S`: zero, the default,
drops the refused entry, and a positive integer retries at that interval.
'''

import asyncio
import os

import config as listener_config
import reply_cache
import weixin_channel_state
import weixin_listener
from rotating_log import RotatingLog
from weixin_listener import Listener


def _run(coro):
    """Run one coroutine to completion."""
    return asyncio.run(coro)


class Recorder:
    """Capture sends and fail the first N of them."""

    def __init__(self, failures: int = 0) -> None:
        """Create a recorder that refuses the first `failures` sends."""
        self.calls = []
        self._failures = failures

    async def __call__(self, user_id: str, text: str, source: str = "agent") -> None:
        """Record one send and refuse it while failures remain."""
        self.calls.append((user_id, text))
        if self._failures > 0:
            self._failures -= 1
            raise RuntimeError("prepare failed")


def _shared():
    """Build a WeChat state with one reachable conversation."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    return shared


def test_the_outbound_retry_defaults_to_zero(monkeypatch):
    """An unset deployment keeps the no-retry default."""
    monkeypatch.delenv("TOPSAILAI_WEIXIN_OUTBOUND_RETRY_S", raising=False)
    assert listener_config.DEFAULT_OUTBOUND_RETRY_S == 0
    assert listener_config.load_config().outbound_retry_s == 0


def test_the_outbound_retry_reads_a_positive_integer(monkeypatch):
    """A positive integer is the retry interval in seconds."""
    monkeypatch.setenv("TOPSAILAI_WEIXIN_OUTBOUND_RETRY_S", "5")
    assert listener_config.load_config().outbound_retry_s == 5


def test_the_outbound_retry_accepts_zero_and_rejects_a_bad_value(monkeypatch):
    """Zero is a real setting, and an invalid value falls back to the default."""
    monkeypatch.setenv("TOPSAILAI_WEIXIN_OUTBOUND_RETRY_S", "0")
    assert listener_config.load_config().outbound_retry_s == 0

    monkeypatch.setenv("TOPSAILAI_WEIXIN_OUTBOUND_RETRY_S", "-3")
    assert listener_config.load_config().outbound_retry_s == 0

    monkeypatch.setenv("TOPSAILAI_WEIXIN_OUTBOUND_RETRY_S", "not-a-number")
    assert listener_config.load_config().outbound_retry_s == 0


def test_weixin_env_template_declares_the_outbound_retry():
    """The template carries the key with its default, so operators can find it."""
    project_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    env_path = os.path.join(project_dir, "config", "weixin.env")
    with open(env_path, "r", encoding="utf-8") as handle:
        env_file = handle.read()
    assert (
        'TOPSAILAI_WEIXIN_OUTBOUND_RETRY_S="${TOPSAILAI_WEIXIN_OUTBOUND_RETRY_S:-0}"'
    ) in env_file


def test_a_refused_body_reply_is_dropped_when_the_retry_is_disabled():
    """With the retry off, a refused reply is dropped instead of kept queued."""
    shared = _shared()
    recorder = Recorder(failures=1)
    errors = []

    _run(
        reply_cache.deliver_or_cache(
            shared, "user-a", "the real answer", reply_cache.DIRECTION_WECHAT
        )
    )
    delivered = _run(
        reply_cache.flush_pending_replies(
            shared.reply_cache(reply_cache.DIRECTION_WECHAT),
            recorder,
            lambda uid: True,
            on_error=errors.append,
            retry=False,
        )
    )

    assert delivered == 0
    assert recorder.calls == [("user-a", "the real answer")]
    assert shared.reply_cache(reply_cache.DIRECTION_WECHAT).entries() == []
    assert errors == ["outbound send refused, entry dropped: prepare failed"]


def test_a_refused_body_reply_is_kept_when_the_retry_is_enabled():
    """With the retry on, the refused reply stays queued for the next pass."""
    shared = _shared()
    recorder = Recorder(failures=1)
    errors = []

    _run(
        reply_cache.deliver_or_cache(
            shared, "user-a", "the real answer", reply_cache.DIRECTION_WECHAT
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

    assert delivered == 0
    assert shared.reply_cache(reply_cache.DIRECTION_WECHAT).entries() == [
        ("user-a", "the real answer")
    ]
    assert errors == ["outbound send refused, entry kept: prepare failed"]


def _bare_listener(tmp_path, retry_s: int, flush_on_inbound: bool = False) -> Listener:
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


def _drain_once(tmp_path, retry_s: int, monkeypatch, flush_on_inbound: bool = False):
    """Run one drain pass and report the retry switch and the sleep interval."""
    listener = _bare_listener(tmp_path, retry_s, flush_on_inbound)
    listener._state.remember_context("user-a", "ctx-1")
    listener._state.reply_cache(reply_cache.DIRECTION_WECHAT).add("user-a", "answer")
    seen = []
    sleeps = []

    async def fake_flush(cache, send, has_token, on_error=None, retry=True):
        seen.append(retry)
        listener.request_stop()
        return 0

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(weixin_listener, "flush_pending_replies", fake_flush)
    listener._sleep = fake_sleep
    _run(listener._drain_outbound_forever())
    return seen, sleeps


def test_the_drain_worker_disables_the_retry_when_the_interval_is_zero(tmp_path, monkeypatch):
    """A zero interval makes the drain drop a refused reply and poll again."""
    seen, sleeps = _drain_once(tmp_path, 0, monkeypatch)

    assert seen == [False]
    assert sleeps == [weixin_listener.OUTBOUND_POLL_S]


def test_the_drain_worker_retries_at_the_configured_interval(tmp_path, monkeypatch):
    """A positive interval keeps the entry and waits that many seconds."""
    seen, sleeps = _drain_once(tmp_path, 5, monkeypatch)

    assert seen == [True]
    assert sleeps == [5]
