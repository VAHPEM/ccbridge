# -*- coding: utf-8 -*-
"""POST /api/term/machine {"op": "sleep" | "wake"}: puts the support model (vLLM at config `support_model_url`) to sleep
or wakes it. `webterm.route` calls `route` only after the checks every pane endpoint has: a known Host, an own or no
Origin, the login cookie, `X-CCB-Token`. The browser names an op, never an address, path or level.

vLLM answers `/is_sleeping`, `/sleep` and `/wake_up` only when it was started for it (`--enable-sleep-mode`, and
`VLLM_SERVER_DEV_MODE=1` in its environment). `state` asks first; without them nothing is offered (`sleep` null) and a
POST is refused (409). Level 1: the weights move from the card to RAM, a wake-up takes seconds. A model that is
answering is not put to sleep, nor one that does not say whether it is (409). One op at a time. Standard library only."""
import json
import re
import threading
import time
from http.client import HTTPException

from . import config, webmachine

OPS = {"sleep": "/sleep?level=1", "wake": "/wake_up"}
OP_TIMEOUT = 120                        # s: tens of GB move between card and RAM
STATE_LIMIT = 1.5                       # s for all of `state`
NO_ANSWER = {"state": "down", "note": "does not answer", "sleep": None, "requests": None, "since": None}
_busy = threading.Lock()
_doing = [""]                           # the op under way


class Refused(Exception):
    pass


def _metric(text, name):
    """The sum of a metric's samples in Prometheus' text format, None without one."""
    vals = [webmachine.number(m) for m in re.findall(rf"^{re.escape(name)}(?:\{{.*\}})? (\S+)", text, re.M)]
    vals = [v for v in vals if v is not None]
    return sum(vals) if vals else None


def _sleeping(base, timeout):
    """True / False, or None when the server does not offer sleep mode."""
    status, body = webmachine.fetch(base, "/is_sleeping", timeout)
    try:
        v = json.loads(body).get("is_sleeping") if status == 200 else None
    except (ValueError, AttributeError):
        v = None
    return v if isinstance(v, bool) else None


def state(base):
    """{"state", "note", "sleep": "awake" | "asleep" | None, "requests", "since"} of the model server at `base`."""
    if _doing[0]:
        return dict(NO_ANSWER, state="busy", note="is going to sleep" if _doing[0] == "sleep" else "is waking up")
    end = time.monotonic() + STATE_LIMIT

    def left():
        return max(0.05, end - time.monotonic())
    try:
        status, body = webmachine.fetch(base, "/v1/models", left())
        if status != 200:
            return dict(NO_ANSWER, state="warn", note=f"answers with an error (HTTP {status})")
        name = str(json.loads(body)["data"][0]["id"]).rsplit("/", 1)[-1][:80]
    except (OSError, ValueError, LookupError, TypeError, HTTPException):
        return dict(NO_ANSWER)
    out = {"state": "ok", "note": name, "sleep": None, "requests": None, "since": None}
    try:
        asleep = _sleeping(base, left())
        if asleep is not None:
            out["sleep"] = "asleep" if asleep else "awake"
        if asleep:
            out.update(state="asleep", note=f"{name} sleeps in RAM and leaves the card free")
        text = webmachine.fetch(base, "/metrics", left())[1].decode("utf-8", "replace")
        out.update(requests=webmachine.whole(_metric(text, "vllm:request_success_total")),
                   since=_metric(text, "process_start_time_seconds"))
    except (OSError, HTTPException):
        pass                                               # it answers; the rest stays unknown
    return out


def _change(base, op):
    now, want = _sleeping(base, STATE_LIMIT), op == "sleep"
    if now is None:
        raise Refused("the support model was started without sleep mode")
    if now == want:
        return
    if want:
        status, body = webmachine.fetch(base, "/metrics", STATE_LIMIT)
        text = body.decode("utf-8", "replace") if status == 200 else ""
        n = _metric(text, "vllm:num_requests_running")
        if n is None:
            raise Refused("cannot tell whether the support model is answering")
        n += _metric(text, "vllm:num_requests_waiting") or 0
        if n:
            raise Refused(f"the support model is answering {n:.0f} request{'' if n == 1 else 's'}, try again later")
    _doing[0] = op
    webmachine.forget()
    status, _ = webmachine.fetch(base, OPS[op], OP_TIMEOUT, method="POST")
    if status != 200:
        raise Refused(f"the support model refused (HTTP {status})")
    if _sleeping(base, STATE_LIMIT) is not want:
        raise Refused("the support model answered, but did not change")


def run(op):
    """Does `op` and waits for its end -> "asleep" | "awake". Refused with the reason in a sentence."""
    base = webmachine.check_url(config.load()["support_model_url"], "support_model_url")
    if base is None:
        raise Refused("no support model is set up (support_model_url)")
    if not _busy.acquire(blocking=False):
        raise Refused("the support model is already changing, wait a moment")
    try:
        _change(base, op)
        return "asleep" if op == "sleep" else "awake"
    finally:
        _doing[0] = ""
        webmachine.forget()
        _busy.release()


def route(h, method):
    from . import webterm
    doc = webterm.read_body(h)
    if isinstance(doc, tuple):
        webterm.send_json(h, doc[0], {"error": doc[1]})
        return True
    op = doc.get("op")
    if not isinstance(op, str) or op not in OPS or set(doc) != {"op"}:
        webterm.send_json(h, 400, {"error": "op (sleep | wake) required"})
        return True
    try:
        webterm.send_json(h, 200, {"sleep": run(op)})
    except Refused as e:
        webterm.send_json(h, 409, {"error": str(e)})
    except (OSError, HTTPException):
        webterm.send_json(h, 502, {"error": "the support model does not answer"})
    return True
