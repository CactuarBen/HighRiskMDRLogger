from pydantic import BaseModel

from .inference_result_in import InferenceResultIn
from .preprocessing_step_in import PreprocessingStepIn


# context of a single decision, as it arrives in the request
class ClinicalSessionIn(BaseModel):
    input_data_hash: str                    # sHA-256 fingerprint of the input
    inference_result: InferenceResultIn     # the output of the model
    preprocessing: list[PreprocessingStepIn] = []   # the transforms applied to the input, in order
