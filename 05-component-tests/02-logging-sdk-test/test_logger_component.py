import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import compliance_logging_sdk
import pytest
from compliance_logging_sdk import core
from compliance_logging_sdk.core import ComplianceLogger
from compliance_logging_sdk.model.clinical_session import ClinicalSession
from compliance_logging_sdk.model.compliance_object import ComplianceObject
from compliance_logging_sdk.model.inference_result import InferenceResult
from compliance_logging_sdk.model.system_metadata import SystemMetadata
from pydantic import ValidationError

# modules that would mean the SDK talks to the network
NETWORK_MODULES = {
    "socket", "ssl", "http", "urllib", "urllib3", "requests", "httpx",
    "aiohttp", "websockets", "ftplib", "smtplib", "xmlrpc",
}

# the logging sdk must not have any connectivity as it must write EVERY event into jsonl with no hiccups
# introduction of any network module violates the isolation of this service and thus introduces possible interference
def test_sdk_imports_no_network_modules() -> None:
    assert compliance_logging_sdk.__file__ is not None
    source_files = list(Path(compliance_logging_sdk.__file__).parent.rglob("*.py"))
    assert source_files  # the scan really looked at something

    found: list[str] = []
    for source_file in source_files:
        for node in ast.walk(ast.parse(source_file.read_text())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            found += [f"{source_file.name}: {name}" for name in names if name.split(".")[0] in NETWORK_MODULES]

    assert found == []


def make_event(label: str = "healthy") -> ComplianceObject:
    return ComplianceObject(
        # eventId gets assigned automatically
        # timestamp gets assigned automatically
        system=SystemMetadata(model_name="demo-model", model_version="1.0"),
        data_controller_id="demo-hospital",
        clinical_session=ClinicalSession(
            input_data_hash="sha256-abc",
            inference_result=InferenceResult(prediction={"label": label}, confidence=0.9, execution_time_ms=1.5),
        ),
    )


# every run of the application writes its own file: queue_<start time>.jsonl.open while it is written to,
# queue_<start time>.jsonl once it is sealed
FILE_NAME = re.compile(r"queue_(\d+)\.jsonl(\.open)?")


def start_time(name: str) -> int:
    match = FILE_NAME.fullmatch(name)
    assert match, f"{name} is not a file of the queue"
    return int(match.group(1))


# the names of the files in the queue folder, in the order they were written
def segment_names(queue_dir: Path) -> list[str]:
    return sorted((file.name for file in queue_dir.iterdir()), key=start_time)


def suffixes(queue_dir: Path) -> list[str]:
    return [".open" if name.endswith(".open") else ".jsonl" for name in segment_names(queue_dir)]


# the lines of all files, in the order they were written
def read_lines(queue_dir: Path) -> list[str]:
    lines: list[str] = []
    for name in segment_names(queue_dir):
        lines += (queue_dir / name).read_text(encoding="utf-8").splitlines()
    return lines


def labels(queue_dir: Path) -> list[str]:
    return [json.loads(line)["clinical_session"]["inference_result"]["prediction"]["label"]
            for line in read_lines(queue_dir)]


# send three simple events to SDK and check output in jsonl
def test_each_event_becomes_one_json_line(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    logger = ComplianceLogger(str(queue_dir))

    for _ in range(3):
        logger.write_event(make_event())

    lines = read_lines(queue_dir)
    assert len(lines) == 3
    for line in lines:
        assert "event_id" in json.loads(line)

# first run of the service must create the folder and the file of the run itself
def test_missing_folder_is_created(tmp_path: Path) -> None:
    queue_dir = tmp_path / "not" / "yet" / "there"

    logger = ComplianceLogger(str(queue_dir))
    logger.write_event(make_event())

    assert suffixes(queue_dir) == [".open"]

# the logger must ONLY append, never modify or delete records: a new run does not touch what an earlier run wrote
def test_a_new_run_leaves_what_an_earlier_run_wrote_alone(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    ComplianceLogger(str(queue_dir)).write_event(make_event("first"))

    ComplianceLogger(str(queue_dir)).write_event(make_event("second"))

    assert labels(queue_dir) == ["first", "second"]
    assert suffixes(queue_dir) == [".jsonl", ".open"]  # the first run is sealed, the second one is still going

# simple reconciliation checks
def test_a_written_line_can_be_read_back_into_the_same_event(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    event = make_event()

    ComplianceLogger(str(queue_dir)).write_event(event)

    line = read_lines(queue_dir)[0]
    assert ComplianceObject.model_validate_json(line) == event


# the file of a run: created at startup, sealed when the run ends
def test_the_file_of_the_run_is_created_at_startup(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"

    ComplianceLogger(str(queue_dir))

    assert suffixes(queue_dir) == [".open"]
    assert read_lines(queue_dir) == []


def test_all_events_of_a_run_go_into_one_file(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    logger = ComplianceLogger(str(queue_dir))

    for _ in range(50):
        logger.write_event(make_event())

    assert suffixes(queue_dir) == [".open"]
    assert len(read_lines(queue_dir)) == 50


def test_close_seals_the_file_of_the_run(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    logger = ComplianceLogger(str(queue_dir))
    logger.write_event(make_event("only"))

    logger.close()

    assert suffixes(queue_dir) == [".jsonl"]
    assert labels(queue_dir) == ["only"]


def test_a_run_that_logged_nothing_leaves_no_file_behind(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"

    ComplianceLogger(str(queue_dir)).close()

    assert segment_names(queue_dir) == []


def test_a_sealed_file_is_never_changed_again(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    first_run = ComplianceLogger(str(queue_dir))
    first_run.write_event(make_event("first"))
    first_run.close()
    sealed_name = segment_names(queue_dir)[0]
    sealed_text = (queue_dir / sealed_name).read_text(encoding="utf-8")

    second_run = ComplianceLogger(str(queue_dir))
    second_run.write_event(make_event("second"))
    second_run.write_event(make_event("third"))

    assert (queue_dir / sealed_name).read_text(encoding="utf-8") == sealed_text


def test_writing_after_close_is_refused(tmp_path: Path) -> None:
    logger = ComplianceLogger(str(tmp_path / "queue"))
    logger.write_event(make_event())
    logger.close()

    with pytest.raises(RuntimeError, match="sealed"):
        logger.write_event(make_event())


# there is one writer per folder: a second logger seals the file of the first one, and the first one finds out
def test_a_logger_whose_file_was_sealed_by_another_logger_refuses_to_write(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    first = ComplianceLogger(str(queue_dir))
    first.write_event(make_event())

    ComplianceLogger(str(queue_dir))

    with pytest.raises(RuntimeError, match="sealed"):
        first.write_event(make_event())


# the files must sort in the order the runs happened
def test_files_of_runs_that_start_in_the_same_second_still_sort_in_the_order_of_the_runs(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"

    for label in ("one", "two", "three"):
        ComplianceLogger(str(queue_dir)).write_event(make_event(label))

    start_times = [start_time(name) for name in segment_names(queue_dir)]
    assert start_times == sorted(set(start_times))  # all different and ascending
    assert labels(queue_dir) == ["one", "two", "three"]


# the clock of a device can be set back, for example after a power loss
def test_a_clock_that_was_set_back_does_not_reorder_the_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    queue_dir = tmp_path / "queue"
    before = ComplianceLogger(str(queue_dir))
    before.write_event(make_event("before"))
    before.close()

    monkeypatch.setattr(core, "time", SimpleNamespace(time=lambda: 5.0))  # it is the year 1970 again
    ComplianceLogger(str(queue_dir)).write_event(make_event("after"))

    assert labels(queue_dir) == ["before", "after"]


# a run that crashed in the middle of a write leaves half a line at the end of its file
def test_half_a_line_left_by_a_crash_is_not_glued_to_the_next_event(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    crashed_run = ComplianceLogger(str(queue_dir))
    crashed_run.write_event(make_event("complete"))
    with crashed_run.path.open("a", encoding="utf-8") as file:
        file.write('{"event_id": "half a li')  # the power was lost here

    ComplianceLogger(str(queue_dir)).write_event(make_event("next run"))

    *old_lines, newest_line = read_lines(queue_dir)
    assert json.loads(newest_line)["clinical_session"]["inference_result"]["prediction"]["label"] == "next run"
    assert old_lines[-1] == '{"event_id": "half a li'  # the half line stays at the end of the old file, on its own


# real processes: one that ends normally and one that is killed, as a power loss would do
RUN_AND_END = """
import os, signal, sys
from compliance_logging_sdk.core import ComplianceLogger
from compliance_logging_sdk.model.clinical_session import ClinicalSession
from compliance_logging_sdk.model.compliance_object import ComplianceObject
from compliance_logging_sdk.model.inference_result import InferenceResult
from compliance_logging_sdk.model.system_metadata import SystemMetadata

logger = ComplianceLogger(sys.argv[1])
logger.write_event(ComplianceObject(
    system=SystemMetadata(model_name="m", model_version="1"),
    data_controller_id="demo-hospital",
    clinical_session=ClinicalSession(
        input_data_hash="h",
        inference_result=InferenceResult(prediction={"label": sys.argv[2]}, confidence=0.9, execution_time_ms=1.0),
    ),
))
if sys.argv[3] == "kill":
    os.kill(os.getpid(), signal.SIGKILL)
"""


def run_process(queue_dir: Path, label: str, how_it_ends: str) -> None:
    subprocess.run([sys.executable, "-c", RUN_AND_END, str(queue_dir), label, how_it_ends], check=False)


def test_a_process_that_ends_normally_seals_its_file(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"

    run_process(queue_dir, "ended-normally", "exit")

    assert suffixes(queue_dir) == [".jsonl"]
    assert labels(queue_dir) == ["ended-normally"]


def test_a_killed_process_leaves_its_file_open_and_the_next_start_seals_it(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    run_process(queue_dir, "killed", "kill")
    assert suffixes(queue_dir) == [".open"]  # nothing could seal it

    ComplianceLogger(str(queue_dir))

    assert suffixes(queue_dir) == [".jsonl", ".open"]
    assert labels(queue_dir) == ["killed"]


# the values of a prediction can be anything json can hold, not only text
MIXED_PREDICTION: dict[str, Any] = {
    "label": "tumor",
    "probability": 0.93,
    "scores": [0.07, 0.93],
    "region": {"x": 120, "y": 48},
    "reviewed": False,
    "note": None,
}


def test_a_prediction_with_numbers_lists_and_nested_values_survives_the_queue(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"
    event = ComplianceObject(
        system=SystemMetadata(model_name="demo-model", model_version="1.0"),
        data_controller_id="demo-hospital",
        clinical_session=ClinicalSession(
            input_data_hash="sha256-abc",
            inference_result=InferenceResult(prediction=MIXED_PREDICTION, confidence=0.93, execution_time_ms=1.5),
        ),
    )

    ComplianceLogger(str(queue_dir)).write_event(event)

    line = read_lines(queue_dir)[0]
    assert ComplianceObject.model_validate_json(line).clinical_session.inference_result.prediction == MIXED_PREDICTION


# the data controller is who is responsible for the data. it is on every record, so a record without one can not exist
def test_the_data_controller_is_written_to_the_queue_line(tmp_path: Path) -> None:
    queue_dir = tmp_path / "queue"

    ComplianceLogger(str(queue_dir)).write_event(make_event())

    assert json.loads(read_lines(queue_dir)[0])["data_controller_id"] == "demo-hospital"


def test_an_event_without_a_data_controller_can_not_be_created() -> None:
    data = make_event().model_dump()
    del data["data_controller_id"]

    with pytest.raises(ValidationError, match="data_controller_id"):
        ComplianceObject(**data)


@pytest.mark.parametrize("value", ["", " ", "   ", "\t"])
def test_an_empty_or_blank_data_controller_can_not_be_used(value: str) -> None:
    data = {**make_event().model_dump(), "data_controller_id": value}

    with pytest.raises(ValidationError, match="data_controller_id"):
        ComplianceObject(**data)
