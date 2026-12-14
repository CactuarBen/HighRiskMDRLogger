from datetime import datetime

from pydantic import BaseModel

from .inference_result import InferenceResult
from .preprocessing_step import PreprocessingStep


# context of a single decision
class ClinicalSession(BaseModel):
    input_data_hash: str                # a SHA-256 fingerprint of the input (for example the image)
    inference_result: InferenceResult   # the InferenceResult above
    preprocessing: list[PreprocessingStep] = []     # the transforms applied to the input, in order

    # human oversight fields (Art. 14 / GDPR Art. 22)
    human_verifier_id: str | None = None
    verification_timestamp: datetime | None = None
    override_flag: bool | None = None
    override_justification: str | None = None
