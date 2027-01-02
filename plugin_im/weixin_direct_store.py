'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-29
Purpose: Stdlib access to the im_bridge message store when the listener is down.

The listener owns the message store and writes it through an ORM. When the
listener process is not running, the bridge socket does not exist, so an agent
answer has nowhere to go: the hook only logs the missing socket and the message
is lost. This module is the one recorded exception that lets a client write an
im_web-only record and read the bounded recent history directly from the same
store, without the listener and without importing the listener package.

It is stdlib-only on purpose. The reply hook runs in a restricted process with
no third-party packages, and the im_web package ships this module beside the
shared bridge client, so neither may depend on SQLAlchemy.

The table it creates is the same `bridge_messages` table the ORM creates, with
the same ten NOT NULL columns, so the listener's ORM read sees one shape no
matter which side wrote the row. Only a SQLite URL can be opened here: a
PostgreSQL URL is reported as unavailable rather than written somewhere else.

Nothing here performs I/O at import time.
'''

from __future__ import annotations

import os
import sqlite3
import time

# The default store file beside the other listener state, matching the ORM
# store's own default so both sides resolve the same database.
DEFAULT_STORE_FILENAME = "messages.db"
# A year of history, matching the ORM store's default retention window.
DEFAULT_RETENTION_DAYS = 365
MS_PER_DAY = 24 * 60 * 60 * 1000

# The closed vocabulary values this module writes. They are repeated here
# rather than imported, because the listener package is not importable from the
# hook process and the im_web package must not import the listener.
SOURCE_AGENT = "agent"
SOURCE_AGENT_TOOL = "agent_tool"
SOURCE_AGENT_HOOK = "agent_hook"
SOURCE_IM_WEB = "im_web"
DIRECTION_OUT = "out"
DELIVERY_SENT = "sent"

# The family each concrete source belongs to, repeated here for the same reason
# the sources are: this module must not import the listener or the im_web
# package. The table is the same one the ORM store writes, so the two copies must
# agree; `tests/unit/test_weixin_direct_store.py` pins that agreement.
SOURCE_KIND_AGENT = "agent"
SOURCE_KIND_USER = "user"
SOURCE_KIND_BY_SOURCE = {
    SOURCE_AGENT: SOURCE_KIND_AGENT,
    SOURCE_AGENT_TOOL: SOURCE_KIND_AGENT,
    SOURCE_AGENT_HOOK: SOURCE_KIND_AGENT,
    SOURCE_IM_WEB: SOURCE_KIND_USER,
}

# The table definition, column for column the same as the ORM model. A row
# written here is read by the listener's ORM query, so the shape must match.
CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS bridge_messages (
    id INTEGER NOT NULL,
    source VARCHAR(32) NOT NULL,
    source_kind VARCHAR(32) NOT NULL DEFAULT '',
    destination VARCHAR(64) NOT NULL,
    user_id VARCHAR(128) NOT NULL,
    text TEXT NOT NULL,
    kind VARCHAR(32) NOT NULL,
    timestamp_ms BIGINT NOT NULL,
    direction VARCHAR(8) NOT NULL,
    delivery VARCHAR(16) NOT NULL,
    created_at_ms BIGINT NOT NULL,
    session_id VARCHAR(128) NOT NULL DEFAULT '',
    marker VARCHAR(128) NOT NULL DEFAULT '',
    PRIMARY KEY (id)
)
"""

# Columns added after the table first shipped. `CREATE TABLE IF NOT EXISTS`
# leaves an existing table untouched, so a database written by an older build
# would keep the old shape and every insert would fail on the unknown column.
# Each entry is added only when the column is absent.
ADDED_COLUMNS = (
    ("session_id", "VARCHAR(128) NOT NULL DEFAULT ''"),
    ("source_kind", "VARCHAR(32) NOT NULL DEFAULT ''"),
    ("marker", "VARCHAR(128) NOT NULL DEFAULT ''"),
)


def default_store_url(state_dir: str) -> str:
    """Return the default SQLite URL for a state directory.

    Args:
        state_dir (str): The listener state directory.

    Returns:
        str: A URL pointing at the message database in that directory.
    """
    return f"sqlite:///{os.path.join(state_dir, DEFAULT_STORE_FILENAME)}"


def resolve_store_url(state_dir: str) -> str:
    """Resolve the message store URL from the environment or the default.

    The listener reads `TOPSAILAI_IM_MESSAGE_STORE_URL` at its own
    configuration boundary. A client process that never received that variable
    still resolves the same default file from the state directory, so the two
    sides agree on one database without extra configuration.

    Args:
        state_dir (str): The listener state directory.

    Returns:
        str: The configured store URL, or the default SQLite URL.
    """
    explicit = (os.environ.get("TOPSAILAI_IM_MESSAGE_STORE_URL") or "").strip()
    if explicit:
        return explicit
    return default_store_url(state_dir)


def sqlite_path_from_url(url: str) -> str:
    """Return the filesystem path of a SQLite URL, or an empty string.

    Only a file-backed SQLite URL can be opened by the stdlib driver. A
    PostgreSQL URL, an in-memory database, or an unreadable value returns an
    empty string so the caller reports the store as unavailable instead of
    writing somewhere else.

    Args:
        url (str): The configured store URL.

    Returns:
        str: The absolute database path, or an empty string when unsupported.
    """
    if not isinstance(url, str):
        return ""
    if not url.startswith("sqlite:///"):
        return ""
    path = url[len("sqlite:///"):]
    if not path or path == ":memory:":
        return ""
    return os.path.abspath(os.path.expanduser(path))


def _connect(path: str) -> sqlite3.Connection:
    """Open one SQLite connection and make sure the table exists.

    Args:
        path (str): Absolute path of the database file.

    Returns:
        sqlite3.Connection: An open connection with the schema present.
    """
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    connection = sqlite3.connect(path, timeout=5.0)
    connection.execute(CREATE_TABLE_SQL)
    _migrate_columns(connection)
    return connection


def _migrate_columns(connection: sqlite3.Connection) -> None:
    """Add the columns a database created by an older build is missing.

    Args:
        connection (sqlite3.Connection): An open connection with the table.
    """
    existing = {
        row[1] for row in connection.execute("PRAGMA table_info(bridge_messages)").fetchall()
    }
    for name, definition in ADDED_COLUMNS:
        if name in existing:
            continue
        connection.execute(f"ALTER TABLE bridge_messages ADD COLUMN {name} {definition}")


def _prune(connection: sqlite3.Connection, now_ms: int, retention_days: int) -> int:
    """Delete rows older than the retention window.

    Args:
        connection (sqlite3.Connection): An open connection.
        now_ms (int): The current time in milliseconds.
        retention_days (int): Days a row is kept before it is pruned.

    Returns:
        int: The number of rows deleted.
    """
    cutoff = now_ms - retention_days * MS_PER_DAY
    cursor = connection.execute(
        "DELETE FROM bridge_messages WHERE created_at_ms < ?", (cutoff,)
    )
    return int(cursor.rowcount or 0)


def record_im_web_message(
    store_url: str,
    text: str,
    user_id: str = "",
    kind: str = "text",
    now_ms: int | None = None,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    session_id: str = "",
    source: str = SOURCE_AGENT,
    marker: str = "",
) -> int | None:
    """Persist one agent answer as an im_web-only record.

    The row is written with the caller's source, destination `im_web`, direction
    `out` and delivery `sent`, which is exactly what the bridge writes when the
    listener is up but WeChat is unavailable. The source names which agent path
    produced the answer, so the tool and the hook stay distinguishable even when
    the listener is down; the family is derived from it. A caller that gets a row
    id back may report acceptance; a caller that gets None must report a failure.

    Args:
        store_url (str): The configured message store URL.
        text (str): The agent answer text.
        user_id (str): The conversation the answer was addressed to.
        kind (str): The message kind, normally `text`.
        now_ms (int | None): The current time in milliseconds, or None.
        retention_days (int): Days a row is kept before it is pruned.
        session_id (str): The agent session the answer belongs to, empty in
            single-session mode.
        source (str): The concrete source that produced the answer.
        marker (str): The business side's own label on the message, carried
            verbatim and never interpreted; empty means no marker.

    Returns:
        int | None: The new row id, or None when the row was not written.
    """
    path = sqlite_path_from_url(store_url)
    if not path:
        return None
    moment = int(time.time() * 1000) if now_ms is None else int(now_ms)
    days = retention_days if isinstance(retention_days, int) and retention_days > 0 else DEFAULT_RETENTION_DAYS
    source_value = source if isinstance(source, str) and source.strip() else SOURCE_AGENT
    source_value = source_value.strip()
    source_kind = SOURCE_KIND_BY_SOURCE.get(source_value, source_value)
    try:
        connection = _connect(path)
    except (OSError, sqlite3.Error):
        return None
    try:
        with connection:
            cursor = connection.execute(
                "INSERT INTO bridge_messages "
                "(source, source_kind, destination, user_id, text, kind, "
                "timestamp_ms, direction, delivery, created_at_ms, session_id, "
                "marker) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    source_value,
                    source_kind,
                    SOURCE_IM_WEB,
                    user_id or "",
                    text,
                    kind or "text",
                    moment,
                    DIRECTION_OUT,
                    DELIVERY_SENT,
                    moment,
                    session_id or "",
                    marker or "",
                ),
            )
            row_id = int(cursor.lastrowid)
            _prune(connection, moment, days)
    except sqlite3.Error:
        return None
    finally:
        connection.close()
    return row_id


def read_recent(
    store_url: str,
    limit: int = 50,
    session_id: str = "",
    destination: str = "",
) -> list[dict]:
    """Return the newest stored messages, oldest first.

    The shape matches what the bridge's `recent` action returns with
    `include_outbound` and `include_meta`, so the im_web page renders a durable
    read exactly like a socket read.

    Args:
        store_url (str): The configured message store URL.
        limit (int): Maximum number of rows to return.
        session_id (str): Optional session filter; a non-empty value restricts
            the page to the rows that belong to that session.
        destination (str): Optional destination filter; a non-empty value
            restricts the page to the rows written for that destination.

    Returns:
        list[dict]: The newest messages, oldest first.

    Raises:
        OSError: When the store cannot be opened or read, so the caller reports
            an explicit error instead of an empty success.
    """
    path = sqlite_path_from_url(store_url)
    if not path:
        raise OSError("message store URL is not a SQLite file")
    if not os.path.exists(path):
        raise OSError(f"message store {path} does not exist")
    bounded = max(1, int(limit))
    connection = sqlite3.connect(path, timeout=5.0)
    try:
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(bridge_messages)").fetchall()
        }
        session_column = "session_id" if "session_id" in columns else "'' AS session_id"
        # An older database has no `source_kind` column, so the family is derived
        # from the stored source instead of read, and the read never fails on a
        # database the migration has not reached yet.
        kind_column = (
            "source_kind"
            if "source_kind" in columns
            else "'' AS source_kind"
        )
        marker_column = "marker" if "marker" in columns else "'' AS marker"
        statement = (
            "SELECT id, user_id, text, kind, timestamp_ms, source, destination, "
            f"direction, delivery, {session_column}, created_at_ms, {kind_column}, "
            f"{marker_column} "
            "FROM bridge_messages "
        )
        conditions = []
        parameters: tuple = ()
        if session_id:
            conditions.append("session_id = ?")
            parameters = parameters + (session_id,)
        if destination:
            conditions.append("destination = ?")
            parameters = parameters + (destination,)
        if conditions:
            statement += "WHERE " + " AND ".join(conditions) + " "
        statement += "ORDER BY id DESC LIMIT ?"
        parameters = parameters + (bounded,)
        rows = connection.execute(statement, parameters).fetchall()
    finally:
        connection.close()
    messages = []
    for row in rows:
        entry = {
            "id": row[0],
            "user_id": row[1],
            "text": row[2],
            "kind": row[3],
            "timestamp_ms": row[4] or row[10],
            "source": row[5],
            "source_kind": row[11] or SOURCE_KIND_BY_SOURCE.get(row[5], row[5]),
            "destination": row[6],
            "direction": row[7],
            "delivery": row[8],
            "session_id": row[9],
        }
        # The marker is reported only when the row carries one, so a reader that
        # never sets it sees exactly the shape it saw before.
        if row[12]:
            entry["marker"] = row[12]
        messages.append(entry)
    messages.reverse()
    return messages
