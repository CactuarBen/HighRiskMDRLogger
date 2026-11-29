import json
import os
from typing import Any

from .audit_log import AuditLog
from .oversight import OversightRecord
from .signing import as_aware, format_timestamp

# the format of the events the API returns: "compliance" (the ComplianceObject as stored, the default) or "fhir"
# (the same stored event as a FHIR R5 AuditEvent). only the answer of GET /events and GET /events/{id} changes, the
# stored event and its signature are the same in both: the FHIR view is made from the stored row when it is asked for
EVENT_FORMATS = ("compliance", "fhir")

# the names which FHIR has no element for are written under urls of this project (a FHIR extension needs a url)
EXTENSION_URL = "urn:compliance-logging:extension:"
CODE_SYSTEM = "urn:compliance-logging:code:"


# reads the env var EVENT_FORMAT, "compliance" when it is not set. any other value is refused, so a typo
# does not silently give the other format
def get_event_format() -> str:
    event_format = os.environ.get("EVENT_FORMAT", "compliance").strip().lower()
    if event_format not in EVENT_FORMATS:
        raise RuntimeError(f"EVENT_FORMAT is '{event_format}', it has to be one of: {', '.join(EVENT_FORMATS)}")
    return event_format


# a value which FHIR has no element for goes into entity.detail: a name (the type) and one value
def detail(name: str, **value: Any) -> dict[str, Any]:
    return {"type": {"text": name}, **value}


# one stored event as a FHIR R5 AuditEvent (resource of the HL7 FHIR standard, release 5.0.0). decisions are the
# oversight records of the event (the clinicians who accepted or overrode the recommendation), they are not part of the
# event itself. this is "FHIR-shaped": the required elements of R5 are there, it was not checked with the official validator
def to_audit_event(event: AuditLog, decisions: list[OversightRecord]) -> dict[str, Any]:
    failed = event.status != "success"

    # the AI model is the first agent, then one agent for every decision of a clinician
    agents: list[dict[str, Any]] = [{
        "type": {"text": "AI model"},
        "who": {"display": f"{event.model_name} {event.model_version}"},
        "extension": [
            {"url": EXTENSION_URL + "model-name", "valueString": event.model_name},
            {"url": EXTENSION_URL + "model-version", "valueString": event.model_version},
        ],
    }]
    for decision in decisions:
        agents.append({
            "type": {"text": "human verifier"},
            "who": {"identifier": {"value": decision.human_verifier_id}},
            "requestor": True,
            "extension": [
                {"url": EXTENSION_URL + "override-flag", "valueBoolean": decision.override_flag},
                {"url": EXTENSION_URL + "override-justification", "valueString": decision.override_justification or ""},
                {"url": EXTENSION_URL + "verified-at",
                 "valueDateTime": format_timestamp(as_aware(decision.verified_at))},
            ],
        })

    details = [
        detail("input_data_hash", valueString=event.input_data_hash),
        detail("prediction", valueString=json.dumps(event.prediction, sort_keys=True)),
        detail("preprocessing", valueString=json.dumps(event.preprocessing, sort_keys=True)),
        detail("execution_time_ms", valueQuantity={"value": event.execution_time_ms, "unit": "ms"}),
        detail("retention_expires_at", valueDateTime=format_timestamp(as_aware(event.retention_expires_at))),
        detail("signature", valueString=event.signature or ""),
    ]
    # a model without a score has no confidence, the detail is left out instead of invented
    if event.confidence is not None:
        details.append(detail("confidence", valueQuantity={"value": event.confidence}))

    outcome: dict[str, Any] = {"code": {"system": "http://hl7.org/fhir/issue-severity",
                                        "code": "error" if failed else "success"}}
    if failed and event.error_message:
        outcome["detail"] = [{"text": event.error_message}]

    return {
        "resourceType": "AuditEvent",
        "id": event.event_id,
        "code": {"coding": [{"system": CODE_SYSTEM + "event-type", "code": "ai-inference",
                             "display": "AI inference"}]},
        "action": "E",
        "recorded": format_timestamp(as_aware(event.timestamp)),
        "outcome": outcome,
        "agent": agents,
        # the data controller is not the source which detected the event, so this is a weak fit (thesis, Table 6)
        "source": {"observer": {"identifier": {"value": event.data_controller_id}}},
        "entity": [{"detail": details}],
    }


# a list of events as a FHIR searchset Bundle
def to_bundle(events: list[AuditLog], decisions_by_event: dict[str, list[OversightRecord]]) -> dict[str, Any]:
    return {
        "resourceType": "Bundle",
        "type": "searchset",
        "entry": [{"resource": to_audit_event(event, decisions_by_event.get(event.event_id, []))} for event in events],
    }
