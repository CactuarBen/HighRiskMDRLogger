Sample application representing the attachment points.

It does not use a real AI framework. The model is simulated: `predict()` in
`sample_application/example_app.py` ignores its input, returns a random label
(`healthy` or `tumor`) with a random confidence between 0.6 and 0.99, and raises
`ValueError("model crashed")` in about 30% of the calls. The point of the
application is to show where a project attaches to the compliance adapter, not
to run a model.

The calling pattern is the one a real project would copy:

1) `adapter.start(data)` before the model runs: hashes the input (SHA-256) and starts the timer
2) the model runs
3) `adapter.finish(prediction, confidence)` when it succeeds: writes the event to the queue and returns its `event_id`
4) `adapter.error(exception)` when it fails: writes a failed event, so a crash is recorded as well

Run it from the repository root after installing the packages (see the root README):

    python -m sample_application.example_app

Events are appended to a queue file in the `queue` folder of the current directory. The forwarder (`03-compliance-forwarder`) delivers them to the backend (`04-compliance-backend`).
