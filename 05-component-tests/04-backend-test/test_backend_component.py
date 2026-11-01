from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

if TYPE_CHECKING:
    from compliance_backend.audit_log import AuditLog


def recompute_signature(row: "AuditLog") -> str:
    from compliance_backend.signing import sign
    timestamp = row.timestamp.replace(tzinfo=UTC)
    return sign(row.event_id, timestamp, row.model_name, row.model_version, row.input_data_hash)


# an SDK event forwarded from the queue
def make_event(
    event_id: str = "event-1", timestamp: str = "2026-10-29T10:00:00Z", confidence: float | None = 0.9
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "timestamp": timestamp,
        "system": {"model_name": "demo-model", "model_version": "1.0"},
        "data_controller_id": "demo-hospital",
        "clinical_session": {
            "input_data_hash": "sha256-abc",
            "inference_result": {
                "prediction": {"label": "tumor"},
                "confidence": confidence,
                "execution_time_ms": 1.5,
            },
        },
    }


def test_post_stores_the_event_and_signs_it(client: TestClient) -> None:
    response = client.post("/events", json=make_event())

    assert response.status_code == 201
    body = response.json()
    assert body["event_id"] == "event-1"
    assert body["model_name"] == "demo-model"
    assert body["input_data_hash"] == "sha256-abc"
    assert body["prediction"] == {"label": "tumor"}
    assert len(body["signature"]) == 64
    int(body["signature"], 16)

# acceptance by missing optional attribute test
def test_post_without_confidence_is_accepted(client: TestClient) -> None:
    response = client.post("/events", json=make_event(confidence=None))

    assert response.status_code == 201
    assert response.json()["confidence"] is None

# rejection by missing required attribute test
def test_post_with_a_missing_required_field_is_rejected(client: TestClient) -> None:
    event = make_event()
    del event["clinical_session"]["input_data_hash"]

    response = client.post("/events", json=event)

    assert response.status_code == 422
    assert client.get("/events").json() == []

# indempotency test
def test_posting_the_same_event_twice_stores_it_once(client: TestClient) -> None:
    first = client.post("/events", json=make_event())
    second = client.post("/events", json=make_event())

    assert second.status_code == 201
    assert second.json()["signature"] == first.json()["signature"]
    assert len(client.get("/events").json()) == 1

# simulate audit pulling existing data by exsiting eventId
def test_get_returns_a_stored_event(client: TestClient) -> None:
    posted = client.post("/events", json=make_event()).json()

    response = client.get("/events/event-1")

    assert response.status_code == 200
    assert response.json() == posted

# simulate audit pulling non-existing data by non-existing eventId
def test_get_unknown_event_is_404(client: TestClient) -> None:
    assert client.get("/events/does-not-exist").status_code == 404

# simulate audit pulling all events, when none exist yet
def test_list_is_empty_at_first(client: TestClient) -> None:
    assert client.get("/events").json() == []

# simulate audit pulling all events, when a few exist already
def test_list_shows_newest_first(client: TestClient) -> None:
    client.post("/events", json=make_event("event-2", "2026-10-29T11:00:00Z"))
    client.post("/events", json=make_event("event-3", "2026-10-29T12:00:00Z"))
    client.post("/events", json=make_event("event-1", "2026-10-29T10:00:00Z"))

    ids = [event["event_id"] for event in client.get("/events").json()]

    assert ids == ["event-3", "event-2", "event-1"]


# prove the signature survives a trip through the database
def test_stored_row_still_matches_its_signature(client: TestClient, session_factory: "sessionmaker[Session]") -> None:
    from compliance_backend.audit_log import AuditLog

    client.post("/events", json=make_event())

    with session_factory() as db:
        row = db.get(AuditLog, "event-1")
        assert row is not None
        assert row.signature == recompute_signature(row)


def test_signature_depends_on_the_secret_key(
    client: TestClient, session_factory: "sessionmaker[Session]", monkeypatch: pytest.MonkeyPatch
) -> None:
    from compliance_backend.audit_log import AuditLog

    client.post("/events", json=make_event())
    monkeypatch.setenv("SIGNING_KEY", "some-other-key")

    with session_factory() as db:
        row = db.get(AuditLog, "event-1")
        assert row is not None
        assert row.signature != recompute_signature(row)


