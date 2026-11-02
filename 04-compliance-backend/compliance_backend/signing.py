import hashlib
import hmac
import os
from datetime import UTC, datetime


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


# returns an HMAC-SHA256 signature over the key fields of an event.
# only someone who knows the secret key can create a matching signature, so a changed row no longer matches its signature.
def sign(
    event_id: str,
    timestamp: datetime,
    model_name: str,
    model_version: str,
    input_data_hash: str,
) -> str:
    message = "|".join([
        event_id,
        format_timestamp(timestamp),
        model_name,
        model_version,
        input_data_hash,
    ])
    return hmac.new(
        get_signing_key().encode(),
        message.encode(),
        hashlib.sha256,
    ).hexdigest()


# checks the signature of a stored event: signs the stored values again and compares the result with the stored one.
def verify(
    event_id: str,
    timestamp: datetime,
    model_name: str,
    model_version: str,
    input_data_hash: str,
    signature: str | None,
) -> bool:
    if signature is None:
        return False
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    expected = sign(event_id, timestamp, model_name, model_version, input_data_hash)
    return hmac.compare_digest(expected, signature)
