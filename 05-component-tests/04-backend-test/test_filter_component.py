from typing import Any

from fastapi.testclient import TestClient


# three events of two models, one without a confidence
# the times are one hour apart so a time range can pick out single events
def make_event(
    event_id: str, timestamp: str, model_name: str = "demo-model", model_version: str = "1.0",
    confidence: float | None = 0.9,
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "timestamp": timestamp,
        "system": {"model_name": model_name, "model_version": model_version},
        "data_controller_id": "demo-hospital",
        "clinical_session": {
            "input_data_hash": "sha256-abc",
            "inference_result": {"prediction": {"label": "tumor"}, "confidence": confidence, "execution_time_ms": 1.5},
        },
    }


def store_events(client: TestClient) -> None:
    client.post("/events", json=make_event("a", "2026-10-29T10:00:00Z", "model-x", "1.0", 0.95))
    client.post("/events", json=make_event("b", "2026-10-29T11:00:00Z", "model-x", "2.0", 0.40))
    client.post("/events", json=make_event("c", "2026-10-29T12:00:00Z", "model-y", "1.0", None))


def ids(client: TestClient, **params: Any) -> list[str]:
    response = client.get("/events", params=params)
    assert response.status_code == 200
    return [event["event_id"] for event in response.json()]


def test_without_a_filter_every_event_is_listed_newest_first(client: TestClient) -> None:
    store_events(client)

    assert ids(client) == ["c", "b", "a"]


def test_filter_by_model_name(client: TestClient) -> None:
    store_events(client)

    assert ids(client, model_name="model-x") == ["b", "a"]
    assert ids(client, model_name="model-y") == ["c"]
    assert ids(client, model_name="no-such-model") == []


def test_filter_by_model_version(client: TestClient) -> None:
    store_events(client)

    assert ids(client, model_version="1.0") == ["c", "a"]
    assert ids(client, model_name="model-x", model_version="2.0") == ["b"]


def test_filter_by_time_includes_from_time_and_excludes_to_time(client: TestClient) -> None:
    store_events(client)

    assert ids(client, from_time="2026-10-29T11:00:00Z") == ["c", "b"]
    assert ids(client, to_time="2026-10-29T11:00:00Z") == ["a"]
    assert ids(client, from_time="2026-10-29T10:00:00Z", to_time="2026-10-29T12:00:00Z") == ["b", "a"]


def test_two_neighbouring_time_ranges_do_not_show_the_same_event_twice(client: TestClient) -> None:
    store_events(client)

    first = ids(client, to_time="2026-10-29T11:00:00Z")
    second = ids(client, from_time="2026-10-29T11:00:00Z")

    assert sorted(first + second) == ["a", "b", "c"]


def test_a_time_with_another_timezone_is_changed_to_utc(client: TestClient) -> None:
    store_events(client)

    # 13:00 in UTC+02:00 is 11:00 in UTC
    assert ids(client, from_time="2026-10-29T13:00:00+02:00", to_time="2026-10-29T14:00:00+02:00") == ["b"]


def test_a_time_without_a_timezone_is_taken_as_utc(client: TestClient) -> None:
    store_events(client)

    assert ids(client, from_time="2026-10-29T11:00:00", to_time="2026-10-29T12:00:00") == ["b"]


def test_filter_by_confidence_range(client: TestClient) -> None:
    store_events(client)

    assert ids(client, min_confidence=0.5) == ["a"]
    assert ids(client, max_confidence=0.5) == ["b"]
    assert ids(client, min_confidence=0.4, max_confidence=0.95) == ["b", "a"]


def test_an_event_without_a_confidence_is_not_found_by_a_confidence_filter(client: TestClient) -> None:
    store_events(client)

    assert "c" not in ids(client, min_confidence=0.0)
    assert "c" not in ids(client, max_confidence=1.0)
    assert "c" in ids(client)


def test_filters_can_be_combined(client: TestClient) -> None:
    store_events(client)

    assert ids(client, model_name="model-x", min_confidence=0.5, from_time="2026-10-29T09:00:00Z") == ["a"]
    assert ids(client, model_name="model-y", min_confidence=0.5) == []


def test_the_page_is_cut_out_of_the_filtered_events(client: TestClient) -> None:
    store_events(client)

    assert ids(client, model_name="model-x", limit=1) == ["b"]
    assert ids(client, model_name="model-x", limit=1, offset=1) == ["a"]
    assert ids(client, model_name="model-x", limit=1, offset=2) == []


def test_a_time_range_that_ends_before_it_starts_is_refused(client: TestClient) -> None:
    store_events(client)

    for params in (
        {"from_time": "2026-10-29T12:00:00Z", "to_time": "2026-10-29T10:00:00Z"},
        {"from_time": "2026-10-29T10:00:00Z", "to_time": "2026-10-29T10:00:00Z"},
    ):
        assert client.get("/events", params=params).status_code == 422


def test_a_confidence_range_that_ends_before_it_starts_is_refused(client: TestClient) -> None:
    store_events(client)

    assert client.get("/events", params={"min_confidence": 0.9, "max_confidence": 0.1}).status_code == 422


def test_values_that_are_not_a_time_or_a_number_are_refused(client: TestClient) -> None:
    assert client.get("/events", params={"from_time": "yesterday"}).status_code == 422
    assert client.get("/events", params={"min_confidence": "high"}).status_code == 422
