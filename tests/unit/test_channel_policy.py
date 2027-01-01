'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-28
Purpose: Pin the channel-policy seam used by the bridge socket core.
'''

import asyncio

import bridge_server
import channel_policy
import state


class Recorder:
    """Capture text sent through a channel policy."""

    def __init__(self) -> None:
        """Create an empty recorder."""
        self.calls = []

    async def __call__(
        self, recipient: str, text: str, source: str = "", *, marker: str = ""
    ) -> None:
        """Record one delivery."""
        self.calls.append((recipient, text))


class CustomChannelPolicy:
    """Small third-channel policy proving the core needs no channel edits."""

    direction_label = "custom"
    destination = ""

    def __init__(self) -> None:
        """Create one pending target and an empty delivery record."""
        self.pending = "custom-user"
        self.deliveries = []

    def available(self) -> bool:
        """Report the custom channel as reachable."""
        return True

    def recipient_refusal(self, recipient: str, *, explicit: bool) -> str:
        """Accept only the custom channel's known recipient."""
        if recipient == "custom-user":
            return ""
        return f"custom recipient unavailable: {recipient}"

    def pending_target(
        self,
        *,
        consume: bool = False,
        allow_fallback: bool = False,
        session_id: str = "",
    ) -> str:
        """Return and optionally consume the custom pending target."""
        recipient = self.pending
        if consume:
            self.pending = ""
        return recipient

    def restore_pending_target(self, recipient: str, session_id: str = "") -> None:
        """Restore a consumed custom pending target."""
        self.pending = recipient

    def missing_pending_reason(self) -> str:
        """Return the custom channel's stable missing-target reason."""
        return "no pending custom reply"

    def media_refusal(self, kind: str, fallback_as_file: bool) -> str:
        """Accept media already validated by the bridge core."""
        return ""

    def decorate_reply(self, text: str) -> str:
        """Decorate a custom mid-turn reply."""
        return f"custom: {text}"

    async def deliver(
        self,
        send,
        recipient: str,
        text: str,
        source: str = "",
        *,
        marker: str = "",
        subkind: str = "",
    ) -> None:
        """Record policy use and invoke the supplied transport."""
        self.deliveries.append((recipient, text))
        await send(recipient, text)


def test_default_policy_sends_to_explicit_recipient_without_channel_state():
    """A simple channel can pass no policy and use direct delivery."""
    recorder = Recorder()
    server = bridge_server.BridgeServer("/unused", state.ListenerState(), recorder)

    reply = asyncio.run(
        server._dispatch(
            b'{"action":"send","to":"plain-user","text":"hello"}\n'
        )
    )

    assert reply == {"ok": True}
    assert recorder.calls == [("plain-user", "hello")]


def test_default_policy_has_channel_neutral_missing_target_reason():
    """Recipient-less actions fail neutrally when no policy is supplied."""
    server = bridge_server.BridgeServer(
        "/unused", state.ListenerState(), Recorder()
    )

    reply = asyncio.run(
        server._dispatch(b'{"action":"reply_pending","text":"hello"}\n')
    )

    assert reply == {
        "ok": True,
        "sent": False,
        "reason": "no pending channel reply",
    }


def test_custom_channel_policy_plugs_in_without_core_changes():
    """A third channel owns targeting, wording, decoration, and delivery."""
    recorder = Recorder()
    policy = CustomChannelPolicy()
    server = bridge_server.BridgeServer(
        "/unused",
        state.ListenerState(),
        recorder,
        channel_policy=policy,
    )

    reply = asyncio.run(
        server._dispatch(b'{"action":"reply_now","text":"working"}\n')
    )

    assert reply == {"ok": True, "accepted": True, "sent": True, "to": "custom-user"}
    assert policy.deliveries == [("custom-user", "custom: working")]
    assert recorder.calls == [("custom-user", "custom: working")]


def test_no_op_policy_satisfies_the_documented_hook_surface():
    """The default explicitly implements every channel-policy hook."""
    policy = channel_policy.NoOpChannelPolicy()

    assert policy.direction_label == "direct"
    assert policy.destination == ""
    assert policy.recipient_refusal("anyone", explicit=True) == ""
    assert policy.pending_target() == ""
    assert policy.missing_pending_reason() == "no pending channel reply"
    assert policy.media_refusal("voice", False) == ""
    assert policy.decorate_reply("hello") == "hello"
