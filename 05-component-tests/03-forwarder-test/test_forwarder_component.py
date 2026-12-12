import json
from pathlib import Path
from typing import Any

import httpx
from compliance_forwarder.forwarder import Forwarder


def test_all_events_are_sent_in_order(tmp_path: Path) -> None:
    backend = FakeBackend(201)
    forwarder = make_forwarder(tmp_path, backend)
    add_events(tmp_path, "e1", "e2", "e3")

    sent = forwarder.run_once()

    assert sent == 3
    assert backend.received_ids == ["e1", "e2", "e3"]


def test_an_event_is_not_sent_a_second_time(tmp_path: Path) -> None:
    backend = FakeBackend(201)
    forwarder = make_forwarder(tmp_path, backend)
    add_events(tmp_path, "e1", "e2", "e3")

    forwarder.run_once()
    sent_again = forwarder.run_once()

    assert sent_again == 0
    assert backend.received_ids == ["e1", "e2", "e3"]


def test_new_events_are_picked_up_on_the_next_pass(tmp_path: Path) -> None:
    backend = FakeBackend(201)
    forwarder = make_forwarder(tmp_path, backend)
    add_events(tmp_path, "e1")
    forwarder.run_once()

    add_events(tmp_path, "e2")
    forwarder.run_once()

    assert backend.received_ids == ["e1", "e2"]


def test_a_server_error_is_retried_and_the_order_is_kept(tmp_path: Path) -> None:
    backend = FakeBackend(201, 500, 201)
    forwarder = make_forwarder(tmp_path, backend)
    add_events(tmp_path, "e1", "e2", "e3")

    first_pass = forwarder.run_once()
    assert first_pass == 1
    assert backend.received_ids == ["e1", "e2"]  # e3 must not jump the queue

    second_pass = forwarder.run_once() # all will be 201 now
    assert second_pass == 2
    assert backend.received_ids == ["e1", "e2", "e2", "e3"]


def test_a_network_error_is_retried(tmp_path: Path) -> None:
    backend = FakeBackend(None, 201)
    forwarder = make_forwarder(tmp_path, backend)
    add_events(tmp_path, "e1", "e2")

    assert forwarder.run_once() == 0 # fails since reply is None (backend down)
    assert forwarder.run_once() == 2


def test_a_rejected_event_is_dead_lettered_and_the_next_one_still_goes(tmp_path: Path) -> None:
    backend = FakeBackend(422, 201)
    forwarder = make_forwarder(tmp_path, backend)
    add_events(tmp_path, "bad", "good")

    sent = forwarder.run_once() # bad gets rejected with 422

    assert sent == 1
    assert backend.received_ids == ["bad", "good"]
    dead_letters = read_dead_letters(tmp_path) # bad should be here
    assert len(dead_letters) == 1
    assert "bad" in dead_letters[0]["line"]
    assert "422" in dead_letters[0]["reason"] # youp
    assert forwarder.run_once() == 0  # the rejected event is not tried again

# json format check
def test_a_line_that_is_not_json_is_dead_lettered_without_being_sent(tmp_path: Path) -> None:
    backend = FakeBackend(201)
    forwarder = make_forwarder(tmp_path, backend)
    add_raw_text(tmp_path, "this is not json\n")
    add_events(tmp_path, "e1")

    sent = forwarder.run_once()

    assert sent == 1
    assert backend.received_ids == ["e1"]
    assert read_dead_letters(tmp_path)[0]["reason"] == "not valid json"

# no resubmissions of already processed events
def test_a_restart_carries_on_where_the_last_run_stopped(tmp_path: Path) -> None:
    backend = FakeBackend(201)
    add_events(tmp_path, "e1", "e2")
    make_forwarder(tmp_path, backend).run_once()

    add_events(tmp_path, "e3")
    restarted = make_forwarder(tmp_path, backend)  # a new object, same state folder
    sent = restarted.run_once()

    assert sent == 1
    assert backend.received_ids == ["e1", "e2", "e3"]

# won't happen, since the folder is created by the SDK before the first event, but stilll
def test_a_missing_queue_folder_is_not_an_error(tmp_path: Path) -> None:
    forwarder = make_forwarder(tmp_path, FakeBackend(201))

    assert forwarder.run_once() == 0

# DOES NOT REPORT UNFINISHED EVENTS!!!
def test_a_line_that_is_still_being_written_waits(tmp_path: Path) -> None:
    backend = FakeBackend(201)
    forwarder = make_forwarder(tmp_path, backend)
    open_segment = segment_path(tmp_path, 1, sealed=False)
    open_segment.parent.mkdir()
    open_segment.write_text(json.dumps({"event_id": "e1"}) + "\n" + '{"event_id": "e2"')

    assert forwarder.run_once() == 1
    assert backend.received_ids == ["e1"]

    with open_segment.open("a") as file:
        file.write("}\n")  # the SDK finishes the line, which was beinng written

    assert forwarder.run_once() == 1
    assert backend.received_ids == ["e1", "e2"]

