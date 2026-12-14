import os
from datetime import UTC, datetime, timedelta

MINIMUM_RETENTION_DAYS = 180
DEFAULT_RETENTION_DAYS = 180

def retention_days() -> int:
    value = os.environ.get("RETENTION_DAYS", str(DEFAULT_RETENTION_DAYS))
    try:
        days = int(value)
    except ValueError:
        raise ValueError(f"RETENTION_DAYS must be a whole number of days, but it is {value!r}") from None
    if days < MINIMUM_RETENTION_DAYS:
        raise ValueError(
            f"RETENTION_DAYS is {days}, but events must be kept for at least {MINIMUM_RETENTION_DAYS} days (six months)"
        )
    return days


def expiry_from_now(days: int | None = None) -> datetime:
    if days is None:
        days = retention_days()
    if days < MINIMUM_RETENTION_DAYS:
        days = MINIMUM_RETENTION_DAYS
    return datetime.now(UTC) + timedelta(days=days)
