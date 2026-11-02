from pydantic import BaseModel, Field, model_validator


# the decision of the clinician about the AI recommendation of one event, as it arrives in POST /oversight/override
# (AI Act Article 14(4)(d): decide not to use the system, or to disregard, override or reverse its output)
class OverrideIn(BaseModel):
    event_id: str                       # the event the decision is about
    # who decided. there is no authentication yet, so this is what the caller says (see the README)
    human_verifier_id: str = Field(min_length=1, pattern=r"\S")
    override_flag: bool                 # true: the clinician overrode the recommendation, false: accepted it
    override_justification: str | None = None   # why, required when the recommendation was overridden

    @model_validator(mode="after")
    def justification_is_required_for_an_override(self) -> "OverrideIn":
        if self.override_flag and not (self.override_justification or "").strip():
            raise ValueError("override_justification is required when the recommendation was overridden")
        return self
