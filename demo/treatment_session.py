#!/usr/bin/env python3
"""A simulated treatment session: you play the clinician.

For every scan the application hands the image to the AI model, the compliance adapter records the inference in the
queue, and the clinician decides: accept the recommendation or override it. The decision goes to the backend, where
it is signed and stored in a table of its own.

THE MODEL IS SIMULATED. It ignores the scan and answers from a fixed script. It is not a medical device.
"""
import argparse
import os
import random
import signal
import sys
import time

import httpx
from compliance_adapter.adapter import ComplianceAdapter

URL = os.environ.get("DEMO_URL", "http://127.0.0.1:8000")
MODEL_NAME, MODEL_VERSION = "demo-model", "1.0"
PREPROCESSING = [
    {"name": "Resize", "parameters": {"spatial_size": [96, 96, 96]}},
    {"name": "Normalize", "parameters": {"mean": 0.0, "std": 1.0}},
]
GREEN, RED, YELLOW, BOLD, DIM, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[1m", "\033[2m", "\033[0m"


def say(text: str = "", colour: str = "") -> None:
    print(f"{colour}{text}{RESET}" if colour else text, flush=True)


def register_model(client: httpx.Client) -> None:
    """states what the manufacturer says about the model (AI Act Article 13(3)); a version can be registered once"""
    metadata = {
        "model_name": MODEL_NAME,
        "model_version": MODEL_VERSION,
        "intended_purpose": "Demonstration only: simulated triage of chest scans. Not a medical device.",
        "accuracy_benchmark": 0.91,
        "robustness_score": 0.84,
        "limitations": "The model is simulated: its output follows a script and says nothing about the scan.",
        "foreseeable_risks": "Anyone who mistakes the demonstration for a diagnostic tool.",
        "change_note": "First version, used for the demonstration.",
    }
    try:
        response = client.post(f"{URL}/metadata/model", json=metadata)
    except httpx.TransportError:
        say("backend not reachable: the model metadata could not be registered", YELLOW)
        return
    if response.status_code == 201:
        say(f"registered {MODEL_NAME} {MODEL_VERSION} with the backend (intended purpose, benchmark, limitations)", DIM)
    elif response.status_code != 409:
        say(f"model metadata refused: {response.status_code} {response.text}", YELLOW)


LABELS = ["healthy", "tumor", "tumor", "healthy", "healthy", "tumor"]     # the "model" reads this script, not the scan


def simulated_model(rng: random.Random, scan: int, fail: bool) -> tuple[dict, float]:
    time.sleep(1.0)     # the model "thinks"
    if fail:
        raise RuntimeError("simulated model failure: out of memory on the accelerator")
    prediction = {
        "label": LABELS[(scan - 1) % len(LABELS)],
        # free text that names a patient: the adapter is told to keep only the label, so this never reaches the queue
        "patient_note": "Jane Example, born 1971, asks to see her results",
    }
    return prediction, round(rng.uniform(0.6, 0.99), 2)


def ask_decision(auto: bool, scan: int) -> tuple[bool, str | None]:
    """returns (overridden, justification)"""
    if auto:
        if scan == 2:
            return True, "Image quality too low, the scan must be repeated"
        return False, None
    while True:
        choice = input(f"{BOLD}accept (a) or override (o)? {RESET}").strip().lower()
        if choice in ("a", "accept"):
            return False, None
        if choice in ("o", "override"):
            reason = input("justification (required for an override): ").strip()
            if reason:
                return True, reason
            say("an override needs a justification", YELLOW)


def wait_for_event(client: httpx.Client, event_id: str, seconds: float = 20.0) -> bool:
    """the forwarder delivers asynchronously: wait until the backend has the event"""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if client.get(f"{URL}/events/{event_id}").status_code == 200:
                return True
        except httpx.TransportError:
            return False        # the backend is down: no point in waiting, the event is safe in the queue
        time.sleep(0.5)
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description="simulated treatment session")
    parser.add_argument("--scans", type=int, default=5)
    parser.add_argument("--auto", action="store_true", help="no questions: accept, except an override of scan 2")
    parser.add_argument("--fail-scan", type=int, default=3, help="the model fails on this scan (0: never)")
    parser.add_argument("--crash-after", type=int, default=0, help="kill this process after N scans (a power cut)")
    parser.add_argument("--clinician", default="dr-example")
    parser.add_argument("--controller", default="hospital-demo", help="data_controller_id: who is responsible")
    parser.add_argument("--queue-dir", default="queue")
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    say("== Treatment session (SIMULATED MODEL: scripted output, not a medical device) ==", BOLD)
    adapter = ComplianceAdapter(args.queue_dir, MODEL_NAME, MODEL_VERSION, args.controller, prediction_keys={"label"})
    with httpx.Client(timeout=5.0) as client:
        register_model(client)
        for scan in range(1, args.scans + 1):
            say(f"\n-- scan {scan} of {args.scans}: patient-{scan} --", BOLD)
            data = rng.randbytes(2048)          # stands for the image: it is hashed, never stored
            adapter.start(data, preprocessing=PREPROCESSING)
            try:
                prediction, confidence = simulated_model(rng, scan, fail=scan == args.fail_scan)
            except RuntimeError as error:
                adapter.error(error)
                say(f"model failed: {error}", RED)
                say("the failed inference is an event too (AI Act Art. 12(1)): see the CAPTURE pane", DIM)
                continue
            event_id = adapter.finish(prediction, confidence)
            say(f"model output   : {prediction}  confidence {confidence}")
            say(f"captured event : {event_id}", GREEN)
            say("stored in the queue: only the label (the free text with the patient's name is dropped) and a hash of the scan", DIM)

            if args.crash_after and scan >= args.crash_after:
                say("\nPOWER CUT (kill -9): the queue file is not closed", RED)
                os.kill(os.getpid(), signal.SIGKILL)

            overridden, reason = ask_decision(args.auto, scan)
            say("waiting for the forwarder to deliver the event ...", DIM)
            if not wait_for_event(client, event_id):
                say("the event has not reached the backend (is it running?). It is safe in the queue; "
                    "this decision is NOT recorded.", YELLOW)
                continue
            response = client.post(f"{URL}/oversight/override", json={
                "event_id": event_id, "human_verifier_id": args.clinician,
                "override_flag": overridden, "override_justification": reason})
            if response.status_code == 201:
                verb = "OVERRIDDEN" if overridden else "accepted"
                say(f"decision {verb} by {args.clinician}: signed and stored (AI Act Art. 14(4), GDPR Art. 22)", GREEN)
            else:
                say(f"decision refused: {response.status_code} {response.text}", RED)
    say("\nsession finished. Now look at it as the auditor:  events   verify all   decisions latest   stats", BOLD)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        say("\nsession interrupted", YELLOW)
        sys.exit(130)
