import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

# the backend is imported inside the functions on purpose, see conftest.py


def make_event(event_id: str = "event-1") -> dict[str, Any]:
    return {
        "event_id": event_id,
        "timestamp": "2026-10-29T10:00:00Z",
        "system": {"model_name": "demo-model", "model_version": "1.0"},
        "data_controller_id": "hospital-radiology",
        "clinical_session": {
            "input_data_hash": "sha256-abc",
            "inference_result": {"prediction": {"label": "tumor"}, "confidence": 0.9, "execution_time_ms": 1.5},
        },
    }


def make_decision(event_id: str = "event-1", **changes: Any) -> dict[str, Any]:
    decision: dict[str, Any] = {
        "event_id": event_id,
        "human_verifier_id": "dr-smith",
        "override_flag": True,
        "override_justification": "The lesion is a vessel, see the second series",
    }
    return {**decision, **changes}


@pytest.fixture
def stored_event(client: TestClient) -> str:
    client.post("/events", json=make_event())
    return "event-1"


# AI Act Article 14(4)(d): the clinician decides to disregard or override the output, and that decision is recorded
def test_an_override_is_stored_with_who_decided_and_why(client: TestClient, stored_event: str) -> None:
    response = client.post("/oversight/override", json=make_decision(stored_event))

    assert response.status_code == 201
    record = response.json()
    assert record["event_id"] == "event-1"
    assert record["human_verifier_id"] == "dr-smith"
    assert record["override_flag"] is True
    assert record["override_justification"] == "The lesion is a vessel, see the second series"
    assert record["record_id"]
    assert record["verified_at"]
    assert record["signature"]
    assert record["retention_expires_at"]


# GDPR Article 22: accepting the recommendation is a decision too, it shows the clinician really looked at it
def test_accepting_the_recommendation_needs_no_justification(client: TestClient, stored_event: str) -> None:
    response = client.post("/oversight/override", json=make_decision(
        stored_event, override_flag=False, override_justification=None))

    assert response.status_code == 201
    assert response.json()["override_flag"] is False
    assert response.json()["override_justification"] is None


@pytest.mark.parametrize("justification", [None, "", "   "])
def test_an_override_without_a_justification_is_refused(
    client: TestClient, stored_event: str, justification: str | None
) -> None:
    decision = make_decision(stored_event, override_justification=justification)

    response = client.post("/oversight/override", json=decision)

    assert response.status_code == 422
    assert client.get(f"/oversight/override/{stored_event}").json() == []


@pytest.mark.parametrize("verifier", ["", " ", "   "])
def test_a_decision_without_a_clinician_is_refused(client: TestClient, stored_event: str, verifier: str) -> None:
    response = client.post("/oversight/override", json=make_decision(stored_event, human_verifier_id=verifier))

    assert response.status_code == 422


def test_a_decision_without_the_clinician_field_or_the_flag_is_refused(client: TestClient, stored_event: str) -> None:
    for missing in ("human_verifier_id", "override_flag", "event_id"):
        decision = make_decision(stored_event)
        del decision[missing]

        assert client.post("/oversight/override", json=decision).status_code == 422


def test_a_decision_about_an_unknown_event_is_404(client: TestClient) -> None:
    response = client.post("/oversight/override", json=make_decision("does-not-exist"))

    assert response.status_code == 404


# the time of the decision comes from the backend, the caller can not backdate it
def test_the_time_of_the_decision_is_set_by_the_backend(client: TestClient, stored_event: str) -> None:
    before = datetime.now(UTC).replace(tzinfo=None)

    record = client.post("/oversight/override", json=make_decision(
        stored_event, verified_at="2020-01-01T00:00:00Z")).json()

    assert datetime.fromisoformat(record["verified_at"]) >= before


# an event can have several decisions: none replaces another, the history stays
def test_every_decision_about_an_event_is_kept_oldest_first(client: TestClient, stored_event: str) -> None:
    client.post("/oversight/override", json=make_decision(stored_event, human_verifier_id="dr-smith"))
    client.post("/oversight/override", json=make_decision(
        stored_event, human_verifier_id="dr-jones", override_flag=False, override_justification=None))

    history = client.get(f"/oversight/override/{stored_event}").json()

    assert [record["human_verifier_id"] for record in history] == ["dr-smith", "dr-jones"]
    assert [record["override_flag"] for record in history] == [True, False]


