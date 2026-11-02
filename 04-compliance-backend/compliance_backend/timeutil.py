from datetime import UTC, datetime


# the database keeps times in UTC without a timezone: a time with a timezone is converted, one without is taken as UTC
def to_database_time(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)
