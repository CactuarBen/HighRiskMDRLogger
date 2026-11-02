from typing import Any

import pytest
from fastapi.testclient import TestClient

# the backend is imported inside the functions on purpose, see conftest.py


def make_event(
    event_id: str,
    model_version: str = "1.0",
    confidence: float | None = 0.8,
    execution_time_ms: float = 10.0,
    timestamp: str = "2026-10-29T10:00:00Z",
    **result: Any,
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "timestamp": timestamp,
        "system": {"model_name": "demo-model", "model_version": model_version},
        "data_controller_id": "hospital-radiology",
        "clinical_session": {
            "input_data_hash": "sha256-abc",
            "inference_result": {
                "prediction": {"label": "tumor"}, "confidence": confidence,
                "execution_time_ms": execution_time_ms, **result,
            },
        },
    }


def decide(client: TestClient, event_id: str, override: bool, clinician: str = "dr-smith") -> None:
    assert client.post("/oversight/override", json={
        "event_id": event_id,
        "human_verifier_id": clinician,
        "override_flag": override,
        "override_justification": "reason" if override else None,
    }).status_code == 201


def stats(client: TestClient, **params: Any) -> list[dict[str, Any]]:
    response = client.get("/stats", params=params)
    assert response.status_code == 200
    return response.json()


def test_without_events_there_are_no_statistics(client: TestClient) -> None:
    assert stats(client) == []


# MDCG 2025-6 Q21: reconstruct the performance of the system from what was recorded
def test_the_numbers_of_one_model_version(client: TestClient) -> None:
    client.post("/events", json=make_event("e1", confidence=0.6, execution_time_ms=10))
    client.post("/events", json=make_event("e2", confidence=0.8, execution_time_ms=30))
    client.post("/events", json=make_event("e3", confidence=None, execution_time_ms=20,
                                           prediction={}, status="failed", error_message="boom"))

    (entry,) = stats(client)

    assert entry["model_name"] == "demo-model"
    assert entry["model_version"] == "1.0"
    assert entry["event_count"] == 3
    assert entry["failed_count"] == 1
    assert entry["average_confidence"] == pytest.approx(0.7)  # the failed event has no confidence, it is left out
    assert entry["average_execution_time_ms"] == pytest.approx(20)
    assert entry["max_execution_time_ms"] == 30


# the override statistics
def test_the_override_statistics_count_events_not_decisions(client: TestClient) -> None:
    for event_id in ("e1", "e2", "e3", "e4"):
        client.post("/events", json=make_event(event_id))
    decide(client, "e1", override=True)
    decide(client, "e1", override=True, clinician="dr-jones")   # a second decision about the same event
    decide(client, "e2", override=False)
    decide(client, "e3", override=False)
    decide(client, "e3", override=True)                         # accepted first, overridden after a second look

    (entry,) = stats(client)

    assert entry["event_count"] == 4
    assert entry["decided_count"] == 3
    assert entry["overridden_count"] == 2
    assert entry["override_rate"] == pytest.approx(2 / 3)


def test_the_override_rate_is_none_before_anything_was_decided(client: TestClient) -> None:
    client.post("/events", json=make_event("e1"))

    (entry,) = stats(client)

    assert entry["decided_count"] == 0
    assert entry["overridden_count"] == 0
    assert entry["override_rate"] is None


# one entry per version, so that the versions can be compared
def test_every_model_version_has_its_own_entry(client: TestClient) -> None:
    client.post("/events", json=make_event("e1", model_version="2.0"))
    client.post("/events", json=make_event("e2", model_version="1.0"))
    client.post("/events", json=make_event("e3", model_version="1.0"))
    decide(client, "e1", override=True)

    entries = stats(client)

    assert [(e["model_version"], e["event_count"], e["overridden_count"]) for e in entries] == [
        ("1.0", 2, 0), ("2.0", 1, 1)]


def test_the_filters_narrow_the_statistics(client: TestClient) -> None:
    client.post("/events", json=make_event("e1", model_version="1.0", timestamp="2026-10-01T10:00:00Z"))
    client.post("/events", json=make_event("e2", model_version="1.0", timestamp="2026-10-15T10:00:00Z"))
    client.post("/events", json=make_event("e3", model_version="2.0", timestamp="2026-10-20T10:00:00Z"))

    assert [e["event_count"] for e in stats(client, model_version="1.0")] == [2]
    assert [e["event_count"] for e in stats(client, model_name="other-model")] == []
    (first_half,) = stats(client, to_time="2026-10-10T00:00:00Z")
    assert first_half["event_count"] == 1
    assert [e["event_count"] for e in stats(client, from_time="2026-10-10T00:00:00Z")] == [1, 1]


# the same period split in two gives the whole period, which is how the performance over time is reconstructed
def test_consecutive_periods_add_up_to_the_whole(client: TestClient) -> None:
    for number in range(1, 7):
        client.post("/events", json=make_event(f"e{number}", timestamp=f"2026-10-0{number}T10:00:00Z"))

    early = stats(client, to_time="2026-10-04T00:00:00Z")[0]["event_count"]
    late = stats(client, from_time="2026-10-04T00:00:00Z")[0]["event_count"]

    assert early + late == stats(client)[0]["event_count"] == 6


def test_a_period_that_ends_before_it_starts_is_refused(client: TestClient) -> None:
    response = client.get("/stats", params={"from_time": "2026-10-10T00:00:00Z", "to_time": "2026-10-01T00:00:00Z"})

    assert response.status_code == 422
