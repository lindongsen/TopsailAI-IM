'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-31
Purpose: The bridge's sibling delivery channels, each judged on its own facts.

im_web and WeChat are two independent channels beside each other. Neither is the
other's fallback and neither may veto the other: a WeChat precondition such as a
missing context token is a WeChat fact and decides only the WeChat leg. This
module gives every sibling its own identity, its own availability test, and its
own delivery act, so the bridge routes by asking each channel instead of
deriving one channel's outcome from another's state.
'''

from typing import Protocol

from im_bridge import DELIVERY_SENT, SOURCE_IM_WEB


class DeliveryChannel(Protocol):
    """One independent delivery target the bridge can address.

    A channel answers two questions about itself and nothing else: whether it
    may take a delivery now, and whether it refuses one recipient. It never
    answers for another channel, and another channel never answers for it.
    """

    name: str

    def available(self) -> bool:
        """Return whether this channel may take a delivery now."""

    def refusal(self, recipient: str) -> str:
        """Return this channel's own refusal for a recipient, or empty."""

    def record(self, bus, message) -> int | None:
        """Persist one message for this channel to observe.

        Args:
            bus: The im_bridge message bus, or None when no bus is configured.
            message: The message to persist.

        Returns:
            int | None: The new row id, or None when the row was not written.
        """


class ImWebChannel:
    """The local im_web sibling channel.

    im_web is a channel in its own right, not a fallback for WeChat. It owns no
    transport: the page is a local reader over the bridge records, so there is
    no connection, no credential, and no per-conversation token that can make it
    unavailable. Its delivery act is persisting the record the page reads.
    """

    name = SOURCE_IM_WEB

    def available(self) -> bool:
        """Return true: the local channel has no transport precondition."""
        return True

    def refusal(self, recipient: str) -> str:
        """Accept every recipient: the page carries no user identity."""
        return ""

    def record(self, bus, message) -> int | None:
        """Persist one message for the im_web page to read.

        The record is written with the delivery label this channel owns, so the
        page shows it as delivered without the bridge having to decide that.

        Args:
            bus: The im_bridge message bus, or None when no bus is configured.
            message: The message to persist.

        Returns:
            int | None: The new row id, or None when the row was not written.
        """
        if bus is None:
            return None
        return bus.record(message, delivery=DELIVERY_SENT)
