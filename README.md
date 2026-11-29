# HighRiskMDRLogger
A standalone prototype for logging the runtime events of the AI-enabled Medical Devices. Satisfies the EU AI Act, MDR (MDAI 2025), GDPR, PLD directives. Subjected to changes.

# Components
The components should be exported into the project under question via little to no changes, the only element that requires configuration is the compliance adapter that is meant to receive the desired outputs from the AI-enabled application

## Project Specific Adapter (01-compliance-adapter)
A dummy adapter for the existing projects, that would attach to the main application doing processing, and demonstrating the contract against a real framework.
It is created with `ComplianceAdapter(queue_dir, model_name, model_version, data_controller_id)`. The `data_controller_id` names who is responsible for the data (for example the hospital) and goes into every event. An empty or blank value is refused when the adapter is created, so no event can be logged without it.

`adapter.start(input_bytes, preprocessing=[{"name": "Resize", "parameters": {...}}, ...])` records the transforms that were applied to the input before the model saw it (AI Act Annex IV point 2(d)), in the order they ran in. The same list can be given to `@trace(..., preprocessing=[...])`. The steps are stored with the event (`preprocessing`, an empty list if none were given).

The prediction is stored as the model returned it; only the input is pseudonymised (SHA-256 hash, see the SDK). An application whose prediction can contain free text that names a patient must remove that text itself before it returns the prediction.

A failed inference is an event too (AI Act Article 12(1)): `adapter.error(exception)` writes an event with `status: failed`, the fingerprint of the input, the time it took and an `error_message` (`ExceptionType: message`, cut after 500 characters). It has no prediction and no confidence. It returns the id of that event, or `None` if `start()` was not called, because then there is no input to log. A successful event has `status: success`.

## Compliance Logging SDK (02-compliance-logging-sdk)
The interceptor SDK, which contains the ComplianceLogger and a @trace decorator, as well as the Objects that would contain the necessary data, namely: ComplianceObject, SystemMetadata, ClinicalSession, InferenceResult. No network code in contained in this component, every captured event is appended to a local queue that is later polled. 
The queue is a folder with one file per run of the application. When the logger starts it creates `queue_<start time>.jsonl.open` (the start time is unix time), and when the run ends it renames the file to `queue_<start time>.jsonl` (sealed): through `ComplianceLogger.close()`, or automatically when the process ends normally. 
A killed process (crash, power loss) cannot seal its file, so the next start of the logger seals it before it creates its own (TODO: implement a notification system to let the user know about corrupted jsonl file). A sealed file is never written to again, so the queue can be cleaned up instead of growing forever. The start time in each name is always later than that of every file already in the folder, so the files sort in the order of the runs even if the clock of the device was set back. There is one writer per queue folder. A run that never ends keeps writing into one file, which grows until the application is restarted. Automated tests were created to perform static-analysis test scans the files for any existing import statements dealing with connectivity and then fails to build if it detects any.

### The `@trace` decorator
`@trace(logger, model_name, model_version, data_controller_id)` records every call of a function as an event, without a change of the function. The function takes the input as `bytes` (first argument) and returns `(prediction, confidence)`:
```python
from compliance_logging_sdk.core import ComplianceLogger
from compliance_logging_sdk.tracing import trace

@trace(ComplianceLogger("queue"), "demo-model", "1.0", "hospital-demo")
def predict(image: bytes) -> tuple[dict, float]:
    ...
```
An exception of the function is written as a failed event and raised again. A failure of the logging itself (for example a full disk) never reaches the application: it goes to Python's log and the function returns its result as usual. The adapter (`start()` / `finish()` / `error()`) does the same without a decorator, for applications where the inference is not one function call.

### Sample lines in a file of the queue, written by ComplianceLogger.write_event:
```json
{"event_id":"131a2c6d-e9b3-4e1f-933b-70d36eb2a2f3","timestamp":"2026-10-29T00:41:23.391853Z","system":{"model_name":"demo-model","model_version":"1.0"},"clinical_session":{"input_data_hash":"sha256-2277f3ddd80c30d9a85a324facb482ab3c54062a30ebcf7956c4dc57670b82b2","inference_result":{"prediction":{"label":"healthy"},"confidence":0.79,"execution_time_ms":0.02968098851852119}},"data_controller_id":"hospital-demo"}
{"event_id":"831f1b80-7a02-484c-b03f-5ea61d613fc3","timestamp":"2026-10-29T00:41:23.391931Z","system":{"model_name":"demo-model","model_version":"1.0"},"clinical_session":{"input_data_hash":"sha256-c9220da099ae6381db577037e305d7ca942fa84609aa631471c6973a75d29485","inference_result":{"prediction":{"label":"tumor"},"confidence":0.67,"execution_time_ms":0.008660004823468626}},"data_controller_id":"hospital-demo"}
```

