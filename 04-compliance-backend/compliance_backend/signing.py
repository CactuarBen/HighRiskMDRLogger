import hashlib
import hmac
import json
import os
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .audit_log import AuditLog


# reads the env var SIGNING_KEY. there is no default on purpose: a key that everyone knows (from the source code)
# would make every signature forgeable, so without a key nothing is signed and the backend does not start
def get_signing_key() -> str:
    key = os.environ.get("SIGNING_KEY", "")
    if not key.strip():
        raise RuntimeError("SIGNING_KEY is not set: the backend signs every event with it, set it to a secret value")
    return key


# turns a datetime into text in one fixed format
def format_timestamp(timestamp: datetime) -> str:
    if timestamp.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return timestamp.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# the values the signature of an event covers: EVERY stored field except the signature itself. a changed prediction,
# confidence, execution time, status, error, preprocessing step, data controller or retention date no longer matches
def event_values(event: "AuditLog") -> list[Any]:
    return [
        event.event_id,
        format_timestamp(as_aware(event.timestamp)),
        event.model_name,
        event.model_version,
        event.input_data_hash,
        event.prediction,
        event.confidence,
        event.execution_time_ms,
        event.status,
        event.error_message,
        event.preprocessing,
        event.data_controller_id,
        format_timestamp(as_aware(event.retention_expires_at)),
        # Art. 15 metrics
        event.accuracy_benchmark,
        event.robustness_score,
        event.cybersecurity_level,
        event.risk_classification,
        # human oversight fields
        event.human_verifier_id,
        format_timestamp(as_aware(event.verification_timestamp)) if event.verification_timestamp else None,
        event.override_flag,
        event.override_justification,
    ]


# the database returns times without a timezone, they are UTC
def as_aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


# an HMAC-SHA256 signature over all the values of an event.
# only someone who knows the secret key can create a matching signature, so a changed row no longer matches its signature.
def sign_event(event: "AuditLog") -> str:
    return sign_values(event_values(event))


# checks the signature of a stored event: signs the stored values again and compares the result with the stored one.
def verify_event_signature(event: "AuditLog") -> bool:
    return verify_values(event_values(event), event.signature)


# the signature of any record: HMAC-SHA256 over the values as json. json keeps the borders between the values
# unambiguous also when a value is free text, which may contain any character (a separator character would not)
def sign_values(values: list[Any]) -> str:
    message = json.dumps(values, separators=(",", ":"), ensure_ascii=False, sort_keys=True)
    return hmac.new(get_signing_key().encode(), message.encode(), hashlib.sha256).hexdigest()


def verify_values(values: list[Any], signature: str | None) -> bool:
    if signature is None:
        return False
    return hmac.compare_digest(sign_values(values), signature)
