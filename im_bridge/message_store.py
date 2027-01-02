'''
Author: DawsonLin
Email: lin_dongsen@126.com
Created: 2026-12-27
Purpose: Persist im_bridge messages through an ORM, with a configurable retention.

The bus records every message it carries so an operator can answer two questions
after the fact: where did this message come from, and where did it go. The record
therefore stores `source` (the endpoint that produced it), `destination` (the
endpoint it was addressed to), `direction` and `delivery` (the outcome of the
delivery) beside the message body.

The store is an ORM model, not raw SQL, so the same code runs on SQLite and on
PostgreSQL: the URL is configuration and the schema uses only portable column
types. No dialect-specific type, function or upsert appears here.

Retention is bounded. Messages accumulate forever otherwise, so rows older than
the configured window are deleted on write and at startup. A non-positive window
falls back to the default, because a zero would either delete everything or grow
without bound depending on how it was read.

Every failure here is non-fatal. The store is an observation of the bus, never a
delivery guarantee, so a database that cannot be reached must not fail a poll or
block a message: the failure is logged and the caller continues.
'''

import os
import time

from sqlalchemy import (
    BigInteger,
    Integer,
    String,
    Text,
    create_engine,
    delete,
    func,
    inspect,
    select,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from im_bridge import (
    DELIVERY_SENT,
    DESTINATION_AGENT,
    DIRECTION_IN,
    BridgeMessage,
    source_kind_for,
)

# A year of history is enough to answer "where did this come from" for any
# conversation still worth reading, and small enough that the table stays cheap.
DEFAULT_RETENTION_DAYS = 365

# The default store is a SQLite file beside the other listener state, so a fresh
# install needs no database server. An operator who runs PostgreSQL sets the URL.
DEFAULT_STORE_FILENAME = "messages.db"

MS_PER_DAY = 24 * 60 * 60 * 1000

# Columns added after the table first shipped. `create_all` creates a missing
# table but never alters an existing one, so an older database would keep the
# old shape and every write would fail on the unknown column. Each entry is a
# portable `ALTER TABLE ... ADD COLUMN` that runs only when the column is
# absent, so the same code migrates SQLite and PostgreSQL without a dialect
# branch and without touching a database that is already current.
ADDED_COLUMNS = (
    ("session_id", "VARCHAR(128) NOT NULL DEFAULT ''"),
    ("source_kind", "VARCHAR(32) NOT NULL DEFAULT ''"),
    ("marker", "VARCHAR(128) NOT NULL DEFAULT ''"),
)


class Base(DeclarativeBase):
    """Declarative base of the message store."""


class BridgeMessageRow(Base):
    """One persisted bridge message.

    The columns make provenance and destination unambiguous: `source` names the
    endpoint that produced the message, `destination` the endpoint it was
    addressed to, and `delivery` the outcome of the delivery. `session_id` names
    the agent session the message belongs to, and is empty in single-session
    mode, where one shared agent serves every conversation.
    """

    __tablename__ = "bridge_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    source_kind: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default=""
    )
    destination: Mapped[str] = mapped_column(
        String(64), nullable=False, default=DESTINATION_AGENT
    )
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="text")
    timestamp_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    direction: Mapped[str] = mapped_column(String(8), nullable=False, default=DIRECTION_IN)
    delivery: Mapped[str] = mapped_column(String(16), nullable=False, default=DELIVERY_SENT)
    created_at_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    session_id: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default=""
    )
    # The business side's own label on the message. The store carries it
    # verbatim and never interprets it, so the column is a plain bounded string
    # with no vocabulary of its own.
    marker: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default=""
    )


def default_store_url(state_dir: str) -> str:
    """Return the default SQLite URL for a state directory.

    Args:
        state_dir (str): The listener state directory.

    Returns:
        str: A SQLAlchemy URL pointing at the message database in that directory.
    """
    path = os.path.join(state_dir, DEFAULT_STORE_FILENAME)
    return f"sqlite:///{path}"


def normalize_retention_days(value) -> int:
    """Return a usable retention window in days.

    A non-positive or unreadable value falls back to the default, because a zero
    would either delete every row or grow without bound depending on how it was
    read, and neither is a retention policy.

    Args:
        value: The candidate retention, in days.

    Returns:
        int: A positive number of days.
    """
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return DEFAULT_RETENTION_DAYS
    return value


