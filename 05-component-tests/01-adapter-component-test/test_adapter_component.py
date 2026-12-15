import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import pytest
from compliance_adapter.adapter import ComplianceAdapter


def read_lines(queue_dir: Path) -> list[str]:
    lines: list[str] = []
    for segment in sorted(queue_dir.glob("*.jsonl*")):
        lines += segment.read_text(encoding="utf-8").splitlines()
    return lines


def read_events(queue_dir: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in read_lines(queue_dir)]


# integration test examining adapter and SDK
def test_finish_writes_one_event(tmp_path: Path) -> None:
    # GIVEN
    # make a queue folder path inside tmp_path
    queue_dir = tmp_path / "queue"
    # create the adapter, call start() then finish()
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    # WHEN
    adapter.start(b"fake image bytes")
    adapter.finish({"label": "healthy"}, 0.95)

    # THEN
    # read the queue and assert it has 1 line
    lines = read_lines(queue_dir)
    assert len(lines) == 1
    # assert the line contains the model_name you passed
    event = json.loads(lines[0])
    assert event["system"]["model_name"] == "demo-model"


def test_event_contains_everything_that_was_passed_in(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "2.5", "demo-hospital")

    adapter.start(b"scan")
    adapter.finish({"label": "tumor"}, 0.83)

    event = read_events(queue_dir)[0]
    result = event["clinical_session"]["inference_result"]
    assert event["system"] == {
        "model_name": "demo-model",
        "model_version": "2.5",
        "accuracy_benchmark": None,
        "robustness_score": None,
        "cybersecurity_level": None,
        "risk_classification": "high-risk",
    }
    assert result["prediction"] == {"label": "tumor"}
    assert result["confidence"] == 0.83


