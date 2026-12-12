import logging
import time
from collections.abc import Collection, Sequence
from typing import Any

from compliance_logging_sdk.core import ComplianceLogger
from compliance_logging_sdk.model.inference_result import InferenceResult
from compliance_logging_sdk.model.preprocessing_step import PreprocessingStep
from compliance_logging_sdk.tracing import as_steps, build_event, failed_result, fingerprint, minimise

logger = logging.getLogger(__name__)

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
    ) -> None:
        if not data_controller_id.strip():
            raise ValueError("data_controller_id must name who is responsible for the data, it can not be empty")
        self.logger = ComplianceLogger(queue_dir)
        self.model_name = model_name
        self.model_version = model_version
        self.data_controller_id = data_controller_id
        self.prediction_keys = prediction_keys
        self.start_time: float | None = None
        self.input_hash: str | None = None
        self.preprocessing: list[PreprocessingStep] = []

    # computes a SHA-256 fingerprint of the input. preprocessing lists the transforms that were applied to the input
    # before the model saw it (in order), as PreprocessingStep or as dictionaries with a name and parameters
    def start(
        self, input_bytes: bytes, preprocessing: Sequence[PreprocessingStep | dict[str, Any]] | None = None
    ) -> None:
        self.preprocessing = as_steps(preprocessing)
        self.start_time = time.perf_counter()
        self.input_hash = fingerprint(input_bytes)

    def finish(self, prediction: dict[str, Any], confidence: float | None) -> str:
        if self.start_time is None or self.input_hash is None:
            raise RuntimeError("finish() called before start()")

        elapsed_ms = (time.perf_counter() - self.start_time) * 1000

        result = InferenceResult(
            prediction=minimise(prediction, self.prediction_keys),
            confidence=confidence,
            execution_time_ms=elapsed_ms,
        )
        return self.log(self.input_hash, result)

    # writes the event of one inference (a successful or a failed one) and forgets the state of start()
    def log(self, input_hash: str, result: InferenceResult) -> str:
        event = build_event(
            self.model_name, self.model_version, self.data_controller_id, input_hash, result, self.preprocessing
        )
        self.logger.write_event(event)
        self.start_time = None
        self.input_hash = None
        self.preprocessing = []
        return event.event_id

    # a failed inference is an event too: it keeps the input fingerprint and the time it took, it has no prediction.
    # returns the id of that event, or None if start() was not called (then there is no input to log)
    def error(self, exception: BaseException) -> str | None:
        logger.error("Inference failed: %s", exception)
        if self.start_time is None or self.input_hash is None:
            return None
        elapsed_ms = (time.perf_counter() - self.start_time) * 1000
        return self.log(self.input_hash, failed_result(exception, elapsed_ms))
