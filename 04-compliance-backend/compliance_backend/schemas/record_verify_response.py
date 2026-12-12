from pydantic import BaseModel


# the answer of GET /oversight/record/{record_id}/verify
class RecordVerifyResponse(BaseModel):
    record_id: str
    signature_valid: bool   # true if the stored values still give the stored signature
