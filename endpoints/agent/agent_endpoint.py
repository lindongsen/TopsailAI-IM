'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: Deliver bridge messages to the agent endpoint.

The endpoint holds the queue callback rather than the listener itself, so it can
be tested independently while the listener keeps ownership of queue capacity.
'''

from im_bridge import DESTINATION_AGENT, BridgeMessage


class QueueFull(Exception):
    """Raised when the agent delivery queue is full, so the message is dropped."""


class AgentEndpoint:
    """The agent endpoint: hands one message to the listener's delivery queue."""

    name = DESTINATION_AGENT

    def __init__(self, enqueue) -> None:
        """Store the queue callback.

        Args:
            enqueue: Callable taking (user_id, text, session_id) that queues one
                message and raises `QueueFull` when the queue is full. A
                callback that accepts only (user_id, text) is still accepted, so
                a caller that has no session concept keeps working.
        """
        self._enqueue = enqueue

    async def deliver(self, message: BridgeMessage) -> None:
        """Queue one message for the agent.

        The session id travels with the message, so the listener can pick the
        queue of the session that serves this user instead of one shared queue.

        Args:
            message (BridgeMessage): The message to deliver.

        Raises:
            QueueFull: When the delivery queue is full.
        """
        try:
            self._enqueue(message.user_id, message.text, message.session_id)
        except TypeError:
            self._enqueue(message.user_id, message.text)
