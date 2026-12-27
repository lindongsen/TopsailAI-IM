'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: The endpoints the listener registers with the im_bridge message bus.

An endpoint owns its own transport and its own translation between its wire
format and a bridge message; the bus only calls `deliver`. The listener
registers two endpoints today: the agent, which receives every inbound message
into its delivery queue, and the external WeChat user, which receives a reply
over the WeChat conversation.

Each class holds a callable rather than the listener itself, so an endpoint can
be tested without a listener and the listener keeps owning the queue and the
send path.
'''

from im_bridge import DESTINATION_AGENT, SOURCE_USER_WECHAT, BridgeMessage


class QueueFull(Exception):
    """Raised when the agent delivery queue is full, so the message is dropped."""


class AgentEndpoint:
    """The agent endpoint: hands one message to the listener's delivery queue."""

    name = DESTINATION_AGENT

    def __init__(self, enqueue) -> None:
        """Store the queue callback.

        Args:
            enqueue: Callable taking (user_id, text) that queues one message and
                raises `QueueFull` when the queue is full.
        """
        self._enqueue = enqueue

    async def deliver(self, message: BridgeMessage) -> None:
        """Queue one message for the agent.

        Args:
            message (BridgeMessage): The message to deliver.

        Raises:
            QueueFull: When the delivery queue is full.
        """
        self._enqueue(message.user_id, message.text)


class UserWechatEndpoint:
    """The external WeChat user endpoint: sends one message to a conversation."""

    name = SOURCE_USER_WECHAT

    def __init__(self, send) -> None:
        """Store the send callback.

        Args:
            send: Coroutine taking (user_id, text) that sends one text.
        """
        self._send = send

    async def deliver(self, message: BridgeMessage) -> None:
        """Send one message to the WeChat conversation.

        Args:
            message (BridgeMessage): The message to deliver.
        """
        await self._send(message.user_id, message.text)
