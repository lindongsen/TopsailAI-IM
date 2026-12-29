'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-25
Purpose: Unit tests for the bounded failed-reply cache.

A reply that fails with a transient platform error (`prepare failed`) used to be
lost: the hook exits, the turn ends, and the operator never sees the answer.
These tests pin the cache that keeps it, the bound that keeps the cache small,
the overflow policy (drop oldest), the in-order flush that a successful send
triggers, and the dedupe rule that stops a retried reply from being sent twice.
'''

import asyncio

import bridge_server
import config
import pytest
import reply_cache
import state
import weixin_channel_state
import weixin_channel_policy


def _run(coro):
    return asyncio.run(coro)


class Recorder:
    """Capture sends and fail the first N of them."""

    def __init__(self, failures: int = 0) -> None:
        self.calls = []
        self._failures = failures

    async def __call__(self, user_id: str, text: str, source: str = "agent") -> None:
        self.calls.append((user_id, text))
        if self._failures > 0:
            self._failures -= 1
            raise RuntimeError("prepare failed")


def test_default_bound_is_100():
    cache = reply_cache.ReplyCache()
    assert reply_cache.DEFAULT_MAX_ENTRIES == 100
    assert cache.count() == 0


def test_non_positive_bound_falls_back_to_the_default():
    cache = reply_cache.ReplyCache(max_entries=0)
    for index in range(reply_cache.DEFAULT_MAX_ENTRIES + 5):
        cache.add("user-a", f"m{index}")
    assert cache.count() == reply_cache.DEFAULT_MAX_ENTRIES


def test_add_keeps_order_and_ignores_blank_values():
    cache = reply_cache.ReplyCache(max_entries=5)
    assert cache.add("user-a", "first") == 0
    assert cache.add("user-a", "second") == 0
    assert cache.add("", "no user") == 0
    assert cache.add("user-a", "   ") == 0
    assert cache.entries() == [("user-a", "first"), ("user-a", "second")]


def test_overflow_drops_the_oldest_entry():
    cache = reply_cache.ReplyCache(max_entries=3)
    for index in range(5):
        cache.add("user-a", f"m{index}")
    assert cache.entries() == [
        ("user-a", "m2"),
        ("user-a", "m3"),
        ("user-a", "m4"),
    ]
    assert cache.dropped() == 2


def test_identical_reply_is_not_queued_twice():
    cache = reply_cache.ReplyCache(max_entries=5)
    cache.add("user-a", "same")
    cache.add("user-a", "same")
    assert cache.entries() == [("user-a", "same")]


def test_note_delivered_removes_the_matching_entry():
    cache = reply_cache.ReplyCache(max_entries=5)
    cache.add("user-a", "one")
    cache.add("user-a", "two")
    assert cache.note_delivered("user-a", "one") is True
    assert cache.entries() == [("user-a", "two")]
    assert cache.note_delivered("user-a", "one") is False


def test_flush_resends_in_order_and_stops_at_the_first_failure():
    cache = reply_cache.ReplyCache(max_entries=5)
    cache.add("user-a", "one")
    cache.add("user-a", "two")
    cache.add("user-a", "three")
    recorder = Recorder(failures=1)

    delivered = _run(
        reply_cache.flush_pending_replies(
            cache, recorder, lambda user_id: True
        )
    )

    assert delivered == 0
    assert recorder.calls == [("user-a", "one")]
    assert cache.entries() == [
        ("user-a", "one"),
        ("user-a", "two"),
        ("user-a", "three"),
    ]

    delivered = _run(
        reply_cache.flush_pending_replies(
            cache, recorder, lambda user_id: True
        )
    )

    assert delivered == 3
    assert recorder.calls == [
        ("user-a", "one"),
        ("user-a", "one"),
        ("user-a", "two"),
        ("user-a", "three"),
    ]
    assert cache.count() == 0


def test_flush_keeps_an_entry_whose_conversation_has_no_token():
    cache = reply_cache.ReplyCache(max_entries=5)
    cache.add("user-a", "one")
    recorder = Recorder()

    delivered = _run(
        reply_cache.flush_pending_replies(
            cache, recorder, lambda user_id: False
        )
    )

    assert delivered == 0
    assert recorder.calls == []
    assert cache.entries() == [("user-a", "one")]


def test_a_no_token_entry_does_not_block_another_conversation():
    cache = reply_cache.ReplyCache(max_entries=5)
    cache.add("user-a", "one")
    cache.add("user-b", "two")
    recorder = Recorder()

    delivered = _run(
        reply_cache.flush_pending_replies(
            cache, recorder, lambda user_id: user_id == "user-b"
        )
    )

    assert delivered == 1
    assert recorder.calls == [("user-b", "two")]
    assert cache.entries() == [("user-a", "one")]


def test_a_failed_send_is_final_and_a_later_success_does_not_replay_it():
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    recorder = Recorder(failures=1)

    with pytest.raises(RuntimeError):
        _run(reply_cache.deliver_or_cache(shared, recorder, "user-a", "lost"))

    assert shared.reply_cache().entries() == []
    assert shared.snapshot()["failed_replies"] == 0

    _run(reply_cache.deliver_or_cache(shared, recorder, "user-a", "next"))

    assert recorder.calls == [("user-a", "lost"), ("user-a", "next")]
    assert shared.reply_cache().count() == 0


def test_a_failed_send_is_not_retried_by_the_same_text():
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    recorder = Recorder(failures=1)

    with pytest.raises(RuntimeError):
        _run(reply_cache.deliver_or_cache(shared, recorder, "user-a", "answer"))

    _run(reply_cache.deliver_or_cache(shared, recorder, "user-a", "answer"))

    assert recorder.calls == [("user-a", "answer"), ("user-a", "answer")]
    assert shared.reply_cache().count() == 0


def test_a_failed_send_is_not_replayed_after_another_reply():
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    recorder = Recorder(failures=1)

    with pytest.raises(RuntimeError):
        _run(reply_cache.deliver_or_cache(shared, recorder, "user-a", "answer"))

    _run(reply_cache.deliver_or_cache(shared, recorder, "user-a", "other"))

    assert recorder.calls == [("user-a", "answer"), ("user-a", "other")]
    assert shared.reply_cache().count() == 0

    _run(reply_cache.deliver_or_cache(shared, recorder, "user-a", "answer"))

    assert recorder.calls == [
        ("user-a", "answer"),
        ("user-a", "other"),
        ("user-a", "answer"),
    ]

def test_config_reads_the_bound_and_defaults_to_100(monkeypatch):
    monkeypatch.delenv("TOPSAILAI_WEIXIN_FAILED_REPLY_MAX", raising=False)
    assert config.load_config().failed_reply_max == 100

    monkeypatch.setenv("TOPSAILAI_WEIXIN_FAILED_REPLY_MAX", "7")
    assert config.load_config().failed_reply_max == 7

    monkeypatch.setenv("TOPSAILAI_WEIXIN_FAILED_REPLY_MAX", "not-a-number")
    assert config.load_config().failed_reply_max == 100


def test_the_listener_state_uses_the_configured_bound(monkeypatch):
    monkeypatch.setenv("TOPSAILAI_WEIXIN_FAILED_REPLY_MAX", "2")
    resolved = config.load_config()
    cache = reply_cache.ReplyCache(max_entries=resolved.failed_reply_max)
    for index in range(4):
        cache.add("user-a", f"m{index}")
    assert cache.entries() == [("user-a", "m2"), ("user-a", "m3")]


def test_a_failed_bridge_reply_is_not_resent_after_recovery(tmp_path):
    """A failed reply_pending is final and does not restore the marker."""
    socket_path = str(tmp_path / "bridge.sock")
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    shared.mark_pending_reply("user-a")
    failing = Recorder(failures=1)
    server = bridge_server.BridgeServer(
        socket_path,
        shared,
        failing,
        channel_policy=weixin_channel_policy.WeixinChannelPolicy(shared),
    )

    async def scenario():
        await server.start()
        try:
            first = await _request(
                socket_path, {"action": "reply_pending", "text": "member answer"}
            )
            second = await _request(
                socket_path, {"action": "reply_pending", "text": "manager answer"}
            )
            return first, second
        finally:
            await server.stop()

    first, second = _run(scenario())

    assert first["ok"] is False
    assert second["ok"] is True
    assert second["sent"] is False
    assert second["reason"] == "no pending weixin reply"
    assert failing.calls == [("user-a", "member answer")]
    assert shared.reply_cache().count() == 0


def test_a_hint_message_is_not_cached():
    cache = reply_cache.ReplyCache(max_entries=5)
    assert cache.add("user-a", "🔄 [manager] [Summary] Started asking the model to summarize it for the conversation history you see") == 0
    assert cache.add("user-a", "🛠️ [manager] [Tool call] Dispatched a task to wx-dev: do the thing") == 0
    assert cache.add("user-a", "❓ [manager] [Input needed] pick one") == 0
    assert cache.add("user-a", "ℹ️ Message received.") == 0
    assert cache.entries() == []


def test_a_failed_hint_message_and_body_content_are_not_cached():
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    recorder = Recorder(failures=2)

    with pytest.raises(RuntimeError):
        _run(
            reply_cache.deliver_or_cache(
                shared, recorder, "user-a", "ℹ️ Message received."
            )
        )
    assert shared.reply_cache().entries() == []

    with pytest.raises(RuntimeError):
        _run(
            reply_cache.deliver_or_cache(
                shared, recorder, "user-a", "the real answer"
            )
        )
    assert shared.reply_cache().entries() == []

    _run(reply_cache.deliver_or_cache(shared, recorder, "user-a", "next answer"))

    assert recorder.calls == [
        ("user-a", "ℹ️ Message received."),
        ("user-a", "the real answer"),
        ("user-a", "next answer"),
    ]
    assert shared.reply_cache().count() == 0


def test_a_hint_message_does_not_evict_a_cached_body_message():
    cache = reply_cache.ReplyCache(max_entries=1)
    cache.add("user-a", "the real answer")
    cache.add("user-a", "🔄 [manager] [Summary] Finished writing the summary back for the agent's working context")
    assert cache.entries() == [("user-a", "the real answer")]
    assert cache.dropped() == 0



def test_a_reply_arriving_while_the_flush_sends_the_same_text_is_not_sent_again():
    """A reply that arrives mid-flush must not duplicate the text in flight.

    The flush claims the entry before its send, so the concurrent caller sees
    the text in flight and sends nothing. Without the claim both callers send
    the same text.
    """
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    shared.reply_cache().add("user-a", "T")
    calls = []
    gate = asyncio.Event()

    async def slow_send(user_id: str, text: str, source: str = "agent") -> None:
        calls.append((user_id, text))
        await gate.wait()

    async def scenario():
        flush = asyncio.create_task(
            reply_cache.flush_pending_replies(
                shared.reply_cache(), slow_send, lambda user_id: True
            )
        )
        await asyncio.sleep(0)
        concurrent = asyncio.create_task(
            reply_cache.deliver_or_cache(shared, slow_send, "user-a", "T")
        )
        await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(flush, concurrent)

    _run(scenario())

    assert calls == [("user-a", "T")]
    assert shared.reply_cache().count() == 0


def test_two_concurrent_callers_send_the_same_text_once():
    """Two callers with an empty cache must not both send the same text.

    The bridge serves one asyncio task per connection, so two requests can
    arrive at once. The claim is taken before the send, so only the first
    caller sends.
    """
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    calls = []
    gate = asyncio.Event()

    async def slow_send(user_id: str, text: str, source: str = "agent") -> None:
        calls.append((user_id, text))
        await gate.wait()

    async def scenario():
        first = asyncio.create_task(
            reply_cache.deliver_or_cache(shared, slow_send, "user-a", "T")
        )
        second = asyncio.create_task(
            reply_cache.deliver_or_cache(shared, slow_send, "user-a", "T")
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(first, second)

    _run(scenario())

    assert calls == [("user-a", "T")]


def test_a_flush_does_not_resend_an_entry_a_concurrent_caller_delivered():
    """The flush must re-check its snapshot before sending a later entry.

    The flush snapshots the cache once, then awaits each send. A concurrent
    caller can deliver and remove a later entry while the flush is sending an
    earlier one; sending it from the stale snapshot would duplicate it.
    """
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    shared.reply_cache().add("user-a", "T1")
    shared.reply_cache().add("user-a", "T2")
    calls = []
    gate = asyncio.Event()

    async def slow_send(user_id: str, text: str, source: str = "agent") -> None:
        calls.append((user_id, text))
        if text == "T1":
            await gate.wait()

    async def scenario():
        flush = asyncio.create_task(
            reply_cache.flush_pending_replies(
                shared.reply_cache(), slow_send, lambda user_id: True
            )
        )
        await asyncio.sleep(0)
        concurrent = asyncio.create_task(
            reply_cache.deliver_or_cache(shared, slow_send, "user-a", "T2")
        )
        await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(flush, concurrent)

    _run(scenario())

    assert calls == [("user-a", "T1"), ("user-a", "T2")]


def test_the_flushed_record_expires_after_the_window():
    """A text may be sent again once the dedupe window has passed.

    The record is a short-lived duplicate guard, not a permanent block: the
    operator may legitimately ask for the same answer again later.
    """
    now = [0.0]
    cache = reply_cache.ReplyCache(dedupe_window_s=10.0, clock=lambda: now[0])
    cache.note_flushed("user-a", "T")
    assert cache.was_flushed("user-a", "T") is True

    now[0] = 11.0
    assert cache.was_flushed("user-a", "T") is False


def test_a_zero_window_disables_the_flushed_record():
    """A zero window restores the post-flush duplicate on purpose."""
    cache = reply_cache.ReplyCache(dedupe_window_s=0.0)
    cache.note_flushed("user-a", "T")
    assert cache.was_flushed("user-a", "T") is False


def test_the_flushed_record_is_bounded():
    """A burst of distinct texts cannot grow the flushed record without limit."""
    cache = reply_cache.ReplyCache(dedupe_window_s=300.0)
    for index in range(reply_cache.MAX_FLUSHED_RECORDS + 5):
        cache.note_flushed("user-a", f"m{index}")
    assert cache.was_flushed("user-a", "m0") is False
    assert cache.was_flushed("user-a", f"m{reply_cache.MAX_FLUSHED_RECORDS + 4}") is True


def test_config_reads_the_dedupe_window_and_defaults_to_300(monkeypatch):
    monkeypatch.delenv("TOPSAILAI_WEIXIN_REPLY_DEDUPE_WINDOW_S", raising=False)
    assert config.load_config().reply_dedupe_window_s == 300.0

    monkeypatch.setenv("TOPSAILAI_WEIXIN_REPLY_DEDUPE_WINDOW_S", "0")
    assert config.load_config().reply_dedupe_window_s == 0.0

    monkeypatch.setenv("TOPSAILAI_WEIXIN_REPLY_DEDUPE_WINDOW_S", "not-a-number")
    assert config.load_config().reply_dedupe_window_s == 300.0


def test_default_ttl_is_24_hours():
    """A cached reply expires after one day by default."""
    assert reply_cache.DEFAULT_TTL_S == 86400.0
    assert config.DEFAULT_FAILED_REPLY_TTL_S == 86400.0


def test_expired_entries_are_dropped_on_read():
    """A reply older than the TTL is gone the next time the cache is read."""
    now = [0.0]
    cache = reply_cache.ReplyCache(ttl_s=10.0, clock=lambda: now[0])
    cache.add("user-a", "old")
    assert cache.entries() == [("user-a", "old")]

    now[0] = 11.0
    assert cache.entries() == []
    assert cache.count() == 0
    assert cache.expired() == 1


def test_expired_entries_are_dropped_on_add():
    """A stale reply cannot occupy a slot the new reply needs."""
    now = [0.0]
    cache = reply_cache.ReplyCache(max_entries=2, ttl_s=10.0, clock=lambda: now[0])
    cache.add("user-a", "old")
    now[0] = 11.0
    cache.add("user-a", "new")
    assert cache.entries() == [("user-a", "new")]
    assert cache.expired() == 1


def test_expired_entries_are_dropped_on_snapshot_count():
    """The status snapshot reports the live count, not the stale one."""
    now = [0.0]
    shared = weixin_channel_state.WeixinChannelState(
        _reply_caches=reply_cache.ReplyCacheSet(ttl_s=10.0, clock=lambda: now[0])
    )
    shared.cache_failed_reply("user-a", "old")
    assert shared.snapshot()["failed_replies"] == 1

    now[0] = 11.0
    snapshot = shared.snapshot()
    assert snapshot["failed_replies"] == 0
    assert snapshot["expired_replies"] == 1


def test_first_and_pop_first_skip_expired_entries():
    """A flush never sends a reply whose TTL has passed."""
    now = [0.0]
    cache = reply_cache.ReplyCache(ttl_s=10.0, clock=lambda: now[0])
    cache.add("user-a", "old")
    now[0] = 11.0
    assert cache.first() is None
    assert cache.pop_first() is None
    assert cache.expired() == 1


def test_expiry_cleanup_is_logged_without_the_text():
    """The cleanup is observable, and the log never quotes the cached text."""
    lines = []
    now = [0.0]
    cache = reply_cache.ReplyCache(
        ttl_s=10.0, clock=lambda: now[0], log=lines.append
    )
    cache.add("user-a", "secret answer")
    now[0] = 11.0
    cache.count()
    assert len(lines) == 1
    assert "1 expired" in lines[0]
    assert "secret answer" not in lines[0]


def test_non_positive_ttl_falls_back_to_the_default():
    """An invalid TTL can never keep entries forever."""
    cache = reply_cache.ReplyCache(ttl_s=0.0)
    assert cache._ttl_s == reply_cache.DEFAULT_TTL_S
    cache = reply_cache.ReplyCache(ttl_s=-5.0)
    assert cache._ttl_s == reply_cache.DEFAULT_TTL_S


def test_config_reads_the_ttl_and_defaults_to_86400(monkeypatch):
    monkeypatch.delenv("TOPSAILAI_WEIXIN_FAILED_REPLY_TTL_S", raising=False)
    assert config.load_config().failed_reply_ttl_s == 86400.0

    monkeypatch.setenv("TOPSAILAI_WEIXIN_FAILED_REPLY_TTL_S", "60")
    assert config.load_config().failed_reply_ttl_s == 60.0

    monkeypatch.setenv("TOPSAILAI_WEIXIN_FAILED_REPLY_TTL_S", "not-a-number")
    assert config.load_config().failed_reply_ttl_s == 86400.0


def test_weixin_env_template_declares_the_ttl():
    """The template carries the key with its default, so operators can find it."""
    import os

    project_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    env_path = os.path.join(project_dir, "config", "weixin.env")
    with open(env_path, "r", encoding="utf-8") as handle:
        env_file = handle.read()
    assert (
        'TOPSAILAI_WEIXIN_FAILED_REPLY_TTL_S="${TOPSAILAI_WEIXIN_FAILED_REPLY_TTL_S:-86400}"'
    ) in env_file


async def _request(socket_path: str, payload: dict) -> dict:
    import json

    reader, writer = await asyncio.open_unix_connection(socket_path)
    try:
        writer.write(json.dumps(payload).encode("utf-8") + b"\n")
        await writer.drain()
        raw = await reader.readline()
    finally:
        writer.close()
        await writer.wait_closed()
    return json.loads(raw.decode("utf-8"))


def test_a_failed_send_is_not_cached_in_either_delivery_direction():
    """A failure on one direction never enters a queue of either direction."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    recorder = Recorder(failures=2)

    with pytest.raises(RuntimeError):
        _run(
            reply_cache.deliver_or_cache(
                shared, recorder, "user-a", "wechat lost", reply_cache.DIRECTION_WECHAT
            )
        )
    with pytest.raises(RuntimeError):
        _run(
            reply_cache.deliver_or_cache(
                shared, recorder, "user-a", "web lost", reply_cache.DIRECTION_WEB
            )
        )

    assert shared.reply_cache(reply_cache.DIRECTION_WECHAT).entries() == []
    assert shared.reply_cache(reply_cache.DIRECTION_WEB).entries() == []
    assert shared.snapshot()["failed_replies"] == 0
    assert shared.snapshot()["failed_replies_by_direction"] == {
        reply_cache.DIRECTION_WECHAT: 0,
        reply_cache.DIRECTION_WEB: 0,
    }


def test_a_direction_bound_does_not_evict_the_other_direction():
    """Each direction has its own bound, so a burst on one keeps the other."""
    shared = weixin_channel_state.WeixinChannelState(
        _reply_caches=reply_cache.ReplyCacheSet(
            bounds={reply_cache.DIRECTION_WECHAT: 1, reply_cache.DIRECTION_WEB: 5}
        )
    )
    shared.cache_failed_reply("user-a", "web kept", reply_cache.DIRECTION_WEB)
    shared.cache_failed_reply("user-a", "wechat 1", reply_cache.DIRECTION_WECHAT)
    shared.cache_failed_reply("user-a", "wechat 2", reply_cache.DIRECTION_WECHAT)

    assert shared.reply_cache(reply_cache.DIRECTION_WECHAT).entries() == [
        ("user-a", "wechat 2")
    ]
    assert shared.reply_cache(reply_cache.DIRECTION_WEB).entries() == [
        ("user-a", "web kept")
    ]


def test_a_seeded_cached_reply_is_not_replayed_by_a_later_send():
    """A later send never replays an entry already sitting in the cache."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    shared.cache_failed_reply("user-a", "wechat lost", reply_cache.DIRECTION_WECHAT)
    shared.cache_failed_reply("user-a", "web lost", reply_cache.DIRECTION_WEB)
    recorder = Recorder()

    _run(
        reply_cache.deliver_or_cache(
            shared, recorder, "user-a", "wechat next", reply_cache.DIRECTION_WECHAT
        )
    )

    assert recorder.calls == [("user-a", "wechat next")]
    assert shared.reply_cache(reply_cache.DIRECTION_WECHAT).entries() == [
        ("user-a", "wechat lost")
    ]
    assert shared.reply_cache(reply_cache.DIRECTION_WEB).entries() == [
        ("user-a", "web lost")
    ]

    recorder.calls.clear()
    _run(
        reply_cache.deliver_or_cache(
            shared, recorder, "user-a", "web next", reply_cache.DIRECTION_WEB
        )
    )

    assert recorder.calls == [("user-a", "web next")]
    assert shared.reply_cache(reply_cache.DIRECTION_WEB).entries() == [
        ("user-a", "web lost")
    ]


def test_the_web_direction_does_not_replay_a_seeded_reply_without_a_context_token():
    """The web page is a local channel, but a seeded entry is not replayed."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.cache_failed_reply("user-a", "web lost", reply_cache.DIRECTION_WEB)
    recorder = Recorder()

    _run(
        reply_cache.deliver_or_cache(
            shared, recorder, "user-a", "web next", reply_cache.DIRECTION_WEB
        )
    )

    assert recorder.calls == [("user-a", "web next")]


def test_an_unknown_direction_is_refused():
    """A typo must not silently put a message in another direction's queue."""
    shared = weixin_channel_state.WeixinChannelState()
    with pytest.raises(ValueError):
        shared.reply_cache("telegram")


def test_config_reads_the_web_bound_and_defaults_to_100(monkeypatch):
    monkeypatch.delenv("TOPSAILAI_WEIXIN_WEB_FAILED_REPLY_MAX", raising=False)
    assert config.load_config().web_failed_reply_max == 100

    monkeypatch.setenv("TOPSAILAI_WEIXIN_WEB_FAILED_REPLY_MAX", "7")
    assert config.load_config().web_failed_reply_max == 7

    monkeypatch.setenv("TOPSAILAI_WEIXIN_WEB_FAILED_REPLY_MAX", "not-a-number")
    assert config.load_config().web_failed_reply_max == 100


def test_weixin_env_template_declares_the_web_bound():
    """The template carries the key with its default, so operators can find it."""
    import os

    project_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    env_path = os.path.join(project_dir, "config", "weixin.env")
    with open(env_path, "r", encoding="utf-8") as handle:
        env_file = handle.read()
    assert (
        'TOPSAILAI_WEIXIN_WEB_FAILED_REPLY_MAX="${TOPSAILAI_WEIXIN_WEB_FAILED_REPLY_MAX:-100}"'
    ) in env_file


def test_clear_drops_every_cached_reply_and_reports_the_count():
    """Clearing the queue reports how many replies were dropped."""
    cache = reply_cache.ReplyCache()
    cache.add("user-a", "first")
    cache.add("user-a", "second")

    assert cache.clear() == 2
    assert cache.entries() == []
    assert cache.count() == 0


def test_clear_logs_the_count_and_never_the_text():
    """The cleanup is observable, and the log never quotes the cached text."""
    lines = []
    cache = reply_cache.ReplyCache(log=lines.append)
    cache.add("user-a", "secret answer")

    cache.clear()

    assert len(lines) == 1
    assert "1 cached" in lines[0]
    assert "secret answer" not in lines[0]


def test_clear_keeps_the_flushed_record():
    """Clearing the queue does not make an already delivered text sendable."""
    cache = reply_cache.ReplyCache()
    cache.add("user-a", "delivered")
    cache.note_flushed("user-a", "delivered")

    cache.clear()

    assert cache.was_flushed("user-a", "delivered") is True
    assert cache.claim("user-a", "delivered") is False


def test_clear_keeps_an_in_flight_claim():
    """A text being sent right now stays claimed after the queue is cleared."""
    cache = reply_cache.ReplyCache()
    cache.add("user-a", "in flight")
    assert cache.claim("user-a", "in flight") is True

    cache.clear()

    assert cache.claim("user-a", "in flight") is False


def test_clearing_the_wechat_queue_leaves_the_web_queue_untouched():
    """The two directions are separate channels, so one clear never drops both."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.cache_failed_reply("user-a", "wechat lost", reply_cache.DIRECTION_WECHAT)
    shared.cache_failed_reply("user-a", "web lost", reply_cache.DIRECTION_WEB)

    cleared = shared.clear_failed_replies(reply_cache.DIRECTION_WECHAT)

    assert cleared == 1
    assert shared.reply_cache(reply_cache.DIRECTION_WECHAT).entries() == []
    assert shared.reply_cache(reply_cache.DIRECTION_WEB).entries() == [
        ("user-a", "web lost")
    ]
    assert shared.snapshot()["failed_replies_by_direction"] == {
        reply_cache.DIRECTION_WECHAT: 0,
        reply_cache.DIRECTION_WEB: 1,
    }


def test_clearing_an_empty_queue_reports_zero():
    """Clearing an empty queue is a normal result, not an error."""
    shared = weixin_channel_state.WeixinChannelState()
    assert shared.clear_failed_replies(reply_cache.DIRECTION_WECHAT) == 0


def test_a_cleared_reply_is_not_resent_by_the_next_flush():
    """A cleared reply is gone, so the next flush sends only the new text."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    shared.cache_failed_reply("user-a", "stale answer", reply_cache.DIRECTION_WECHAT)
    shared.clear_failed_replies(reply_cache.DIRECTION_WECHAT)
    recorder = Recorder()

    _run(
        reply_cache.deliver_or_cache(
            shared, recorder, "user-a", "fresh answer", reply_cache.DIRECTION_WECHAT
        )
    )

    assert recorder.calls == [("user-a", "fresh answer")]


def test_clearing_an_unknown_direction_is_refused():
    """A typo must not silently clear another direction's queue."""
    shared = weixin_channel_state.WeixinChannelState()
    with pytest.raises(ValueError):
        shared.clear_failed_replies("telegram")


def test_a_cached_command_reply_keeps_its_source_after_a_flush():
    """A command reply that failed must still be recorded as command on retry."""
    cache = reply_cache.ReplyCache(max_entries=5)
    cache.add("user-a", "listed 3 tasks", source="command")
    calls = []

    async def send(user_id: str, text: str, source: str = "agent") -> None:
        calls.append((user_id, text, source))

    delivered = _run(
        reply_cache.flush_pending_replies(cache, send, lambda user_id: True)
    )

    assert calls == [("user-a", "listed 3 tasks", "command")]


def test_deliver_or_cache_keeps_the_source_of_a_failed_command_reply():
    """A failed command reply is final and still carries its own source."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    calls = []

    async def failing_send(user_id: str, text: str, source: str = "agent") -> None:
        calls.append((user_id, text, source))
        raise RuntimeError("prepare failed")

    with pytest.raises(RuntimeError):
        _run(
            reply_cache.deliver_or_cache(
                shared,
                failing_send,
                "user-a",
                "listed 3 tasks",
                reply_cache.DIRECTION_WECHAT,
                source="command",
            )
        )

    assert calls == [("user-a", "listed 3 tasks", "command")]
    entries = shared.reply_cache(reply_cache.DIRECTION_WECHAT).entries_with_source()
    assert entries == []


def test_deliver_or_cache_forwards_the_row_id_only_to_the_direct_send():
    """A persisted row id reaches the immediate send, not a later retry."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-1")
    calls = []

    async def send(user_id, text, source="agent", row_id=None):
        calls.append((user_id, text, source, row_id))

    _run(
        reply_cache.deliver_or_cache(
            shared, send, "user-a", "answer", reply_cache.DIRECTION_WECHAT, row_id=7
        )
    )

    assert calls == [("user-a", "answer", "agent", 7)]
