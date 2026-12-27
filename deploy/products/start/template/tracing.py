"""Sends one span per model call to the collector: OpenTelemetry over HTTP, as JSON, with the standard library only.

It never makes a request wait or fail: a thread of its own sends, gives up after 10 seconds and drops what it could not
send; with more than 200 spans waiting, new ones are dropped. OTEL_EXPORTER_OTLP_ENDPOINT empty: nothing is sent.
The questions and answers are in the trace; take `input` and `output` out in model.py when they must not be kept."""
import json
import os
import queue
import sys
import threading
import time
import urllib.request

ENDPOINT = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").rstrip("/")
SERVICE = os.environ.get("OTEL_SERVICE_NAME") or "__NAME__"
_waiting = queue.Queue(200)
_lock = threading.Lock()
_sender = None


def log(level, msg, **fields):
    """One line of JSON; the place's log search splits it into fields."""
    print(json.dumps(dict(fields, level=level, msg=msg), ensure_ascii=False), file=sys.stderr, flush=True)


def _value(value):
    if isinstance(value, int):
        return {"intValue": str(value)}
    return {"stringValue": str(value)}


def _attributes(pairs):
    return [{"key": key, "value": _value(value)} for key, value in pairs.items() if value is not None]


def record(name, start_ns, end_ns, attributes, error=""):
    """Puts the span into the line and gives back its trace id."""
    global _sender
    trace_id = os.urandom(16).hex()
    if not ENDPOINT:
        return trace_id
    span = {"traceId": trace_id, "spanId": os.urandom(8).hex(), "name": name, "kind": 3,
            "startTimeUnixNano": str(start_ns), "endTimeUnixNano": str(end_ns), "attributes": _attributes(attributes),
            "status": {"code": 2, "message": error} if error else {}}
    with _lock:
        if _sender is None:
            _sender = threading.Thread(target=_send_for_ever, daemon=True)
            _sender.start()
    try:
        _waiting.put_nowait(span)
    except queue.Full:
        log("warn", "trace dropped: too many wait for the collector", trace_id=trace_id)
    return trace_id


def _send_for_ever():
    while True:
        spans = [_waiting.get()]
        while len(spans) < 20 and not _waiting.empty():
            spans.append(_waiting.get())
        body = {"resourceSpans": [{"resource": {"attributes": _attributes({"service.name": SERVICE})},
                                   "scopeSpans": [{"scope": {"name": "product"}, "spans": spans}]}]}
        try:
            request = urllib.request.Request(ENDPOINT + "/v1/traces", data=json.dumps(body).encode(),
                                             headers={"Content-Type": "application/json"})
            urllib.request.urlopen(request, timeout=10).close()
        except Exception as error:        # whatever it is, the product goes on
            log("warn", "traces dropped: %s" % error, count=len(spans))
        for _ in spans:
            _waiting.task_done()


def flush(seconds=5.0):
    """Waits a moment for what is still to be sent; before the program ends."""
    end = time.monotonic() + seconds
    while _waiting.unfinished_tasks and time.monotonic() < end:
        time.sleep(0.02)
