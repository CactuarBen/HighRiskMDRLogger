import functools
import hashlib
import logging
import time
from collections.abc import Callable, Collection, Sequence
from typing import Any

from .core import ComplianceLogger
from .model.clinical_session import ClinicalSession
from .model.compliance_object import ComplianceObject
from .model.inference_result import InferenceResult
from .model.preprocessing_step import PreprocessingStep
from .model.system_metadata import SystemMetadata

logger = logging.getLogger(__name__)

# the message of an exception can be long, only the start of it goes into the audit event
MAX_ERROR_LENGTH = 500


# a SHA-256 fingerprint of the input (for example the image), the input itself is never stored
def fingerprint(input_bytes: bytes) -> str:
    return "sha256-" + hashlib.sha256(input_bytes).hexdigest()


# data minimisation for the output (GDPR Article 25(2)): when allowed_keys is given, only these top-level keys of the
# prediction are kept, everything else never reaches the queue. None keeps the whole prediction
def minimise(prediction: dict[str, Any], allowed_keys: Collection[str] | None) -> dict[str, Any]:
    if allowed_keys is None:
        return prediction
    return {key: value for key, value in prediction.items() if key in allowed_keys}


# the failed inference as an inference result: no prediction, no confidence, what went wrong
def failed_result(exception: BaseException, execution_time_ms: float) -> InferenceResult:
    message = f"{type(exception).__name__}: {exception}"
    return InferenceResult(
        prediction={},
        confidence=None,
        execution_time_ms=execution_time_ms,
        status="failed",
        error_message=message[:MAX_ERROR_LENGTH],
    )


# the steps as objects, they can be given as PreprocessingStep or as plain dictionaries
def as_steps(steps: Sequence[PreprocessingStep | dict[str, Any]] | None) -> list[PreprocessingStep]:
    return [PreprocessingStep.model_validate(step) for step in steps or []]


# assembles the audit record of one inference
def build_event(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    model_name: str,
    model_version: str,
    data_controller_id: str,
    input_hash: str,
    result: InferenceResult,
    preprocessing: Sequence[PreprocessingStep] = (),
    # Art. 15 metrics
    accuracy_benchmark: float | None = None,
    robustness_score: float | None = None,
    cybersecurity_level: str | None = None,
    risk_classification: str = "high-risk",
    # retention
    retention_period_days: int = 185,
    # human oversight fields (optional, may be set async)
    human_verifier_id: str | None = None,
    verification_timestamp: Any = None,
    override_flag: bool | None = None,
    override_justification: str | None = None,
) -> ComplianceObject:
    return ComplianceObject(
        system=SystemMetadata(
            model_name=model_name,
            model_version=model_version,
            accuracy_benchmark=accuracy_benchmark,
            robustness_score=robustness_score,
            cybersecurity_level=cybersecurity_level,
            risk_classification=risk_classification,  # type: ignore[arg-type]
        ),
        clinical_session=ClinicalSession(
            input_data_hash=input_hash,
            inference_result=result,
            preprocessing=list(preprocessing),
            human_verifier_id=human_verifier_id,
            verification_timestamp=verification_timestamp,
            override_flag=override_flag,
            override_justification=override_justification,
        ),
        data_controller_id=data_controller_id,
        retention_period_days=retention_period_days,
    )


# @trace(...) records every call of the decorated function as an audit event (AI Act Article 12(1)), without a change
# of the function itself. the contract: the function takes the input as bytes (first argument) and returns
# (prediction, confidence). preprocessing lists the transforms the caller applied to the input, they are recorded
# with every event. prediction_keys limits which keys of the prediction are stored (the function still returns all
# of them to its caller). when it raises, a failed event is written and the exception goes on to the caller.
# a failure of the logging itself never reaches the application: it is written to Python's log and the result of the
# function is returned as it is (the interceptor must not affect the clinical engine)
def trace(
    compliance_logger: ComplianceLogger,
    model_name: str,
    model_version: str,
    data_controller_id: str,
    preprocessing: Sequence[PreprocessingStep | dict[str, Any]] | None = None,
    prediction_keys: Collection[str] | None = None,
) -> Callable[[Callable[..., tuple[dict[str, Any], float | None]]], Callable[..., tuple[dict[str, Any], float | None]]]:
    if not data_controller_id.strip():
        raise ValueError("data_controller_id must name who is responsible for the data, it can not be empty")
    steps = as_steps(preprocessing)     # checked once, when the decorator is created

    def record(input_hash: str, result: InferenceResult) -> None:
        try:
            event = build_event(model_name, model_version, data_controller_id, input_hash, result, steps)
            compliance_logger.write_event(event)
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("the audit event could not be written")

    def decorator(function: Callable[..., tuple[dict[str, Any], float | None]]):
        @functools.wraps(function)
        def wrapper(input_bytes: bytes, *args: Any, **kwargs: Any) -> tuple[dict[str, Any], float | None]:
            input_hash = fingerprint(input_bytes)
            started = time.perf_counter()
            try:
                prediction, confidence = function(input_bytes, *args, **kwargs)
            except Exception as error:
                record(input_hash, failed_result(error, (time.perf_counter() - started) * 1000))
                raise
            record(input_hash, InferenceResult(
                prediction=minimise(prediction, prediction_keys),
                confidence=confidence,
                execution_time_ms=(time.perf_counter() - started) * 1000,
            ))
            return prediction, confidence

        return wrapper

    return decorator
