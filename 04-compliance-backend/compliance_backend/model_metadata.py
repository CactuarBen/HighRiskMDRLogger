from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import DateTime, Float, String, Table, event
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .database import Base, get_db
from .schemas.changelog_entry import ChangelogEntry
from .schemas.model_metadata_in import ModelMetadataIn
from .schemas.model_metadata_response import ModelMetadataResponse
from .write_once import install_rules


# one row per registered version of a model. rows are write-once (see write_once.py): a change is a new version
class ModelMetadata(Base):

    __tablename__ = "model_metadata"

    model_name: Mapped[str] = mapped_column(String, primary_key=True)
    model_version: Mapped[str] = mapped_column(String, primary_key=True)
    intended_purpose: Mapped[str] = mapped_column(String)
    accuracy_benchmark: Mapped[float | None] = mapped_column(Float)
    robustness_score: Mapped[float | None] = mapped_column(Float)
    limitations: Mapped[str] = mapped_column(String, default="")
    foreseeable_risks: Mapped[str] = mapped_column(String, default="")
    change_note: Mapped[str] = mapped_column(String, default="")
    registered_at: Mapped[datetime] = mapped_column(DateTime)


@event.listens_for(ModelMetadata.__table__, "after_create")
def add_write_once_rules(_target: Table, connection: Connection, **_kwargs: Any) -> None:
    install_rules(connection)


DbSession = Annotated[Session, Depends(get_db)]

MODEL_NOT_FOUND = "Model not found, make sure the model name (and version) is correct"

router = APIRouter(prefix="/metadata/model")


# registers what is stated about a version of a model. a version can be registered once, it can not be changed
@router.post("", response_model=ModelMetadataResponse, status_code=201)
def register_model(metadata: ModelMetadataIn, db: DbSession) -> ModelMetadata:
    row = ModelMetadata(**metadata.model_dump(), registered_at=datetime.now(UTC))
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="This version of the model is already registered, register the changes as a new version",
        ) from None
    db.refresh(row)
    return row


# the versions of a model, newest first: when each was registered and what changed (AI Act Article 13(3)(c))
@router.get("/{model_name}/changelog", response_model=list[ChangelogEntry])
def get_changelog(model_name: str, db: DbSession) -> list[ModelMetadata]:
    rows = (db.query(ModelMetadata).filter(ModelMetadata.model_name == model_name)
            .order_by(ModelMetadata.registered_at.desc(), ModelMetadata.model_version.desc()).all())
    if not rows:
        raise HTTPException(status_code=404, detail=MODEL_NOT_FOUND)
    return rows


# one version of a model
@router.get("/{model_name}/{model_version}", response_model=ModelMetadataResponse)
def get_model_version(model_name: str, model_version: str, db: DbSession) -> ModelMetadata:
    row = db.get(ModelMetadata, (model_name, model_version))
    if row is None:
        raise HTTPException(status_code=404, detail=MODEL_NOT_FOUND)
    return row


# the version that was registered last (AI Act Article 13(3)(b))
@router.get("/{model_name}", response_model=ModelMetadataResponse)
def get_latest_model(model_name: str, db: DbSession) -> ModelMetadata:
    row = (db.query(ModelMetadata).filter(ModelMetadata.model_name == model_name)
           .order_by(ModelMetadata.registered_at.desc(), ModelMetadata.model_version.desc()).first())
    if row is None:
        raise HTTPException(status_code=404, detail=MODEL_NOT_FOUND)
    return row
