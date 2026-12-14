from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field, computed_field

from .clinical_session import ClinicalSession
from .system_metadata import SystemMetadata


# full audit record
# it's the top-level object that gets written to the queue and sent to the backend
class ComplianceObject(BaseModel):
    event_id: str = Field(default_factory=lambda: str(uuid4())) # unique id, generated automatically
    # when it was logged, in UTC, generated automatically
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    system: SystemMetadata
    clinical_session: ClinicalSession
    # who is responsible for the data, for example the hospital department that runs the system. it is on every record, so it can not be missing, empty or only spaces
    data_controller_id: str = Field(min_length=1, pattern=r"\S")

    # retention: 6 months minimum per AI Act, default 185 days (6 months + buffer)
    retention_period_days: int = Field(default=185, ge=180)
    # populated by backend after signing
    compliance_signature: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def eu_ai_act(self) -> dict[str, Any]:
        """Regulatory view mapping to EU AI Act articles."""
        return {
            "art_12_logging": {
                "event_id": self.event_id,
                "timestamp": self.timestamp.isoformat(),
                "retention_period_days": self.retention_period_days,
            },
            "art_13_transparency": {
                "model_name": self.system.model_name,
                "model_version": self.system.model_version,
                "risk_classification": self.system.risk_classification,
            },
            "art_14_human_oversight": {
                "human_verifier_id": self.clinical_session.human_verifier_id,
                "verification_timestamp": (
                    self.clinical_session.verification_timestamp.isoformat()
                    if self.clinical_session.verification_timestamp else None
                ),
                "override_flag": self.clinical_session.override_flag,
                "override_justification": self.clinical_session.override_justification,
            },
            "art_15_accuracy_robustness_cybersecurity": {
                "accuracy_benchmark": self.system.accuracy_benchmark,
                "robustness_score": self.system.robustness_score,
                "cybersecurity_level": self.system.cybersecurity_level,
            },
            "art_19_26_quality_management": {
                "preprocessing_steps": len(self.clinical_session.preprocessing),
                "execution_time_ms": self.clinical_session.inference_result.execution_time_ms,
                "status": self.clinical_session.inference_result.status,
            },
        }

    @computed_field  # type: ignore[prop-decorator]
    @property
    def gdpr(self) -> dict[str, Any]:
        """Regulatory view mapping to GDPR articles."""
        return {
            "art_5_data_minimisation": {
                "input_data_hash": self.clinical_session.input_data_hash,
                "data_controller_id": self.data_controller_id,
            },
            "art_22_automated_decision": {
                "human_verifier_id": self.clinical_session.human_verifier_id,
                "override_flag": self.clinical_session.override_flag,
            },
            "art_25_data_protection_by_design": {
                "retention_period_days": self.retention_period_days,
            },
            "art_32_security": {
                "compliance_signature": self.compliance_signature,
                "cybersecurity_level": self.system.cybersecurity_level,
            },
        }

    @computed_field  # type: ignore[prop-decorator]
    @property
    def pld(self) -> dict[str, Any]:
        """Regulatory view mapping to Product Liability Directive."""
        return {
            "art_10_defect_traceability": {
                "event_id": self.event_id,
                "timestamp": self.timestamp.isoformat(),
                "model_name": self.system.model_name,
                "model_version": self.system.model_version,
                "input_data_hash": self.clinical_session.input_data_hash,
                "execution_time_ms": self.clinical_session.inference_result.execution_time_ms,
                "status": self.clinical_session.inference_result.status,
                "error_message": self.clinical_session.inference_result.error_message,
            },
        }
