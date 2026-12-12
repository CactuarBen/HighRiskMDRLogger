from typing import Any

from pydantic import BaseModel


# one preprocessing step as it arrives in the request
# mirrors the SDK's PreprocessingStep, but is declared here so the backend does not import the SDK
class PreprocessingStepIn(BaseModel):
    name: str
    parameters: dict[str, Any] = {}
