from typing import Literal

from pydantic import BaseModel, Field


# information about the AI that generated the output, as it arrives in the request
class SystemMetadataIn(BaseModel):
    model_name: str     # name of the AI model release
    model_version: str  # version of the AI model release

    # Art. 15 metrics (accuracy, robustness, cybersecurity)
    accuracy_benchmark: float | None = Field(default=None, ge=0, le=1)
    robustness_score: float | None = Field(default=None, ge=0, le=1)
    cybersecurity_level: str | None = None
    risk_classification: Literal["high-risk", "limited-risk", "minimal-risk"] = "high-risk"
