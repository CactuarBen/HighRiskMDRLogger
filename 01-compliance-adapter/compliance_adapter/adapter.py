import logging
import time
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from compliance_logging_sdk.core import ComplianceLogger
from compliance_logging_sdk.model.inference_result import InferenceResult
from compliance_logging_sdk.model.preprocessing_step import PreprocessingStep
from compliance_logging_sdk.model.system_metadata import SystemMetadata
from compliance_logging_sdk.tracing import as_steps, build_event, failed_result, fingerprint, minimise

logger = logging.getLogger(__name__)


@dataclass
class _InferenceState:
    """Per-inference state that is reset after each log() call."""
    start_time: float | None = None
    input_hash: str | None = None
    preprocessing: list[PreprocessingStep] = field(default_factory=list)
    # human oversight fields (set via start())
    human_verifier_id: str | None = None
    verification_timestamp: datetime | None = None
    override_flag: bool | None = None
    override_justification: str | None = None


# bridge between the AI application and the compliance SDK
class ComplianceAdapter:

    # creates a ComplianceLogger for the queue folder and remembers model metadata and who the data controller is.
    # prediction_keys (optional) limits which keys of the prediction are stored: the rest never reaches the queue
    # (GDPR Article 25(2), data minimisation). without it the whole prediction is stored
    def __init__(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        queue_dir: str,
        model_name: str,
        model_version: str,
        data_controller_id: str,
        prediction_keys: Collection[str] | None = None,
        # Art. 15 metrics
        accuracy_benchmark: float | None = None,
        robustness_score: float | None = None,
        cybersecurity_level: str | None = None,
        risk_classification: str = "high-risk",
        # retention
        retention_period_days: int = 185,
    ) -> None:
        if not data_controller_id.strip():
            raise ValueError("data_controller_id must name who is responsible for the data, it can not be empty")
        self._logger = ComplianceLogger(queue_dir)
        self._system = SystemMetadata(
            model_name=model_name,
            model_version=model_version,
            accuracy_benchmark=accuracy_benchmark,
            robustness_score=robustness_score,
            cybersecurity_level=cybersecurity_level,
            risk_classification=risk_classification,
        )
        self._data_controller_id = data_controller_id
        self._prediction_keys = prediction_keys
        self._retention_period_days = retention_period_days
        self._state = _InferenceState()

    # computes a SHA-256 fingerprint of the input. preprocessing lists the transforms that were applied to the input
    # before the model saw it (in order), as PreprocessingStep or as dictionaries with a name and parameters.
    # human oversight fields are optional (verification may happen async)
    def start(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        input_bytes: bytes,
        preprocessing: Sequence[PreprocessingStep | dict[str, Any]] | None = None,
        human_verifier_id: str | None = None,
        verification_timestamp: datetime | None = None,
        override_flag: bool | None = None,
        override_justification: str | None = None,
    ) -> None:
        self._state = _InferenceState(
            start_time=time.perf_counter(),
            input_hash=fingerprint(input_bytes),
            preprocessing=as_steps(preprocessing),
            human_verifier_id=human_verifier_id,
            verification_timestamp=verification_timestamp,
            override_flag=override_flag,
            override_justification=override_justification,
        )

    def finish(self, prediction: dict[str, Any], confidence: float | None) -> str:
        if self._state.start_time is None or self._state.input_hash is None:
            raise RuntimeError("finish() called before start()")

        elapsed_ms = (time.perf_counter() - self._state.start_time) * 1000

        result = InferenceResult(
            prediction=minimise(prediction, self._prediction_keys),
            confidence=confidence,
            execution_time_ms=elapsed_ms,
        )
        return self._log(self._state.input_hash, result)

    # writes the event of one inference (a successful or a failed one) and forgets the state of start()
    def _log(self, input_hash: str, result: InferenceResult) -> str:
        event = build_event(
            self._system.model_name,
            self._system.model_version,
            self._data_controller_id,
            input_hash,
            result,
            self._state.preprocessing,
            accuracy_benchmark=self._system.accuracy_benchmark,
            robustness_score=self._system.robustness_score,
            cybersecurity_level=self._system.cybersecurity_level,
            risk_classification=self._system.risk_classification,
            retention_period_days=self._retention_period_days,
            human_verifier_id=self._state.human_verifier_id,
            verification_timestamp=self._state.verification_timestamp,
            override_flag=self._state.override_flag,
            override_justification=self._state.override_justification,
        )
        self._logger.write_event(event)
        self._state = _InferenceState()
        return event.event_id

    # a failed inference is an event too: it keeps the input fingerprint and the time it took, it has no prediction.
    # returns the id of that event, or None if start() was not called (then there is no input to log)
    def error(self, exception: BaseException) -> str | None:
        logger.error("Inference failed: %s", exception)
        if self._state.start_time is None or self._state.input_hash is None:
            return None
        elapsed_ms = (time.perf_counter() - self._state.start_time) * 1000
        return self._log(self._state.input_hash, failed_result(exception, elapsed_ms))

    def close(self) -> None:
        """Close the underlying logger, sealing the queue file for this run."""
        self._logger.close()
