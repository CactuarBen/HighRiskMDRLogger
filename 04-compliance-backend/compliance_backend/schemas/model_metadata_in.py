from pydantic import BaseModel, Field


# what the manufacturer states about a version of a model, as it arrives in POST /metadata/model
# (AI Act Article 13(3): intended purpose, validated performance, limitations, foreseeable risks, changes)
class ModelMetadataIn(BaseModel):
    model_name: str = Field(min_length=1, pattern=r"\S")
    model_version: str = Field(min_length=1, pattern=r"\S")
    intended_purpose: str = Field(min_length=1, pattern=r"\S")     # what the model is meant to be used for
    accuracy_benchmark: float | None = Field(default=None, ge=0, le=1)     # validated accuracy, between 0 and 1
    robustness_score: float | None = Field(default=None, ge=0, le=1)       # validated robustness, between 0 and 1
    limitations: str = ""               # what the model can not do or where it is known to fail
    foreseeable_risks: str = ""         # what can go wrong when it is used as intended
    change_note: str = ""               # what changed compared with the version before (the changelog entry)
