from pydantic import BaseModel


# the answer of GET /events/{event_id}/verify
class VerifyResponse(BaseModel):
    event_id: str
    signature_valid: bool   # true if the stored values still give the stored signature
