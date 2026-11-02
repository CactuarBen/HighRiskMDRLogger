from typing import Any, Literal

from pydantic import BaseModel


# the model output as it arrives in the request
# mirrors the SDK's InferenceResult, but is declared here so the backend does not import the SDK
class InferenceResultIn(BaseModel):
    prediction: dict[str, Any] = {}     # the output of the model, saved as dictionary, with any json values i.e. a label, a probability, a list, etc...
    confidence: float | None            # confidence of the output, some models give none
    execution_time_ms: float            # how long the inference took
    status: Literal["success", "failed"] = "success"   # a failed inference is stored as an event too
    error_message: str | None = None    # what went wrong, only set when the status is failed
