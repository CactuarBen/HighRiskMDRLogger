from datetime import datetime

from pydantic import BaseModel, ConfigDict


# the stored metadata of a version of a model, as returned by the API
class ModelMetadataResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    model_name: str
    model_version: str
    intended_purpose: str
    accuracy_benchmark: float | None
    robustness_score: float | None
    limitations: str
    foreseeable_risks: str
    change_note: str
    registered_at: datetime     # when the backend stored it, in UTC