# retention: the backend stamps the moment after which the purge may delete the event
# (the thesis default is 180 days, the six months the AI Act asks for as a minimum)
def stored_expiry(client: TestClient, event_id: str = "event-1") -> datetime:
    return datetime.fromisoformat(client.get(f"/events/{event_id}").json()["retention_expires_at"])


def seconds_between(first: datetime, second: datetime) -> float:
    return abs((first - second).total_seconds())


def test_an_event_is_kept_for_180_days_by_default(client: TestClient) -> None:
    client.post("/events", json=make_event())

    expected = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=180)
    assert seconds_between(stored_expiry(client), expected) < 60


def test_the_retention_period_can_be_changed_with_an_environment_variable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RETENTION_DAYS", "365")  # longer than the minimum, as national law can ask for
    client.post("/events", json=make_event())

    expected = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=365)
    assert seconds_between(stored_expiry(client), expected) < 60


# the timestamp of the event comes from the clock of the device, which can be wrong
def test_retention_is_counted_from_the_moment_of_receipt_not_from_the_event_timestamp(client: TestClient) -> None:
    client.post("/events", json=make_event(timestamp="2020-01-01T00:00:00Z"))

    expected = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=180)
    assert seconds_between(stored_expiry(client), expected) < 60


# paging of GET /events, the list is newest first
def post_events(client: TestClient, count: int) -> None:
    for number in range(count):
        client.post("/events", json=make_event(f"event-{number:03d}", f"2026-10-29T10:{number % 60:02d}:00Z"))


def test_list_returns_one_page_at_a_time(client: TestClient) -> None:
    client.post("/events", json=make_event("event-1", "2026-10-29T10:00:00Z"))
    client.post("/events", json=make_event("event-2", "2026-10-29T11:00:00Z"))
    client.post("/events", json=make_event("event-3", "2026-10-29T12:00:00Z"))
    client.post("/events", json=make_event("event-4", "2026-10-29T13:00:00Z"))
    client.post("/events", json=make_event("event-5", "2026-10-29T14:00:00Z"))

    first_page = [event["event_id"] for event in client.get("/events?limit=2").json()]
    second_page = [event["event_id"] for event in client.get("/events?limit=2&offset=2").json()]
    last_page = [event["event_id"] for event in client.get("/events?limit=2&offset=4").json()]

    assert first_page == ["event-5", "event-4"]
    assert second_page == ["event-3", "event-2"]
    assert last_page == ["event-1"]
    assert client.get("/events?limit=2&offset=10").json() == []


def test_list_returns_at_most_100_events_unless_asked_for_more(client: TestClient) -> None:
    post_events(client, 105)

    assert len(client.get("/events").json()) == 100
    assert len(client.get("/events?limit=105").json()) == 105


def test_list_refuses_a_page_size_that_is_too_big_or_makes_no_sense(client: TestClient) -> None:
    assert client.get("/events?limit=0").status_code == 422
    assert client.get("/events?limit=1001").status_code == 422
    assert client.get("/events?offset=-1").status_code == 422


# a model output is not only text: a label next to a probability, a list of scores, a nested dictionary ...
MIXED_PREDICTION: dict[str, Any] = {
    "label": "tumor",
    "probability": 0.93,
    "scores": [0.07, 0.93],
    "region": {"x": 120, "y": 48},
    "reviewed": False,
    "note": None,
}


def test_a_prediction_with_numbers_lists_and_nested_values_is_stored_and_returned_unchanged(
    client: TestClient,
) -> None:
    event = make_event()
    event["clinical_session"]["inference_result"]["prediction"] = MIXED_PREDICTION

    response = client.post("/events", json=event)

    assert response.status_code == 201
    assert response.json()["prediction"] == MIXED_PREDICTION
    assert client.get("/events/event-1").json()["prediction"] == MIXED_PREDICTION
    assert client.get("/events").json()[0]["prediction"] == MIXED_PREDICTION
