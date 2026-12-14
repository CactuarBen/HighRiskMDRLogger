from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


# the stored event which is returned by the API
# the fields match the columns of the AuditLog table
class EventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    event_id: str
    timestamp: datetime
    model_name: str
    model_version: str
    input_data_hash: str
    prediction: dict[str, Any] | None
    confidence: float | None
    execution_time_ms: float
    preprocessing: list[dict[str, Any]]
    status: str
    error_message: str | None
    signature: str | None
    data_controller_id: str
    retention_expires_at: datetime

    # Art. 15 metrics
    accuracy_benchmark: float | None
    robustness_score: float | None
    cybersecurity_level: str | None
    risk_classification: str

    # human oversight fields
    human_verifier_id: str | None
    verification_timestamp: datetime | None
    override_flag: bool | None
    override_justification: str | None