# incremental delays and their reset
def test_the_waiting_time_grows_while_the_backend_fails_and_resets_afterwards(tmp_path: Path) -> None:
    backend = FakeBackend(500, 500, 201)
    forwarder = make_forwarder(
        tmp_path, backend, poll_seconds=0.5, backoff_start_seconds=1.0, backoff_max_seconds=60.0
    )
    add_events(tmp_path, "e1")
    delays: list[float] = []

    # sleep only records the delay, so the test does not really wait
    forwarder.run_forever(stop=lambda: len(delays) >= 4, sleep=delays.append)

    assert delays == [1.0, 2.0, 0.5, 0.5]

# reaching the maximum delay
def test_the_waiting_time_stops_growing_at_the_maximum(tmp_path: Path) -> None:
    forwarder = make_forwarder(
        tmp_path, FakeBackend(500), backoff_start_seconds=1.0, backoff_max_seconds=5.0
    )
    add_events(tmp_path, "e1")
    delays: list[float] = []

    forwarder.run_forever(stop=lambda: len(delays) >= 5, sleep=delays.append)

    assert delays == [1.0, 2.0, 4.0, 5.0, 5.0]


# files of the queue: every run of the application writes its own file, queue_<start time>.jsonl.open, and seals it
# (queue_<start time>.jsonl) when the run ends. in these tests the start times are small numbers like 1, 2, 3.
# once everything in a sealed file is delivered the forwarder deletes it, so the queue does not grow forever
def test_a_sealed_segment_is_deleted_once_everything_in_it_is_delivered(tmp_path: Path) -> None:
    backend = FakeBackend(201)
    forwarder = make_forwarder(tmp_path, backend)
    add_events(tmp_path, "e1", "e2", segment=1, sealed=True)

    assert forwarder.run_once() == 2

    assert not segment_path(tmp_path, 1, sealed=True).exists()


def test_the_open_segment_is_never_deleted(tmp_path: Path) -> None:
    forwarder = make_forwarder(tmp_path, FakeBackend(201))
    add_events(tmp_path, "e1", "e2", segment=1, sealed=False)

    assert forwarder.run_once() == 2

    assert segment_path(tmp_path, 1, sealed=False).exists()  # the SDK still writes to it


def test_events_of_several_segments_are_sent_in_order(tmp_path: Path) -> None:
    backend = FakeBackend(201)
    forwarder = make_forwarder(tmp_path, backend)
    add_events(tmp_path, "e1", "e2", segment=1, sealed=True)
    add_events(tmp_path, "e3", segment=2, sealed=True)
    add_events(tmp_path, "e4", segment=3, sealed=False)

    assert forwarder.run_once() == 4

    assert backend.received_ids == ["e1", "e2", "e3", "e4"]
    assert not segment_path(tmp_path, 1, sealed=True).exists()
    assert not segment_path(tmp_path, 2, sealed=True).exists()
    assert segment_path(tmp_path, 3, sealed=False).exists()


def test_a_segment_is_kept_until_all_of_it_is_delivered(tmp_path: Path) -> None:
    backend = FakeBackend(201, 500, 201)
    forwarder = make_forwarder(tmp_path, backend)
    add_events(tmp_path, "e1", "e2", "e3", segment=1, sealed=True)

    assert forwarder.run_once() == 1  # e2 fails
    assert segment_path(tmp_path, 1, sealed=True).exists()  # e2 and e3 are not delivered yet

    assert forwarder.run_once() == 2
    assert not segment_path(tmp_path, 1, sealed=True).exists()
    assert backend.received_ids == ["e1", "e2", "e2", "e3"]


# the SDK seals the file the forwarder was in the middle of (the run ended), and the next run starts its own
def test_a_segment_sealed_after_the_forwarder_started_on_it_is_finished_and_deleted(tmp_path: Path) -> None:
    backend = FakeBackend(201)
    forwarder = make_forwarder(tmp_path, backend)
    add_events(tmp_path, "e1", "e2", segment=1, sealed=False)
    forwarder.run_once()

    segment_path(tmp_path, 1, sealed=False).rename(segment_path(tmp_path, 1, sealed=True))  # what the SDK does
    add_events(tmp_path, "e3", segment=2, sealed=False)
    sent = forwarder.run_once()

    assert sent == 1  # only e3, e1 and e2 were delivered before
    assert backend.received_ids == ["e1", "e2", "e3"]
    assert not segment_path(tmp_path, 1, sealed=True).exists()


# the program can stop after the last line of a sealed file was delivered, but before the file was deleted
def test_a_crash_after_the_last_line_but_before_the_delete_deletes_the_file_without_sending_it_again(
    tmp_path: Path,
) -> None:
    backend = FakeBackend(201)
    forwarder = make_forwarder(tmp_path, backend)
    add_events(tmp_path, "e1", segment=1, sealed=True)
    forwarder.save_cursor(1, segment_path(tmp_path, 1, sealed=True).stat().st_size)

    assert forwarder.run_once() == 0

    assert not backend.received_ids
    assert not segment_path(tmp_path, 1, sealed=True).exists()


