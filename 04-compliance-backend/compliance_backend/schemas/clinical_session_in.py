from datetime import datetime

from pydantic import BaseModel

from .inference_result_in import InferenceResultIn
from .preprocessing_step_in import PreprocessingStepIn


# context of a single decision, as it arrives in the request
class ClinicalSessionIn(BaseModel):
    input_data_hash: str                    # sHA-256 fingerprint of the input
    inference_result: InferenceResultIn     # the output of the model
    preprocessing: list[PreprocessingStepIn] = []   # the transforms applied to the input, in order

    # human oversight fields (Art. 14 / GDPR Art. 22)
    human_verifier_id: str | None = None
    verification_timestamp: datetime | None = None
    override_flag: bool | None = None
    override_justification: str | None = None
