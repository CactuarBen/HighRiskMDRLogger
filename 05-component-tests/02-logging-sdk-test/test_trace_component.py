import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import pytest
from compliance_logging_sdk.core import ComplianceLogger
from compliance_logging_sdk.tracing import fingerprint, trace


def read_events(queue_dir: Path) -> list[dict[str, Any]]:
    lines: list[str] = []
    for segment in sorted(queue_dir.glob("*.jsonl*")):
        lines += segment.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def make_traced(queue_dir: Path) -> Any:
    @trace(ComplianceLogger(queue_dir), "demo-model", "1.0", "demo-hospital")
    def predict(image: bytes, threshold: float = 0.5) -> tuple[dict[str, Any], float]:
        return {"label": "tumor" if len(image) > 3 else "healthy", "threshold": threshold}, 0.9

    return predict


# the decorated function returns what it returned before, and one event is written per call
def test_a_call_is_recorded_and_the_result_is_unchanged(tmp_path: Path) -> None:
    predict = make_traced(tmp_path / "queue")

    result = predict(b"scan")

    assert result == ({"label": "tumor", "threshold": 0.5}, 0.9)
    events = read_events(tmp_path / "queue")
    assert len(events) == 1
    event = events[0]
    assert event["system"]["model_name"] == "demo-model"
    assert event["system"]["model_version"] == "1.0"
    assert event["system"]["risk_classification"] == "high-risk"
    assert event["data_controller_id"] == "demo-hospital"
    inference = event["clinical_session"]["inference_result"]
    assert inference["prediction"] == {"label": "tumor", "threshold": 0.5}
    assert inference["confidence"] == 0.9
    assert inference["status"] == "success"
    assert inference["execution_time_ms"] >= 0


def test_every_call_is_one_event(tmp_path: Path) -> None:
    predict = make_traced(tmp_path / "queue")

    for scan in (b"a", b"bb", b"scan"):
        predict(scan)

    assert len(read_events(tmp_path / "queue")) == 3


def test_the_input_is_stored_as_a_fingerprint_only(tmp_path: Path) -> None:
    predict = make_traced(tmp_path / "queue")

    predict(b"very secret patient scan")

    line = (next((tmp_path / "queue").glob("*.jsonl*"))).read_text(encoding="utf-8")
    assert "very secret patient scan" not in line
    expected = "sha256-" + hashlib.sha256(b"very secret patient scan").hexdigest()
    assert json.loads(line)["clinical_session"]["input_data_hash"] == expected
    assert fingerprint(b"very secret patient scan") == expected


def test_extra_arguments_reach_the_function(tmp_path: Path) -> None:
    predict = make_traced(tmp_path / "queue")

    prediction, _ = predict(b"scan", threshold=0.8)

    assert prediction["threshold"] == 0.8


def test_the_decorated_function_keeps_its_name(tmp_path: Path) -> None:
    assert make_traced(tmp_path / "queue").__name__ == "predict"


# an exception goes on to the caller, and the failure is an event too
def test_a_failure_is_recorded_and_raised_again(tmp_path: Path) -> None:
    @trace(ComplianceLogger(tmp_path / "queue"), "demo-model", "1.0", "demo-hospital")
    def predict(image: bytes) -> tuple[dict[str, Any], float]:
        raise ValueError(f"model crashed on {len(image)} bytes")

    with pytest.raises(ValueError, match="model crashed"):
        predict(b"scan")

    inference = read_events(tmp_path / "queue")[0]["clinical_session"]["inference_result"]
    assert inference["status"] == "failed"
    assert inference["error_message"] == "ValueError: model crashed on 4 bytes"
    assert inference["prediction"] == {}
    assert inference["confidence"] is None


# the interceptor must not affect the clinical engine: when the logging fails, the application gets its result
def test_a_failing_logger_does_not_break_the_inference(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    compliance_logger = ComplianceLogger(tmp_path / "queue")
    compliance_logger.close()  # sealed: write_event now raises
    predict = trace(compliance_logger, "demo-model", "1.0", "demo-hospital")(lambda image: ({"label": "ok"}, 0.9))

    with caplog.at_level(logging.ERROR):
        result = predict(b"scan")

    assert result == ({"label": "ok"}, 0.9)
    assert "could not be written" in caplog.text


def test_a_failing_logger_does_not_hide_the_exception_of_the_function(tmp_path: Path) -> None:
    compliance_logger = ComplianceLogger(tmp_path / "queue")
    compliance_logger.close()

    def crash(image: bytes) -> tuple[dict[str, Any], float]:
        raise ValueError("model crashed")

    with pytest.raises(ValueError, match="model crashed"):
        trace(compliance_logger, "demo-model", "1.0", "demo-hospital")(crash)(b"scan")


@pytest.mark.parametrize("value", ["", " ", "   "])
def test_an_empty_data_controller_is_refused(tmp_path: Path, value: str) -> None:
    with pytest.raises(ValueError, match="data_controller_id"):
        trace(ComplianceLogger(tmp_path / "queue"), "demo-model", "1.0", value)


def test_the_preprocessing_steps_are_recorded_with_every_call(tmp_path: Path) -> None:
    steps = [{"name": "Resize", "parameters": {"spatial_size": [96, 96, 96]}}]

    @trace(ComplianceLogger(tmp_path / "queue"), "demo-model", "1.0", "demo-hospital", preprocessing=steps)
    def predict(image: bytes) -> tuple[dict[str, Any], float]:  # pylint: disable=unused-argument
        return {"label": "ok"}, 0.9

    predict(b"scan")
    predict(b"scan 2")

    events = read_events(tmp_path / "queue")
    assert [e["clinical_session"]["preprocessing"] for e in events] == [steps, steps]


def test_a_step_without_a_name_is_refused_when_the_decorator_is_created(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        trace(ComplianceLogger(tmp_path / "queue"), "m", "1", "hospital", preprocessing=[{"parameters": {}}])


# the application still gets the whole prediction, only the audit event is minimised
def test_only_the_allowed_prediction_keys_are_stored_but_the_caller_gets_all(tmp_path: Path) -> None:
    @trace(ComplianceLogger(tmp_path / "queue"), "demo-model", "1.0", "demo-hospital", prediction_keys=["label"])
    def predict(image: bytes) -> tuple[dict[str, Any], float]:  # pylint: disable=unused-argument
        return {"label": "tumor", "patient_name": "Jane Doe"}, 0.9

    prediction, _ = predict(b"scan")

    assert prediction == {"label": "tumor", "patient_name": "Jane Doe"}
    line = next((tmp_path / "queue").glob("*.jsonl*")).read_text(encoding="utf-8")
    assert json.loads(line)["clinical_session"]["inference_result"]["prediction"] == {"label": "tumor"}
    assert "Jane Doe" not in line
