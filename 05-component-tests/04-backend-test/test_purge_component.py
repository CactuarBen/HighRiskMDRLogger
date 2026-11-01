import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

# the backend is imported inside the functions on purpose: importing it creates the database engine, and that has
# to happen after the conftest.py fixture moved to a temporary folder (otherwise audit.db is created in the repo root)

# the moment the purge runs in these tests
NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
LONG_AGO = datetime(2026, 1, 1, 0, 0)       # retention over
YESTERDAY = datetime(2026, 11, 1, 12, 0)    # retention over
TOMORROW = datetime(2026, 11, 3, 12, 0)     # still has to be kept


# stores an event whose retention period ends at expires_at (UTC)
def add_event(
    db: Session, event_id: str, expires_at: datetime, timestamp: datetime = datetime(2026, 10, 29, 10, 0)
) -> None:
    from compliance_backend.audit_log import AuditLog

    db.add(AuditLog(
        event_id=event_id,
        timestamp=timestamp,
        model_name="demo-model",
        model_version="1.0",
        input_data_hash="sha256-abc",
        prediction={"label": "tumor"},
        confidence=0.9,
        execution_time_ms=1.5,
        signature="signature",
        data_controller_id="demo-hospital",
        retention_expires_at=expires_at,
    ))
    db.commit()


def remaining_ids(db: Session) -> list[str]:
    from compliance_backend.audit_log import AuditLog

    return sorted(row.event_id for row in db.query(AuditLog).all())


def run_purge(db: Session, purge_log: Path, dry_run: bool = False, now: datetime | None = None) -> int:
    from compliance_backend.purge import purge

    return purge(db, purge_log, dry_run=dry_run, now=now)


def read_purge_log(purge_log: Path) -> list[dict[str, str]]:
    return [json.loads(line) for line in purge_log.read_text(encoding="utf-8").splitlines()]


def test_only_events_whose_retention_is_over_are_deleted(
    session_factory: "sessionmaker[Session]", tmp_path: Path
) -> None:
    with session_factory() as db:
        add_event(db, "expired-long-ago", LONG_AGO)
        add_event(db, "expired-yesterday", YESTERDAY)
        add_event(db, "still-kept", TOMORROW)

        deleted = run_purge(db, tmp_path / "purge_log.jsonl", now=NOW)

        assert deleted == 2
        assert remaining_ids(db) == ["still-kept"]


def test_an_event_that_expires_exactly_now_is_deleted(
    session_factory: "sessionmaker[Session]", tmp_path: Path
) -> None:
    with session_factory() as db:
        add_event(db, "expires-now", datetime(2026, 11, 2, 12, 0))

        assert run_purge(db, tmp_path / "purge_log.jsonl", now=NOW) == 1
        assert remaining_ids(db) == []


def test_nothing_is_deleted_or_logged_when_nothing_has_expired(
    session_factory: "sessionmaker[Session]", tmp_path: Path
) -> None:
    purge_log = tmp_path / "purge_log.jsonl"
    with session_factory() as db:
        add_event(db, "still-kept", TOMORROW)

        assert run_purge(db, purge_log, now=NOW) == 0
        assert remaining_ids(db) == ["still-kept"]
    assert not purge_log.exists()


# the age comes from the stamp of the backend, an old timestamp of the device must not get an event deleted
def test_the_event_timestamp_does_not_decide_what_is_deleted(
    session_factory: "sessionmaker[Session]", tmp_path: Path
) -> None:
    with session_factory() as db:
        add_event(db, "old-clock-new-stamp", TOMORROW, timestamp=datetime(2000, 1, 1))

        assert run_purge(db, tmp_path / "purge_log.jsonl", now=NOW) == 0
        assert remaining_ids(db) == ["old-clock-new-stamp"]


def test_a_dry_run_only_counts(session_factory: "sessionmaker[Session]", tmp_path: Path) -> None:
    purge_log = tmp_path / "purge_log.jsonl"
    with session_factory() as db:
        add_event(db, "expired", YESTERDAY)

        assert run_purge(db, purge_log, dry_run=True, now=NOW) == 1
        assert remaining_ids(db) == ["expired"]
    assert not purge_log.exists()


def test_a_purge_that_deleted_events_leaves_a_record(session_factory: "sessionmaker[Session]", tmp_path: Path) -> None:
    purge_log = tmp_path / "purge_log.jsonl"
    with session_factory() as db:
        add_event(db, "expired-1", YESTERDAY, timestamp=datetime(2026, 5, 1, 8, 0))
        add_event(db, "expired-2", YESTERDAY, timestamp=datetime(2026, 5, 3, 9, 30))
        add_event(db, "still-kept", TOMORROW)

        run_purge(db, purge_log, now=NOW)

    (record,) = read_purge_log(purge_log)
    assert record["deleted"] == 2
    assert record["purged_at"] == NOW.isoformat()
    assert record["oldest_event"].startswith("2026-05-01 08:00")
    assert record["newest_event"].startswith("2026-05-03 09:30")


def test_every_purge_adds_a_line_to_the_record(session_factory: "sessionmaker[Session]", tmp_path: Path) -> None:
    purge_log = tmp_path / "purge_log.jsonl"
    with session_factory() as db:
        add_event(db, "expired-1", YESTERDAY)
        run_purge(db, purge_log, now=NOW)
        add_event(db, "expired-2", YESTERDAY)
        run_purge(db, purge_log, now=NOW)

    assert len(read_purge_log(purge_log)) == 2


# events must never be deleted without a record of it
def test_nothing_is_deleted_when_the_record_cannot_be_written(
    session_factory: "sessionmaker[Session]", tmp_path: Path
) -> None:
    broken_log = tmp_path / "a_folder"
    broken_log.mkdir()  # a folder can not be opened as a file
    with session_factory() as db:
        add_event(db, "expired", YESTERDAY)

        with pytest.raises(OSError):
            run_purge(db, broken_log, now=NOW)

        assert remaining_ids(db) == ["expired"]


# the command line: python -m compliance_backend.purge
def run_command(monkeypatch: pytest.MonkeyPatch, session_factory: "sessionmaker[Session]", *arguments: str) -> None:
    from compliance_backend import purge as purge_module

    monkeypatch.setattr(purge_module, "SessionLocal", session_factory)
    monkeypatch.setattr(sys, "argv", ["purge", *arguments])
    purge_module.main()


def test_the_command_deletes_expired_events_and_writes_the_record(
    session_factory: "sessionmaker[Session]", tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    purge_log = tmp_path / "purge_log.jsonl"
    with session_factory() as db:
        add_event(db, "expired", LONG_AGO)
        add_event(db, "still-kept", datetime(2999, 1, 1))

    run_command(monkeypatch, session_factory, "--purge-log", str(purge_log))

    with session_factory() as db:
        assert remaining_ids(db) == ["still-kept"]
    assert len(read_purge_log(purge_log)) == 1


def test_the_command_with_dry_run_deletes_nothing(
    session_factory: "sessionmaker[Session]", tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    purge_log = tmp_path / "purge_log.jsonl"
    with session_factory() as db:
        add_event(db, "expired", LONG_AGO)

    run_command(monkeypatch, session_factory, "--dry-run", "--purge-log", str(purge_log))

    with session_factory() as db:
        assert remaining_ids(db) == ["expired"]
    assert not purge_log.exists()
