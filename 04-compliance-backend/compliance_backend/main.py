from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy.orm import Session

from .audit_log import AuditLog
from .database import Base, engine, get_db
from .retention import expiry_from_now, retention_days
from .schemas.event_request import EventRequest
from .schemas.event_response import EventResponse
from .signing import sign

# force minimum retention of 6 months as per EU AI ACT Article 06
retention_days()

Base.metadata.create_all(bind=engine)

DbSession = Annotated[Session, Depends(get_db)]

app = FastAPI(title="Compliance Backend")


# incoming POST request that tells backend to create, then sign, then persist a record into db
@app.post("/events", response_model=EventResponse, status_code=201)
def create_event(event: EventRequest, db: DbSession) -> AuditLog:

    # duplication check (indempotance), so that two events with same eventId couldn't be persisted
    existing = db.get(AuditLog, event.event_id)
    if existing is not None:
        return existing

    signature = sign(event.event_id,
                     event.timestamp,
                     event.system.model_name,
                     event.system.model_version,
                     event.clinical_session.input_data_hash)
    audit_log = AuditLog(event_id=event.event_id,
                         timestamp=event.timestamp,
                         model_name=event.system.model_name,
                         model_version=event.system.model_version,
                         input_data_hash=event.clinical_session.input_data_hash,
                         prediction=event.clinical_session.inference_result.prediction,
                         confidence=event.clinical_session.inference_result.confidence,
                         execution_time_ms=event.clinical_session.inference_result.execution_time_ms,
                         signature=signature,
                         retention_expires_at=expiry_from_now())
    db.add(audit_log)
    db.commit()
    db.refresh(audit_log)
    return audit_log

# incoming GET request that requests to present a specific event by ID
@app.get("/events/{event_id}", response_model=EventResponse)
def get_event(event_id: str, db: DbSession) -> AuditLog:
    audit_log = db.get(AuditLog, event_id)
    if audit_log is None:
        raise HTTPException(status_code=404, detail="Event not found, make sure the event id is correct")
    return audit_log

# incoming GET request that requests to show the persisted events, newest first, one page at a time
# (returning all of them would use more and more memory as the table grows)
@app.get("/events", response_model=list[EventResponse])
def list_events(
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[AuditLog]:
    query = db.query(AuditLog).order_by(AuditLog.timestamp.desc(), AuditLog.event_id)
    return query.offset(offset).limit(limit).all()