def test_the_position_is_forgotten_when_a_sealed_file_is_deleted(tmp_path: Path) -> None:
    forwarder = make_forwarder(tmp_path, FakeBackend(201))
    add_events(tmp_path, "e1", segment=1, sealed=True)

    forwarder.run_once()

    assert forwarder.read_cursor() == (0, 0)


# the application is started again after everything was delivered and deleted. the new file has a smaller number
# than the one the forwarder worked on before (for example because the clock of the device was set back).
# an event must never be skipped or deleted only because of that number
def test_a_new_run_after_everything_was_cleaned_up_is_delivered_even_if_its_number_is_smaller(tmp_path: Path) -> None:
    backend = FakeBackend(201)
    forwarder = make_forwarder(tmp_path, backend)
    add_events(tmp_path, "run-1", segment=50, sealed=True)
    forwarder.run_once()
    assert not segment_path(tmp_path, 50, sealed=True).exists()

    add_events(tmp_path, "run-2", segment=3, sealed=True)  # a smaller number than 50
    sent = forwarder.run_once()

    assert sent == 1
    assert backend.received_ids == ["run-1", "run-2"]
    assert not segment_path(tmp_path, 3, sealed=True).exists()


# the same, but with the forwarder in the middle of a file when the new file with the smaller number appears
def test_a_file_with_a_smaller_number_than_the_one_in_progress_is_not_deleted_unsent(tmp_path: Path) -> None:
    backend = FakeBackend(201)
    forwarder = make_forwarder(tmp_path, backend)
    add_events(tmp_path, "old-1", "old-2", segment=50, sealed=False)
    forwarder.run_once()  # the cursor points into file 50

    add_events(tmp_path, "new-1", segment=3, sealed=True)
    forwarder.run_once()

    assert "new-1" in backend.received_ids
    assert not segment_path(tmp_path, 3, sealed=True).exists()


def test_a_position_in_a_file_that_is_gone_is_harmless(tmp_path: Path) -> None:
    backend = FakeBackend(201)
    forwarder = make_forwarder(tmp_path, backend)
    forwarder.save_cursor(7, 12345)  # the file 7 does not exist anymore
    add_events(tmp_path, "e1", segment=8, sealed=True)

    assert forwarder.run_once() == 1

    assert backend.received_ids == ["e1"]


# the SDK can seal or remove a file between the moment the forwarder lists the files and the moment it opens one
def test_a_file_that_disappears_after_it_was_listed_is_not_an_error(tmp_path: Path) -> None:
    forwarder = make_forwarder(tmp_path, FakeBackend(201))
    gone = segment_path(tmp_path, 1, sealed=False)
    forwarder.list_segments = lambda: [(1, gone, False)]  # type: ignore[method-assign]

    assert forwarder.run_once() == 0


def test_the_cursor_points_behind_the_last_delivered_line(tmp_path: Path) -> None:
    forwarder = make_forwarder(tmp_path, FakeBackend(201))
    add_events(tmp_path, "e1", "e2", segment=1, sealed=False)

    forwarder.run_once()

    assert forwarder.read_cursor() == (1, segment_path(tmp_path, 1, sealed=False).stat().st_size)


# helper classes and methods

# a fake backend. it answers with the given status codes one after the other,
# the last one is repeated, where none means "the network is down" (no answer at all)
class FakeBackend:

    # unresponsive backend
    def __init__(self, *statuses: int | None) -> None:
        self.statuses = list(statuses)
        self.received_ids: list[str] = []

    # any response
    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.received_ids.append(json.loads(request.content)["event_id"])
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        if status is None:
            raise httpx.ConnectError("backend is down", request=request)
        return httpx.Response(status)


# create a forwarder that would be sending events from the queue folder to backend
def make_forwarder(tmp_path: Path, backend: FakeBackend, **settings: Any) -> Forwarder:
    client = httpx.Client(transport=httpx.MockTransport(backend))
    return Forwarder(
        str(tmp_path / "queue"), "http://backend", str(tmp_path / "state"), client=client, **settings
    )


# the path of a file of the queue folder: queue_<start time>.jsonl.open is written to, queue_<start time>.jsonl is sealed
def segment_path(tmp_path: Path, segment: int, sealed: bool) -> Path:
    return tmp_path / "queue" / (f"queue_{segment}.jsonl" if sealed else f"queue_{segment}.jsonl.open")


# mock SDK that adds one event at a time to a segment
def add_events(tmp_path: Path, *event_ids: str, segment: int = 1, sealed: bool = False) -> None:
    path = segment_path(tmp_path, segment, sealed)
    path.parent.mkdir(exist_ok=True)
    with path.open("a") as file:
        for event_id in event_ids:
            file.write(json.dumps({"event_id": event_id}) + "\n")

# adds text that is not an event to the open segment
def add_raw_text(tmp_path: Path, text: str) -> None:
    path = segment_path(tmp_path, 1, sealed=False)
    path.parent.mkdir(exist_ok=True)
    with path.open("a") as file:
        file.write(text)

# used to detect dead letters
def read_dead_letters(tmp_path: Path) -> list[dict[str, Any]]:
    dead_letter_file = tmp_path / "state" / "dead_letter.jsonl"
    return [json.loads(line) for line in dead_letter_file.read_text().splitlines()]
