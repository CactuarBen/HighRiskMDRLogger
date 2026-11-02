from typing import Any

from pydantic import BaseModel


# one transform that was applied to the input before the model saw it (AI Act Annex IV point 2(d)), for example
# {"name": "Resize", "parameters": {"spatial_size": [96, 96, 96]}}. the order of the steps is the order they ran in
class PreprocessingStep(BaseModel):
    name: str                           # the name of the transform
    parameters: dict[str, Any] = {}     # its settings, any json values
