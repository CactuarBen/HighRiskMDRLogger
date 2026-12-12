import json
import logging
import os
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx

from compliance_forwarder.model.outcome import Outcome

logger = logging.getLogger(__name__)

# the files the SDK writes, one per run of the application: queue_1730000000.jsonl.open is still written to,
# queue_1730000000.jsonl is sealed (the run ended, the file never changes). the number is the start time of the run
FILE_NAME = re.compile(r"queue_(\d+)\.jsonl(\.open)?")

# reads the segments of the queue folder and parses events to send to backend
class Forwarder:

    def __init__(
        self,
        queue_dir: str,
        backend_url: str,
        state_dir: str,
        client: httpx.Client | None = None,
        poll_seconds: float = 1.0,
        backoff_start_seconds: float = 1.0,
        backoff_max_seconds: float = 60.0,
    ) -> None:
        self.queue_dir = Path(queue_dir)
        self.url = backend_url.rstrip("/") + "/events"
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.cursor_file = self.state_dir / "cursor.txt"
        self.dead_letter_file = self.state_dir / "dead_letter.jsonl"

        self.owns_client = client is None
        self.client = client if client is not None else httpx.Client(timeout=5.0)

        self.poll_seconds = poll_seconds
        self.backoff_start_seconds = backoff_start_seconds
        self.backoff_max_seconds = backoff_max_seconds
        self.failures = 0

    # where the forwarder stopped: the number in the name of the file it was reading and how many bytes of it were
    # handled. (0, 0) means it was not in the middle of a file
    def read_cursor(self) -> tuple[int, int]:
        if not self.cursor_file.exists():
            return 0, 0
        segment, offset = self.cursor_file.read_text(encoding="utf-8").split()
        return int(segment), int(offset)

    # written to .tmp first and then renamed, so a crash can not leave half a cursor behind
    def save_cursor(self, segment: int, offset: int) -> None:
        temporary_file = self.cursor_file.with_suffix(".tmp")
        temporary_file.write_text(f"{segment} {offset}", encoding="utf-8")
        os.replace(temporary_file, self.cursor_file)

    # the files in the queue folder, oldest first, as (number, path, sealed)
    def list_segments(self) -> list[tuple[int, Path, bool]]:
        if not self.queue_dir.exists():
            return []
        segments: list[tuple[int, Path, bool]] = []
        for path in self.queue_dir.iterdir():
            match = FILE_NAME.fullmatch(path.name)
            if match:
                segments.append((int(match.group(1)), path, match.group(2) is None))
        return sorted(segments)

    # a line the backend will never accept is kept here, so it is not lost and does not block the lines behind it
    def dead_letter(self, line: str, reason: str) -> None:
        record = {
            "dead_lettered_at": datetime.now(UTC).isoformat(),
            "reason": reason,
            "line": line,
        }
        with self.dead_letter_file.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record) + "\n")
        logger.error("event dead-lettered: %s", reason)

    # sent (2XX): the backend stored it successfully!
    # retry (5XX): network error or server error, try the same line again later in some time
    # rejected (4XX): the backend refuses to accept the event, repeating would do the same -> deadletter!
    def send(self, line: str) -> Outcome:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            self.dead_letter(line, "not valid json")
            return Outcome.REJECTED

        try:
            response = self.client.post(self.url, json=event)
        except httpx.HTTPError as error:
            logger.warning("backend not reachable: %s", error)
            return Outcome.RETRY

        if response.is_success:
            return Outcome.SENT

        if response.is_client_error:
            self.dead_letter(line, f"backend answered {response.status_code}")
            return Outcome.REJECTED

        # account for information (1XX), redirects (3XX) etc
        logger.warning("backend answered %s, will retry", response.status_code)
        return Outcome.RETRY

    # sends the lines of one segment, starting at the byte position start. the file is read line by line,
    # so the memory use does not depend on the size of the segment.
    # returns how many events the backend stored and whether the pass has to stop because a line needs a retry
    def send_segment(self, number: int, path: Path, start: int, sealed: bool) -> tuple[int, bool]:
        sent = 0
        offset = start
        with path.open("rb") as file:
            file.seek(start)
            for raw_line in file:
                # the last line of the open segment may be half written, the rest of it comes next pass
                if not raw_line.endswith(b"\n") and not sealed:
                    break
                line = raw_line.decode("utf-8")
                if line.strip():
                    outcome = self.send(line)
                    if outcome == Outcome.RETRY:
                        return sent, True
                    if outcome == Outcome.SENT:
                        sent += 1
                offset += len(raw_line)
                self.save_cursor(number, offset)
        return sent, False

    # one pass over the new events, returns how many events the backend stored.
    # nothing is ever deleted because of its number or its place in the order, only because it was delivered:
    # a file that is not the one the cursor points to has not been touched yet, whatever number it has
    def run_once(self) -> int:
        cursor_number, offset = self.read_cursor()
        sent = 0

        for number, path, sealed in self.list_segments():
            start = offset if number == cursor_number else 0
            try:
                count, retry = self.send_segment(number, path, start, sealed)
            except FileNotFoundError:
                # the SDK sealed or removed the file after it was listed, the next pass lists the files again
                return sent
            sent += count
            if retry:
                self.failures += 1
                return sent

            # the open file is the newest one and the SDK still writes to it, so there is nothing after it
            if not sealed:
                break

            # sealed and all of it delivered. the position is forgotten first and the file deleted after that,
            # so a crash in between sends the file again (the backend ignores duplicates), but never loses an event
            self.save_cursor(0, 0)
            path.unlink()

        self.failures = 0
        return sent

    # delay increasing if the backend is TEMPORARILY down
    def next_delay(self) -> float:
        if self.failures == 0:
            return self.poll_seconds
        delay = self.backoff_start_seconds * 2 ** (self.failures - 1)
        return min(delay, self.backoff_max_seconds)

    def run_forever(
        self,
        stop: Callable[[], bool] = lambda: False,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        while not stop():
            self.run_once()
            sleep(self.next_delay())

    def close(self) -> None:
        if self.owns_client:
            self.client.close()