## Compliance Forwarder (03-compliance-forwarder)
The compliance forwarder is a standalone Python process that polls the SDK’s local queue. Once the payload is captured, it uses an HTTP post call to deliver the events to the backend. The queue is durable, since the files stay on the disk until they are delivered, meaning that if the forwarder or the backend is down, the events wait in the files.

The forwarder remembers where it stopped in a cursor file (`state/cursor.txt`: the start time in the name of the file it is reading and the byte position in it), so after a restart it carries on from there. It reads a file line by line, so its memory use does not depend on the size of the queue (about 28 MB at 10,000 and at 300,000 queued events, also with all 300,000 in one file, measured). Once every event of a sealed file is delivered, the forwarder deletes that file, so delivered events do not pile up on the device a second time. It never deletes a file because of its number or its place in the order, only because it was delivered. The permanent copy, and the retention period, belong to the backend.

Run it with `python -m compliance_forwarder.main --queue-dir queue --backend-url http://localhost:8000`.

2XX responses successfully deliver the payload to backend

Transient failures (connectivity errors, timeouts, 500 errors) are later re-tried with a continuously increasing time gap between them. 

If a 4XX response is received, then the event would be sent to the deadletter queue, since retrying that specific payload would fail identically forever and block the events that were following it.

1XX, 3XX and other responses are treated as warnings and processed same as transient issues (retry in some time)


## Compliance Backend (04-compliance-backend)  - main service, should be present on the medical device
The only part of the system that holds permanent records. 
It is a FastAPI service that gets the events from the forwarder, signs them, stores them and then an auditor can request them.

Chain of events:
1) Receives events through `POST /events` accepts the JSON the SDK wrote to the queue.
2) Ignores duplicates by checking `event_id`,so that the forwarder can resend an event after a timeout or a crash.
3) Signs each new event with an HMAC-SHA256 signature over every stored field (`event_id`, `timestamp`, `model_name`, `model_version`, `input_data_hash`, `prediction`, `confidence`, `execution_time_ms`, `status`, `error_message`, `preprocessing`, `data_controller_id` and `retention_expires_at`; the values are encoded as json, so text inside a prediction can not shift into another field), computed with a secret key stored at `SIGNING_KEY` env var (required, there is no default). Without the key nobody can produce a matching signature, so a stored row in which anything was changed no longer matches its signature.
4) Persists the event into a relational db. One row per event in the `audit_logs` table (SQLite, file `audit.db`). The row also gets `retention_expires_at`: the moment the backend received the event plus `RETENTION_DAYS` (default 180 days, the six-month minimum of AI Act articles 19 and 26; a value below 180, or one that is not a whole number, is refused and the backend does not start). It is counted from the moment of receipt and not from the event timestamp, because that comes from the clock of the device, which can be wrong.
5) Makes it possible to retrieve a specific id by eventId as well as allow filtering by model name, model version, time range, confidence range and clinician.
6) Lets an auditor check a stored event with `GET /events/{event_id}/verify`: the backend signs the stored values again and says whether the result matches the stored signature.
7) Refuses (`422`) an event without a `data_controller_id`, so every stored row says who is responsible for the data. The field is part of the signature, so changing it afterwards is detected by the verify route. A database created before this field existed has to be recreated (delete `audit.db`), and queue lines written before it existed are refused by the backend and end up in the forwarder dead letter file.
8) Keeps stored events write-once in the database itself: SQLite triggers refuse every `UPDATE` of `audit_logs`, and refuse every `DELETE` except one made by the purge command (`compliance_backend/write_once.py`), and then only for events whose retention period is over.

9) Registers the metadata of the model versions (`model_metadata` table): what the model is for, its validated performance, its limitations and what changed in each version, so that a deployer can see them and the history of versions (AI Act Article 13(3)). A registered version is write-once as well: the database refuses to change or delete it (a change is a new version), and the purge does not touch it.

10) Records the decision of the clinician about each recommendation in a table of its own (`oversight_records`), because the events themselves are write-once. A decision points to its event, is signed with the same HMAC key (over all of its fields, as json), is write-once in the database, and is kept for `RETENTION_DAYS` counted from the moment it was made; the purge command then deletes it and writes it to the purge log like an event. The event is not changed by a decision, so it still verifies. `human_verifier_id` is what the caller says: there is no authentication yet, so the identity of the clinician is self-asserted.

