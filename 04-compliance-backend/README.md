The only part of the system that contains permanent records.
Receives audit events, stores them in a SQLite database (`audit.db`) and allows audit to read them.

Stored events are write-once: SQLite triggers refuse every UPDATE of `audit_logs` and every DELETE except the purge command's, which may only delete events whose retention period is over (`write_once.py`). Someone with administrator access to the database file can drop the triggers; the signature check (`GET /events/{id}/verify`) is the second line.

- Functions:
1) Receiving events from the forwarder, which sends it over POST request via HTTP
2) Signs each received event by computing HMAC-SHA256 (key from the `SIGNING_KEY` environment variable) over every stored field except the signature itself: event_id, timestamp, model_name, model_version, input_data_hash, prediction, confidence, execution_time_ms, status, error_message, preprocessing, data_controller_id and retention_expires_at (`signing.py`)
3) Stores the signed events by persisting them as an audit_logs into SQLite (`audit.db`). PostgreSQL is not supported: the write-once triggers exist for SQLite only (`write_once.py`)
4) Audit can read the events by accesing them as a GET /events/{id} or GET /events (a page at a time). The list takes optional filters: `model_name`, `model_version`, `from_time`, `to_time`, `min_confidence`, `max_confidence`.
   `GET /events/{id}/verify` checks the stored signature again: it signs the stored values and compares the result.
5) Stamps every event with `retention_expires_at` (receipt + `RETENTION_DAYS`, default 180; the backend refuses to start with a value below 180 or one that is not a whole number). `python -m compliance_backend.purge` deletes the events past it and keeps a record of every purge.

Prerequsities
- httpx2, needed by the tests (`pip install -e ".[dev]"`)
