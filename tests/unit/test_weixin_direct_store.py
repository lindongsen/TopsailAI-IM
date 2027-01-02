'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-29
Purpose: Unit tests for the stdlib message store used when the listener is down.

The listener owns the message store and writes it through an ORM. When the
listener process is not running, the bridge socket does not exist, so the
stdlib module writes an im_web-only record directly into the same table. These
tests pin the two properties that make that safe: the table shape is identical
to the ORM's, and a store that cannot be opened is refused rather than written
somewhere else.
'''

import os
import sqlite3

import pytest

import message_store
import weixin_bridge
import weixin_direct_store


def _columns(path):
    """Return the column list of the bridge_messages table in one database."""
    connection = sqlite3.connect(path)
    try:
        return connection.execute("PRAGMA table_info(bridge_messages)").fetchall()
    finally:
        connection.close()


def test_the_table_shape_matches_the_orm_table(tmp_path):
    """A row written here must be readable by the listener's ORM query."""
    orm_path = str(tmp_path / "orm.db")
    store = message_store.MessageStore(url=f"sqlite:///{orm_path}")
    store.close()

    direct_path = str(tmp_path / "direct.db")
    assert weixin_direct_store.record_im_web_message(
        f"sqlite:///{direct_path}", "hello"
    ) is not None

    assert _columns(direct_path) == _columns(orm_path)


def test_a_non_sqlite_url_is_refused(tmp_path):
    """A PostgreSQL URL cannot be opened by the stdlib driver."""
    assert weixin_direct_store.record_im_web_message(
        "postgresql://host/db", "hello"
    ) is None


def test_an_in_memory_url_is_refused(tmp_path):
    """An in-memory database would lose the row, so it is refused."""
    assert weixin_direct_store.record_im_web_message("sqlite:///:memory:", "hello") is None


def test_record_writes_an_agent_to_im_web_sent_row(tmp_path):
    """The row must carry the same provenance the bridge writes."""
    store_url = weixin_direct_store.default_store_url(str(tmp_path))
    row_id = weixin_direct_store.record_im_web_message(
        store_url, "the answer", user_id="operator@im.wechat"
    )
    assert row_id == 1

    connection = sqlite3.connect(str(tmp_path / "messages.db"))
    try:
        row = connection.execute(
            "SELECT source, destination, user_id, text, direction, delivery "
            "FROM bridge_messages WHERE id = ?",
            (row_id,),
        ).fetchone()
    finally:
        connection.close()
    assert row == (
        "agent",
        "im_web",
        "operator@im.wechat",
        "the answer",
        "out",
        "sent",
    )


def test_read_recent_returns_the_newest_rows_oldest_first(tmp_path):
    """The page shape matches the bridge's recent action."""
    store_url = weixin_direct_store.default_store_url(str(tmp_path))
    weixin_direct_store.record_im_web_message(store_url, "first", now_ms=1000)
    weixin_direct_store.record_im_web_message(store_url, "second", now_ms=2000)

    messages = weixin_direct_store.read_recent(store_url, limit=10)

    assert [message["text"] for message in messages] == ["first", "second"]
    assert messages[0]["source"] == "agent"
    assert messages[0]["destination"] == "im_web"
    assert messages[0]["direction"] == "out"
    assert messages[0]["delivery"] == "sent"
    assert [message["id"] for message in messages] == [1, 2]


def test_read_recent_raises_when_the_store_is_missing(tmp_path):
    """A missing store is an explicit error, never an empty success."""
    store_url = weixin_direct_store.default_store_url(str(tmp_path))
    with pytest.raises(OSError):
        weixin_direct_store.read_recent(store_url, limit=10)


def test_read_recent_raises_for_a_non_sqlite_url(tmp_path):
    """A store this module cannot open must be reported, not read elsewhere."""
    with pytest.raises(OSError):
        weixin_direct_store.read_recent("postgresql://host/db", limit=10)


def test_record_prunes_rows_older_than_the_retention_window(tmp_path):
    """The store stays bounded: a row past the window is deleted on write."""
    store_url = weixin_direct_store.default_store_url(str(tmp_path))
    old_ms = 1
    weixin_direct_store.record_im_web_message(store_url, "old", now_ms=old_ms)
    weixin_direct_store.record_im_web_message(
        store_url, "new", now_ms=old_ms + 400 * weixin_direct_store.MS_PER_DAY
    )

    messages = weixin_direct_store.read_recent(store_url, limit=10)

    assert [message["text"] for message in messages] == ["new"]


def test_call_bridge_reply_now_falls_back_to_the_store(tmp_path):
    """A missing socket must not lose a mid-turn reply."""
    config = weixin_bridge.BridgeConfig(
        socket_path=str(tmp_path / "absent.sock"),
        timeout_s=1.0,
        store_url=weixin_direct_store.default_store_url(str(tmp_path)),
    )

    reply = weixin_bridge.call_bridge(
        {"action": "reply_now", "text": "still working"}, config
    )

    assert reply["ok"] is True
    assert reply["accepted"] is True
    assert reply["sent"] is True
    assert reply["destination"] == "im_web"
    assert reply["message_id"] == 1
    assert os.path.exists(str(tmp_path / "messages.db"))


def test_call_bridge_other_actions_still_fail_on_a_missing_socket(tmp_path):
    """Only an agent answer has an im_web-only destination."""
    config = weixin_bridge.BridgeConfig(
        socket_path=str(tmp_path / "absent.sock"),
        timeout_s=1.0,
        store_url=weixin_direct_store.default_store_url(str(tmp_path)),
    )

    with pytest.raises(FileNotFoundError):
        weixin_bridge.call_bridge({"action": "send", "text": "hello"}, config)


def test_call_bridge_reply_now_refuses_a_store_it_cannot_write(tmp_path):
    """A store that cannot be written must still raise, not report success."""
    config = weixin_bridge.BridgeConfig(
        socket_path=str(tmp_path / "absent.sock"),
        timeout_s=1.0,
        store_url="postgresql://host/db",
    )

    with pytest.raises(FileNotFoundError):
        weixin_bridge.call_bridge({"action": "reply_now", "text": "hello"}, config)


def test_read_recent_falls_back_to_created_at_when_timestamp_is_zero(tmp_path):
    """A stored row with no message timestamp still shows when it was stored."""
    store_url = weixin_direct_store.default_store_url(str(tmp_path))
    weixin_direct_store.record_im_web_message(store_url, "reply", now_ms=1700000000000)
    connection = sqlite3.connect(str(tmp_path / "messages.db"))
    try:
        connection.execute(
            "UPDATE bridge_messages SET timestamp_ms = 0 WHERE text = ?", ("reply",)
        )
        connection.commit()
    finally:
        connection.close()

    messages = weixin_direct_store.read_recent(store_url, limit=10)

    assert messages[0]["timestamp_ms"] == 1700000000000


def test_read_recent_filters_by_destination(tmp_path):
    """A destination filter returns only the rows written for that destination."""
    store_url = weixin_direct_store.default_store_url(str(tmp_path))
    weixin_direct_store.record_im_web_message(store_url, "web answer", now_ms=1000)
    weixin_direct_store.record_im_web_message(store_url, "wechat notice", now_ms=2000)
    connection = sqlite3.connect(str(tmp_path / "messages.db"))
    try:
        connection.execute(
            "UPDATE bridge_messages SET destination = ? WHERE text = ?",
            ("user_wechat", "wechat notice"),
        )
        connection.commit()
    finally:
        connection.close()

    messages = weixin_direct_store.read_recent(
        store_url, limit=10, destination="user_wechat"
    )

    assert [message["text"] for message in messages] == ["wechat notice"]


def test_read_recent_without_a_destination_keeps_every_row(tmp_path):
    """An absent destination filter keeps the global durable view."""
    store_url = weixin_direct_store.default_store_url(str(tmp_path))
    weixin_direct_store.record_im_web_message(store_url, "web answer", now_ms=1000)
    weixin_direct_store.record_im_web_message(store_url, "wechat notice", now_ms=2000)
    connection = sqlite3.connect(str(tmp_path / "messages.db"))
    try:
        connection.execute(
            "UPDATE bridge_messages SET destination = ? WHERE text = ?",
            ("user_wechat", "wechat notice"),
        )
        connection.commit()
    finally:
        connection.close()

    messages = weixin_direct_store.read_recent(store_url, limit=10)

    assert [message["text"] for message in messages] == ["web answer", "wechat notice"]


def test_read_recent_combines_the_session_and_destination_filters(tmp_path):
    """Both filters apply together on the durable read."""
    store_url = weixin_direct_store.default_store_url(str(tmp_path))
    weixin_direct_store.record_im_web_message(
        store_url, "session a", now_ms=1000, session_id="s-a"
    )
    weixin_direct_store.record_im_web_message(
        store_url, "session b", now_ms=2000, session_id="s-b"
    )

    messages = weixin_direct_store.read_recent(
        store_url, limit=10, session_id="s-a", destination="im_web"
    )

    assert [message["text"] for message in messages] == ["session a"]
