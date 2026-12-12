from datetime import datetime

from pydantic import BaseModel, ConfigDict


# one line of GET /metadata/model/{model_name}/changelog
class ChangelogEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    model_version: str
    registered_at: datetime
    change_note: str
