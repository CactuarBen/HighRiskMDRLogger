#!/usr/bin/env python3
"""The auditor's view of the demo: asks the backend, and tries to tamper with the database.

    events [N] | show ID | verify [ID|all] | decisions [ID] | stats | model
    tamper | tamper-admin | restore | purge-dry-run

ID can be the first characters of an event id, or 'latest'.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import httpx

URL = os.environ.get("DEMO_URL", "http://127.0.0.1:8000")
STATE = Path(os.environ.get("DEMO_STATE", "."))
DB, BACKUP = STATE / "audit.db", STATE / "audit.db.bak"
GREEN, RED, YELLOW, BOLD, DIM, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[1m", "\033[2m", "\033[0m"


def get(path: str, **params: object) -> object:
    try:
        response = httpx.get(f"{URL}{path}", params=params, timeout=5.0)
    except httpx.TransportError:
        sys.exit(f"{RED}the backend does not answer at {URL}. Is it running? (outage-start){RESET}")
    if response.status_code != 200:
        sys.exit(f"{RED}{response.status_code}: {response.text}{RESET}")
    return response.json()


def resolve(text: str | None) -> str:
    """'latest' or the first characters of an event id -> the full event id"""
    events = get("/events", limit=1000)
    if not events:
        sys.exit("no events stored yet: run  session")
    if text in (None, "latest"):
        return events[0]["event_id"]
    matches = [event["event_id"] for event in events if event["event_id"].startswith(text)]
    if len(matches) != 1:
        sys.exit(f"{len(matches)} events start with '{text}'")
    return matches[0]


def events(limit: int = 10) -> None:
    rows = get("/events", limit=limit)
    print(f"{BOLD}{'time':8}  {'event':8}  {'status':7}  {'conf':5}  {'label':8}  {'controller'}{RESET}")
    for row in rows:
        prediction = row["prediction"] or {}
        colour = RED if row["status"] == "failed" else GREEN
        confidence = "-" if row["confidence"] is None else f"{row['confidence']:.2f}"
        print(f"{row['timestamp'][11:19]}  {row['event_id'][:8]}  {colour}{row['status']:7}{RESET}  "
              f"{confidence:5}  {prediction.get('label', '-'):8}  {row['data_controller_id']}")
    print(f"{DIM}{len(rows)} shown, newest first. Every row carries an HMAC signature over all its fields.{RESET}")


def show(text: str | None) -> None:
    print(json.dumps(get(f"/events/{resolve(text)}"), indent=2))


def check(event_id: str) -> bool:
    valid = get(f"/events/{event_id}/verify")["signature_valid"]
    print(f"{event_id[:8]}  {GREEN + 'signature valid' if valid else RED + 'SIGNATURE INVALID: tampered'}{RESET}")
    return bool(valid)


def verify(text: str | None) -> None:
    if text == "all":
        results = [check(row["event_id"]) for row in get("/events", limit=1000)]
        for row in get("/events", limit=1000):
            for record in get(f"/oversight/override/{row['event_id']}"):
                valid = get(f"/oversight/record/{record['record_id']}/verify")["signature_valid"]
                print(f"  decision {record['record_id'][:8]}  {GREEN + 'valid' if valid else RED + 'INVALID'}{RESET}")
                results.append(bool(valid))
        print(f"{BOLD}{sum(results)} of {len(results)} signatures valid{RESET}")
    else:
        check(resolve(text))


def decisions(text: str | None) -> None:
    for record in get(f"/oversight/override/{resolve(text)}"):
        verb = "OVERRIDDEN" if record["override_flag"] else "accepted"
        print(f"{record['verified_at'][11:19]}  {record['human_verifier_id']}  {verb}  {record['override_justification'] or ''}")


def stats() -> None:
    print(json.dumps(get("/stats"), indent=2))


def model() -> None:
    print(json.dumps(get("/metadata/model/demo-model"), indent=2))
    print(f"{DIM}changelog:{RESET}", json.dumps(get("/metadata/model/demo-model/changelog")))


def tamper() -> None:
    """the same thing a careless or malicious person would try: change a stored event"""
    event_id = resolve("latest")
    print(f"trying: UPDATE audit_logs SET confidence = 0.99 WHERE event_id = '{event_id[:8]}...'")
    connection = sqlite3.connect(DB)
    try:
        connection.execute("UPDATE audit_logs SET confidence = 0.99 WHERE event_id = ?", (event_id,))
        connection.commit()
        print(f"{RED}the update went through: the write-once trigger is missing!{RESET}")
    except sqlite3.DatabaseError as error:
        print(f"{GREEN}refused by the database itself:{RESET} {error}")
    finally:
        connection.close()


def tamper_admin() -> None:
    """an administrator can drop the trigger: the signature is the second line of defence"""
    event_id = resolve("latest")
    shutil.copy2(DB, BACKUP)
    print(f"{DIM}database copied to {BACKUP.name}: restore puts it back{RESET}")
    connection = sqlite3.connect(DB)
    try:
        connection.execute("DROP TRIGGER IF EXISTS audit_logs_no_update")
        connection.execute("UPDATE audit_logs SET confidence = 0.99, execution_time_ms = 1 WHERE event_id = ?", (event_id,))
        connection.commit()
    finally:
        connection.close()
    print(f"{YELLOW}as an administrator: dropped the trigger and changed the confidence of {event_id[:8]}{RESET}")
    print("now verify it:")
    check(event_id)
    print(f"{DIM}run  restore  to put the database back{RESET}")


def restore() -> None:
    if not BACKUP.exists():
        sys.exit("nothing to restore (tamper-admin makes the copy)")
    shutil.copy2(BACKUP, DB)
    BACKUP.unlink()
    print(f"{GREEN}database restored{RESET}")
    check(resolve("latest"))


def purge_dry_run() -> None:
    environment = dict(os.environ, SIGNING_KEY=(STATE / "signing.key").read_text().strip())
    subprocess.run([sys.executable, "-m", "compliance_backend.purge", "--dry-run"], cwd=STATE, env=environment, check=False)


def main() -> None:
    command, argument = (sys.argv[1] if len(sys.argv) > 1 else ""), (sys.argv[2] if len(sys.argv) > 2 else None)
    commands = {
        "events": lambda: events(int(argument) if argument else 10),
        "show": lambda: show(argument), "verify": lambda: verify(argument or "latest"),
        "decisions": lambda: decisions(argument), "stats": stats, "model": model,
        "tamper": tamper, "tamper-admin": tamper_admin, "restore": restore, "purge-dry-run": purge_dry_run,
    }
    if command not in commands:
        sys.exit(__doc__)
    commands[command]()


if __name__ == "__main__":
    main()
