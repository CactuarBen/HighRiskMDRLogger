from typing import Any

import pytest
from fastapi.testclient import TestClient

# the backend is imported inside the functions on purpose, see conftest.py


def make_event(
    event_id: str, model_name: str = "demo-model", timestamp: str = "2026-10-29T10:00:00Z"
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "timestamp": timestamp,
        "system": {"model_name": model_name, "model_version": "1.0"},
        "data_controller_id": "hospital-radiology",
        "clinical_session": {
            "input_data_hash": "sha256-abc",
            "inference_result": {"prediction": {"label": "tumor"}, "confidence": 0.9, "execution_time_ms": 1.5},
        },
    }


def decide(client: TestClient, event_id: str, clinician: str, override: bool = True) -> None:
    response = client.post("/oversight/override", json={
        "event_id": event_id,
        "human_verifier_id": clinician,
        "override_flag": override,
        "override_justification": "reason" if override else None,
    })
    assert response.status_code == 201


def ids(client: TestClient, **params: Any) -> list[str]:
    response = client.get("/events", params=params)
    assert response.status_code == 200
    return [event["event_id"] for event in response.json()]


# AI Act Article 72: the events can be queried by clinician too
@pytest.fixture
def decided_events(client: TestClient) -> None:
    for number, model in ((1, "model-a"), (2, "model-a"), (3, "model-b"), (4, "model-a")):
        client.post("/events", json=make_event(f"event-{number}", model, f"2026-10-2{number}T10:00:00Z"))
    decide(client, "event-1", "dr-smith")
    decide(client, "event-2", "dr-smith", override=False)
    decide(client, "event-2", "dr-jones")
    decide(client, "event-3", "dr-jones")


# every test works with the same decided events
pytestmark = pytest.mark.usefixtures("decided_events")


def test_the_events_of_one_clinician_are_returned(client: TestClient) -> None:
    assert ids(client, human_verifier_id="dr-smith") == ["event-2", "event-1"]
    assert ids(client, human_verifier_id="dr-jones") == ["event-3", "event-2"]


# accepting a recommendation is a decision as well as overriding it
def test_accepted_and_overridden_events_are_both_found(client: TestClient) -> None:
    assert "event-2" in ids(client, human_verifier_id="dr-smith")  # accepted by dr-smith


# an event that two clinicians looked at shows up for each of them, and once only
def test_an_event_with_several_decisions_is_listed_once(client: TestClient) -> None:
    decide(client, "event-1", "dr-smith", override=False)  # a second decision of the same clinician

    assert ids(client, human_verifier_id="dr-smith").count("event-1") == 1


def test_an_event_without_a_decision_is_not_found_by_any_clinician(client: TestClient) -> None:
    assert "event-4" not in ids(client, human_verifier_id="dr-smith")
    assert "event-4" not in ids(client, human_verifier_id="dr-jones")


def test_an_unknown_clinician_finds_nothing(client: TestClient) -> None:
    assert ids(client, human_verifier_id="nobody") == []


def test_the_filter_combines_with_the_other_filters(client: TestClient) -> None:
    assert ids(client, human_verifier_id="dr-jones", model_name="model-b") == ["event-3"]
    assert ids(client, human_verifier_id="dr-smith", model_name="model-b") == []
    assert ids(client, human_verifier_id="dr-smith", from_time="2026-10-22T00:00:00Z") == ["event-2"]


def test_the_filter_is_applied_before_the_page_is_cut(client: TestClient) -> None:
    assert ids(client, human_verifier_id="dr-smith", limit=1) == ["event-2"]
    assert ids(client, human_verifier_id="dr-smith", limit=1, offset=1) == ["event-1"]


def test_without_the_filter_all_events_are_listed(client: TestClient) -> None:
    assert len(ids(client)) == 4
