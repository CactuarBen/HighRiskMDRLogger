from datetime import datetime

from pydantic import BaseModel, ConfigDict


# a stored decision of a clinician, as returned by the API
class OversightRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    record_id: str
    event_id: str
    human_verifier_id: str
    verified_at: datetime       # when the backend stored the decision, in UTC
    override_flag: bool
    override_justification: str | None
    signature: str
    retention_expires_at: datetime
