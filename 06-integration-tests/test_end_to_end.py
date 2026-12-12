import hashlib
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from compliance_adapter.adapter import ComplianceAdapter
from compliance_forwarder.forwarder import Forwarder
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

if TYPE_CHECKING:
    from compliance_backend.audit_log import AuditLog


# the queue is a folder of numbered segments, sorting the names puts them in the order they were written
def read_queue(queue_dir: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for segment in sorted(queue_dir.glob("*.jsonl*")):
        events += [json.loads(line) for line in segment.read_text(encoding="utf-8").splitlines()]
    return events


# runs the adapter once per scan, the way an application would
def log_predictions(queue_dir: Path, scans: list[bytes]) -> None:
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")
    for scan in scans:
        adapter.start(scan)
        adapter.finish({"label": "healthy"}, 0.9)


def test_events_travel_from_adapter_to_backend(
    tmp_path: Path, client: TestClient, forward: Callable[[Path], list[int]]
) -> None:
    queue_dir = tmp_path / "queue"
    log_predictions(queue_dir, [b"scan 1", b"scan 2", b"scan 3"])

    codes = forward(queue_dir)

    assert codes == [201, 201, 201]
    for sent in read_queue(queue_dir):
        stored = client.get(f"/events/{sent['event_id']}").json()
        assert stored["model_name"] == sent["system"]["model_name"]
        assert stored["input_data_hash"] == sent["clinical_session"]["input_data_hash"]
        assert stored["prediction"] == sent["clinical_session"]["inference_result"]["prediction"]
        assert len(stored["signature"]) == 64


def test_delivering_the_queue_twice_stores_each_event_once(
    tmp_path: Path, client: TestClient, forward: Callable[[Path], list[int]]
) -> None:
    queue_dir = tmp_path / "queue"
    log_predictions(queue_dir, [b"scan 1", b"scan 2", b"scan 3"])

    forward(queue_dir)
    forward(queue_dir)

    assert len(client.get("/events").json()) == 3


def test_a_failed_prediction_is_stored_as_a_failed_event(
    tmp_path: Path, client: TestClient, forward: Callable[[Path], list[int]]
) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    for scan in (b"scan 1", b"bad scan", b"scan 3"):
        adapter.start(scan)
        try:
            if scan == b"bad scan":
                raise ValueError("model crashed")
            adapter.finish({"label": "healthy"}, 0.9)
        except ValueError as error:
            adapter.error(error)

    codes = forward(queue_dir)

    assert codes == [201, 201, 201]
    events = client.get("/events").json()
    assert sorted(e["status"] for e in events) == ["failed", "success", "success"]
    failed = next(e for e in events if e["status"] == "failed")
    assert failed["error_message"] == "ValueError: model crashed"
    assert failed["prediction"] == {}
    assert failed["confidence"] is None
    assert client.get(f"/events/{failed['event_id']}/verify").json()["signature_valid"] is True


# the claim of the whole project: a changed record no longer matches its signature
def test_a_tampered_row_no_longer_matches_its_signature(
    tmp_path: Path,
    forward: Callable[[Path], list[int]],
    session_factory: "sessionmaker[Session]",
    recompute_signature: Callable[["AuditLog"], str],
) -> None:
    from compliance_backend.audit_log import AuditLog

    queue_dir = tmp_path / "queue"
    log_predictions(queue_dir, [b"scan 1"])
    forward(queue_dir)
    event_id = read_queue(queue_dir)[0]["event_id"]

    with session_factory() as db:
        row = db.get(AuditLog, event_id)
        assert row is not None
        assert row.signature == recompute_signature(row)  # untouched, signature matches
        remove_write_once_rules(db)
        row.model_name = "tampered-model"
        db.commit()

    with session_factory() as db:
        row = db.get(AuditLog, event_id)
        assert row is not None
        assert row.signature != recompute_signature(row)  # changed, signature no longer matches!


# below are tests with real forwarder delivering the events, over real http to a running backend

def stored_events(backend_url: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = httpx.get(f"{backend_url}/events").json()
    return events


def test_the_forwarder_delivers_what_the_adapter_logged(
    tmp_path: Path, live_backend: str, make_forwarder: Callable[[Path, str], Forwarder]
) -> None:
    queue_dir = tmp_path / "queue"
    log_predictions(queue_dir, [b"scan 1", b"scan 2", b"scan 3"])

    sent = make_forwarder(queue_dir, live_backend).run_once()

    assert sent == 3
    stored = stored_events(live_backend)
    assert {event["event_id"] for event in stored} == {event["event_id"] for event in read_queue(queue_dir)}
    assert all(len(event["signature"]) == 64 for event in stored)


def test_events_wait_in_the_queue_while_the_backend_is_down(
    tmp_path: Path, live_backend: str, make_forwarder: Callable[[Path, str], Forwarder]
) -> None:
    queue_dir = tmp_path / "queue"
    log_predictions(queue_dir, [b"scan 1", b"scan 2"])

    down = make_forwarder(queue_dir, "http://127.0.0.1:1")  # nothing listens on port 1
    assert down.run_once() == 0
    assert down.failures == 1
    assert stored_events(live_backend) == []

    up = make_forwarder(queue_dir, live_backend)
    assert up.run_once() == 2
    assert len(stored_events(live_backend)) == 2


def test_a_bad_line_is_dead_lettered_and_later_events_still_arrive(
    tmp_path: Path, live_backend: str, make_forwarder: Callable[[Path, str], Forwarder]
) -> None:
    queue_dir = tmp_path / "queue"
    log_predictions(queue_dir, [b"scan 1"])
    open_file = next(queue_dir.glob("queue_*.jsonl.open"))  # the file of the first run, nothing sealed it yet
    with open_file.open("a") as file:
        file.write(json.dumps({"event_id": "broken"}) + "\n")  # the backend answers 422
    log_predictions(queue_dir, [b"scan 2"])

    sent = make_forwarder(queue_dir, live_backend).run_once()

    assert sent == 2
    assert len(stored_events(live_backend)) == 2
    dead_letters = (tmp_path / "forwarder_state" / "dead_letter.jsonl").read_text().splitlines()
    assert len(dead_letters) == 1
    assert "broken" in dead_letters[0]


def test_a_restarted_forwarder_sends_only_the_new_events(
    tmp_path: Path, live_backend: str, make_forwarder: Callable[[Path, str], Forwarder]
) -> None:
    queue_dir = tmp_path / "queue"
    log_predictions(queue_dir, [b"scan 1", b"scan 2"])
    assert make_forwarder(queue_dir, live_backend).run_once() == 2

    log_predictions(queue_dir, [b"scan 3"])
    restarted = make_forwarder(queue_dir, live_backend)

    assert restarted.run_once() == 1
    assert len(stored_events(live_backend)) == 3


def test_the_event_id_kept_by_the_application_finds_the_patients_event(
    tmp_path: Path, live_backend: str, make_forwarder: Callable[[Path, str], Forwarder]
) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")
    scans = {"patient-7": b"scan of patient 7", "patient-8": b"scan of patient 8"}
    event_ids: dict[str, str] = {}  # what the application stores in its own patient records

    for patient, scan in scans.items():
        adapter.start(scan)
        event_ids[patient] = adapter.finish({"label": "healthy"}, 0.9)
    make_forwarder(queue_dir, live_backend).run_once()

    response = httpx.get(f"{live_backend}/events/{event_ids['patient-7']}")

    assert response.status_code == 200
    expected_hash = "sha256-" + hashlib.sha256(scans["patient-7"]).hexdigest()
    assert response.json()["input_data_hash"] == expected_hash  # patient 7's scan, not patient 8's


# every run of the application writes its own file of the queue and seals it when the run ends.
# once the backend has everything in a sealed file the forwarder deletes it
def run_application(queue_dir: Path, scans: list[bytes]) -> list[str]:
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")
    event_ids: list[str] = []
    for scan in scans:
        adapter.start(scan)
        event_ids.append(adapter.finish({"label": "healthy"}, 0.9))
    adapter.logger.close()  # the run ends
    return event_ids


def test_delivered_files_are_deleted_so_the_queue_does_not_grow(
    tmp_path: Path, live_backend: str, make_forwarder: Callable[[Path, str], Forwarder]
) -> None:
    queue_dir = tmp_path / "queue"
    for number in range(5):  # five runs of the application
        run_application(queue_dir, [b"scan %d" % number])
    assert len(list(queue_dir.iterdir())) == 5

    sent = make_forwarder(queue_dir, live_backend).run_once()

    assert sent == 5
    assert len(stored_events(live_backend)) == 5
    assert not list(queue_dir.iterdir())  # everything was delivered, nothing is left on the disk


# the events must arrive in the order they were logged, also when they are spread over several runs
def test_events_of_several_runs_arrive_in_the_order_they_were_logged(
    tmp_path: Path, live_backend: str, make_forwarder: Callable[[Path, str], Forwarder]
) -> None:
    queue_dir = tmp_path / "queue"
    logged_ids = run_application(queue_dir, [b"scan 1", b"scan 2", b"scan 3"])
    logged_ids += run_application(queue_dir, [b"scan 4", b"scan 5", b"scan 6"])
    logged_ids += run_application(queue_dir, [b"scan 7", b"scan 8"])

    make_forwarder(queue_dir, live_backend).run_once()

    stored = stored_events(live_backend)
    stored_in_arrival_order = sorted(stored, key=lambda event: event["timestamp"])
    assert [event["event_id"] for event in stored_in_arrival_order] == logged_ids


# the bug that was found while redesigning: the application is started again after the forwarder delivered and
# deleted everything, and the events of the new run were deleted without ever being sent
def test_a_restart_of_the_application_after_everything_was_delivered_loses_nothing(
    tmp_path: Path, live_backend: str, make_forwarder: Callable[[Path, str], Forwarder]
) -> None:
    queue_dir = tmp_path / "queue"
    forwarder = make_forwarder(queue_dir, live_backend)
    run_application(queue_dir, [b"first run"])
    assert forwarder.run_once() == 1
    assert not list(queue_dir.iterdir())

    second_run_ids = run_application(queue_dir, [b"second run"])

    assert forwarder.run_once() == 1
    assert second_run_ids[0] in {event["event_id"] for event in stored_events(live_backend)}


# a power loss: the process is killed, nothing could seal its file. the next start of the application seals it
KILLED_RUN = """
import os, signal, sys
from compliance_adapter.adapter import ComplianceAdapter

adapter = ComplianceAdapter(sys.argv[1], "demo-model", "1.0", "demo-hospital")
adapter.start(b"scan before the power loss")
adapter.finish({"label": "healthy"}, 0.9)
os.kill(os.getpid(), signal.SIGKILL)
"""


def test_events_written_before_a_power_loss_are_still_delivered(
    tmp_path: Path, live_backend: str, make_forwarder: Callable[[Path, str], Forwarder]
) -> None:
    queue_dir = tmp_path / "queue"
    subprocess.run([sys.executable, "-c", KILLED_RUN, str(queue_dir)], check=False)
    assert len(list(queue_dir.glob("*.jsonl.open"))) == 1  # killed, so nothing sealed the file

    run_application(queue_dir, [b"scan after the restart"])
    sent = make_forwarder(queue_dir, live_backend).run_once()

    assert sent == 2
    assert len(stored_events(live_backend)) == 2
    assert not list(queue_dir.iterdir())


# a model output travels the whole way: the application, the queue, the forwarder, the backend, and back out of the API
def test_a_prediction_with_numbers_lists_and_nested_values_reaches_the_backend_unchanged(
    tmp_path: Path, live_backend: str, make_forwarder: Callable[[Path, str], Forwarder]
) -> None:
    prediction: dict[str, Any] = {
    "label": "tumor",
    "probability": 0.93,
    "scores": [0.07, 0.93],
    "region": {"x": 120, "y": 48},
    "reviewed": False,
    "note": None,
}
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")
    adapter.start(b"scan")
    event_id = adapter.finish(prediction, 0.93)
    adapter.logger.close()

    make_forwarder(queue_dir, live_backend).run_once()

    assert httpx.get(f"{live_backend}/events/{event_id}").json()["prediction"] == prediction
    assert not (tmp_path / "forwarder_state" / "dead_letter.jsonl").exists()  # nothing was rejected


def test_a_delivered_event_verifies_and_stops_verifying_once_its_row_is_changed(
    tmp_path: Path,
    live_backend: str,
    make_forwarder: Callable[[Path, str], Forwarder],
    session_factory: "sessionmaker[Session]",
) -> None:
    from compliance_backend.audit_log import AuditLog

    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")
    adapter.start(b"scan")
    event_id = adapter.finish({"label": "healthy"}, 0.9)
    adapter.logger.close()
    make_forwarder(queue_dir, live_backend).run_once()

    before = httpx.get(f"{live_backend}/events/{event_id}/verify").json()
    assert before == {"event_id": event_id, "signature_valid": True}

    with session_factory() as db:
        remove_write_once_rules(db)
        db.query(AuditLog).filter(AuditLog.event_id == event_id).update({"model_name": "tampered-model"})
        db.commit()

    after = httpx.get(f"{live_backend}/events/{event_id}/verify").json()
    assert after == {"event_id": event_id, "signature_valid": False}


# the lesson of the defects L8 and L9 of the thesis: a field has to be followed through every layer, because a layer
# can accept it and silently drop it. the data controller is looked at in the queue, in the answer of the API for one
# event and for the list, and in the database row itself
def test_the_data_controller_is_present_in_every_layer_from_the_application_to_the_database(
    tmp_path: Path,
    live_backend: str,
    make_forwarder: Callable[[Path, str], Forwarder],
    session_factory: "sessionmaker[Session]",
) -> None:
    from compliance_backend.audit_log import AuditLog

    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "hospital-radiology-dept")
    adapter.start(b"scan")
    event_id = adapter.finish({"label": "healthy"}, 0.9)
    adapter.logger.close()
    assert read_queue(queue_dir)[0]["data_controller_id"] == "hospital-radiology-dept"

    make_forwarder(queue_dir, live_backend).run_once()

    assert httpx.get(f"{live_backend}/events/{event_id}").json()["data_controller_id"] == "hospital-radiology-dept"
    assert stored_events(live_backend)[0]["data_controller_id"] == "hospital-radiology-dept"
    with session_factory() as db:
        row = db.get(AuditLog, event_id)
        assert row is not None
        assert row.data_controller_id == "hospital-radiology-dept"


# events that were written to the queue before the data controller existed do not have the field. the backend refuses
# them with a client error, so the forwarder puts them aside and the events behind them are still delivered
def test_an_event_from_before_the_data_controller_existed_is_put_aside_and_blocks_nothing(
    tmp_path: Path, live_backend: str, make_forwarder: Callable[[Path, str], Forwarder]
) -> None:
    queue_dir = tmp_path / "queue"
    queue_dir.mkdir()
    old_event = {
        "event_id": "old-event",
        "timestamp": "2026-10-29T10:00:00Z",
        "system": {"model_name": "demo-model", "model_version": "1.0"},
        "clinical_session": {
            "input_data_hash": "sha256-abc",
            "inference_result": {"prediction": {"label": "healthy"}, "confidence": 0.9, "execution_time_ms": 1.0},
        },
    }
    (queue_dir / "queue_1.jsonl").write_text(json.dumps(old_event) + "\n", encoding="utf-8")
    new_event_id = run_application(queue_dir, [b"scan after the upgrade"])[0]

    make_forwarder(queue_dir, live_backend).run_once()

    assert [event["event_id"] for event in stored_events(live_backend)] == [new_event_id]
    dead_letters = (tmp_path / "forwarder_state" / "dead_letter.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(dead_letters) == 1
    assert "old-event" in dead_letters[0]


# the filters of the list route work on events that really travelled through the queue and the forwarder
def test_the_list_route_can_filter_events_that_were_delivered_by_the_forwarder(
    tmp_path: Path, live_backend: str, make_forwarder: Callable[[Path, str], Forwarder]
) -> None:
    queue_dir = tmp_path / "queue"
    event_ids = run_application(queue_dir, [b"first scan", b"second scan"])
    make_forwarder(queue_dir, live_backend).run_once()

    found = httpx.get(f"{live_backend}/events", params={"model_name": "demo-model", "model_version": "1.0"}).json()
    assert sorted(event["event_id"] for event in found) == sorted(event_ids)
    assert httpx.get(f"{live_backend}/events", params={"model_name": "another-model"}).json() == []
    assert httpx.get(f"{live_backend}/events", params={"from_time": "2999-01-01T00:00:00Z"}).json() == []

# someone with administrator access to the database first removes the write-once rules, only then a row can be changed
def remove_write_once_rules(db: Session) -> None:
    from sqlalchemy import text

    from compliance_backend.write_once import DELETE_TRIGGER, NO_UPDATE_TRIGGER

    db.execute(text(f"DROP TRIGGER IF EXISTS {NO_UPDATE_TRIGGER}"))
    db.execute(text(f"DROP TRIGGER IF EXISTS {DELETE_TRIGGER}"))


# the preprocessing steps survive the whole way: adapter, queue, forwarder, backend
def test_the_preprocessing_steps_reach_the_backend(
    tmp_path: Path, client: TestClient, forward: Callable[[Path], list[int]]
) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")
    steps = [{"name": "Resize", "parameters": {"spatial_size": [96, 96, 96]}}]

    adapter.start(b"scan", preprocessing=steps)
    event_id = adapter.finish({"label": "healthy"}, 0.9)
    assert forward(queue_dir) == [201]

    assert client.get(f"/events/{event_id}").json()["preprocessing"] == steps


# the whole way of a decision: the event comes from the application, the clinician overrides it afterwards
def test_a_clinician_can_override_an_event_that_came_through_the_queue(
    tmp_path: Path, client: TestClient, forward: Callable[[Path], list[int]]
) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")
    adapter.start(b"scan")
    event_id = adapter.finish({"label": "tumor"}, 0.7)
    assert forward(queue_dir) == [201]

    decision = client.post("/oversight/override", json={
        "event_id": event_id,
        "human_verifier_id": "dr-smith",
        "override_flag": True,
        "override_justification": "a vessel, not a tumour",
    })

    assert decision.status_code == 201
    history = client.get(f"/oversight/override/{event_id}").json()
    assert [(r["human_verifier_id"], r["override_flag"]) for r in history] == [("dr-smith", True)]
    assert client.get(f"/events/{event_id}/verify").json()["signature_valid"] is True
