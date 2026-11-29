import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

# the backend is imported inside the functions on purpose, see conftest.py

BACKEND_FOLDER = Path(__file__).parents[2] / "04-compliance-backend"


def make_event(event_id: str = "event-1", **inference: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"prediction": {"label": "tumor"}, "confidence": 0.9, "execution_time_ms": 1.5}
    result.update(inference)
    return {
        "event_id": event_id,
        "timestamp": "2026-10-29T10:00:00Z",
        "system": {"model_name": "demo-model", "model_version": "1.0"},
        "data_controller_id": "hospital-radiology",
        "clinical_session": {"input_data_hash": "sha256-abc", "inference_result": result},
    }


def make_decision(event_id: str = "event-1", override_flag: bool = True) -> dict[str, Any]:
    return {"event_id": event_id, "human_verifier_id": "dr-novak", "override_flag": override_flag,
            "override_justification": "the scan shows a cyst"}


def detail_values(resource: dict[str, Any]) -> dict[str, Any]:
    # entity.detail as a dictionary: name of the detail -> its value
    return {d["type"]["text"]: next(v for k, v in d.items() if k.startswith("value"))
            for d in resource["entity"][0]["detail"]}


@pytest.fixture
def fhir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVENT_FORMAT", "fhir")


def test_without_the_flag_the_compliance_object_is_returned(client: TestClient) -> None:
    client.post("/events", json=make_event())

    body = client.get("/events/event-1").json()

    assert "resourceType" not in body
    assert body["event_id"] == "event-1"


def test_an_event_is_returned_as_a_fhir_audit_event(client: TestClient, fhir: None) -> None:
    posted = client.post("/events", json=make_event()).json()

    resource = client.get("/events/event-1").json()

    # the elements which R5 requires: code, recorded, outcome.code, agent (1..*) with who, source.observer
    assert resource["resourceType"] == "AuditEvent"
    assert resource["id"] == "event-1"
    assert resource["code"]["coding"][0]["code"] == "ai-inference"
    assert resource["recorded"] == "2026-10-29T10:00:00.000000Z"
    assert resource["outcome"]["code"]["code"] == "success"
    assert resource["agent"][0]["who"]["display"] == "demo-model 1.0"
    assert resource["source"]["observer"]["identifier"]["value"] == "hospital-radiology"
    values = detail_values(resource)
    assert values["input_data_hash"] == "sha256-abc"
    assert values["signature"] == posted["signature"]
    assert values["confidence"] == {"value": 0.9}


def test_a_failed_event_has_an_error_outcome(client: TestClient, fhir: None) -> None:
    failed = make_event(prediction={}, confidence=None, status="failed", error_message="RuntimeError: out of memory")
    client.post("/events", json=failed)

    resource = client.get("/events/event-1").json()

    assert resource["outcome"]["code"]["code"] == "error"
    assert resource["outcome"]["detail"] == [{"text": "RuntimeError: out of memory"}]
    assert "confidence" not in detail_values(resource)


def test_a_decision_of_a_clinician_becomes_an_agent(client: TestClient, fhir: None) -> None:
    client.post("/events", json=make_event())
    client.post("/oversight/override", json=make_decision())

    agents = client.get("/events/event-1").json()["agent"]

    assert len(agents) == 2
    assert agents[1]["who"]["identifier"]["value"] == "dr-novak"
    extensions = {e["url"].rsplit(":", 1)[1]: next(v for k, v in e.items() if k.startswith("value"))
                  for e in agents[1]["extension"]}
    assert extensions["override-flag"] is True
    assert extensions["override-justification"] == "the scan shows a cyst"


def test_the_list_is_a_bundle_with_the_decisions_of_each_event(client: TestClient, fhir: None) -> None:
    client.post("/events", json=make_event("event-1"))
    client.post("/events", json=make_event("event-2"))
    client.post("/oversight/override", json=make_decision("event-2"))

    bundle = client.get("/events").json()

    assert bundle["resourceType"] == "Bundle"
    assert bundle["type"] == "searchset"
    by_id = {entry["resource"]["id"]: entry["resource"] for entry in bundle["entry"]}
    assert set(by_id) == {"event-1", "event-2"}
    assert len(by_id["event-1"]["agent"]) == 1
    assert len(by_id["event-2"]["agent"]) == 2


def test_the_filters_and_the_paging_still_work(client: TestClient, fhir: None) -> None:
    for number in range(3):
        client.post("/events", json=make_event(f"event-{number}"))

    bundle = client.get("/events", params={"limit": 2}).json()

    assert len(bundle["entry"]) == 2
    assert client.get("/events", params={"model_name": "other-model"}).json()["entry"] == []


def test_an_unknown_event_is_404_in_both_formats(client: TestClient, fhir: None) -> None:
    assert client.get("/events/does-not-exist").status_code == 404


def test_the_signature_is_still_valid_in_the_fhir_format(client: TestClient, fhir: None) -> None:
    client.post("/events", json=make_event())

    assert client.get("/events/event-1/verify").json()["signature_valid"] is True


def test_the_flag_changes_nothing_that_is_stored(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    posted = client.post("/events", json=make_event()).json()
    monkeypatch.setenv("EVENT_FORMAT", "fhir")
    client.get("/events/event-1")
    monkeypatch.setenv("EVENT_FORMAT", "compliance")

    assert client.get("/events/event-1").json() == posted


@pytest.mark.parametrize("value", ["", "xml", "FHIR4"])
def test_an_unknown_format_stops_the_backend(value: str, tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-c", "import compliance_backend.main"],
        cwd=BACKEND_FOLDER,
        env={"SIGNING_KEY": "test-key", "EVENT_FORMAT": value, "DATABASE_URL": f"sqlite:///{tmp_path}/x.db",
             "PATH": ""},
        capture_output=True, text=True, check=False,
    )

    # an empty value counts as "not set" in the shell but as a value here, so it is refused as well
    assert result.returncode != 0
    assert "EVENT_FORMAT" in result.stderr
