import atexit
import re
import time
from pathlib import Path

from .model.compliance_object import ComplianceObject

# every run of the application writes its events into a file of its own in the queue folder:
# queue_1730000000.jsonl.open is written to, the number is the start time of the run (unix time).
# when the run ends the file is renamed to queue_1730000000.jsonl (sealed) and nothing is written to it anymore.
# there is one writer per queue folder
OPEN_SUFFIX = ".open"
FILE_NAME = re.compile(r"queue_(\d+)\.jsonl(\.open)?")


class ComplianceLogger:

    # set up the logger: seals the file that a run which did not end properly (crash, power loss) left behind
    # and starts the file of this run
    def __init__(self, queue_dir: str | Path) -> None:
        self.queue_dir = Path(queue_dir)
        self.queue_dir.mkdir(parents=True, exist_ok=True)

        for path in self.queue_dir.iterdir():
            match = FILE_NAME.fullmatch(path.name)
            if match and match.group(2):
                self.seal(path)

        self.path = self.queue_dir / f"queue_{self.next_start_time()}.jsonl{OPEN_SUFFIX}"
        self.path.touch()
        atexit.register(self.close)  # the file is sealed when the process ends normally

    # the number in the name is the time the file was started, and it is later than the number of every file that
    # exists. so the files always sort in the order they were written, also when two runs start in the same second
    # or the clock of the device was set back
    def next_start_time(self) -> int:
        matches = [FILE_NAME.fullmatch(path.name) for path in self.queue_dir.iterdir()]
        numbers = [int(match.group(1)) for match in matches if match]
        return max(int(time.time()), max(numbers, default=0) + 1)

    # a file without events is removed, any other is renamed from .jsonl.open to .jsonl: the forwarder sees from the
    # name that nothing is written to it anymore, so it can delete it once everything in it is delivered
    @staticmethod
    def seal(path: Path) -> None:
        if not path.exists():
            return
        if path.stat().st_size == 0:
            path.unlink()
        else:
            path.rename(path.with_suffix(""))

    # append one event to the file of this run as a single line of json
    def write_event(self, event: ComplianceObject) -> None:
        if not self.path.exists():
            raise RuntimeError("the queue file of this logger is sealed, create a new ComplianceLogger")
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(event.model_dump_json() + "\n")

    # shut the logger down: seals the file of this run
    def close(self) -> None:
        self.seal(self.path)
