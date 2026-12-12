from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

# the backend is imported inside the functions on purpose, see conftest.py


def make_metadata(version: str = "1.0", **changes: Any) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "model_name": "demo-model",
        "model_version": version,
        "intended_purpose": "Segmentation of liver tumours in CT images",
        "accuracy_benchmark": 0.94,
        "robustness_score": 0.9,
        "limitations": "Not validated for paediatric patients",
        "foreseeable_risks": "A missed lesion",
        "change_note": "First release",
    }
    return {**metadata, **changes}


# AI Act Article 13(3)(b): the deployer can see what the model is for and how well it performs
def test_registered_metadata_is_returned(client: TestClient) -> None:
    posted = client.post("/metadata/model", json=make_metadata())

    assert posted.status_code == 201
    stored = client.get("/metadata/model/demo-model").json()
    for name, value in make_metadata().items():
        assert stored[name] == value
    assert stored["registered_at"]
    assert posted.json() == stored


def test_a_specific_version_can_be_read(client: TestClient) -> None:
    client.post("/metadata/model", json=make_metadata("1.0", accuracy_benchmark=0.9))
    client.post("/metadata/model", json=make_metadata("2.0", accuracy_benchmark=0.95))

    assert client.get("/metadata/model/demo-model/1.0").json()["accuracy_benchmark"] == 0.9
    assert client.get("/metadata/model/demo-model/2.0").json()["accuracy_benchmark"] == 0.95


def test_the_latest_version_is_the_one_registered_last(client: TestClient) -> None:
    client.post("/metadata/model", json=make_metadata("2.0"))
    client.post("/metadata/model", json=make_metadata("1.1"))  # a patch of the old line, registered after

    assert client.get("/metadata/model/demo-model").json()["model_version"] == "1.1"


def test_the_metadata_of_another_model_is_not_mixed_in(client: TestClient) -> None:
    client.post("/metadata/model", json=make_metadata("1.0"))
    client.post("/metadata/model", json=make_metadata("1.0", model_name="other-model", intended_purpose="Other"))

    assert client.get("/metadata/model/other-model").json()["intended_purpose"] == "Other"
    assert len(client.get("/metadata/model/demo-model/changelog").json()) == 1


# AI Act Article 13(3)(c): the version history and what changed
def test_the_changelog_lists_the_versions_newest_first(client: TestClient) -> None:
    for version, note in (("1.0", "First release"), ("1.1", "Retrained"), ("2.0", "New architecture")):
        client.post("/metadata/model", json=make_metadata(version, change_note=note))

    changelog = client.get("/metadata/model/demo-model/changelog").json()

    assert [entry["model_version"] for entry in changelog] == ["2.0", "1.1", "1.0"]
    assert [entry["change_note"] for entry in changelog] == ["New architecture", "Retrained", "First release"]
    assert all(entry["registered_at"] for entry in changelog)
    assert set(changelog[0]) == {"model_version", "registered_at", "change_note"}


# "changelog" is a route, not a version called changelog
def test_a_version_called_changelog_does_not_hide_the_changelog(client: TestClient) -> None:
    client.post("/metadata/model", json=make_metadata("1.0"))

    assert isinstance(client.get("/metadata/model/demo-model/changelog").json(), list)


def test_unknown_models_and_versions_are_404(client: TestClient) -> None:
    client.post("/metadata/model", json=make_metadata("1.0"))

    assert client.get("/metadata/model/unknown").status_code == 404
    assert client.get("/metadata/model/unknown/changelog").status_code == 404
    assert client.get("/metadata/model/demo-model/9.9").status_code == 404
    assert client.get("/metadata/model/unknown/1.0").status_code == 404


# a registered version is a statement that the deployer relied on, it is not replaced afterwards
def test_a_version_can_only_be_registered_once(client: TestClient) -> None:
    client.post("/metadata/model", json=make_metadata("1.0"))

    again = client.post("/metadata/model", json=make_metadata("1.0", accuracy_benchmark=0.99))

    assert again.status_code == 409
    assert client.get("/metadata/model/demo-model/1.0").json()["accuracy_benchmark"] == 0.94


@pytest.mark.parametrize("changes", [
    {"model_name": ""}, {"model_name": " "}, {"model_version": ""}, {"model_version": "  "},
    {"intended_purpose": ""}, {"intended_purpose": "   "},
    {"accuracy_benchmark": 1.5}, {"accuracy_benchmark": -0.1}, {"robustness_score": 2},
])
def test_incomplete_or_impossible_metadata_is_refused(client: TestClient, changes: dict[str, Any]) -> None:
    response = client.post("/metadata/model", json=make_metadata(**changes))

    assert response.status_code == 422
    assert client.get("/metadata/model/demo-model").status_code == 404


def test_the_performance_numbers_are_optional(client: TestClient) -> None:
    metadata = make_metadata()
    del metadata["accuracy_benchmark"]
    del metadata["robustness_score"]

    assert client.post("/metadata/model", json=metadata).status_code == 201
    assert client.get("/metadata/model/demo-model").json()["accuracy_benchmark"] is None


# the same write-once rule as the events: the database itself refuses to change or delete a registered version
def test_registered_metadata_can_not_be_changed_in_the_database(
    client: TestClient, session_factory: "sessionmaker[Session]"
) -> None:
    from compliance_backend.model_metadata import ModelMetadata

    client.post("/metadata/model", json=make_metadata())

    with session_factory() as db:
        with pytest.raises(DBAPIError, match="can not be changed"):
            db.query(ModelMetadata).update({"accuracy_benchmark": 0.99})
            db.commit()


def test_registered_metadata_can_not_be_deleted_in_the_database(
    client: TestClient, session_factory: "sessionmaker[Session]"
) -> None:
    from compliance_backend.model_metadata import ModelMetadata

    client.post("/metadata/model", json=make_metadata())

    with session_factory() as db:
        with pytest.raises(DBAPIError, match="can not be deleted"):
            db.query(ModelMetadata).delete()
            db.commit()

    assert client.get("/metadata/model/demo-model").status_code == 200


# the purge only deletes expired events, never registered metadata
def test_the_purge_does_not_touch_registered_metadata(
    client: TestClient, session_factory: "sessionmaker[Session]", tmp_path: Any
) -> None:
    from datetime import UTC, datetime, timedelta

    from compliance_backend.purge import purge

    client.post("/metadata/model", json=make_metadata())

    with session_factory() as db:
        purge(db, tmp_path / "purge_log.jsonl", now=datetime.now(UTC) + timedelta(days=3650))

    assert client.get("/metadata/model/demo-model").status_code == 200