| Route | Answer |
|---|---|
| `POST /events` | `201` with the stored event, including its `signature` |
| `GET /events/{event_id}` | `200` with the event, `404` if the id is unknown |
| `GET /events/{event_id}/verify` | `200` with `{"event_id": ..., "signature_valid": true or false}`, `404` if the id is unknown |
| `GET /events?limit=100&offset=0` | `200` with one page of events, newest first. Optional filters: `model_name`, `model_version`, `from_time` (included), `to_time` (not included), `min_confidence`, `max_confidence`, `human_verifier_id` (the events this clinician made a decision about, accepted or overridden; AI Act Article 72); they are applied before the page is cut. `422` if a time or number is invalid, or if the range ends before it starts |
| `GET /stats` | `200` with one entry per model version, so that the performance of the system can be reconstructed over time (MDCG 2025-6 Q21): `event_count`, `failed_count`, `decided_count` (events a clinician decided about), `overridden_count`, `override_rate` (`overridden_count / decided_count`, `null` before anything was decided), `average_confidence`, `average_execution_time_ms` and `max_execution_time_ms`. The override numbers count events, not decisions. Optional filters: `model_name`, `model_version`, `from_time` (included), `to_time` (not included); ask for one period after the other to see the development over time. `422` if the range ends before it starts |
| `POST /metadata/model` | `201` with what the manufacturer states about a version of a model: `model_name`, `model_version`, `intended_purpose` (required), `accuracy_benchmark` and `robustness_score` (0 to 1, optional), `limitations`, `foreseeable_risks`, `change_note`. `409` if that version is already registered, `422` if something required is missing or a number is out of range |
| `POST /oversight/override` | `201` with the decision of a clinician about the recommendation of an event (AI Act Article 14(4)(d), GDPR Article 22): `event_id`, `human_verifier_id`, `override_flag` (true: overridden, false: accepted) and `override_justification`, which is required when `override_flag` is true. The backend adds `record_id`, `verified_at` (it can not be backdated), `signature` and `retention_expires_at`. `404` if the event is unknown, `422` if the clinician is missing or an override has no justification |
| `GET /oversight/override/{event_id}` | `200` with every decision about the event, oldest first (an event can have several, none replaces another), `404` if the event is unknown |
| `GET /oversight/clinician/{human_verifier_id}` | `200` with the decisions of one clinician, newest first, paged with `limit` and `offset` |
| `GET /oversight/record/{record_id}/verify` | `200` with `{"record_id": ..., "signature_valid": true or false}`, `404` if the id is unknown |
| `GET /metadata/model/{model_name}` | `200` with the version that was registered last (AI Act Article 13(3)(b)), `404` if the model is unknown |
| `GET /metadata/model/{model_name}/{model_version}` | `200` with one version, `404` if unknown |
| `GET /metadata/model/{model_name}/changelog` | `200` with the versions of the model, newest first, each with `registered_at` and its `change_note` (AI Act Article 13(3)(c)) |

Run it from the folder where `audit.db` should live:
```bash
SIGNING_KEY=<your secret> uvicorn compliance_backend.main:app --port 8000
```
`SIGNING_KEY` is required: there is no default key, because a default that is readable in the source code would make every signature forgeable. Without it (or with a blank value) the backend refuses to start, before it touches the database.

### Choosing the format of the answer
`EVENT_FORMAT` (optional) decides what `GET /events` and `GET /events/{event_id}` return: `compliance` (default) is the stored event as it is (the ComplianceObject fields), `fhir` is the same stored event as an HL7 FHIR R5 `AuditEvent` (a list is a `Bundle` of type `searchset`). Any other value stops the backend at start-up.
```
EVENT_FORMAT=fhir SIGNING_KEY=<your secret> uvicorn compliance_backend.main:app --port 8000
```
Only the answer changes. What is stored, the signature and `/verify` are the same in both formats, because the FHIR event is made from the stored row when it is asked for (the clinician decisions of the event become additional `agent` entries). The fields FHIR has no element for (model name and version, confidence, execution time, preprocessing, retention date, signature, override flag and justification) are carried as `entity.detail` or as extensions under `urn:compliance-logging:extension:`. A developer who prefers FHIR can extend `fhir_audit_event.py`, a developer who prefers the ComplianceObject changes nothing. The result is FHIR-shaped (the elements R5 requires are present) but it was not checked with the official FHIR validator, the signature is not a separate `Provenance` resource, and the codes `ai-inference` and the extension urls are this project's own.

### Checking a signature
`GET /events/{event_id}/verify` signs every stored field of the event again (see step 3 above) with the key in `SIGNING_KEY` and compares the result with the stored signature. An event with a changed value in any field, with no signature, or with a signature made with another key answers `signature_valid: false`.

### Retention and the purge
The events are kept until `retention_expires_at`. After that the purge command deletes them:
```bash
python -m compliance_backend.purge --dry-run      # only counts the events that are past their retention
python -m compliance_backend.purge                # deletes them
```
The same command also deletes the oversight records whose retention period is over (their line in the purge log has `"table": "oversight_records"`).
It is meant to be started by a timer (cron or a systemd timer) and is not an endpoint of the API on purpose, as the API has no authentication. Every run that deletes events first adds a line to the purge log (`purge_log.jsonl`, or the file in `PURGE_LOG`) with the time, the number of deleted events and the oldest and newest of them, so events are never deleted without a trace. SQLite does not shrink its file after deleting, it reuses the freed space.