def test_input_is_stored_as_a_sha256_fingerprint_only(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")
    patient_data = b"very secret patient scan"

    adapter.start(patient_data)
    adapter.finish({"label": "healthy"}, 0.9)

    expected_hash = "sha256-" + hashlib.sha256(patient_data).hexdigest()
    event = read_events(queue_dir)[0]
    assert event["clinical_session"]["input_data_hash"] == expected_hash
    assert "very secret patient scan" not in "".join(read_lines(queue_dir))


def test_same_input_gives_the_same_hash(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    for _ in range(2):
        adapter.start(b"same scan")
        adapter.finish({"label": "healthy"}, 0.9)

    first, second = read_events(queue_dir)
    assert first["clinical_session"]["input_data_hash"] == second["clinical_session"]["input_data_hash"]


def test_finish_without_confidence_still_writes_the_event(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    adapter.start(b"scan")
    adapter.finish({"label": "healthy"}, None)

    event = read_events(queue_dir)[0]
    assert event["clinical_session"]["inference_result"]["confidence"] is None


def test_finish_before_start_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    with pytest.raises(RuntimeError, match="before start"):
        adapter.finish({"label": "healthy"}, 0.9)

    assert read_events(queue_dir) == []


def test_error_writes_a_failed_event_and_logs_the_failure(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")
    adapter.start(b"scan")

    with caplog.at_level(logging.ERROR):
        event_id = adapter.error(ValueError("model crashed"))

    events = read_events(queue_dir)
    assert len(events) == 1
    assert events[0]["event_id"] == event_id
    result = events[0]["clinical_session"]["inference_result"]
    assert result["status"] == "failed"
    assert result["error_message"] == "ValueError: model crashed"
    assert result["prediction"] == {}
    assert result["confidence"] is None
    assert result["execution_time_ms"] >= 0
    assert "model crashed" in caplog.text


# the failed event still says which input it was, as a fingerprint
def test_a_failed_event_keeps_the_input_fingerprint(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")
    adapter.start(b"scan")
    adapter.error(ValueError("model crashed"))

    event = read_events(queue_dir)[0]
    expected = "sha256-" + hashlib.sha256(b"scan").hexdigest()
    assert event["clinical_session"]["input_data_hash"] == expected


def test_a_successful_event_has_the_status_success(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")
    adapter.start(b"scan")
    adapter.finish({"label": "healthy"}, 0.9)

    result = read_events(queue_dir)[0]["clinical_session"]["inference_result"]
    assert result["status"] == "success"
    assert result["error_message"] is None


# without start() there is no input to log, so there is no event, only the line in Python's log
def test_error_before_start_writes_no_event(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    with caplog.at_level(logging.ERROR):
        assert adapter.error(ValueError("model crashed")) is None

    assert read_events(queue_dir) == []
    assert "model crashed" in caplog.text


def test_a_very_long_error_message_is_cut(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")
    adapter.start(b"scan")
    adapter.error(ValueError("x" * 5000))

    message = read_events(queue_dir)[0]["clinical_session"]["inference_result"]["error_message"]
    assert len(message) == 500


# the adapter can be used again after a failure
def test_the_adapter_works_again_after_a_failure(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")
    adapter.start(b"bad")
    adapter.error(ValueError("model crashed"))
    adapter.start(b"good")
    adapter.finish({"label": "healthy"}, 0.9)

    statuses = [e["clinical_session"]["inference_result"]["status"] for e in read_events(queue_dir)]
    assert statuses == ["failed", "success"]


# link between a patient and an event
def test_finish_returns_the_id_of_the_event_it_logged(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    returned_ids: list[str] = []
    for scan in (b"scan 1", b"scan 2"):
        adapter.start(scan)
        returned_ids.append(adapter.finish({"label": "healthy"}, 0.9))

    assert returned_ids == [event["event_id"] for event in read_events(queue_dir)]


def test_every_event_gets_its_own_id(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    for scan in (b"scan 1", b"scan 2"):
        adapter.start(scan)
        adapter.finish({"label": "healthy"}, 0.9)

    first, second = read_events(queue_dir)
    assert first["event_id"] != second["event_id"]


def test_execution_time_is_measured(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    adapter.start(b"scan")
    adapter.finish({"label": "healthy"}, 0.9)

    execution_time = read_events(queue_dir)[0]["clinical_session"]["inference_result"]["execution_time_ms"]
    assert 0 <= execution_time < 1000


# a model output is not only text: a label next to a probability, a list of scores, a nested dictionary ...
MIXED_PREDICTION: dict[str, Any] = {
    "label": "tumor",
    "probability": 0.93,
    "scores": [0.07, 0.93],
    "region": {"x": 120, "y": 48},
    "reviewed": False,
    "note": None,
}


def test_a_prediction_with_numbers_lists_and_nested_values_is_logged(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    adapter.start(b"scan")
    adapter.finish(MIXED_PREDICTION, 0.93)  # must not raise into the application

    event = read_events(queue_dir)[0]
    assert event["clinical_session"]["inference_result"]["prediction"] == MIXED_PREDICTION


# who is responsible for the data goes onto every event, it is set once, when the adapter is created
def test_the_event_carries_the_data_controller_of_the_adapter(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "hospital-radiology")

    adapter.start(b"scan")
    adapter.finish({"label": "healthy"}, 0.9)

    assert read_events(queue_dir)[0]["data_controller_id"] == "hospital-radiology"


# a missing data controller has to be found when the application starts, not inside every inference later
@pytest.mark.parametrize("value", ["", " ", "   "])
def test_an_adapter_without_a_data_controller_is_refused_when_it_is_created(tmp_path: Path, value: str) -> None:
    queue_dir = tmp_path / "queue"

    with pytest.raises(ValueError, match="data_controller_id"):
        ComplianceAdapter(str(queue_dir), "demo-model", "1.0", value)

    assert not queue_dir.exists()  # it stopped before it created anything


# AI Act Annex IV point 2(d): the transforms applied to the input before the model saw it
RESIZE = {"name": "Resize", "parameters": {"spatial_size": [96, 96, 96]}}
NORMALIZE = {"name": "NormalizeIntensity", "parameters": {}}


def test_the_preprocessing_steps_are_written_to_the_event_in_order(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    adapter.start(b"scan", preprocessing=[RESIZE, NORMALIZE])
    adapter.finish({"label": "healthy"}, 0.9)

    assert read_events(queue_dir)[0]["clinical_session"]["preprocessing"] == [RESIZE, NORMALIZE]


def test_an_event_without_preprocessing_has_an_empty_list(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    adapter.start(b"scan")
    adapter.finish({"label": "healthy"}, 0.9)

    assert read_events(queue_dir)[0]["clinical_session"]["preprocessing"] == []


# the steps of one inference must not leak into the next one
def test_the_steps_of_one_inference_are_not_carried_into_the_next(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    adapter.start(b"scan 1", preprocessing=[RESIZE])
    adapter.finish({"label": "healthy"}, 0.9)
    adapter.start(b"scan 2")
    adapter.finish({"label": "healthy"}, 0.9)

    steps = [e["clinical_session"]["preprocessing"] for e in read_events(queue_dir)]
    assert steps == [[RESIZE], []]


def test_a_failed_event_keeps_the_preprocessing_steps(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    adapter.start(b"scan", preprocessing=[RESIZE])
    adapter.error(ValueError("model crashed"))

    assert read_events(queue_dir)[0]["clinical_session"]["preprocessing"] == [RESIZE]


def test_a_step_without_a_name_is_refused(tmp_path: Path) -> None:
    adapter = ComplianceAdapter(str(tmp_path / "queue"), "demo-model", "1.0", "demo-hospital")

    with pytest.raises(ValueError):
        adapter.start(b"scan", preprocessing=[{"parameters": {}}])


# GDPR Article 25(2): only what is needed is stored, here the keys of the prediction that were allowed
def test_only_the_allowed_prediction_keys_are_stored(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital", prediction_keys={"label"})

    adapter.start(b"scan")
    adapter.finish({"label": "tumor", "patient_name": "Jane Doe", "report": "free text"}, 0.9)

    line = read_lines(queue_dir)[0]
    assert json.loads(line)["clinical_session"]["inference_result"]["prediction"] == {"label": "tumor"}
    assert "Jane Doe" not in line
    assert "free text" not in line


def test_without_a_list_the_whole_prediction_is_stored(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital")

    adapter.start(b"scan")
    adapter.finish({"label": "tumor", "score": 3}, 0.9)

    result = read_events(queue_dir)[0]["clinical_session"]["inference_result"]
    assert result["prediction"] == {"label": "tumor", "score": 3}


# an empty list stores no prediction at all, the event still says that an inference happened
def test_an_empty_list_stores_no_prediction_but_still_the_event(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(str(queue_dir), "demo-model", "1.0", "demo-hospital", prediction_keys=set())

    adapter.start(b"scan")
    adapter.finish({"label": "tumor"}, 0.9)

    result = read_events(queue_dir)[0]["clinical_session"]["inference_result"]
    assert result["prediction"] == {}
    assert result["confidence"] == 0.9


def test_an_allowed_key_that_the_model_did_not_return_is_simply_absent(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    adapter = ComplianceAdapter(
        str(queue_dir), "demo-model", "1.0", "demo-hospital", prediction_keys={"label", "score"}
    )

    adapter.start(b"scan")
    adapter.finish({"label": "tumor"}, 0.9)

    assert read_events(queue_dir)[0]["clinical_session"]["inference_result"]["prediction"] == {"label": "tumor"}
