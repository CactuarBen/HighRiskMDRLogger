Writes the events into the queue which is read by the forwarder.
The queue is a folder with one file per run of the application: `queue_<start time>.jsonl.open` is written to, and when the run ends the file is renamed to `queue_<start time>.jsonl` (sealed). A file left open by a killed process is sealed by the next start.

Contains the four models 
- ClinicalSession
- ComplianceObject
- InferenceResult
- SystemMetadata

as well as
- ComplianceLogger