def test_an_event_without_a_decision_has_an_empty_history(client: TestClient, stored_event: str) -> None:
    assert client.get(f"/oversight/override/{stored_event}").json() == []


def test_the_history_of_an_unknown_event_is_404(client: TestClient) -> None:
    assert client.get("/oversight/override/does-not-exist").status_code == 404


def test_the_decisions_of_one_event_do_not_show_up_for_another(client: TestClient) -> None:
    client.post("/events", json=make_event("event-1"))
    client.post("/events", json=make_event("event-2"))
    client.post("/oversight/override", json=make_decision("event-1"))

    assert client.get("/oversight/override/event-2").json() == []


# the override history of a clinician (the API group of AI Act Article 14)
def test_the_decisions_of_a_clinician_are_listed_newest_first(client: TestClient) -> None:
    for number in (1, 2, 3):
        client.post("/events", json=make_event(f"event-{number}"))
        client.post("/oversight/override", json=make_decision(f"event-{number}"))
    client.post("/oversight/override", json=make_decision("event-1", human_verifier_id="dr-jones"))

    decisions = client.get("/oversight/clinician/dr-smith").json()

    assert [record["event_id"] for record in decisions] == ["event-3", "event-2", "event-1"]
    assert {record["human_verifier_id"] for record in decisions} == {"dr-smith"}


def test_the_decisions_of_a_clinician_are_paged(client: TestClient) -> None:
    for number in (1, 2, 3):
        client.post("/events", json=make_event(f"event-{number}"))
        client.post("/oversight/override", json=make_decision(f"event-{number}"))

    page = client.get("/oversight/clinician/dr-smith", params={"limit": 2, "offset": 1}).json()

    assert [record["event_id"] for record in page] == ["event-2", "event-1"]
    assert client.get("/oversight/clinician/dr-smith", params={"limit": 0}).status_code == 422


def test_an_unknown_clinician_has_no_decisions(client: TestClient) -> None:
    assert client.get("/oversight/clinician/nobody").json() == []


# the decision is not stored inside the event: the event stays as it was signed
def test_a_decision_does_not_change_the_event(client: TestClient, stored_event: str) -> None:
    before = client.get(f"/events/{stored_event}").json()

    client.post("/oversight/override", json=make_decision(stored_event))

    assert client.get(f"/events/{stored_event}").json() == before
    assert client.get(f"/events/{stored_event}/verify").json()["signature_valid"] is True


# the decision is signed like an event, so a changed decision no longer matches its signature
def test_a_decision_verifies_and_a_changed_one_does_not(
    client: TestClient, stored_event: str, session_factory: "sessionmaker[Session]"
) -> None:
    from compliance_backend.oversight import OversightRecord
    from compliance_backend.write_once import OVERSIGHT_NO_UPDATE_TRIGGER

    record_id = client.post("/oversight/override", json=make_decision(stored_event)).json()["record_id"]
    verified = client.get(f"/oversight/record/{record_id}/verify").json()
    assert verified == {"record_id": record_id, "signature_valid": True}

    # someone with administrator access removes the rule and rewrites the justification
    with session_factory() as db:
        db.execute(text(f"DROP TRIGGER {OVERSIGHT_NO_UPDATE_TRIGGER}"))
        db.query(OversightRecord).update({"override_justification": "never mind"})
        db.commit()

    assert client.get(f"/oversight/record/{record_id}/verify").json()["signature_valid"] is False


def test_the_signature_covers_every_field_of_the_decision(
    client: TestClient, stored_event: str, session_factory: "sessionmaker[Session]"
) -> None:
    from compliance_backend.oversight import OversightRecord
    from compliance_backend.write_once import OVERSIGHT_NO_UPDATE_TRIGGER

    record_id = client.post("/oversight/override", json=make_decision(stored_event)).json()["record_id"]
    changes: dict[str, Any] = {
        "human_verifier_id": "someone-else",
        "override_flag": False,
        "override_justification": "changed",
        "event_id": "other-event",
        "verified_at": datetime(2020, 1, 1),
    }
    for column, value in changes.items():
        with session_factory() as db:
            db.execute(text(f"DROP TRIGGER IF EXISTS {OVERSIGHT_NO_UPDATE_TRIGGER}"))
            original = db.get(OversightRecord, record_id)
            assert original is not None
            old_value = getattr(original, column)
            db.query(OversightRecord).update({column: value})
            db.commit()
        assert client.get(f"/oversight/record/{record_id}/verify").json()["signature_valid"] is False, column
        with session_factory() as db:
            db.query(OversightRecord).update({column: old_value})
            db.commit()
        assert client.get(f"/oversight/record/{record_id}/verify").json()["signature_valid"] is True, column


