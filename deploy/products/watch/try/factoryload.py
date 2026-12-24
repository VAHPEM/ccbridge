"""Sends the traces of made-up Claude Code sessions, without text:  factoryload.py SESSIONS SECONDS [ADDRESS]
One process per session, as in the factory. Each does a step about every 4 seconds: one model call, one tool, one hook;
names and numbers of the spans as Claude Code sends them. Busier than a real session, which mostly waits for the model.
Standard library only (OTLP as JSON). ADDRESS: default http://127.0.0.1:4318
"""
import json
import multiprocessing
import os
import random
import sys
import time
import urllib.request


def attrs(**kw):
    return [{"key": k.replace("__", "."), "value": {"intValue": str(v)} if isinstance(v, int) else {"stringValue": v}} for k, v in kw.items()]


def session(number, seconds, address, results):
    rnd = random.Random()
    sid = "thu-%d-%d" % (os.getpid(), number)
    resource = {"attributes": attrs(service__name="claude-code", service__version="0-try")}
    sent = failed = 0
    slowest = 0.0
    time.sleep(rnd.random() * 4)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        now = time.time_ns()
        trace, root = "%032x" % rnd.getrandbits(128), "%016x" % rnd.getrandbits(64)

        def span(name, parent, start_ms, ms, **kw):
            s = {"traceId": trace, "spanId": root if parent is None else "%016x" % rnd.getrandbits(64), "name": name, "kind": 1,
                 "startTimeUnixNano": str(now + start_ms * 1000000), "endTimeUnixNano": str(now + (start_ms + ms) * 1000000),
                 "attributes": attrs(session__id=sid, **kw)}
            if parent:
                s["parentSpanId"] = parent
            return s
        spans = [
            span("claude_code.interaction", None, 0, 3900, user_prompt_length=rnd.randint(20, 900), interaction__sequence=1),
            span("claude_code.llm_request", root, 5, 3000, model="claude-sonnet-5-6", gen_ai__request__model="claude-sonnet-5-6",
                 input_tokens=rnd.randint(2, 900), output_tokens=rnd.randint(50, 1500), cache_read_tokens=rnd.randint(20000, 150000),
                 cache_creation_tokens=rnd.randint(200, 4000), duration_ms=3000, ttft_ms=700, stop_reason="tool_use", attempt=1),
            span("claude_code.tool", root, 3010, 800, tool_name=rnd.choice(["Bash", "Read", "Edit"]), duration_ms=800),
            span("claude_code.hook", root, 3820, 50, hook_event="PostToolUse", num_hooks=2, duration_ms=50),
        ]
        body = json.dumps({"resourceSpans": [{"resource": resource, "scopeSpans": [{"scope": {"name": "try"}, "spans": spans}]}]})
        t = time.monotonic()
        try:
            urllib.request.urlopen(urllib.request.Request(address + "/v1/traces", body.encode(), {"Content-Type": "application/json"}),
                                   timeout=10).read()
            sent += len(spans)
        except OSError:
            failed += len(spans)
        slowest = max(slowest, time.monotonic() - t)
        time.sleep(max(0.0, 3.5 + rnd.random() - (time.monotonic() - t)))
    results.put((sent, failed, slowest))


if __name__ == "__main__":
    count, length = int(sys.argv[1]), float(sys.argv[2])
    target = sys.argv[3] if len(sys.argv) > 3 else "http://127.0.0.1:4318"
    queue = multiprocessing.Queue()
    workers = [multiprocessing.Process(target=session, args=(i, length, target, queue)) for i in range(count)]
    for w in workers:
        w.start()
    done = [queue.get() for _ in workers]
    print("sessions %d, spans taken %d, refused %d, slowest answer %.0f ms" % (
        count, sum(d[0] for d in done), sum(d[1] for d in done), max(d[2] for d in done) * 1000))
