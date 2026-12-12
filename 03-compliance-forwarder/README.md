Reads the files of the queue folder and sends the events to the backend using the POST request.
A sealed file is deleted once all of its events are delivered. The position of the forwarder is kept in `state/cursor.txt`.

`python -m compliance_forwarder.main --queue-dir queue --backend-url http://localhost:8000`