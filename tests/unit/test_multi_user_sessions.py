'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-29
Purpose: Unit tests for the per-session pending-reply slot and its policy.

Multi-user mode keeps one pending-reply slot per session, so an answer produced
by one user's session can never be sent to another user. These tests pin the
slot itself, the policy that scopes it, and the bridge parameter that carries
the session id.
'''

import asyncio

import bridge_server
import state
import weixin_channel_policy
import weixin_channel_state


class Recorder:
    """Capture text sent through a channel policy."""

    def __init__(self) -> None:
        """Create an empty recorder."""
        self.calls = []

    async def __call__(self, recipient: str, text: str, source: str = "agent") -> None:
        """Record one delivery."""
        self.calls.append((recipient, text))


def _policy(shared, operator_user="", multi_user=True):
    """Build a WeChat policy with the multi-user switch set explicitly."""
    shared.set_logged_in("bot-1")
    return weixin_channel_policy.WeixinChannelPolicy(
        shared, operator_user, multi_user=multi_user
    )


def _drain(shared, send):
    """Run one drain pass over the WeChat outbound queue.

    The bridge only enqueues; the adaptor's drain worker owns the send. A test
    that wants to see the text reach the transport must drain the queue the
    way the worker does.

    Args:
        shared (WeixinChannelState): State owning the outbound queue.
        send: Coroutine called with one queued entry.

    Returns:
        int: How many entries the drain delivered.
    """
    import reply_cache

    return asyncio.run(
        reply_cache.flush_pending_replies(
            shared.reply_cache(reply_cache.DIRECTION_WECHAT),
            send,
            lambda user_id: True,
            on_error=shared.set_error,
        )
    )


def test_pending_slot_is_kept_per_session():
    """Two sessions keep two pending targets at the same time."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.mark_pending_reply("user-a", "s-a")
    shared.mark_pending_reply("user-b", "s-b")

    assert shared.peek_pending_reply("s-a") == "user-a"
    assert shared.peek_pending_reply("s-b") == "user-b"


def test_taking_one_session_leaves_the_other_slot():
    """Consuming one session's slot must not clear another session's slot."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.mark_pending_reply("user-a", "s-a")
    shared.mark_pending_reply("user-b", "s-b")

    assert shared.take_pending_reply("s-a") == "user-a"
    assert shared.take_pending_reply("s-a") == ""
    assert shared.peek_pending_reply("s-b") == "user-b"


def test_restoring_a_session_slot_keeps_the_other_slot():
    """A failed send restores only the slot it consumed."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.mark_pending_reply("user-a", "s-a")
    shared.mark_pending_reply("user-b", "s-b")
    shared.take_pending_reply("s-a")

    shared.restore_pending_reply("user-a", "s-a")

    assert shared.peek_pending_reply("s-a") == "user-a"
    assert shared.peek_pending_reply("s-b") == "user-b"


def test_empty_session_id_keeps_the_shared_slot():
    """An empty session id is the single-user slot, unchanged."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.mark_pending_reply("user-a")

    assert shared.peek_pending_reply() == "user-a"
    assert shared.peek_pending_reply("s-a") == ""


def test_snapshot_reports_the_session_slot_count():
    """The status snapshot counts session slots without naming them."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.mark_pending_reply("user-a", "s-a")
    shared.mark_pending_reply("user-b", "s-b")

    snapshot = shared.snapshot()

    assert snapshot["has_pending_reply"] is True
    assert snapshot["pending_reply_sessions"] == 2
    assert "user-a" not in str(snapshot)


def test_policy_scopes_the_pending_target_to_the_session():
    """In multi-user mode the lookup is scoped to the session that asked."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.mark_pending_reply("user-a", "s-a")
    shared.mark_pending_reply("user-b", "s-b")
    policy = _policy(shared)

    assert policy.pending_target(session_id="s-a") == "user-a"
    assert policy.pending_target(session_id="s-b") == "user-b"


def test_policy_never_falls_back_to_the_operator_for_a_scoped_lookup():
    """A scoped lookup must not send one user's answer to the operator."""
    shared = weixin_channel_state.WeixinChannelState()
    policy = _policy(shared, operator_user="operator")

    assert policy.pending_target(allow_fallback=True, session_id="s-a") == ""


def test_policy_keeps_the_operator_fallback_in_single_user_mode():
    """Single-user mode keeps the operator fallback it always had."""
    shared = weixin_channel_state.WeixinChannelState()
    policy = _policy(shared, operator_user="operator", multi_user=False)

    assert policy.pending_target(allow_fallback=True, session_id="s-a") == "operator"


def test_policy_ignores_the_session_id_in_single_user_mode():
    """A hook may always send a session id; single-user mode ignores it."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.mark_pending_reply("user-a")
    policy = _policy(shared, multi_user=False)

    assert policy.pending_target(session_id="s-a") == "user-a"


def test_policy_restores_the_scoped_slot():
    """A failed send restores the slot of the session that asked."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.mark_pending_reply("user-a", "s-a")
    policy = _policy(shared)
    policy.pending_target(consume=True, session_id="s-a")

    policy.restore_pending_target("user-a", "s-a")

    assert shared.peek_pending_reply("s-a") == "user-a"


def test_request_session_reads_an_optional_string():
    """An absent session id is empty; a string is stripped."""
    server = bridge_server.BridgeServer("/unused", state.ListenerState(), Recorder())

    assert server._request_session({}) == ("", None)
    assert server._request_session({"session_id": None}) == ("", None)
    assert server._request_session({"session_id": " s-a "}) == ("s-a", None)


def test_request_session_refuses_a_non_string():
    """A non-string session id is refused instead of coerced."""
    server = bridge_server.BridgeServer("/unused", state.ListenerState(), Recorder())

    session_id, refusal = server._request_session({"session_id": 7})

    assert session_id == ""
    assert refusal == {
        "ok": False,
        "error": "parameter 'session_id' must be a string",
    }


def test_reply_pending_routes_to_the_session_that_asked():
    """A reply_pending request with a session id sends to that session's user."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-a")
    shared.remember_context("user-b", "ctx-b")
    shared.mark_pending_reply("user-a", "s-a")
    shared.mark_pending_reply("user-b", "s-b")
    recorder = Recorder()
    server = bridge_server.BridgeServer(
        "/unused", shared, recorder, channel_policy=_policy(shared)
    )

    reply = asyncio.run(
        server._dispatch(
            b'{"action":"reply_pending","text":"answer","session_id":"s-b"}\n'
        )
    )

    _drain(shared, recorder)

    assert reply["ok"] is True
    assert reply["to"] == "user-b"
    assert recorder.calls == [("user-b", "answer")]


def test_reply_pending_refuses_a_non_string_session_id():
    """A malformed session id is refused before any send."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.remember_context("user-a", "ctx-a")
    shared.mark_pending_reply("user-a", "s-a")
    recorder = Recorder()
    server = bridge_server.BridgeServer(
        "/unused", shared, recorder, channel_policy=_policy(shared)
    )

    reply = asyncio.run(
        server._dispatch(b'{"action":"reply_pending","text":"answer","session_id":7}\n')
    )

    assert reply["ok"] is False
    assert recorder.calls == []
