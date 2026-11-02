import hashlib
import logging
import time
from typing import Any

from compliance_logging_sdk.core import ComplianceLogger
from compliance_logging_sdk.model.clinical_session import ClinicalSession
from compliance_logging_sdk.model.compliance_object import ComplianceObject
from compliance_logging_sdk.model.inference_result import InferenceResult
from compliance_logging_sdk.model.system_metadata import SystemMetadata

logger = logging.getLogger(__name__)

# the message of an exception can be long, only the start of it goes into the audit event
MAX_ERROR_LENGTH = 500

# bridge between the AI application and the compliance SDK
class ComplianceAdapter:

    # creates a ComplianceLogger for the queue folder and remembers model metadata and who the data controller is.
    def __init__(self, queue_dir: str, model_name: str, model_version: str, data_controller_id: str) -> None:
        if not data_controller_id.strip():
            raise ValueError("data_controller_id must name who is responsible for the data, it can not be empty")
        self.logger = ComplianceLogger(queue_dir)
        self.model_name = model_name
        self.model_version = model_version
        self.data_controller_id = data_controller_id
        self.start_time: float | None = None
        self.input_hash: str | None = None

    # computes a SHA-256 fingerprint of the input
    def start(self, input_bytes: bytes) -> None:
        self.start_time = time.perf_counter()
        self.input_hash = "sha256-" + hashlib.sha256(input_bytes).hexdigest()

    def finish(self, prediction: dict[str, Any], confidence: float | None) -> str:
        if self.start_time is None or self.input_hash is None:
            raise RuntimeError("finish() called before start()")

        elapsed_ms = (time.perf_counter() - self.start_time) * 1000

        result = InferenceResult(
            prediction=prediction,
            confidence=confidence,
            execution_time_ms=elapsed_ms,
        )
        return self.log(self.input_hash, result)

    # writes the event of one inference (a successful or a failed one) and forgets the state of start()
    def log(self, input_hash: str, result: InferenceResult) -> str:
        session = ClinicalSession(
            input_data_hash=input_hash,
            inference_result=result,
        )
        system = SystemMetadata(
            model_name=self.model_name,
            model_version=self.model_version,
        )
        event = ComplianceObject(
            system=system,
            clinical_session=session,
            data_controller_id=self.data_controller_id,
        )

        self.logger.write_event(event)
        self.start_time = None
        self.input_hash = None
        return event.event_id

    # a failed inference is an event too: it keeps the input fingerprint and the time it took, it has no prediction.
    # returns the id of that event, or None if start() was not called (then there is no input to log)
    def error(self, exception: BaseException) -> str | None:
        logger.error("Inference failed: %s", exception)
        if self.start_time is None or self.input_hash is None:
            return None
        elapsed_ms = (time.perf_counter() - self.start_time) * 1000
        message = f"{type(exception).__name__}: {exception}"
        return self.log(self.input_hash, InferenceResult(
            prediction={},
            confidence=None,
            execution_time_ms=elapsed_ms,
            status="failed",
            error_message=message[:MAX_ERROR_LENGTH],
        ))
