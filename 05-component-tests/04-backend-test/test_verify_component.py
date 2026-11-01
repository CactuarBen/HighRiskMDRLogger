from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

# the backend is imported inside the functions on purpose: importing it creates the database engine, and that has
# to happen after the conftest.py fixture moved to a temporary folder (otherwise audit.db is created in the repo root)


# an SDK event forwarded from the queue
def make_event(event_id: str = "event-1") -> dict[str, Any]:
    return {
        "event_id": event_id,
        "timestamp": "2026-10-29T10:00:00Z",
        "system": {"model_name": "demo-model", "model_version": "1.0"},
        "data_controller_id": "demo-hospital",
        "clinical_session": {
            "input_data_hash": "sha256-abc",
            "inference_result": {"prediction": {"label": "tumor"}, "confidence": 0.9, "execution_time_ms": 1.5},
        },
    }


# someone with administrator access to the database first removes the write-once rules, only then a row can be changed
def remove_write_once_rules(db: Session) -> None:
    from compliance_backend.write_once import DELETE_TRIGGER, NO_UPDATE_TRIGGER
    from sqlalchemy import text

    db.execute(text(f"DROP TRIGGER IF EXISTS {NO_UPDATE_TRIGGER}"))
    db.execute(text(f"DROP TRIGGER IF EXISTS {DELETE_TRIGGER}"))


# changes a stored row directly in the database, around the API, the way someone with access to the database could
def change_row(session_factory: "sessionmaker[Session]", row_id: str, /, **changes: Any) -> None:
    from compliance_backend.audit_log import AuditLog

    with session_factory() as db:
        remove_write_once_rules(db)
        db.query(AuditLog).filter(AuditLog.event_id == row_id).update(changes)
        db.commit()


def test_an_untouched_event_verifies(client: TestClient) -> None:
    client.post("/events", json=make_event())

    response = client.get("/events/event-1/verify")

    assert response.status_code == 200
    assert response.json() == {"event_id": "event-1", "signature_valid": True}


# the signature covers these five fields: if any of them is changed after the event was stored, it must show
@pytest.mark.parametrize("field, new_value", [
    ("model_name", "another-model"),
    ("model_version", "9.9"),
    ("input_data_hash", "sha256-of-another-scan"),
    ("timestamp", datetime(2026, 10, 29, 10, 1)),
    ("event_id", "event-1-renamed"),
])
def test_a_change_to_a_signed_field_is_detected(
    client: TestClient, session_factory: "sessionmaker[Session]", field: str, new_value: Any
) -> None:
    client.post("/events", json=make_event())
    change_row(session_factory, "event-1", **{field: new_value})
    event_id_now = new_value if field == "event_id" else "event-1"

    response = client.get(f"/events/{event_id_now}/verify")

    assert response.status_code == 200
    assert response.json()["signature_valid"] is False


# the limit of the signature, stated by a test so it can not be forgotten: it covers five fields, not the whole row.
# a changed prediction, confidence or execution time still verifies. if the signature is ever extended to cover
# them, this test has to change
@pytest.mark.parametrize("field, new_value", [
    ("prediction", {"label": "healthy"}),
    ("confidence", 0.1),
    ("execution_time_ms", 999.0),
])
def test_a_change_to_a_field_outside_the_signature_is_not_detected_yet(
    client: TestClient, session_factory: "sessionmaker[Session]", field: str, new_value: Any
) -> None:
    client.post("/events", json=make_event())
    change_row(session_factory, "event-1", **{field: new_value})

    assert client.get("/events/event-1/verify").json()["signature_valid"] is True


def test_an_event_without_a_signature_does_not_verify(
    client: TestClient, session_factory: "sessionmaker[Session]"
) -> None:
    client.post("/events", json=make_event())
    change_row(session_factory, "event-1", signature=None)

    assert client.get("/events/event-1/verify").json()["signature_valid"] is False


def test_a_signature_made_with_another_key_does_not_verify(
    client: TestClient, session_factory: "sessionmaker[Session]"
) -> None:
    from compliance_backend.signing import sign

    client.post("/events", json=make_event())
    foreign_signature = "0" * 64  # someone who does not know the key can only guess
    change_row(session_factory, "event-1", signature=foreign_signature)
    assert sign("a", datetime(2026, 1, 1, tzinfo=UTC), "m", "1", "h") != foreign_signature

    assert client.get("/events/event-1/verify").json()["signature_valid"] is False


def test_the_backend_does_not_verify_after_its_own_key_changed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.post("/events", json=make_event())
    monkeypatch.setenv("SIGNING_KEY", "some-other-key")

    assert client.get("/events/event-1/verify").json()["signature_valid"] is False


def test_an_unknown_event_is_404(client: TestClient) -> None:
    assert client.get("/events/does-not-exist/verify").status_code == 404


def test_the_answer_contains_nothing_but_the_id_and_the_result(client: TestClient) -> None:
    client.post("/events", json=make_event())

    assert set(client.get("/events/event-1/verify").json()) == {"event_id", "signature_valid"}


def test_posting_the_same_event_again_does_not_change_the_result(client: TestClient) -> None:
    client.post("/events", json=make_event())
    client.post("/events", json=make_event())

    assert client.get("/events/event-1/verify").json()["signature_valid"] is True


# the function behind the route
def test_verify_accepts_the_timestamp_as_the_database_returns_it_without_a_timezone() -> None:
    from compliance_backend.signing import sign, verify

    aware = datetime(2026, 10, 29, 10, 0, tzinfo=UTC)
    signature = sign("event-1", aware, "demo-model", "1.0", "sha256-abc")

    assert verify("event-1", aware, "demo-model", "1.0", "sha256-abc", signature)
    assert verify("event-1", aware.replace(tzinfo=None), "demo-model", "1.0", "sha256-abc", signature)
    assert not verify("event-1", aware + timedelta(seconds=1), "demo-model", "1.0", "sha256-abc", signature)


@pytest.mark.parametrize("signature", [None, "", "not-a-signature", "0" * 64])
def test_verify_rejects_a_missing_or_wrong_signature(signature: str | None) -> None:
    from compliance_backend.signing import verify

    moment = datetime(2026, 10, 29, 10, 0, tzinfo=UTC)
    assert not verify("event-1", moment, "demo-model", "1.0", "sha256-abc", signature)
