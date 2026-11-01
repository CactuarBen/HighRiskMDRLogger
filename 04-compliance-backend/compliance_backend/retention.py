import os
from datetime import UTC, datetime, timedelta

# the AI Act asks providers and deployers to keep the logs for at least six months (articles 19 and 26)
DEFAULT_RETENTION_DAYS = 180


# how long an event is kept, can be changed with the environment variable RETENTION_DAYS
def retention_days() -> int:
    return int(os.environ.get("RETENTION_DAYS", DEFAULT_RETENTION_DAYS))


# the moment after which an event that is stored right now may be purged.
# it is counted from the moment the backend receives the event and not from the timestamp of the event:
# that one comes from the clock of the device, which can be wrong
def expiry_from_now() -> datetime:
    return datetime.now(UTC) + timedelta(days=retention_days())
