from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

# the backend is imported inside the functions on purpose: importing it creates the database engine, and that has
# to happen after the conftest.py fixture moved to a temporary folder (otherwise audit.db is created in the repo root)


# an SDK event forwarded from the queue
def make_event(event_id: str = "event-1", **changes: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "event_id": event_id,
        "timestamp": "2026-10-29T10:00:00Z",
        "system": {"model_name": "demo-model", "model_version": "1.0"},
        "data_controller_id": "hospital-radiology",
        "clinical_session": {
            "input_data_hash": "sha256-abc",
            "inference_result": {"prediction": {"label": "tumor"}, "confidence": 0.9, "execution_time_ms": 1.5},
        },
    }
    return {**event, **changes}


# the data controller has to come back out of every route that returns an event
def test_the_data_controller_is_stored_and_returned_by_every_route(client: TestClient) -> None:
    posted = client.post("/events", json=make_event())

    assert posted.status_code == 201
    assert posted.json()["data_controller_id"] == "hospital-radiology"
    assert client.get("/events/event-1").json()["data_controller_id"] == "hospital-radiology"
    assert client.get("/events").json()[0]["data_controller_id"] == "hospital-radiology"


def test_the_data_controller_is_in_the_database_row(
    client: TestClient, session_factory: "sessionmaker[Session]"
) -> None:
    from compliance_backend.audit_log import AuditLog

    client.post("/events", json=make_event())

    with session_factory() as db:
        row = db.get(AuditLog, "event-1")
        assert row is not None
        assert row.data_controller_id == "hospital-radiology"


# an event that does not say who is responsible for the data is refused, and nothing is stored
def test_an_event_without_a_data_controller_is_refused(client: TestClient) -> None:
    event = make_event()
    del event["data_controller_id"]

    response = client.post("/events", json=event)

    assert response.status_code == 422
    assert client.get("/events").json() == []


@pytest.mark.parametrize("value", ["", " ", "   ", None, 123])
def test_an_empty_or_unusable_data_controller_is_refused(client: TestClient, value: Any) -> None:
    response = client.post("/events", json=make_event(data_controller_id=value))

    assert response.status_code == 422
    assert client.get("/events").json() == []


# a replay of an event that is already stored returns the stored one: the first data controller stays
def test_a_replayed_event_keeps_its_first_data_controller(client: TestClient) -> None:
    client.post("/events", json=make_event())

    replay = client.post("/events", json=make_event(data_controller_id="someone-else"))

    assert replay.json()["data_controller_id"] == "hospital-radiology"


def test_an_event_with_a_data_controller_still_verifies(client: TestClient) -> None:
    client.post("/events", json=make_event())

    assert client.get("/events/event-1/verify").json()["signature_valid"] is True


# the limit, stated by a test so it can not be forgotten: the signature covers five fields and the data controller
def remove_write_once_rules(db: Session) -> None:
    from compliance_backend.write_once import DELETE_TRIGGER, NO_UPDATE_TRIGGER
    from sqlalchemy import text

    db.execute(text(f"DROP TRIGGER IF EXISTS {NO_UPDATE_TRIGGER}"))
    db.execute(text(f"DROP TRIGGER IF EXISTS {DELETE_TRIGGER}"))


# this test has to change
def test_a_change_to_the_data_controller_is_not_detected_yet(
    client: TestClient, session_factory: "sessionmaker[Session]"
) -> None:
    from compliance_backend.audit_log import AuditLog

    client.post("/events", json=make_event())
    with session_factory() as db:
        remove_write_once_rules(db)
        db.query(AuditLog).filter(AuditLog.event_id == "event-1").update({"data_controller_id": "someone-else"})
        db.commit()

    assert client.get("/events/event-1/verify").json()["signature_valid"] is True
