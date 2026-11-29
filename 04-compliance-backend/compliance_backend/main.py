from datetime import datetime
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy.orm import Session

from .audit_log import AuditLog
from .database import Base, engine, get_db
from .fhir_audit_event import get_event_format, to_audit_event, to_bundle
from .model_metadata import router as model_metadata_router
from .oversight import OversightRecord
from .oversight import router as oversight_router
from .stats import router as stats_router
from .retention import expiry_from_now, retention_days
from .schemas.event_request import EventRequest
from .schemas.event_response import EventResponse
from .schemas.verify_response import VerifyResponse
from .signing import get_signing_key, sign_event, verify_event_signature
from .timeutil import to_database_time
from .write_once import install_rules

# force minimum retention of 6 months as per EU AI ACT Article 06
retention_days()

# the backend does not start without a signing key, otherwise it would store events it can not sign
get_signing_key()

# the backend does not start with an unknown EVENT_FORMAT either ("compliance" or "fhir")
get_event_format()

Base.metadata.create_all(bind=engine)
with engine.begin() as connection:
    install_rules(connection)

DbSession = Annotated[Session, Depends(get_db)]

EVENT_NOT_FOUND = "Event not found, make sure the event id is correct"

app = FastAPI(title="Compliance Backend")
app.include_router(model_metadata_router)
app.include_router(oversight_router)
app.include_router(stats_router)


# incoming POST request that tells backend to create, then sign, then persist a record into db
@app.post("/events", response_model=EventResponse, status_code=201)
def create_event(event: EventRequest, db: DbSession) -> AuditLog:

    # duplication check (indempotance), so that two events with same eventId couldn't be persisted
    existing = db.get(AuditLog, event.event_id)
    if existing is not None:
        return existing

    audit_log = AuditLog(event_id=event.event_id,
                         timestamp=event.timestamp,
                         model_name=event.system.model_name,
                         model_version=event.system.model_version,
                         input_data_hash=event.clinical_session.input_data_hash,
                         prediction=event.clinical_session.inference_result.prediction,
                         confidence=event.clinical_session.inference_result.confidence,
                         execution_time_ms=event.clinical_session.inference_result.execution_time_ms,
                         preprocessing=[step.model_dump() for step in event.clinical_session.preprocessing],
                         status=event.clinical_session.inference_result.status,
                         error_message=event.clinical_session.inference_result.error_message,
                         signature=None,
                         data_controller_id=event.data_controller_id,
                         retention_expires_at=expiry_from_now())
    # the signature covers every field above, so it is made when the row is complete
    audit_log.signature = sign_event(audit_log)
    db.add(audit_log)
    db.commit()
    db.refresh(audit_log)
    return audit_log

# incoming GET request that requests to present a specific event by ID. the answer is the stored event, or the same
# event as a FHIR AuditEvent when EVENT_FORMAT is "fhir" (the stored event and its signature do not change)
@app.get("/events/{event_id}", response_model=None)
def get_event(event_id: str, db: DbSession) -> EventResponse | dict[str, Any]:
    audit_log = db.get(AuditLog, event_id)
    if audit_log is None:
        raise HTTPException(status_code=404, detail=EVENT_NOT_FOUND)
    if get_event_format() == "fhir":
        decisions = db.query(OversightRecord).filter(OversightRecord.event_id == event_id).order_by(
            OversightRecord.verified_at, OversightRecord.record_id).all()
        return to_audit_event(audit_log, decisions)
    return EventResponse.model_validate(audit_log)

# incoming GET request that checks the signature of a stored event, by signing its stored values again
# (for the auditor, who has to be able to show that a stored event was not changed afterwards)
@app.get("/events/{event_id}/verify", response_model=VerifyResponse)
def verify_event(event_id: str, db: DbSession) -> VerifyResponse:
    audit_log = db.get(AuditLog, event_id)
    if audit_log is None:
        raise HTTPException(status_code=404, detail=EVENT_NOT_FOUND)
    return VerifyResponse(event_id=audit_log.event_id, signature_valid=verify_event_signature(audit_log))


# incoming GET request that requests to show the persisted events, newest first, one page at a time
@app.get("/events", response_model=None)
def list_events(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    model_name: str | None = None,
    model_version: str | None = None,
    from_time: datetime | None = None,
    to_time: datetime | None = None,
    min_confidence: float | None = None,
    max_confidence: float | None = None,
    human_verifier_id: str | None = None,
) -> list[EventResponse] | dict[str, Any]:
    if from_time is not None and to_time is not None and to_database_time(from_time) >= to_database_time(to_time):
        raise HTTPException(status_code=422, detail="from_time has to be earlier than to_time")
    if min_confidence is not None and max_confidence is not None and min_confidence > max_confidence:
        raise HTTPException(status_code=422, detail="min_confidence can not be bigger than max_confidence")

    query = db.query(AuditLog)
    if model_name is not None:
        query = query.filter(AuditLog.model_name == model_name)
    if model_version is not None:
        query = query.filter(AuditLog.model_version == model_version)
    if from_time is not None:
        query = query.filter(AuditLog.timestamp >= to_database_time(from_time))
    if to_time is not None:
        query = query.filter(AuditLog.timestamp < to_database_time(to_time))
    if min_confidence is not None:
        query = query.filter(AuditLog.confidence >= min_confidence)
    if max_confidence is not None:
        query = query.filter(AuditLog.confidence <= max_confidence)

    if human_verifier_id is not None:
        # the events this clinician made a decision about (accepted or overridden), each event once
        decided = db.query(OversightRecord.event_id).filter(OversightRecord.human_verifier_id == human_verifier_id)
        query = query.filter(AuditLog.event_id.in_(decided))

    query = query.order_by(AuditLog.timestamp.desc(), AuditLog.event_id)
    events = query.offset(offset).limit(limit).all()
    if get_event_format() == "fhir":
        # the decisions of all the events on this page in one query, grouped by event
        decisions_by_event: dict[str, list[OversightRecord]] = {}
        decisions = db.query(OversightRecord).filter(OversightRecord.event_id.in_([e.event_id for e in events])).order_by(
            OversightRecord.verified_at, OversightRecord.record_id).all()
        for decision in decisions:
            decisions_by_event.setdefault(decision.event_id, []).append(decision)
        return to_bundle(events, decisions_by_event)
    return [EventResponse.model_validate(event) for event in events]
