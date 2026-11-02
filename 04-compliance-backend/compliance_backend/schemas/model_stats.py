from pydantic import BaseModel


# the numbers of one version of a model in a period, one entry of GET /stats
class ModelStats(BaseModel):
    model_name: str
    model_version: str
    event_count: int                    # all events, failed ones included
    failed_count: int                   # the inferences that raised an error
    decided_count: int                  # the events a clinician made a decision about
    overridden_count: int               # the events where a clinician overrode the recommendation (at least once)
    override_rate: float | None         # overridden_count / decided_count, None if nothing was decided yet
    average_confidence: float | None    # of the events that have a confidence, None if there is none
    average_execution_time_ms: float | None
    max_execution_time_ms: float | None
