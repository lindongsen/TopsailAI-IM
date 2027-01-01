'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-30
Purpose: Pin the retryability the WeChat policy gives an enqueued outbound text.

The bridge `action=send` path reaches the outbound queue only through
`WeixinChannelPolicy.deliver`, so the policy owns the retry decision. That
decision reads the `subkind` the sender declared and never inspects the text:
a notice is enqueued non-retryable, because a provable refusal has to drop it
instead of keeping it queued for replay, and body content stays retryable so a
transient refusal is retried. The text shape and the source decide nothing, so
a notice whose text reads like prose is still a notice and a body message whose
text carries a notice tag is still body content.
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


def test_a_declared_notice_is_enqueued_non_retryable():
    """A message the sender declared a notice is delivered once, not replayed."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)

    _run(
        policy.deliver(
            UnusedSend(), "user-a", NOTICE, "agent_tool", subkind="notice"
        )
    )

    assert _queued_retryable(shared) is False


def test_a_declared_notice_whose_text_reads_like_prose_is_non_retryable():
    """The flood case: a `#`-prefixed notice is a notice because it says so."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)

    _run(
        policy.deliver(
            UnusedSend(), "user-a", HASH_NOTICE, "agent_hook", subkind="notice"
        )
    )

    assert _queued_retryable(shared) is False


def test_a_body_message_that_looks_like_a_notice_tag_stays_retryable():
    """The text shape decides nothing: a declared body keeps its retry."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)

    _run(
        policy.deliver(
            UnusedSend(), "user-a", NOTICE, "agent_tool", subkind="body"
        )
    )

    assert _queued_retryable(shared) is True


def test_a_message_with_no_declared_subkind_stays_retryable():
    """An absent field means body content, so every existing caller is unchanged."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)

    _run(policy.deliver(UnusedSend(), "user-a", NOTICE, "agent_tool"))

    assert _queued_retryable(shared) is True


def test_a_hook_source_without_a_declared_subkind_stays_retryable():
    """The source decides nothing either: only the declared field does."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)

    _run(policy.deliver(UnusedSend(), "user-a", BODY, "agent_hook"))

    assert _queued_retryable(shared) is True


def test_a_body_reply_stays_retryable():
    """Body content keeps the retry so a transient refusal is retried."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)

    _run(policy.deliver(UnusedSend(), "user-a", BODY, "agent"))

    assert _queued_retryable(shared) is True


def test_the_policy_never_calls_the_transport_itself():
    """Enqueueing is the delivery success; the drain worker owns the send."""
    shared = _state()
    policy = weixin_channel_policy.WeixinChannelPolicy(shared)
    send = UnusedSend()

    _run(policy.deliver(send, "user-a", NOTICE, "agent_tool", subkind="notice"))

    assert send.calls == []
