'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: Unit tests for the listener recording every message in the ORM store.

The store is an observation, never a delivery guarantee: a message is persisted
before delivery is attempted, so a failed delivery is still attributable and
still visible, and a store that cannot be opened never stops the listener.
'''

import asyncio

import pytest

import config as listener_config
import im_bridge
from rotating_log import RotatingLog
from weixin_adapter import InboundMessage
from weixin_listener import Listener

SENDER = "human-user@im.wechat"
NOW = 1_795_582_800_000


class RecordingSupervisor:
    """Stand-in agent client that records delivery instead of writing a FIFO."""

    def __init__(self) -> None:
        """Create an empty recorder."""
        self.delivered = []
        self.stopped = False
        self._progress = None

    def set_progress(self, progress) -> None:
        """Accept the listener's stage reporter."""
        self._progress = progress

    async def deliver(self, text: str) -> bool:
        """Record one delivery."""
        self.delivered.append(text)
        return True

    def stop(self) -> None:
        """Record that the listener released the agent."""
        self.stopped = True

    async def observe_status(self) -> tuple:
        """Report no recorded session, so `/status` stays local."""
        return [], "", ""

    async def observe_session_detail(self, session_id: str) -> tuple:
        """Report no stopped-session document."""
        return None, ""


def _listener(tmp_path, allowed_users=()) -> Listener:
    """Build a listener that never binds a socket or polls WeChat."""
    resolved = listener_config.ListenerConfig(
        state_dir=str(tmp_path),
        socket_path=str(tmp_path / "bridge.sock"),
        token_path=str(tmp_path / "credentials.json"),
        log_path=str(tmp_path / "listener.log"),
        log_max_bytes=1024 * 1024,
        log_backups=2,
        allowed_users=allowed_users,
        base_url="",
    )
    log = RotatingLog(resolved.log_path, resolved.log_max_bytes, resolved.log_backups)
    listener = Listener(resolved, log, RecordingSupervisor())
    listener.sent = []

    async def record_send(user_id: str, context_token: str, text: str) -> None:
        listener.sent.append((user_id, text))

    listener._adapter.send_text = record_send
    return listener


def _drain(listener) -> int:
    """Run one drain pass over the listener's WeChat outbound queue.

    The listener only enqueues; the drain worker owns the send. A test that
    wants to see the reply reach the transport must drain the queue the way
    the worker does.

    Args:
        listener (Listener): The listener whose queue to drain.

    Returns:
        int: How many entries the drain delivered.
    """
    import reply_cache

    return asyncio.run(
        reply_cache.flush_pending_replies(
            listener._state.reply_cache(reply_cache.DIRECTION_WECHAT),
            listener._drain_send,
            lambda user_id: bool(listener._state.context_token_for(user_id)),
            on_error=listener._record_outbound_error,
        )
    )


def _inbound(text: str, user_id: str = SENDER) -> InboundMessage:
    """Build one inbound message."""
    return InboundMessage(
        user_id=user_id,
        text=text,
        kind="text",
        timestamp_ms=NOW,
        context_token="ctx-1",
    )


def test_the_listener_builds_a_store_from_the_configured_url(tmp_path):
    """The store must be built from the resolved configuration."""
    listener = _listener(tmp_path)
    assert listener._message_store.available
    listener._message_store.close()


def test_an_inbound_message_is_persisted_with_its_source_and_destination(tmp_path):
    """A queued message must be persisted before delivery is attempted."""
    listener = _listener(tmp_path)

    asyncio.run(listener._handle_inbound(_inbound("hello agent")))

    rows = listener._message_store.recent(limit=10)
    assert len(rows) == 1
    row = rows[0]
    assert row.source == im_bridge.SOURCE_USER_WECHAT
    assert row.destination == im_bridge.DESTINATION_AGENT
    assert row.direction == im_bridge.DIRECTION_IN
    assert row.delivery == im_bridge.DELIVERY_SENT
    assert row.text == "hello agent"
    listener._message_store.close()


def test_a_handled_command_is_persisted_even_though_it_never_reaches_the_bus(tmp_path):
    """A command is answered without an agent turn, so it is recorded directly."""
    listener = _listener(tmp_path)

    asyncio.run(listener._handle_inbound(_inbound("/list")))

    rows = listener._message_store.recent(limit=10)
    inbound = [row for row in rows if row.direction == im_bridge.DIRECTION_IN]
    assert len(inbound) == 1
    assert inbound[0].source == im_bridge.SOURCE_USER_WECHAT
    assert inbound[0].destination == im_bridge.DESTINATION_AGENT
    listener._message_store.close()


def test_an_outbound_text_is_persisted_with_the_agent_as_its_source(tmp_path):
    """A reply sent to WeChat must name the agent as its source."""
    listener = _listener(tmp_path)
    listener._state.remember_context(SENDER, "ctx-1")

    asyncio.run(listener._send_text(SENDER, "reply text"))

    rows = listener._message_store.recent(limit=10)
    assert len(rows) == 1
    row = rows[0]
    assert row.source == im_bridge.SOURCE_AGENT
    assert row.destination == im_bridge.SOURCE_USER_WECHAT
    assert row.direction == im_bridge.DIRECTION_OUT
    assert row.delivery == im_bridge.DELIVERY_SENT
    assert row.text == "reply text"
    listener._message_store.close()


def test_a_listener_built_without_a_bus_records_nothing(tmp_path):
    """A test double built with object.__new__ must not raise."""
    listener = object.__new__(Listener)
    listener._record_inbound(_inbound("hello"))
    listener._record_outbound(SENDER, "reply", "text")


def test_an_im_web_only_record_written_while_down_is_seeded_after_restart(tmp_path):
    """A row written while the listener was down must appear in `recent`."""
    import weixin_direct_store

    store_url = weixin_direct_store.default_store_url(str(tmp_path))
    row_id = weixin_direct_store.record_im_web_message(
        store_url, "answer while down", user_id=SENDER
    )
    assert row_id is not None

    listener = _listener(tmp_path)
    messages = listener._state.recent(10, include_outbound=True, include_meta=True)
    assert len(messages) == 1
    assert messages[0]["text"] == "answer while down"
    assert messages[0]["direction"] == im_bridge.DIRECTION_OUT
    assert messages[0]["source"] == im_bridge.SOURCE_AGENT
    assert messages[0]["destination"] == im_bridge.SOURCE_IM_WEB
    assert messages[0]["delivery"] == im_bridge.DELIVERY_SENT
    listener._message_store.close()


def test_seeding_twice_does_not_duplicate_a_record(tmp_path):
    """Seeding the same store twice must not duplicate an outbound record."""
    import weixin_direct_store

    store_url = weixin_direct_store.default_store_url(str(tmp_path))
    assert weixin_direct_store.record_im_web_message(store_url, "answer") is not None

    listener = _listener(tmp_path)
    listener._seed_outbound_from_store()
    messages = listener._state.recent(10, include_outbound=True, include_meta=True)
    assert [message["text"] for message in messages] == ["answer"]
    listener._message_store.close()


def test_a_wechat_outbound_row_is_not_seeded_into_the_outbound_buffer(tmp_path):
    """Only im_web-only rows are seeded; a WeChat row is not a live record."""
    listener = _listener(tmp_path)
    listener._state.remember_context(SENDER, "ctx-1")
    asyncio.run(listener._send_text(SENDER, "reply text"))
    listener._message_store.close()

    restarted = _listener(tmp_path)
    messages = restarted._state.recent(10, include_outbound=True, include_meta=True)
    assert messages == []
    restarted._message_store.close()


def test_a_store_that_cannot_be_read_seeds_nothing(tmp_path):
    """A broken store must never stop the listener from starting."""
    listener = _listener(tmp_path)
    listener._message_store.close()
    listener._message_store = None

    listener._seed_outbound_from_store()

    assert listener._state.recent(10, include_outbound=True) == []


def test_an_inbound_message_record_carries_the_persisted_row_id(tmp_path):
    """The recent record names the same row the store wrote."""
    listener = _listener(tmp_path)

    asyncio.run(listener._handle_inbound(_inbound("hello agent")))

    rows = listener._message_store.recent(limit=10)
    messages = listener._state.recent(10, include_meta=True)
    assert messages[0]["id"] == rows[0].id
    listener._message_store.close()


def test_a_handled_command_record_carries_the_persisted_row_id(tmp_path):
    """A command is recorded directly, and its recent record names that row."""
    listener = _listener(tmp_path)

    asyncio.run(listener._handle_inbound(_inbound("/list")))

    rows = listener._message_store.recent(limit=10)
    inbound = [row for row in rows if row.direction == im_bridge.DIRECTION_IN]
    messages = listener._state.recent(10, include_meta=True)
    assert messages[0]["id"] == inbound[0].id
    listener._message_store.close()


def test_an_outbound_text_record_carries_the_persisted_row_id(tmp_path):
    """A direct outbound send records one row and the recent record names it."""
    listener = _listener(tmp_path)
    listener._state.remember_context(SENDER, "ctx-1")

    asyncio.run(listener._send_text(SENDER, "reply text"))

    rows = listener._message_store.recent(limit=10)
    messages = listener._state.recent(
        10, include_outbound=True, include_meta=True
    )
    assert len(rows) == 1
    assert messages[0]["id"] == rows[0].id
    listener._message_store.close()


def test_a_bridge_dispatched_outbound_text_reuses_the_row_without_duplicating(tmp_path):
    """The bridge already persisted the row, so delivery must not write a second."""
    listener = _listener(tmp_path)
    listener._state.remember_context(SENDER, "ctx-1")
    message = im_bridge.BridgeMessage(
        source=im_bridge.SOURCE_AGENT,
        text="reply text",
        user_id=SENDER,
        destination=im_bridge.SOURCE_USER_WECHAT,
        direction=im_bridge.DIRECTION_OUT,
        delivery=im_bridge.DELIVERY_PENDING,
    )

    result = asyncio.run(listener._bridge_bus.dispatch(message))
    # The bridge only enqueues; the drain worker owns the send.
    _drain(listener)

    rows = listener._message_store.recent(limit=10)
    messages = listener._state.recent(
        10, include_outbound=True, include_meta=True
    )
    assert result.row_id == rows[0].id
    assert len(rows) == 1
    assert messages[0]["id"] == rows[0].id
    listener._message_store.close()


def test_an_ambiguous_send_failure_is_recorded_as_delivered(tmp_path):
    """A lost answer is not a refusal: the platform may have queued the text."""
    listener = _listener(tmp_path)
    listener._state.remember_context(SENDER, "ctx-1")

    async def time_out(user_id: str, context_token: str, text: str) -> None:
        raise TimeoutError("sendmessage timed out")

    listener._adapter.send_text = time_out

    asyncio.run(listener._send_text(SENDER, "reply text"))

    rows = listener._message_store.recent(limit=10)
    assert len(rows) == 1
    assert rows[0].delivery == im_bridge.DELIVERY_SENT
    listener._message_store.close()


def test_a_provable_refusal_is_still_recorded_as_failed(tmp_path):
    """A refusal proves the message never entered the queue."""
    listener = _listener(tmp_path)
    listener._state.remember_context(SENDER, "ctx-1")

    async def refuse(user_id: str, context_token: str, text: str) -> None:
        raise RuntimeError("prepare failed")

    listener._adapter.send_text = refuse

    with pytest.raises(RuntimeError):
        asyncio.run(listener._send_text(SENDER, "reply text"))

    rows = listener._message_store.recent(limit=10)
    assert len(rows) == 1
    assert rows[0].delivery == im_bridge.DELIVERY_FAILED
    listener._message_store.close()
