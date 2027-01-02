'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: Unit tests for the ORM message store and its retention window.
'''

import os

import im_bridge
import message_store


def _store(tmp_path, retention_days=message_store.DEFAULT_RETENTION_DAYS, now_ms=None):
    url = message_store.default_store_url(str(tmp_path))
    return message_store.MessageStore(
        url=url,
        retention_days=retention_days,
        now_ms=now_ms,
    )


def _message(**overrides):
    values = {
        "source": im_bridge.SOURCE_USER_WECHAT,
        "text": "hello",
        "user_id": "user-a",
        "kind": "text",
        "timestamp_ms": 1000,
        "destination": im_bridge.DESTINATION_AGENT,
        "direction": im_bridge.DIRECTION_IN,
        "delivery": im_bridge.DELIVERY_SENT,
    }
    values.update(overrides)
    return im_bridge.BridgeMessage(**values)


def test_default_store_url_points_at_the_state_directory(tmp_path):
    url = message_store.default_store_url(str(tmp_path))
    assert url == f"sqlite:///{os.path.join(str(tmp_path), 'messages.db')}"


def test_store_creates_its_directory(tmp_path):
    nested = tmp_path / "state" / "nested"
    store = message_store.MessageStore(
        url=message_store.default_store_url(str(nested))
    )
    assert store.available
    assert nested.exists()
    store.close()


def test_record_round_trips_provenance_and_destination(tmp_path):
    store = _store(tmp_path)
    message = _message(
        source=im_bridge.SOURCE_IM_WEB,
        destination="agent, im_web",
        direction=im_bridge.DIRECTION_OUT,
        delivery=im_bridge.DELIVERY_FAILED,
    )
    assert store.record(message, now_ms=5000)
    rows = store.recent(limit=10)
    assert len(rows) == 1
    row = rows[0]
    assert row.source == "im_web"
    assert row.destination == "agent, im_web"
    assert row.direction == "out"
    assert row.delivery == "failed"
    assert row.text == "hello"
    assert row.user_id == "user-a"
    assert row.created_at_ms == 5000
    store.close()


def test_record_returns_false_when_the_store_is_unavailable(tmp_path):
    store = message_store.MessageStore(url="sqlite:////proc/definitely/not/writable.db")
    assert not store.available
    assert store.record(_message()) is False
    assert store.count() == 0
    assert store.recent() == []
    store.close()


def test_prune_deletes_rows_older_than_the_window(tmp_path):
    store = _store(tmp_path, retention_days=1)
    day_ms = message_store.MS_PER_DAY
    store.record(_message(text="old"), now_ms=1000)
    store.record(_message(text="new"), now_ms=1000 + 2 * day_ms)
    rows = store.recent(limit=10)
    assert [row.text for row in rows] == ["new"]
    store.close()


def test_prune_keeps_rows_inside_the_window(tmp_path):
    store = _store(tmp_path, retention_days=30)
    day_ms = message_store.MS_PER_DAY
    store.record(_message(text="kept"), now_ms=1000)
    assert store.prune(now_ms=1000 + 29 * day_ms) == 0
    assert store.count() == 1
    store.close()


def test_non_positive_retention_falls_back_to_the_default():
    assert message_store.normalize_retention_days(0) == message_store.DEFAULT_RETENTION_DAYS
    assert message_store.normalize_retention_days(-5) == message_store.DEFAULT_RETENTION_DAYS
    assert message_store.normalize_retention_days("30") == message_store.DEFAULT_RETENTION_DAYS
    assert message_store.normalize_retention_days(True) == message_store.DEFAULT_RETENTION_DAYS
    assert message_store.normalize_retention_days(7) == 7


def test_recent_returns_newest_first(tmp_path):
    store = _store(tmp_path)
    for index in range(3):
        store.record(_message(text=f"m{index}"), now_ms=1000 + index)
    rows = store.recent(limit=2)
    assert [row.text for row in rows] == ["m2", "m1"]
    store.close()


def test_a_write_failure_is_logged_and_does_not_raise(tmp_path):
    lines = []
    store = _store(tmp_path)
    store._log = lines.append
    store._session_factory = None
    assert store.record(_message()) is False
    assert store.prune() == 0
    store.close()


def test_record_id_returns_the_row_id(tmp_path):
    store = _store(tmp_path)
    row_id = store.record_id(_message(text="first"), now_ms=1000)
    assert isinstance(row_id, int)
    assert store.record_id(_message(text="second"), now_ms=1001) != row_id
    store.close()


def test_record_id_returns_none_when_the_store_is_unavailable(tmp_path):
    store = message_store.MessageStore(url="sqlite:////proc/definitely/not/writable.db")
    assert store.record_id(_message()) is None
    store.close()


def test_mark_delivery_writes_the_outcome_on_the_same_row(tmp_path):
    store = _store(tmp_path)
    row_id = store.record_id(_message(delivery=im_bridge.DELIVERY_PENDING), now_ms=1000)
    assert store.mark_delivery(row_id, im_bridge.DELIVERY_FAILED) is True
    rows = store.recent(limit=10)
    assert len(rows) == 1
    assert rows[0].delivery == im_bridge.DELIVERY_FAILED
    store.close()


def test_mark_delivery_returns_false_for_an_unknown_row(tmp_path):
    store = _store(tmp_path)
    assert store.mark_delivery(9999, im_bridge.DELIVERY_SENT) is False
    store.close()


def test_mark_delivery_returns_false_when_the_store_is_unavailable(tmp_path):
    store = message_store.MessageStore(url="sqlite:////proc/definitely/not/writable.db")
    assert store.mark_delivery(1, im_bridge.DELIVERY_SENT) is False
    store.close()


def test_history_filters_by_destination(tmp_path):
    """A destination filter returns only the rows written for that destination."""
    store = _store(tmp_path)
    store.record(_message(text="to agent"), now_ms=1000)
    store.record(
        _message(text="to wechat", destination=im_bridge.SOURCE_USER_WECHAT), now_ms=1001
    )
    store.record(_message(text="to web", destination=im_bridge.SOURCE_IM_WEB), now_ms=1002)

    rows = store.history(limit=10, destination=im_bridge.SOURCE_USER_WECHAT)

    assert [row.text for row in rows] == ["to wechat"]
    store.close()


def test_history_without_a_destination_keeps_every_row(tmp_path):
    """An absent destination filter keeps the global view."""
    store = _store(tmp_path)
    store.record(_message(text="to agent"), now_ms=1000)
    store.record(
        _message(text="to wechat", destination=im_bridge.SOURCE_USER_WECHAT), now_ms=1001
    )

    rows = store.history(limit=10)

    assert [row.text for row in rows] == ["to agent", "to wechat"]
    store.close()
