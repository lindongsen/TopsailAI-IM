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
            send: Coroutine taking (user_id, text, row_id) that sends one text
                and identifies the row the bridge persisted before delivery.
        """
        self._send = send

    async def deliver(self, message: BridgeMessage) -> None:
        """Send one message to the WeChat conversation.

        Args:
            message (BridgeMessage): The message to deliver.
        """
        await self._send(message.user_id, message.text, message.row_id)
