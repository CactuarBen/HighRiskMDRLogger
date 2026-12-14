from datetime import datetime

from pydantic import BaseModel, Field

from .clinical_session_in import ClinicalSessionIn
from .system_metadata_in import SystemMetadataIn


# final full event accepted by POST /events
# mirrors the SDK's ComplianceObject, but is declared here so the backend does not import the SDK
class EventRequest(BaseModel):
    event_id: str                           # unique id, created by the SDK
    timestamp: datetime                     # when the SDK logged the event, in UTC
    system: SystemMetadataIn
    clinical_session: ClinicalSessionIn
    data_controller_id: str = Field(min_length=1, pattern=r"\S")
    # retention: when sent by SDK, overrides the backend's RETENTION_DAYS setting
    retention_period_days: int | None = Field(default=None, ge=180)
