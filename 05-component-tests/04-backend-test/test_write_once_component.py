from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

# the backend is imported inside the functions on purpose: importing it creates the database engine, and that has
# to happen after the conftest.py fixture moved to a temporary folder (otherwise audit.db is created in the repo root)

NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
EXPIRED = datetime(2026, 1, 1, 0, 0)
STILL_KEPT = datetime(2026, 11, 3, 12, 0)


def add_event(db: Session, event_id: str, expires_at: datetime) -> None:
    from compliance_backend.audit_log import AuditLog

    db.add(AuditLog(
        event_id=event_id,
        timestamp=datetime(2026, 10, 29, 10, 0),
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


def stored_ids(db: Session) -> list[str]:
    from compliance_backend.audit_log import AuditLog

    db.expire_all()
    return sorted(row.event_id for row in db.query(AuditLog).all())


def test_a_stored_event_can_not_be_changed(session_factory: "sessionmaker[Session]") -> None:
    from compliance_backend.audit_log import AuditLog

    with session_factory() as db:
        add_event(db, "event-1", STILL_KEPT)

    with session_factory() as db:
        with pytest.raises(DBAPIError, match="can not be changed"):
            db.query(AuditLog).filter(AuditLog.event_id == "event-1").update({"model_name": "another-model"})
            db.commit()

    with session_factory() as db:
        row = db.get(AuditLog, "event-1")
        assert row is not None
        assert row.model_name == "demo-model"


def test_every_column_is_protected_not_only_the_signed_ones(session_factory: "sessionmaker[Session]") -> None:
    with session_factory() as db:
        add_event(db, "event-1", STILL_KEPT)

    for assignment in ("prediction = '{}'", "confidence = 0.1", "data_controller_id = 'someone-else'",
                       "retention_expires_at = '2000-01-01 00:00:00'", "signature = NULL"):
        with session_factory() as db:
            with pytest.raises(DBAPIError, match="can not be changed"):
                db.execute(text(f"UPDATE audit_logs SET {assignment}"))


def test_a_stored_event_can_not_be_deleted_by_normal_code(session_factory: "sessionmaker[Session]") -> None:
    from compliance_backend.audit_log import AuditLog

    with session_factory() as db:
        add_event(db, "kept", STILL_KEPT)
        add_event(db, "expired", EXPIRED)       # even an event whose retention is over

    with session_factory() as db:
        with pytest.raises(DBAPIError, match="only be deleted by the purge"):
            db.query(AuditLog).delete()
            db.commit()

    with session_factory() as db:
        assert stored_ids(db) == ["expired", "kept"]


def test_the_purge_deletes_expired_events_and_nothing_else(
    session_factory: "sessionmaker[Session]", tmp_path: Path
) -> None:
    from compliance_backend.purge import purge

    with session_factory() as db:
        add_event(db, "kept", STILL_KEPT)
        add_event(db, "expired", EXPIRED)

    with session_factory() as db:
        assert purge(db, tmp_path / "purge_log.jsonl", now=NOW) == 1

    with session_factory() as db:
        assert stored_ids(db) == ["kept"]


def test_even_during_a_purge_an_event_that_has_to_be_kept_can_not_be_deleted(
    session_factory: "sessionmaker[Session]",
) -> None:
    from compliance_backend.audit_log import AuditLog
    from compliance_backend.write_once import allow_purge

    with session_factory() as db:
        add_event(db, "kept", STILL_KEPT)

    with session_factory() as db:
        with allow_purge(NOW), pytest.raises(DBAPIError, match="only be deleted by the purge"):
            db.query(AuditLog).delete()
            db.commit()

    with session_factory() as db:
        assert stored_ids(db) == ["kept"]


def test_after_a_purge_the_rule_holds_again(session_factory: "sessionmaker[Session]", tmp_path: Path) -> None:
    from compliance_backend.audit_log import AuditLog
    from compliance_backend.purge import purge

    with session_factory() as db:
        add_event(db, "expired-1", EXPIRED)
        add_event(db, "expired-2", EXPIRED)

    with session_factory() as db:
        purge(db, tmp_path / "purge_log.jsonl", now=NOW)
    with session_factory() as db:
        add_event(db, "expired-3", EXPIRED)

    with session_factory() as db:
        with pytest.raises(DBAPIError, match="only be deleted by the purge"):
            db.query(AuditLog).delete()
            db.commit()


def test_the_api_still_stores_events_and_repeating_an_event_still_works(client: TestClient) -> None:
    event = {
        "event_id": "event-1",
        "timestamp": "2026-10-29T10:00:00Z",
        "system": {"model_name": "demo-model", "model_version": "1.0"},
        "data_controller_id": "demo-hospital",
        "clinical_session": {
            "input_data_hash": "sha256-abc",
            "inference_result": {"prediction": {"label": "tumor"}, "confidence": 0.9, "execution_time_ms": 1.5},
        },
    }

    assert client.post("/events", json=event).status_code == 201
    assert client.post("/events", json=event).status_code == 201
    assert len(client.get("/events").json()) == 1


# a database that was created before the rules existed gets them when the backend starts
def test_a_table_without_the_rules_gets_them_when_they_are_installed(
    session_factory: "sessionmaker[Session]",
) -> None:
    from compliance_backend.audit_log import AuditLog
    from compliance_backend.write_once import DELETE_TRIGGER, NO_UPDATE_TRIGGER, install_rules

    with session_factory() as db:
        add_event(db, "event-1", STILL_KEPT)
        db.execute(text(f"DROP TRIGGER {NO_UPDATE_TRIGGER}"))
        db.execute(text(f"DROP TRIGGER {DELETE_TRIGGER}"))
        db.commit()

        db.query(AuditLog).update({"model_name": "changed"})       # no rule, so this works
        db.commit()

        install_rules(db.connection())
        db.commit()

    with session_factory() as db:
        with pytest.raises(DBAPIError, match="can not be changed"):
            db.query(AuditLog).update({"model_name": "changed again"})
            db.commit()


# this is the limit of the rules: someone with administrator access can remove them. the signature is the second line
def test_someone_who_removes_the_rules_can_change_a_row_and_the_signature_shows_it(
    client: TestClient, session_factory: "sessionmaker[Session]"
) -> None:
    from compliance_backend.audit_log import AuditLog
    from compliance_backend.write_once import DELETE_TRIGGER, NO_UPDATE_TRIGGER

    event = {
        "event_id": "event-1",
        "timestamp": "2026-10-29T10:00:00Z",
        "system": {"model_name": "demo-model", "model_version": "1.0"},
        "data_controller_id": "demo-hospital",
        "clinical_session": {
            "input_data_hash": "sha256-abc",
            "inference_result": {"prediction": {"label": "tumor"}, "confidence": 0.9, "execution_time_ms": 1.5},
        },
    }
    client.post("/events", json=event)

    with session_factory() as db:
        db.execute(text(f"DROP TRIGGER {NO_UPDATE_TRIGGER}"))
        db.execute(text(f"DROP TRIGGER {DELETE_TRIGGER}"))
        db.query(AuditLog).update({"model_name": "tampered-model"})
        db.commit()

    assert client.get("/events/event-1/verify").json()["signature_valid"] is False
