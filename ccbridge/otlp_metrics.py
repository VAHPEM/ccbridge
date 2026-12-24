# -*- coding: utf-8 -*-
"""Claude Code's own metrics on their way to Prometheus: config `metrics_otlp_url`, "" = off. One job's or pane's part of
its relay (`otlp`).

`Sums` keeps four counters and, of their attributes, the few fixed values below (an allow-list: what is not named here goes
nowhere: Claude Code puts the e-mail address, the organization's id and an installation id on every metric), adds them up
over the job's sessions and passes the sums on. Read back by `otlp_usage`."""
import hashlib
import http.client
import json
import math
import re
import secrets
import threading
import time

from . import otlp

KEY = otlp.METRICS              # the receiver's base, as OTEL_EXPORTER_OTLP_ENDPOINT: http://127.0.0.1:9090/api/v1/otlp
RETRY_S = 30.0                  # sums the receiver did not take are sent again after this, or with the next ones
MAX_SERIES = 200                # per job; the label values below give fewer

TOKENS, COST = "claude_code_token_usage_total", "claude_code_cost_usage_total"
ACTIVE, DECISIONS = "claude_code_active_time_total", "claude_code_edit_decision_total"
METRICS = {                     # Claude Code's metric -> (the name passed on, the attributes kept)
    "claude_code.token.usage": (TOKENS, ("type", "model", "source")),
    "claude_code.cost.usage": (COST, ("model", "source")),
    "claude_code.active_time.total": (ACTIVE, ("type",)),
    "claude_code.code_edit_tool.decision": (DECISIONS, ("decision",)),
}
VALUES = {"type": ("input", "output", "cacheRead", "cacheCreation", "user", "cli"),
          "source": ("main", "subagent", "auxiliary"), "decision": ("accept", "reject")}
MODELS = ("fable", "mythos", "opus", "sonnet", "haiku")


# --- labels ----------------------------------------------------------------------------------------------------------
def short_id(name):
    """`t1224-231734-tokens-and-cost` -> `t1224-231734`: the rest of an id is its title, which may say anything."""
    m = re.match(r"t?\d{4,8}-\d{6}", name or "")
    return m.group(0) if m else ""


def instance_of(job_id):
    """A job's `instance` label: its time and a few hex digits, so that two jobs of one second stay two."""
    return f"{short_id(job_id) or 'job'}-{hashlib.sha256(job_id.encode()).hexdigest()[:6]}"


def model_kind(name):
    return next((m for m in MODELS if m in str(name).lower()), "other") if name else "default"


def _attributes(items):
    """OTLP/JSON attributes -> {key: value as text}."""
    out = {}
    for a in items or ():
        v = a.get("value") or {}
        out[a.get("key")] = str(next(iter(v.values()), ""))
    return out


def _labels(keep, attrs):
    out = {}
    for k in keep:
        v = attrs.get("query_source" if k == "source" else k)
        out[k] = model_kind(v) if k == "model" else v if v in VALUES[k] else "other"
    return out


