'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-30
Purpose: Pin the retryability the WeChat policy gives an enqueued outbound text.

The bridge `action=send` path reaches the outbound queue only through
`WeixinChannelPolicy.deliver`, so the policy owns the hint-versus-body
classification. A stage notice must be enqueued non-retryable, because a
provable refusal has to drop it instead of keeping it queued for replay; a
body message stays retryable so a transient refusal is retried.
'''

import asyncio

import weixin_channel_policy
import weixin_channel_state


NOTICE = "[manager] [Tool call] Dispatched a task to wx-dev: do the thing"
HASH_NOTICE = "# 2027/40 self-proof 6/6 holds · ledger 2027/44 dev deb built"
BODY = "the real answer"


class UnusedSend:
    """Stand in for the transport the drain worker owns, never called here."""

    def __init__(self) -> None:
        """Create an empty call record."""
        self.calls = []

    async def __call__(self, recipient: str, text: str, source: str = "") -> None:
        """Record a delivery; the policy must not call it."""
        self.calls.append((recipient, text))


def _state():
    """Build a WeChat state with a reachable conversation for user-a."""
    shared = weixin_channel_state.WeixinChannelState()
    shared.set_logged_in("bot-1")
    shared.remember_context("user-a", "ctx-1")
    return shared


def _run(coro):
    """Run one coroutine to completion."""
    return asyncio.run(coro)


def _queued_retryable(shared):
    """Return the retryability flag of the single queued entry."""
    entries = shared.reply_cache(weixin_channel_policy.DIRECTION_WECHAT)
    entries = entries.entries_with_retryable()
    assert len(entries) == 1, entries
    return entries[0][4]


def test_a_tool_call_notice_is_enqueued_non_retryable():
    """A hook notice enqueued through the policy is delivered once, not replayed."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)

    _run(policy.deliver(UnusedSend(), "user-a", NOTICE, "agent_tool"))

    assert _queued_retryable(shared) is False


def test_a_summary_notice_is_enqueued_non_retryable():
    """A context summary notice is a stage notice like a tool call."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)

    _run(policy.deliver(UnusedSend(), "user-a", "[manager] [Summary] foo", "agent_tool"))

    assert _queued_retryable(shared) is False


def test_an_input_needed_notice_is_enqueued_non_retryable():
    """A request for input is a stage notice and must not be replayed."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)

    _run(
        policy.deliver(
            UnusedSend(), "user-a", "❓ [manager] [Input needed] pick one", "agent_tool"
        )
    )

    assert _queued_retryable(shared) is False


def test_a_body_reply_stays_retryable():
    """Body content keeps the retry so a transient refusal is retried."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)

    _run(policy.deliver(UnusedSend(), "user-a", BODY, "agent"))

    assert _queued_retryable(shared) is True


def test_a_hook_notice_is_enqueued_non_retryable_by_its_source():
    """A hook notice is a notice whatever its text looks like, so it is never replayed."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)

    _run(policy.deliver(UnusedSend(), "user-a", HASH_NOTICE, "agent_hook"))

    assert _queued_retryable(shared) is False


def test_a_hook_notice_without_a_hint_tag_is_still_non_retryable():
    """The `#`-prefixed hook notice the tag classifier does not know is the flood case."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)

    _run(policy.deliver(UnusedSend(), "user-a", "plain hook text", "agent_hook"))

    assert _queued_retryable(shared) is False


def test_a_body_reply_from_another_source_stays_retryable():
    """Only the hook source loses the retry, so a transient refusal is still retried."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)

    _run(policy.deliver(UnusedSend(), "user-a", BODY, "system"))

    assert _queued_retryable(shared) is True


def test_the_policy_never_calls_the_transport_itself():
    """Enqueueing is the delivery success; the drain worker owns the send."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)
    send = UnusedSend()

    _run(policy.deliver(send, "user-a", NOTICE, "agent_tool"))

    assert send.calls == []