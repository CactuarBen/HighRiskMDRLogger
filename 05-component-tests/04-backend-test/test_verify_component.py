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


# the signature covers every stored field: if any of them is changed after the event was stored, it must show
@pytest.mark.parametrize("field, new_value", [
    ("model_name", "another-model"),
    ("model_version", "9.9"),
    ("input_data_hash", "sha256-of-another-scan"),
    ("timestamp", datetime(2026, 10, 29, 10, 1)),
    ("event_id", "event-1-renamed"),
    ("prediction", {"label": "healthy"}),
    ("confidence", 0.1),
    ("execution_time_ms", 999.0),
    ("status", "failed"),
    ("error_message", "something that was not there"),
    ("preprocessing", [{"name": "Resize", "parameters": {}}]),
    ("data_controller_id", "someone-else"),
    ("retention_expires_at", datetime(2026, 11, 1)),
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


# a change inside the prediction is a change of the prediction, however deep it is
def test_a_change_deep_inside_the_prediction_is_detected(
    client: TestClient, session_factory: "sessionmaker[Session]"
) -> None:
    event = make_event()
    event["clinical_session"]["inference_result"]["prediction"] = {"scores": [0.1, 0.9], "nested": {"label": "tumor"}}
    client.post("/events", json=event)
    assert client.get("/events/event-1/verify").json()["signature_valid"] is True

    change_row(session_factory, "event-1", prediction={"scores": [0.1, 0.9], "nested": {"label": "healthy"}})

    assert client.get("/events/event-1/verify").json()["signature_valid"] is False


# every kind of event verifies when it is untouched: with and without confidence, a failed one, one with steps
@pytest.mark.parametrize("changes", [
    {"confidence": None},
    {"status": "failed", "error_message": "ValueError: boom", "prediction": {}, "confidence": None},
])
def test_untouched_events_of_every_kind_verify(client: TestClient, changes: dict[str, Any]) -> None:
    event = make_event()
    event["clinical_session"]["inference_result"].update(changes)
    event["clinical_session"]["preprocessing"] = [{"name": "Resize", "parameters": {"spatial_size": [96, 96]}}]
    client.post("/events", json=event)

    assert client.get("/events/event-1/verify").json()["signature_valid"] is True


def test_a_prediction_with_unusual_characters_and_numbers_verifies(client: TestClient) -> None:
    event = make_event()
    event["clinical_session"]["inference_result"]["prediction"] = {
        "label": "Tumör | “quoted”", "score": 0.1 + 0.2, "big": 10**15, "list": [1, 2.5, None, True],
    }
    client.post("/events", json=event)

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
    client.post("/events", json=make_event())
    foreign_signature = "0" * 64  # someone who does not know the key can only guess
    change_row(session_factory, "event-1", signature=foreign_signature)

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
def make_row(timestamp: datetime) -> Any:
    from compliance_backend.audit_log import AuditLog

    return AuditLog(
        event_id="event-1", timestamp=timestamp, model_name="demo-model", model_version="1.0",
        input_data_hash="sha256-abc", prediction={"label": "tumor"}, confidence=0.9, execution_time_ms=1.5,
        status="success", error_message=None, preprocessing=[], data_controller_id="demo-hospital",
        retention_expires_at=datetime(2027, 4, 27, 10, 0, tzinfo=UTC),
    )


def test_verify_accepts_the_timestamp_as_the_database_returns_it_without_a_timezone() -> None:
    from compliance_backend.signing import sign_event, verify_event_signature

    aware = datetime(2026, 10, 29, 10, 0, tzinfo=UTC)
    row = make_row(aware)
    row.signature = sign_event(row)

    assert verify_event_signature(row)
    assert verify_event_signature(make_row_like(row, timestamp=aware.replace(tzinfo=None)))
    assert not verify_event_signature(make_row_like(row, timestamp=aware + timedelta(seconds=1)))


def make_row_like(row: Any, **changes: Any) -> Any:
    copy = make_row(row.timestamp)
    copy.signature = row.signature
    for name, value in changes.items():
        setattr(copy, name, value)
    return copy


@pytest.mark.parametrize("signature", [None, "", "not-a-signature", "0" * 64])
def test_verify_rejects_a_missing_or_wrong_signature(signature: str | None) -> None:
    from compliance_backend.signing import verify_event_signature

    row = make_row(datetime(2026, 10, 29, 10, 0, tzinfo=UTC))
    row.signature = signature

    assert not verify_event_signature(row)


# the signature does not depend on the order of the keys inside the prediction, only on what they hold
def test_the_order_of_the_keys_in_the_prediction_does_not_matter() -> None:
    from compliance_backend.signing import sign_event

    moment = datetime(2026, 10, 29, 10, 0, tzinfo=UTC)
    first, second = make_row(moment), make_row(moment)
    first.prediction = {"a": 1, "b": 2}
    second.prediction = {"b": 2, "a": 1}

    assert sign_event(first) == sign_event(second)
