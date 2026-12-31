'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-28
Purpose: Channel-policy seam used by the bridge socket core.

The bridge owns request validation, action dispatch, and reply shapes. A channel
owns every rule that depends on its transport: recipient reachability, pending
reply targeting, fallback selection, refusal wording, media restrictions,
message decoration, retry, and caching. The core imports only this protocol and
therefore does not change when a new channel is added.
'''

from collections.abc import Awaitable, Callable
from typing import Protocol

SendText = Callable[..., Awaitable[None]]


class ChannelPolicy(Protocol):
    """Channel-owned behavior invoked by the bridge socket core."""

    direction_label: str
    destination: str

    def available(self) -> bool:
        """Return whether this channel may receive a delivery now."""

    def recipient_refusal(self, recipient: str, *, explicit: bool) -> str:
        """Return a channel refusal for a recipient, or an empty string."""

    def pending_target(
        self,
        *,
        consume: bool = False,
        allow_fallback: bool = False,
        session_id: str = "",
    ) -> str:
        """Resolve a pending target, optionally consuming or falling back."""

    def restore_pending_target(self, recipient: str, session_id: str = "") -> None:
        """Restore a consumed target after a failed delivery."""

    def missing_pending_reason(self) -> str:
        """Return the stable reason used when no pending target exists."""

    def media_refusal(self, kind: str, fallback_as_file: bool) -> str:
        """Return a channel-specific media refusal, or an empty string."""

    def decorate_reply(self, text: str) -> str:
        """Decorate a mid-turn reply for this channel."""

    async def deliver(
        self, send: SendText, recipient: str, text: str, *, marker: str = ""
    ) -> None:
        """Deliver text using this channel's retry and cache policy.

        The optional `marker` is the business side's own label on the message.
        A policy that carries it forwards it to the transport; a policy that
        ignores it still delivers the text, because the marker never changes
        delivery behaviour.
        """


class NoOpChannelPolicy:
    """Default policy for channels with no reachability or pending state.

    Explicit recipients are always reachable and delivery calls the supplied
    transport directly. Recipient-less actions have no pending target. This
    implementation lets a simple or future channel use the bridge without
    implementing hooks it does not need.
    """

    direction_label = "direct"
    destination = ""

    def available(self) -> bool:
        """Return true because the no-op policy has no external connection."""
        return True

    def recipient_refusal(self, recipient: str, *, explicit: bool) -> str:
        """Accept every explicit recipient."""
        return ""

    def pending_target(
        self,
        *,
        consume: bool = False,
        allow_fallback: bool = False,
        session_id: str = "",
    ) -> str:
        """Return no target because this policy owns no pending state."""
        return ""

    def restore_pending_target(self, recipient: str, session_id: str = "") -> None:
        """Do nothing because this policy never consumes a target."""

    def missing_pending_reason(self) -> str:
        """Return the channel-neutral missing-target reason."""
        return "no pending channel reply"

    def media_refusal(self, kind: str, fallback_as_file: bool) -> str:
        """Accept every media combination already accepted by the core."""
        return ""

    def decorate_reply(self, text: str) -> str:
        """Return an undecorated mid-turn reply."""
        return text

    async def deliver(
        self, send: SendText, recipient: str, text: str, *, marker: str = ""
    ) -> None:
        """Call the supplied transport directly.

        The marker is forwarded only when it is set, so a transport that takes
        the plain two-argument call keeps working.
        """
        if marker:
            await send(recipient, text, marker=marker)
        else:
            await send(recipient, text)