Note: a database created before `retention_expires_at`, `status`, `error_message` or `preprocessing` existed has to be recreated, the table is not migrated. Events stored before the signature covered every field (it covered five) no longer verify, so such a database has to be recreated as well. The `model_metadata` table is new and is created when the backend starts.

# Requirement status

The prototype was assessed against 25 requirements derived from the AI Act, GDPR, PLD and MDR/MDCG 2025-6. Of the first 23, 14 are fully met, 7 are partly met and 2 are not met; the last two (`MDR-01-87`, `GDPR-01-15`) were added after the remaining articles were reviewed and are not implemented. The statuses mirror Table 5 of the thesis and describe what the prototype stores and exposes, not regulatory conformity.

| Requirement | Source | Status | Evidence in the prototype and gap |
| --- | --- | --- | --- |
| `EUAIACT-01-12-01` | AI Act Art. 12(1) | Fully met | Every inference is captured by the adapter or `@trace` and appended to the queue. |
| `EUAIACT-01-12-02` | AI Act Art. 12(2) | Fully met | Each event links the hashed input, model name and version, output and execution time. |
| `EUAIACT-01-13-03` | AI Act Art. 13(3)(b) | Fully met | Model metadata routes under `/metadata/model`. |
| `EUAIACT-02-13-03` | AI Act Art. 13(3)(c) | Fully met | Version history through `GET /metadata/model/{model_name}/changelog`. |
| `EUAIACT-01-14-04` | AI Act Art. 14(4) | Partly met | Override, justification and verifier are recorded (`POST /oversight/override`); the verifier identity is self-asserted because there is no authentication. |
| `EUAIACT-01-21` | AI Act Art. 21 | Partly met | Filtered, paged listing (`GET /events`) and per-event verification exist; there is no bulk export of events with verification results. |
| `EUAIACT-01-19-01_26-06` | AI Act Art. 19(1) / 26(6) | Fully met | `retention_expires_at` is stored per event; start-up refuses a `RETENTION_DAYS` below 180. |
| `EUAIACT-01-72` | AI Act Art. 72 | Fully met | Events can be filtered by model, clinician and time range. |
| `EUAIACT-01-73` | AI Act Art. 73 | Not met | No detection or escalation of serious incidents. |
| `EUAIACT-01-IV` | AI Act Annex IV(2)(d), extended | Fully met | Preprocessing steps are recorded with every event. |
| `EUAIACT-01-86` | AI Act Art. 86 (Annex III route only) | Fully met | The underlying record is retrievable with `GET /events/{event_id}`. |
| `EUAIACT-02-14-04` | AI Act Art. 14(4)(e) | Not met | Passive-observer design: no way to intervene in or interrupt an inference. |
| `GDPR-01-05` | GDPR Art. 5(1)(c) | Fully met | SHA-256 hash of the input computed in the SDK; no raw patient data in the audit trail. |
| `GDPR-02-05` | GDPR Art. 5(2) | Fully met | `data_controller_id` is required on every event. |
| `GDPR-01-22` | GDPR Art. 22 | Partly met | The verifier is recorded when an override is filed, but is self-asserted, and no record has to be filed when nothing was overridden. |
| `GDPR-01-25` | GDPR Art. 25 | Partly met | The input is hashed (SHA-256) in the SDK before transmission; the prediction is stored as sent and is not minimised. |
| `GDPR-01-30` | GDPR Art. 30 | Partly met | Records are stored and producible; the register of processing activities itself is an organisational document. |
| `GDPR-01-32` | GDPR Art. 32 | Fully met | HMAC-SHA256 signature over every stored field and write-once storage; there is no encryption in transit or at rest. |
| `PLD-01-10` | PLD Art. 10 | Fully met | Events are retrievable by event id, with signature and model version. |
| `PLD-01-13` | PLD Arts. 9-10, Recital 46 | Partly met | Signing and re-verification (`GET /events/{event_id}/verify`) support scrutiny; there is no export bundle or trade-secret redaction. |
| `MDR-01-09` | MDCG 2025-6 Q9 | Fully met | Confidence is stored and filterable (`min_confidence`, `max_confidence`). |
| `MDR-01-21` | MDCG 2025-6 Q21 | Fully met | Execution time, per-model statistics and override statistics (`GET /stats`). |
| `MDR-01-22` | MDCG 2025-6 Q22 | Partly met | Signing and write-once storage; no authentication and no TLS. |
| `MDR-01-87` | MDR Art. 87 (added) | Not met | No incident flag and no export for incident reports. |
| `GDPR-01-15` | GDPR Arts. 11, 15 (added, optional) | Not met | No lookup by data subject; identifiers are hashed. |