# --- the sums --------------------------------------------------------------------------------------------------------
class Sums:
    """`labels`: task, plan and role, given by ccbridge, never read from what a session sends. `instance`:
    service.instance.id, Prometheus' label `instance`: one ccbridge job. `names`: for the session's own resource."""
    signal = "metrics"

    def __init__(self, url, labels, instance, model=""):
        self.host, self.port, self.base = otlp.split(url)
        self.labels, self.instance = {k: v for k, v in labels.items() if v}, instance
        self.names = dict(self.labels, model_kind=model_kind(model))
        self.sums, self.last, self.lock = {}, {}, threading.Lock()
        self.sending, self.wake = threading.Lock(), threading.Event()
        self.dirty = self.ended = False
        self.began = self.stamp = time.time_ns()

    def start(self):
        threading.Thread(target=self._pass_on, daemon=True).start()
        return self

    def take(self, body):
        """Adds one export of a session to the sums."""
        try:
            points = list(_points(json.loads(body)))
        except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
            return
        with self.lock:
            for name, labels, value, stream in points:
                if stream is not None:              # cumulative (a user's own settings can ask for it): what is new
                    value, self.last[stream] = value - self.last.get(stream, 0.0), value
                key = (name, tuple(sorted(labels.items())))
                if value > 0 and (key in self.sums or len(self.sums) < MAX_SERIES):
                    self.sums[key] = self.sums.get(key, 0.0) + value
                    self.dirty = True
        self.wake.set()

    def document(self):
        """The sums as one OTLP/JSON export."""
        with self.lock:
            sums, self.dirty = dict(self.sums), False
        self.stamp = max(time.time_ns(), self.stamp + 1_000_000)        # Prometheus counts in ms, one sample each
        by = {}
        for (name, labels), value in sorted(sums.items()):
            by.setdefault(name, []).append({
                "attributes": _items({**self.labels, **dict(labels)}), "asDouble": value,
                "startTimeUnixNano": str(self.began), "timeUnixNano": str(self.stamp)})
        return {"resourceMetrics": [{
            "resource": {"attributes": _items({"service.name": otlp.SERVICE, "service.instance.id": self.instance})},
            "scopeMetrics": [{"scope": {"name": otlp.SERVICE}, "metrics": [
                {"name": n, "sum": {"aggregationTemporality": 2, "isMonotonic": True, "dataPoints": p}}
                for n, p in by.items()]}]}]}

    def send(self, timeout=None):
        """-> True when the receiver took the sums. No proxy, no redirect: it goes to this address or nowhere."""
        timeout = otlp.SEND_TIMEOUT if timeout is None else timeout
        if not self.sending.acquire(timeout=timeout):
            return False
        try:
            conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
            try:
                conn.request("POST", self.base + "/v1/metrics", json.dumps(self.document()).encode(),
                             {"Content-Type": "application/json"})
                ok = conn.getresponse().status in (200, 202, 204)
            except (OSError, http.client.HTTPException):
                ok = False
            finally:
                conn.close()
        finally:
            self.sending.release()
        if not ok:
            with self.lock:
                self.dirty = True
        return ok

    def _pass_on(self):
        late = False
        while not self.ended:
            self.wake.wait(RETRY_S if late else None)
            self.wake.clear()
            if self.dirty and not self.ended:
                late = not self.send()

    def close(self):
        """After the job's last process: what is not passed on yet goes now, once."""
        try:
            self.ended = True
            self.wake.set()
            if self.dirty:
                self.send(otlp.END_TIMEOUT)
        except Exception:  # noqa: BLE001 - a metric never costs a job or a pane its end
            pass


def _items(d):
    return [{"key": k, "value": {"stringValue": v}} for k, v in d.items()]


def _points(doc):
    """(name, labels, value, stream) of every data point that is passed on. `stream`: None for a delta; else what tells
    this running total from others."""
    for rm in doc.get("resourceMetrics") or ():
        for sm in rm.get("scopeMetrics") or ():
            for m in sm.get("metrics") or ():
                if m.get("name") not in METRICS:
                    continue
                name, keep = METRICS[m["name"]]
                s = m.get("sum") or {}
                delta = s.get("aggregationTemporality") in (1, "AGGREGATION_TEMPORALITY_DELTA")
                for p in s.get("dataPoints") or ():
                    value = float(p["asDouble"] if "asDouble" in p else p.get("asInt") or 0)
                    if not math.isfinite(value) or value < 0:
                        continue
                    attrs = _attributes(p.get("attributes"))
                    stream = None if delta else (name, str(p.get("startTimeUnixNano")), json.dumps(attrs, sort_keys=True))
                    yield name, _labels(keep, attrs), value, stream


# --- the two that start sessions ------------------------------------------------------------------------------------
def of_job(cfg, job):
    from . import config, jobs
    from .runner import is_review_task
    meta = job.meta
    task = str(meta.get("task") or "")
    d = jobs.read_json(config.tasks_dir() / task / "task.json", {}) if task else {}
    plan = d.get("plan") if isinstance(d, dict) else None
    role = "job" if not task else "reviewer" if is_review_task(task) else "worker"
    return Sums(cfg[KEY], {"task": short_id(task), "plan": short_id(str(plan or "")), "role": role}, instance_of(job.id),
                meta.get("model"))


def of_pane(cfg, label, argv):
    """`label`: the pane's CCBRIDGE_TERM_PANE (`termlaunch.describe`)."""
    role = "overview" if label == "overview" else "eureka" if ":eureka" in label else "pane"
    model = argv[argv.index("--model") + 1] if "--model" in argv[:-1] else ""
    return Sums(cfg[KEY], {"role": role}, f"pane-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}",
                "" if model == "default" else model)
