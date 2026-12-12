from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool


# every test signs with a key of its own, the backend has no default key (see test_signing_key_component.py)
@pytest.fixture(autouse=True)
def signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIGNING_KEY", "test-key")


@pytest.fixture
def session_factory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator["sessionmaker[Session]"]:
    monkeypatch.chdir(tmp_path)
    # importing audit_log, model_metadata and oversight registers the tables on Base, nothing in this file uses the names
    from compliance_backend import audit_log  # noqa: F401  # pylint: disable=unused-import
    from compliance_backend import model_metadata  # noqa: F401  # pylint: disable=unused-import
    from compliance_backend import oversight  # noqa: F401  # pylint: disable=unused-import
    from compliance_backend.database import Base

    # make every connection shares the same in-memory database
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


@pytest.fixture
def client(session_factory: "sessionmaker[Session]", monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("SIGNING_KEY", "test-key")
    from compliance_backend.database import get_db
    from compliance_backend.main import app

    def override_get_db() -> Iterator[Session]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
