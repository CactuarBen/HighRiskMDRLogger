#!/usr/bin/env python3
"""Follows the queue folder of the SDK and prints every event as soon as it is written (the capture, live).

Only what is in the queue is shown, so this is exactly what leaves the application: the hash of the input, the
minimised prediction and the preprocessing, never the raw input.
"""
import json
import os
import re
import sys
import time

GREEN, RED, YELLOW, DIM, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[0m"
FILE_NAME = re.compile(r"^queue_(\d+)\.jsonl(\.open)?$")


def files(queue_dir: str) -> dict[str, str]:
    """run id -> current path (a file is renamed from .jsonl.open to .jsonl when it is sealed)"""
    found: dict[str, str] = {}
    if not os.path.isdir(queue_dir):
        return found
    for name in os.listdir(queue_dir):
        match = FILE_NAME.match(name)
        if match:
            found[match.group(1)] = os.path.join(queue_dir, name)
    return found


def show(line: str) -> None:
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        print(f"{RED}half-written line ignored:{RESET} {line[:60]}")
        return
    session = event.get("clinical_session", {})
    result = session.get("inference_result", {})
    failed = result.get("status") == "failed"
    when = str(event.get("timestamp", ""))[11:19]
    steps = ",".join(step.get("name", "?") for step in session.get("preprocessing", [])) or "-"
    colour = RED if failed else GREEN
    outcome = result.get("error_message") if failed else f"{result.get('prediction')} conf={result.get('confidence')}"
    print(f"{DIM}{when}{RESET} {colour}{result.get('status', '?'):7}{RESET} "
          f"{session.get('input_data_hash', '')[:15]}... {outcome} {DIM}steps={steps} "
          f"{result.get('execution_time_ms', 0):.0f} ms{RESET}", flush=True)


def main() -> None:
    queue_dir = sys.argv[1] if len(sys.argv) > 1 else "queue"
    from_start = "--from-start" in sys.argv
    positions: dict[str, int] = {}
    paths: dict[str, str] = {}
    first = True
    print(f"{DIM}watching {os.path.abspath(queue_dir)}: new events appear here the moment they are written{RESET}", flush=True)
    while True:
        for run_id, path in sorted(files(queue_dir).items()):
            if run_id not in positions:
                positions[run_id] = 0 if (from_start or not first) else os.path.getsize(path)
                if not first:
                    print(f"{YELLOW}new queue file {os.path.basename(path)}{RESET}", flush=True)
            elif paths.get(run_id) != path and run_id in paths:
                print(f"{YELLOW}sealed: {os.path.basename(paths[run_id])} -> {os.path.basename(path)}{RESET}", flush=True)
            paths[run_id] = path
            with open(path, "rb") as handle:
                handle.seek(positions[run_id])
                chunk = handle.read()
            complete = chunk.rfind(b"\n") + 1      # only whole lines: a half-written line waits for its end
            for raw in chunk[:complete].decode("utf-8", errors="replace").splitlines():
                if raw.strip():
                    show(raw)
            positions[run_id] += complete
        first = False
        time.sleep(0.3)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
