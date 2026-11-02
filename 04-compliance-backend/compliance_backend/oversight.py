from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import Boolean, DateTime, String, Table, event
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapped, Session, mapped_column

from .audit_log import AuditLog
from .database import Base, get_db
from .retention import expiry_from_now
from .schemas.override_in import OverrideIn
from .schemas.oversight_record_response import OversightRecordResponse
from .schemas.record_verify_response import RecordVerifyResponse
from .signing import format_timestamp, sign_values, verify_values
from .write_once import install_rules


# one row per decision of a clinician about an AI recommendation. the events themselves are write-once, so the
# decision is a record of its own that points to the event. it is write-once and signed like an event, and it is kept
# for the retention period counted from the moment it was made
class OversightRecord(Base):

    __tablename__ = "oversight_records"

    record_id: Mapped[str] = mapped_column(String, primary_key=True)
    event_id: Mapped[str] = mapped_column(String, index=True)
    human_verifier_id: Mapped[str] = mapped_column(String, index=True)
    verified_at: Mapped[datetime] = mapped_column(DateTime)
    override_flag: Mapped[bool] = mapped_column(Boolean)
    override_justification: Mapped[str | None] = mapped_column(String)
    signature: Mapped[str] = mapped_column(String)
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime)


@event.listens_for(OversightRecord.__table__, "after_create")
def add_write_once_rules(_target: Table, connection: Connection, **_kwargs: Any) -> None:
    install_rules(connection)


# the values the signature covers: every column of the decision
def signed_values(record: OversightRecord) -> list[Any]:
    verified_at = record.verified_at if record.verified_at.tzinfo else record.verified_at.replace(tzinfo=UTC)
    return [record.record_id, record.event_id, record.human_verifier_id, format_timestamp(verified_at),
            record.override_flag, record.override_justification]


DbSession = Annotated[Session, Depends(get_db)]

EVENT_NOT_FOUND = "Event not found, make sure the event id is correct"
RECORD_NOT_FOUND = "Record not found, make sure the record id is correct"

router = APIRouter(prefix="/oversight")


# stores the decision of a clinician about the recommendation of an event. an event can have several (a second
# opinion, a changed mind): none replaces another, all of them stay
@router.post("/override", response_model=OversightRecordResponse, status_code=201)
def record_decision(decision: OverrideIn, db: DbSession) -> OversightRecord:
    if db.get(AuditLog, decision.event_id) is None:
        raise HTTPException(status_code=404, detail=EVENT_NOT_FOUND)

    record = OversightRecord(record_id=str(uuid4()),
                             event_id=decision.event_id,
                             human_verifier_id=decision.human_verifier_id,
                             verified_at=datetime.now(UTC),
                             override_flag=decision.override_flag,
                             override_justification=decision.override_justification,
                             signature="",
                             retention_expires_at=expiry_from_now())
    record.signature = sign_values(signed_values(record))
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


# the decisions about one event, oldest first
@router.get("/override/{event_id}", response_model=list[OversightRecordResponse])
def get_decisions(event_id: str, db: DbSession) -> list[OversightRecord]:
    if db.get(AuditLog, event_id) is None:
        raise HTTPException(status_code=404, detail=EVENT_NOT_FOUND)
    return (db.query(OversightRecord).filter(OversightRecord.event_id == event_id)
            .order_by(OversightRecord.verified_at, OversightRecord.record_id).all())


# the decisions of one clinician, newest first, one page at a time
@router.get("/clinician/{human_verifier_id}", response_model=list[OversightRecordResponse])
def get_decisions_of_clinician(
    human_verifier_id: str,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[OversightRecord]:
    return (db.query(OversightRecord).filter(OversightRecord.human_verifier_id == human_verifier_id)
            .order_by(OversightRecord.verified_at.desc(), OversightRecord.record_id)
            .offset(offset).limit(limit).all())


# checks the signature of a stored decision, by signing its stored values again
@router.get("/record/{record_id}/verify", response_model=RecordVerifyResponse)
def verify_record(record_id: str, db: DbSession) -> RecordVerifyResponse:
    record = db.get(OversightRecord, record_id)
    if record is None:
        raise HTTPException(status_code=404, detail=RECORD_NOT_FOUND)
    return RecordVerifyResponse(record_id=record.record_id,
                                signature_valid=verify_values(signed_values(record), record.signature))
