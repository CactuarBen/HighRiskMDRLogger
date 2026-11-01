from datetime import UTC, datetime
from uuid import uuid4

from pydantic import BaseModel, Field

from .clinical_session import ClinicalSession
from .system_metadata import SystemMetadata


# full audit record
# it's the top-level object that gets written to the queue and sent to the backend
class ComplianceObject(BaseModel):
    event_id: str = Field(default_factory=lambda: str(uuid4())) # unique id, generated automatically
    # when it was logged, in UTC, generated automatically
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    system: SystemMetadata
    clinical_session: ClinicalSession
    # who is responsible for the data, for example the hospital department that runs the system. it is on every record, so it can not be missing, empty or only spaces
    data_controller_id: str = Field(min_length=1, pattern=r"\S")
