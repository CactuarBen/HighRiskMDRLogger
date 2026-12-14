from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, String, Table, event
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .write_once import install_rules


# one row per stored audit event, the values arrive inside the event sent by the SDK, so nothing is generated here
class AuditLog(Base):

    __tablename__ = "audit_logs"

    event_id: Mapped[str] = mapped_column(String, primary_key=True)         # unique id, a repeated id is rejected
    timestamp: Mapped[datetime] = mapped_column(DateTime)        # when the SDK logged the event, in UTC

    model_name: Mapped[str] = mapped_column(String)
    model_version: Mapped[str] = mapped_column(String)

    input_data_hash: Mapped[str] = mapped_column(String)    # SHA-256 fingerprint of the input, shall be chained
    prediction: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # the model output, a dictionary
    confidence: Mapped[float | None] = mapped_column(Float)  # optional, some models give no score

    execution_time_ms: Mapped[float] = mapped_column(Float)   # how long the inference took
    status: Mapped[str] = mapped_column(String, default="success")  # success or failed
    error_message: Mapped[str | None] = mapped_column(String)  # only set when the inference failed
    # the transforms applied to the input before inference, in order, as a list of {name, parameters}
    preprocessing: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    signature: Mapped[str | None] = mapped_column(String)                          # added by the backend before saving

    data_controller_id: Mapped[str] = mapped_column(String)

    # set by the backend when it stores the event: the purge may delete the event after this moment (UTC)
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime)

    # Art. 15 metrics (accuracy, robustness, cybersecurity)
    accuracy_benchmark: Mapped[float | None] = mapped_column(Float)
    robustness_score: Mapped[float | None] = mapped_column(Float)
    cybersecurity_level: Mapped[str | None] = mapped_column(String)
    risk_classification: Mapped[str] = mapped_column(String, default="high-risk")

    # human oversight fields (Art. 14 / GDPR Art. 22)
    human_verifier_id: Mapped[str | None] = mapped_column(String)
    verification_timestamp: Mapped[datetime | None] = mapped_column(DateTime)
    override_flag: Mapped[bool | None] = mapped_column(Boolean)
    override_justification: Mapped[str | None] = mapped_column(String)


# every new audit_logs table gets the write-once rules (main.py adds them to a table that already exists)
@event.listens_for(AuditLog.__table__, "after_create")
def add_write_once_rules(_target: Table, connection: Connection, **_kwargs: Any) -> None:
    install_rules(connection)
