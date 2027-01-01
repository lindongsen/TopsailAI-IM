'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: Deliver bridge messages to the external WeChat user endpoint.

The endpoint holds the send callback rather than the listener itself, so it can
be tested independently while the listener keeps ownership of the adapter.
'''

from im_bridge import SOURCE_USER_WECHAT, BridgeMessage


class UserWechatEndpoint:
    """The external WeChat user endpoint: sends one message to a conversation."""

    name = SOURCE_USER_WECHAT

    def __init__(self, send) -> None:
        """Store the send callback.

        Args:
            send: Coroutine taking (user_id, text, source, row_id) that sends
                one text, keeps its provenance, and identifies the row the
                bridge persisted before delivery.
        """
        self._send = send

    async def deliver(self, message: BridgeMessage) -> None:
        """Send one message to the WeChat conversation.

        The message's own source is passed to the send callback, so a reply
        that came from the agent, a command, or the system keeps its
        provenance on the outbound record instead of being flattened to one
        default. The message's marker and sub-kind are forwarded the same way,
        and only when they are set, so a send callback that takes the older
        signature keeps working.

        Args:
            message (BridgeMessage): The message to deliver.
        """
        extra: dict = {"source": message.source, "row_id": message.row_id}
        if message.marker:
            extra["marker"] = message.marker
        if message.subkind:
            extra["subkind"] = message.subkind
        await self._send(message.user_id, message.text, **extra)
