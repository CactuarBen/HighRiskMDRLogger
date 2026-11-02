from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import Integer, case, func
from sqlalchemy.orm import Session

from .audit_log import AuditLog
from .database import get_db
from .oversight import OversightRecord
from .schemas.model_stats import ModelStats
from .timeutil import to_database_time

DbSession = Annotated[Session, Depends(get_db)]

router = APIRouter()


# the performance of the system as it was recorded, per version of a model, so that it can be reconstructed over time
# (MDCG 2025-6 Q21): ask for one period after the other with from_time and to_time. the override numbers count
# events, not decisions: an event decided on twice counts once
@router.get("/stats", response_model=list[ModelStats])
def get_stats(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: DbSession,
    model_name: str | None = None,
    model_version: str | None = None,
    from_time: datetime | None = None,
    to_time: datetime | None = None,
) -> list[ModelStats]:
    if from_time is not None and to_time is not None and to_database_time(from_time) >= to_database_time(to_time):
        raise HTTPException(status_code=422, detail="from_time has to be earlier than to_time")

    decided = db.query(OversightRecord.event_id)
    overridden = db.query(OversightRecord.event_id).filter(OversightRecord.override_flag.is_(True))

    query = db.query(
        AuditLog.model_name,
        AuditLog.model_version,
        func.count(AuditLog.event_id),
        func.sum(case((AuditLog.status == "failed", 1), else_=0).cast(Integer)),
        func.sum(case((AuditLog.event_id.in_(decided), 1), else_=0).cast(Integer)),
        func.sum(case((AuditLog.event_id.in_(overridden), 1), else_=0).cast(Integer)),
        func.avg(AuditLog.confidence),
        func.avg(AuditLog.execution_time_ms),
        func.max(AuditLog.execution_time_ms),
    )
    if model_name is not None:
        query = query.filter(AuditLog.model_name == model_name)
    if model_version is not None:
        query = query.filter(AuditLog.model_version == model_version)
    if from_time is not None:
        query = query.filter(AuditLog.timestamp >= to_database_time(from_time))
    if to_time is not None:
        query = query.filter(AuditLog.timestamp < to_database_time(to_time))

    rows = query.group_by(AuditLog.model_name, AuditLog.model_version).order_by(
        AuditLog.model_name, AuditLog.model_version).all()
    return [ModelStats(model_name=name, model_version=version, event_count=count, failed_count=failed,
                       decided_count=decided_count, overridden_count=overridden_count,
                       override_rate=overridden_count / decided_count if decided_count else None,
                       average_confidence=confidence, average_execution_time_ms=average_time,
                       max_execution_time_ms=max_time)
            for (name, version, count, failed, decided_count, overridden_count,
                 confidence, average_time, max_time) in rows]