def test_a_free_text_justification_can_not_be_shifted_into_another_field(client: TestClient, stored_event: str) -> None:
    # the values are signed as json, a separator inside the text must not make two different records look the same
    first = client.post("/oversight/override", json=make_decision(stored_event, override_justification="a|b")).json()
    second = client.post("/oversight/override", json=make_decision(stored_event, override_justification="a")).json()

    assert first["signature"] != second["signature"]


def test_verifying_an_unknown_record_is_404(client: TestClient) -> None:
    assert client.get("/oversight/record/does-not-exist/verify").status_code == 404


# the same write-once rule as the events
def test_a_stored_decision_can_not_be_changed_in_the_database(
    client: TestClient, stored_event: str, session_factory: "sessionmaker[Session]"
) -> None:
    from compliance_backend.oversight import OversightRecord

    client.post("/oversight/override", json=make_decision(stored_event))

    with session_factory() as db:
        with pytest.raises(DBAPIError, match="can not be changed"):
            db.query(OversightRecord).update({"override_flag": False})
            db.commit()


def test_a_stored_decision_can_not_be_deleted_by_normal_code(
    client: TestClient, stored_event: str, session_factory: "sessionmaker[Session]"
) -> None:
    from compliance_backend.oversight import OversightRecord

    client.post("/oversight/override", json=make_decision(stored_event))

    with session_factory() as db:
        with pytest.raises(DBAPIError, match="only be deleted by the purge"):
            db.query(OversightRecord).delete()
            db.commit()


# retention: the decision is kept for the retention period counted from the moment it was made, then the purge deletes it
def test_the_decision_is_kept_for_the_retention_period(client: TestClient, stored_event: str) -> None:
    record = client.post("/oversight/override", json=make_decision(stored_event)).json()

    expires = datetime.fromisoformat(record["retention_expires_at"])
    assert timedelta(days=179) < expires - datetime.now(UTC).replace(tzinfo=None) <= timedelta(days=180)


def test_the_purge_deletes_expired_decisions_and_logs_it_before(
    client: TestClient, stored_event: str, session_factory: "sessionmaker[Session]", tmp_path: Path
) -> None:
    from compliance_backend.oversight import OversightRecord
    from compliance_backend.purge import purge_oversight

    client.post("/oversight/override", json=make_decision(stored_event))
    purge_log = tmp_path / "purge_log.jsonl"

    with session_factory() as db:
        assert purge_oversight(db, purge_log, now=datetime.now(UTC) + timedelta(days=10)) == 0
        assert not purge_log.exists()
        assert purge_oversight(db, purge_log, dry_run=True, now=datetime.now(UTC) + timedelta(days=181)) == 1
        assert db.query(OversightRecord).count() == 1
        assert purge_oversight(db, purge_log, now=datetime.now(UTC) + timedelta(days=181)) == 1
        assert db.query(OversightRecord).count() == 0

    (line,) = purge_log.read_text(encoding="utf-8").splitlines()
    assert json.loads(line)["table"] == "oversight_records"
    assert json.loads(line)["deleted"] == 1


def test_a_decision_that_has_to_be_kept_survives_the_purge(
    client: TestClient, stored_event: str, session_factory: "sessionmaker[Session]", tmp_path: Path
) -> None:
    from compliance_backend.oversight import OversightRecord
    from compliance_backend.purge import purge_oversight

    client.post("/oversight/override", json=make_decision(stored_event))

    with session_factory() as db:
        purge_oversight(db, tmp_path / "purge_log.jsonl", now=datetime.now(UTC) + timedelta(days=100))
        assert db.query(OversightRecord).count() == 1
