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
    for statement in RULES:
        connection.exec_driver_sql(statement)
