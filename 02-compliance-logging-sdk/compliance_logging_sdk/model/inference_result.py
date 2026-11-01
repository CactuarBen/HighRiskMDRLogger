from typing import Any

from pydantic import BaseModel


# contains the information about the inference session
class InferenceResult(BaseModel):
    prediction: dict[str, Any] = {}     # any: a label, a probability, a list of scores, a nested dictionary
    confidence: float | None = None     # model's sensitivity, confidence of output
    execution_time_ms: float            # how long the inference process took
