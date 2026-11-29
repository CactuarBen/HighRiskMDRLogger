# Demonstration for the curator

A live demonstration of the compliance logging prototype on a Raspberry Pi. The curator connects over SSH, plays a
clinician in a treatment session, and watches the capture happen: what the application writes, what the forwarder
delivers, what the backend signs and stores, and what an auditor can check afterwards.

**The AI model is simulated.** It ignores the scan and answers from a fixed script. This demonstration shows the
logging, not a diagnosis, and nothing here was tested against a real model such as MONAI (see chapter 8 of the thesis).

## What you see

One tmux window with four panes:

```
+---------------------------+--------------------------------------+
| BACKEND                   |                                      |
| signs, stores, answers    |                                      |
+---------------------------+  OPERATOR                            |
| FORWARDER                 |  you are the clinician and the       |
| delivers the queue        |  auditor: type the commands here     |
+---------------------------+                                      |
| CAPTURE                   |                                      |
| events as the SDK writes  |                                      |
| them, live                |                                      |
+---------------------------+--------------------------------------+
```

## Setup (once, on the Raspberry Pi)

```bash
sudo apt install tmux python3-venv git
git clone <this repository> && cd HighRiskMDRLogger/demo
./demo.sh setup          # creates demo/.venv and installs the four components
```

The code needs Python 3.11 or newer (it uses `datetime.UTC`); the repository's CI runs 3.14. If Raspberry Pi OS ships an
older one, install a newer one (for example with `uv venv --python 3.14 demo/.venv`) and run `./demo.sh setup` again.
It was written and tested on a Linux PC with Python 3.14; it has not been run on a Raspberry Pi yet, so do one
complete run yourself before the curator connects.

## Running it

```bash
./demo.sh start                  # starts backend, forwarder and the live queue in tmux
./demo.sh attach                 # joins the window (Ctrl-b d leaves it, the demo keeps running)
./demo.sh attach --read-only     # a second person can watch without being able to type
./demo.sh status                 # is it running?
./demo.sh reset                  # removes the database and the queue: a clean start for the next run
./demo.sh stop
```

Everything lives in `demo/state/` (database, queue, signing key). `reset` keeps the signing key.

## Script for the curator (about 12 minutes)

Type the commands in the OPERATOR pane. `help` shows the list at any time.

1. **Start a treatment session.** Type `session`. For each scan the model gives a recommendation and you decide.
   Accept scan 1, override scan 2 (type a justification, it is required), and note that scan 3 fails.
   *What happens:* the CAPTURE pane shows every event the moment it is written to the queue; the FORWARDER pane shows
   it being delivered; the BACKEND pane shows the request arriving.
2. **Look at what was captured.** `events`, then `show latest`.
   *What it proves:* the event has a hash of the input, the model name and version, the confidence, the time the model
   took, the preprocessing steps, who is responsible for the data (`data_controller_id`) and a signature. The scan itself
   is not stored (AI Act Art. 12, GDPR Art. 5(1)(c)).
3. **Pseudonymisation of the input.** The scan in the OPERATOR pane never appears in the CAPTURE pane, only its SHA-256
   hash. *What it proves:* the input is pseudonymised before it leaves the application (GDPR Art. 25(1)); the
   prediction is stored as the model returned it. The failed scan is recorded as an event too (AI Act Art. 12(1)).
4. **The clinician's decisions.** `decisions latest`, and `stats`. *What it proves:* an accept or override with its
   justification is signed and stored in a table of its own (AI Act Art. 14(4), GDPR Art. 22), and the override rate
   per model version can be reconstructed (MDCG 2025-6 Q21). `model` shows what the manufacturer states about the
   model (AI Act Art. 13(3)).
5. **Check the signatures.** `verify all`. *What it proves:* the backend signs the stored values again and compares them
   with the stored signature (PLD Art. 10).
6. **Try to tamper.** `tamper`: the database itself refuses to change a stored event. Then `tamper-admin`: an
   administrator drops the trigger and changes the confidence of the latest event. `verify latest` now says
   *SIGNATURE INVALID*. `restore` puts the database back. *What it proves:* write-once storage is the first line of
   defence and the signature is the second.
7. **Break the backend.** `outage-stop`, then `session --auto --scans 2`. The FORWARDER pane shows it retrying with
   growing delays, `queue-files` shows the events waiting on disk. `outage-start`: the events arrive, `events` shows them.
   *What it proves:* a backend failure never reaches the medical application and no event is lost. (The
   clinician's decision is sent straight to the backend, so decisions made during the outage are not recorded: a known
   limitation.)
8. **Cut the power.** `session --crash-after 2` kills the application after two scans. `queue-files` shows the queue file
   still open (`.jsonl.open`). Start `session --auto --scans 1`: the CAPTURE pane shows the old file being sealed.
   *What it proves:* a crash leaves the captured events intact.
9. **Retention.** `purge-dry-run` shows what the purge would delete (nothing: events are kept 180 days).

## What this demonstration does not show

- No authentication: anyone who can reach the backend can write events and decisions, and the clinician identity is
  self-asserted (thesis section 9.2). The backend therefore listens on `127.0.0.1` only.
- No TLS and no encryption at rest; PostgreSQL is not supported (SQLite only); the input hash is plain SHA-256.
- The SDK does not call `fsync`, so a real power cut can lose the newest events; the `kill -9` in step 8 does not
  show that.
- Times are UTC.

## Letting the curator in over SSH

- Use key-based SSH and a separate user (for example `curator`) that owns a copy of the repository. Do not open the
  backend port: it is bound to `127.0.0.1` and is reachable from inside the SSH session only.
- Better still, run `./demo.sh attach --read-only` yourself and let the curator watch (screen share or a second SSH
  session with `--read-only`), then hand over the keyboard for the tamper steps.
- `./demo.sh reset` between runs. The signing key is generated on first start and never leaves `demo/state/`.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| `tmux is missing` | `sudo apt install tmux` |
| `Python 3.11 or newer is needed` | install a newer Python (see Setup) |
| typing does nothing | the pane is in scroll mode (a scroll or click did it): press `q`. Check that the OPERATOR pane is the active one: `Ctrl-b o` moves to the next pane |
| the BACKEND pane shows `address already in use` | another backend uses port 8000: `./demo.sh stop`, then start again, or use another port: `DEMO_PORT=8011 ./demo.sh start` |
| `the backend does not answer` | `outage-start`, or `./demo.sh status` |
| strange state after experiments | `./demo.sh reset`, then `./demo.sh start` |

## Files

| File | What it is |
| --- | --- |
| `demo.sh` | launcher: setup, start, attach, stop, reset, outage-stop, outage-start |
| `setup.sh` | creates `.venv` and installs the four components |
| `treatment_session.py` | the simulated treatment session (adapter, simulated model, clinician's decisions) |
| `watch_queue.py` | the CAPTURE pane: follows the queue folder |
| `audit_tools.py` | the auditor's commands and the tamper steps |
| `operator.rc`, `banner.txt` | the shell of the OPERATOR pane |
| `env.sh` | folders, address and signing key; `DEMO_STATE`, `DEMO_VENV`, `DEMO_PORT`, `DEMO_URL`, `DEMO_SESSION` and `DEMO_MOUSE` (default `off`) can be overridden |
