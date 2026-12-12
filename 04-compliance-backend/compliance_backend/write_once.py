import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Connection, Engine

NO_UPDATE_TRIGGER = "audit_logs_no_update"
DELETE_TRIGGER = "audit_logs_delete_only_by_purge"
OVERSIGHT_NO_UPDATE_TRIGGER = "oversight_records_no_update"
OVERSIGHT_DELETE_TRIGGER = "oversight_records_delete_only_by_purge"
METADATA_NO_UPDATE_TRIGGER = "model_metadata_no_update"
METADATA_NO_DELETE_TRIGGER = "model_metadata_no_delete"

RULES = (
    f"""
    CREATE TRIGGER IF NOT EXISTS {NO_UPDATE_TRIGGER}
    BEFORE UPDATE ON audit_logs
    BEGIN
        SELECT RAISE(ABORT, 'a stored event can not be changed');
    END
    """,
    f"""
    CREATE TRIGGER IF NOT EXISTS {DELETE_TRIGGER}
    BEFORE DELETE ON audit_logs
    WHEN write_once_delete_allowed(OLD.retention_expires_at) = 0
    BEGIN
        SELECT RAISE(ABORT, 'a stored event can only be deleted by the purge, after its retention period');
    END
    """,
)

# the records of the clinician's decisions are kept like the events: never changed, deleted only by the purge
OVERSIGHT_RULES = (
    f"""
    CREATE TRIGGER IF NOT EXISTS {OVERSIGHT_NO_UPDATE_TRIGGER}
    BEFORE UPDATE ON oversight_records
    BEGIN
        SELECT RAISE(ABORT, 'a stored oversight record can not be changed');
    END
    """,
    f"""
    CREATE TRIGGER IF NOT EXISTS {OVERSIGHT_DELETE_TRIGGER}
    BEFORE DELETE ON oversight_records
    WHEN write_once_delete_allowed(OLD.retention_expires_at) = 0
    BEGIN
        SELECT RAISE(ABORT, 'a stored oversight record can only be deleted by the purge, after its retention period');
    END
    """,
)

# registered model metadata is never changed and never deleted, a new version is a new row. the purge does not touch it
METADATA_RULES = (
    f"""
    CREATE TRIGGER IF NOT EXISTS {METADATA_NO_UPDATE_TRIGGER}
    BEFORE UPDATE ON model_metadata
    BEGIN
        SELECT RAISE(ABORT, 'registered model metadata can not be changed, register a new version instead');
    END
    """,
    f"""
    CREATE TRIGGER IF NOT EXISTS {METADATA_NO_DELETE_TRIGGER}
    BEFORE DELETE ON model_metadata
    BEGIN
        SELECT RAISE(ABORT, 'registered model metadata can not be deleted');
    END
    """,
)

# the rules of every table. a table that does not exist (yet) is skipped, install_rules runs again when it is created
RULES_BY_TABLE = {"audit_logs": RULES, "oversight_records": OVERSIGHT_RULES, "model_metadata": METADATA_RULES}

# the moment the running purge works with, None as long as no purge runs
_purge_now: ContextVar[datetime | None] = ContextVar("purge_now", default=None)


# the purge wraps its delete in this block, only inside of it events can be deleted, and only the ones whose
@contextmanager
def allow_purge(now: datetime) -> Iterator[None]:
    token = _purge_now.set(now if now.tzinfo is None else now.astimezone(UTC).replace(tzinfo=None))
    try:
        yield
    finally:
        _purge_now.reset(token)


def delete_allowed(retention_expires_at: str) -> int:
    now = _purge_now.get()
    if now is None:
        return 0
    return int(datetime.fromisoformat(retention_expires_at) <= now)


@event.listens_for(Engine, "connect")
def register_function(dbapi_connection: Any, _record: Any) -> None:
    if isinstance(dbapi_connection, sqlite3.Connection):
        dbapi_connection.create_function("write_once_delete_allowed", 1, delete_allowed)


def install_rules(connection: Connection) -> None:
    if connection.dialect.name != "sqlite":
        return
    for table, statements in RULES_BY_TABLE.items():
        exists = connection.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,))
        if exists.first() is None:
            continue
        for statement in statements:
            connection.exec_driver_sql(statement)
