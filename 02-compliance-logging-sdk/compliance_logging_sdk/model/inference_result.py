from typing import Any, Literal

from pydantic import BaseModel


# contains the information about the inference session
class InferenceResult(BaseModel):
    prediction: dict[str, Any] = {}     # any: a label, a probability, a list of scores, a nested dictionary
    confidence: float | None = None     # model's sensitivity, confidence of output
    execution_time_ms: float            # how long the inference process took
    # a failed inference is an event too (AI Act Article 12(1) asks for every inference): it has no prediction
    status: Literal["success", "failed"] = "success"
    error_message: str | None = None    # what went wrong, only set when the status is failed