class MessageStore:
    """ORM-backed record of the messages the bus carried."""

    def __init__(
        self,
        url: str,
        log=None,
        retention_days: int = DEFAULT_RETENTION_DAYS,
        now_ms=None,
    ) -> None:
        """Open the store and make sure its schema exists.

        Args:
            url (str): SQLAlchemy URL of the database.
            log: Callable sink receiving one diagnostic line, or None.
            retention_days (int): Days a message is kept before it is pruned.
            now_ms: Callable returning the current time in milliseconds, or None.
        """
        self._url = url
        self._log = log or (lambda message: None)
        self._retention_days = normalize_retention_days(retention_days)
        self._now_ms = now_ms or (lambda: int(time.time() * 1000))
        self._engine = None
        self._session_factory = None
        self._open()

    def _open(self) -> None:
        """Create the engine, the schema and the session factory.

        A store that cannot be opened is reported and left unusable: the bus
        keeps carrying messages, and the failure is visible in the log.
        """
        try:
            self._prepare_sqlite_directory()
            connect_args = {}
            if self._url.startswith("sqlite"):
                # The bridge server and the poll loop may touch the store from
                # different threads, so the SQLite connection must allow it.
                connect_args["check_same_thread"] = False
            self._engine = create_engine(self._url, connect_args=connect_args)
            Base.metadata.create_all(self._engine)
            self._migrate_columns()
            self._session_factory = sessionmaker(bind=self._engine, expire_on_commit=False)
        except Exception as error:
            self._engine = None
            self._session_factory = None
            self._log(f"message store unavailable: {type(error).__name__}: {error}")

    def _prepare_sqlite_directory(self) -> None:
        """Create the parent directory of a SQLite file URL.

        SQLite creates the file but not the directory, so a fresh state
        directory would otherwise fail on the first write.
        """
        if not self._url.startswith("sqlite:///"):
            return
        path = self._url[len("sqlite:///"):]
        if not path or path == ":memory:":
            return
        directory = os.path.dirname(os.path.abspath(path))
        if directory:
            os.makedirs(directory, exist_ok=True)

    def _migrate_columns(self) -> None:
        """Add the columns a database created by an older build is missing.

        `create_all` creates a missing table but never alters an existing one,
        so a database written before `session_id` existed would keep the old
        shape and every insert would fail on the unknown column. Each entry of
        `ADDED_COLUMNS` is added only when the column is absent, using a plain
        `ALTER TABLE ... ADD COLUMN` that both SQLite and PostgreSQL accept.
        """
        inspector = inspect(self._engine)
        if not inspector.has_table(BridgeMessageRow.__tablename__):
            return
        existing = {column["name"] for column in inspector.get_columns(BridgeMessageRow.__tablename__)}
        for name, definition in ADDED_COLUMNS:
            if name in existing:
                continue
            try:
                with self._engine.begin() as connection:
                    connection.execute(
                        text(f"ALTER TABLE {BridgeMessageRow.__tablename__} ADD COLUMN {name} {definition}")
                    )
            except Exception as error:
                self._log(f"message store migration failed for {name}: {type(error).__name__}: {error}")

    @property
    def available(self) -> bool:
        """Return whether the store opened successfully.

        Returns:
            bool: True when the engine and schema are usable.
        """
        return self._session_factory is not None

    def record(self, message: BridgeMessage, now_ms: int | None = None) -> bool:
        """Persist one message and prune rows outside the retention window.

        Args:
            message (BridgeMessage): The message to persist.
            now_ms (int | None): The current time in milliseconds, or None.

        Returns:
            bool: True when the row was written.
        """
        return self.record_id(message, now_ms=now_ms) is not None

    def record_id(self, message: BridgeMessage, now_ms: int | None = None) -> int | None:
        """Persist one message and return its row id.

        The id lets the caller write the delivery outcome on the same row after
        the delivery is attempted, so a message is persisted before delivery and
        still names its outcome afterwards.

        Args:
            message (BridgeMessage): The message to persist.
            now_ms (int | None): The current time in milliseconds, or None.

        Returns:
            int | None: The new row id, or None when the row was not written.
        """
        if self._session_factory is None:
            return None
        moment = self._now_ms() if now_ms is None else now_ms
        try:
            with self._session_factory() as session:
                row = BridgeMessageRow(
                    source=message.source,
                    source_kind=message.source_kind or source_kind_for(message.source),
                    destination=message.destination,
                    user_id=message.user_id,
                    text=message.text,
                    kind=message.kind,
                    timestamp_ms=message.timestamp_ms,
                    direction=message.direction,
                    delivery=message.delivery,
                    created_at_ms=moment,
                    session_id=message.session_id,
                    marker=message.marker,
                )
                session.add(row)
                session.commit()
                row_id = int(row.id)
        except Exception as error:
            self._log(f"message store write failed: {type(error).__name__}: {error}")
            return None
        self.prune(now_ms=moment)
        return row_id

    def mark_delivery(self, row_id: int, delivery: str) -> bool:
        """Record the delivery outcome of one persisted message.

        Args:
            row_id (int): The row id returned by `record_id`.
            delivery (str): The outcome label, `sent` or `failed`.

        Returns:
            bool: True when the row was updated.
        """
        if self._session_factory is None:
            return False
        try:
            with self._session_factory() as session:
                row = session.get(BridgeMessageRow, row_id)
                if row is None:
                    return False
                row.delivery = delivery
                session.commit()
        except Exception as error:
            self._log(f"message store update failed: {type(error).__name__}: {error}")
            return False
        return True

    def prune(self, now_ms: int | None = None) -> int:
        """Delete rows older than the retention window.

        Args:
            now_ms (int | None): The current time in milliseconds, or None.

        Returns:
            int: The number of rows deleted.
        """
        if self._session_factory is None:
            return 0
        moment = self._now_ms() if now_ms is None else now_ms
        cutoff = moment - self._retention_days * MS_PER_DAY
        try:
            with self._session_factory() as session:
                result = session.execute(
                    delete(BridgeMessageRow).where(BridgeMessageRow.created_at_ms < cutoff)
                )
                session.commit()
                return int(result.rowcount or 0)
        except Exception as error:
            self._log(f"message store prune failed: {type(error).__name__}: {error}")
            return 0

    def count(self) -> int:
        """Return the number of stored messages.

        Returns:
            int: The row count, or 0 when the store is unavailable.
        """
        if self._session_factory is None:
            return 0
        try:
            with self._session_factory() as session:
                return int(session.execute(select(func.count()).select_from(BridgeMessageRow)).scalar_one())
        except Exception as error:
            self._log(f"message store count failed: {type(error).__name__}: {error}")
            return 0

    def recent(self, limit: int = 50) -> list[BridgeMessageRow]:
        """Return the newest stored messages, newest first.

        Args:
            limit (int): Maximum number of rows to return.

        Returns:
            list[BridgeMessageRow]: The newest rows, or an empty list.
        """
        if self._session_factory is None:
            return []
        try:
            with self._session_factory() as session:
                statement = (
                    select(BridgeMessageRow)
                    .order_by(BridgeMessageRow.id.desc())
                    .limit(limit)
                )
                return list(session.execute(statement).scalars())
        except Exception as error:
            self._log(f"message store read failed: {type(error).__name__}: {error}")
            return []

    def history(
        self,
        limit: int = 50,
        after_id: int | None = None,
        before_id: int | None = None,
        session_id: str | None = None,
        destination: str | None = None,
    ) -> list[BridgeMessageRow]:
        """Return one id-cursor page in chronological order.

        Args:
            limit (int): Maximum rows to return.
            after_id (int | None): Select rows newer than this id.
            before_id (int | None): Select rows older than this id.
            session_id (str | None): Optional session filter; a non-empty value
                restricts the page to the rows that belong to that session.
            destination (str | None): Optional destination filter; a non-empty
                value restricts the page to the rows written for that
                destination, so a reader can show one destination's records.

        Returns:
            list[BridgeMessageRow]: Selected rows, oldest first.
        """
        if self._session_factory is None:
            return []
        try:
            with self._session_factory() as session:
                statement = select(BridgeMessageRow)
                if session_id:
                    statement = statement.where(BridgeMessageRow.session_id == session_id)
                if destination:
                    statement = statement.where(BridgeMessageRow.destination == destination)
                if after_id is not None:
                    statement = statement.where(BridgeMessageRow.id > after_id).order_by(BridgeMessageRow.id.asc())
                elif before_id is not None:
                    statement = statement.where(BridgeMessageRow.id < before_id).order_by(BridgeMessageRow.id.desc())
                else:
                    statement = statement.order_by(BridgeMessageRow.id.desc())
                rows = list(session.execute(statement.limit(limit)).scalars())
                if after_id is None:
                    rows.reverse()
                return rows
        except Exception as error:
            self._log(f"message store history read failed: {type(error).__name__}: {error}")
            return []

    def close(self) -> None:
        """Dispose the engine, releasing its connections."""
        if self._engine is not None:
            self._engine.dispose()
        self._engine = None
        self._session_factory = None
