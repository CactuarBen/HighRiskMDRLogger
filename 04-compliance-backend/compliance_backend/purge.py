import argparse
import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from .audit_log import AuditLog
from .database import SessionLocal
from .oversight import OversightRecord
from .write_once import allow_purge

logger = logging.getLogger(__name__)


# deletes the events whose retention period is over and returns how many there were.
# with dry_run nothing is deleted, the events are only counted.
# a line about every run that deletes something is added to the purge log. it is written BEFORE the delete,
# so events are never deleted without a trace of it
def purge(db: Session, purge_log: Path, dry_run: bool = False, now: datetime | None = None) -> int:
    now = now if now is not None else datetime.now(UTC)
    expired = db.query(AuditLog).filter(AuditLog.retention_expires_at <= now)

    count = expired.count()
    if count == 0 or dry_run:
        return count

    oldest, newest = (
        db.query(func.min(AuditLog.timestamp), func.max(AuditLog.timestamp))
        .filter(AuditLog.retention_expires_at <= now)
        .one()
    )
    record: dict[str, Any] = {
        "purged_at": now.isoformat(),
        "deleted": count,
        "oldest_event": str(oldest),
        "newest_event": str(newest),
    }
    with purge_log.open("a", encoding="utf-8") as file:
        file.write(json.dumps(record) + "\n")

    # the delete is only allowed inside this block, see write_once.py
    with allow_purge(now):
        expired.delete(synchronize_session=False)
        db.commit()
    return count


# the same for the decisions of the clinicians (oversight records): they are kept for the retention period counted
# from the moment they were made, and then deleted by the purge, with a line in the purge log written BEFORE the delete
def purge_oversight(db: Session, purge_log: Path, dry_run: bool = False, now: datetime | None = None) -> int:
    now = now if now is not None else datetime.now(UTC)
    expired = db.query(OversightRecord).filter(OversightRecord.retention_expires_at <= now)

    count = expired.count()
    if count == 0 or dry_run:
        return count

    oldest, newest = (
        db.query(func.min(OversightRecord.verified_at), func.max(OversightRecord.verified_at))
        .filter(OversightRecord.retention_expires_at <= now)
        .one()
    )
    record: dict[str, Any] = {
        "purged_at": now.isoformat(),
        "table": "oversight_records",
        "deleted": count,
        "oldest_record": str(oldest),
        "newest_record": str(newest),
    }
    with purge_log.open("a", encoding="utf-8") as file:
        file.write(json.dumps(record) + "\n")

    with allow_purge(now):
        expired.delete(synchronize_session=False)
        db.commit()
    return count


# python -m compliance_backend.purge --dry-run
# meant to be started by a timer (cron or a systemd timer), it is not an endpoint of the API on purpose
def main() -> None:
    parser = argparse.ArgumentParser(description="delete the events whose retention period is over")
    parser.add_argument("--dry-run", action="store_true", help="only count the events, delete nothing")
    parser.add_argument(
        "--purge-log",
        default=os.environ.get("PURGE_LOG", "purge_log.jsonl"),
        help="the file that gets a line for every purge that deleted events",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with SessionLocal() as db:
        count = purge(db, Path(args.purge_log), dry_run=args.dry_run)
        decisions = purge_oversight(db, Path(args.purge_log), dry_run=args.dry_run)
    verb = "would delete" if args.dry_run else "deleted"
    logger.info("%s %d expired events and %d expired oversight records", verb, count, decisions)


if __name__ == "__main__":
    main()
