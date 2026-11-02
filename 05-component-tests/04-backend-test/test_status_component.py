from typing import Any

from fastapi.testclient import TestClient

# the backend is imported inside the functions on purpose, see conftest.py


def make_event(event_id: str = "event-1", **result: Any) -> dict[str, Any]:
    inference_result = {"prediction": {"label": "tumor"}, "confidence": 0.9, "execution_time_ms": 1.5, **result}
    return {
        "event_id": event_id,
        "timestamp": "2026-10-29T10:00:00Z",
        "system": {"model_name": "demo-model", "model_version": "1.0"},
        "data_controller_id": "hospital-radiology",
        "clinical_session": {"input_data_hash": "sha256-abc", "inference_result": inference_result},
    }


# an event from an older SDK has no status, it is a successful one
def test_an_event_without_a_status_is_a_successful_one(client: TestClient) -> None:
    response = client.post("/events", json=make_event())

    assert response.status_code == 201
    assert response.json()["status"] == "success"
    assert response.json()["error_message"] is None


def test_a_failed_event_is_stored_and_returned_by_every_route(client: TestClient) -> None:
    failed = make_event(prediction={}, confidence=None, status="failed", error_message="ValueError: model crashed")

    assert client.post("/events", json=failed).status_code == 201

    for stored in (client.get("/events/event-1").json(), client.get("/events").json()[0]):
        assert stored["status"] == "failed"
        assert stored["error_message"] == "ValueError: model crashed"
        assert stored["prediction"] == {}
        assert stored["confidence"] is None


def test_a_failed_event_can_be_verified(client: TestClient) -> None:
    client.post("/events", json=make_event(prediction={}, confidence=None, status="failed", error_message="boom"))

    assert client.get("/events/event-1/verify").json()["signature_valid"] is True


def test_an_unknown_status_is_refused(client: TestClient) -> None:
    response = client.post("/events", json=make_event(status="maybe"))

    assert response.status_code == 422
    assert client.get("/events").json() == []
