# -*- coding: utf-8 -*-
"""Claude Code's own metrics (OpenTelemetry) on their way to Prometheus: config `metrics_otlp_url`, "" = off.

Claude Code puts the e-mail address, the organization's id and an installation id on every metric and has no switch
for them; Prometheus' OTLP receiver has none either. So a session never sends to Prometheus itself: whoever starts
it (`runner`, `ptyhost`) runs a `Relay` on a free loopback port for as long as it lives. The relay keeps four counters
and, of their attributes, the few fixed values below (an allow-list: what is not named here goes nowhere), adds them
up over the job's sessions and passes the sums on. It answers 200 at once, whether anybody listens behind it or not.
Metrics only: the logs and traces exporters are `none` and have no endpoint. Nothing here ever raises into a start.
"""
import hashlib
import http.client
import http.server
import ipaddress
import json
import math
import re
import secrets
import socketserver
import threading
import time
from urllib.parse import urlsplit

KEY = "metrics_otlp_url"        # the receiver's base, as OTEL_EXPORTER_OTLP_ENDPOINT: http://127.0.0.1:9090/api/v1/otlp
SERVICE = "ccbridge"            # service.name: Prometheus' label `job`; service.instance.id (`instance`): one ccbridge job
INTERVAL_MS = 15000             # how often a session sends (Claude Code's default: 60000)
SEND_TIMEOUT, END_TIMEOUT = 5.0, 2.0
RETRY_S = 30.0                  # sums the receiver did not take are sent again after this, or with the next ones
MAX_BODY = 8 << 20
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
# variables besides OTEL_* that turn on, or redirect, what is not a metric
DROP = ("CLAUDE_CODE_ENHANCED_TELEMETRY_BETA", "ENABLE_ENHANCED_TELEMETRY_BETA", "ENABLE_BETA_TRACING_DETAILED",
        "BETA_TRACING_ENDPOINT", "CLAUDE_CODE_OTEL_DIAG_STDERR")


# --- the address -----------------------------------------------------------------------------------------------------
def split(url):
    """-> (host, port, base path) of a loopback http URL; ValueError for anything else. A name is not looked up:
    `localhost` is 127.0.0.1."""
    u = urlsplit(url)
    host = "127.0.0.1" if u.hostname == "localhost" else u.hostname or ""
    try:
        ok = ipaddress.ip_address(host).is_loopback
    except ValueError:
        ok = False
    if u.scheme != "http" or not ok or u.query or u.fragment or "@" in u.netloc or re.search(r"[^!-~]", url):
        raise ValueError("must be an http URL on a loopback address, such as http://127.0.0.1:9090/api/v1/otlp")
    return host, u.port or 80, u.path.rstrip("/")


def check_config(cfg):
    url = cfg[KEY]
    try:
        if not isinstance(url, str):
            raise ValueError("must be a string")
        if url:
            split(url)
    except ValueError as e:
        raise SystemExit(f"ccbridge: {KEY}: {e}")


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


# --- the environment -------------------------------------------------------------------------------------------------
def environment(env, endpoint, attrs):
    """`env` with Claude Code's metrics sent to `endpoint` and every other signal off. Inherited OTEL_* go: a header or
    an endpoint of another collector would come along."""
    out = {k: v for k, v in env.items() if not k.startswith("OTEL_") and k not in DROP}
    out.update({
        "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
        "OTEL_METRICS_EXPORTER": "otlp", "OTEL_LOGS_EXPORTER": "none", "OTEL_TRACES_EXPORTER": "none",
        "OTEL_EXPORTER_OTLP_METRICS_PROTOCOL": "http/json",
        "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT": endpoint,          # this signal's only: the others have no address
        "OTEL_EXPORTER_OTLP_METRICS_COMPRESSION": "none",
        "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE": "delta",
        "OTEL_METRIC_EXPORT_INTERVAL": str(INTERVAL_MS),
        "OTEL_METRICS_INCLUDE_SESSION_ID": "false", "OTEL_METRICS_INCLUDE_ACCOUNT_UUID": "false",
        "OTEL_METRICS_INCLUDE_VERSION": "false", "OTEL_METRICS_INCLUDE_ENTRYPOINT": "false",
        "OTEL_METRICS_INCLUDE_REPOSITORY": "false", "OTEL_RESOURCE_INCLUDE_HOST": "0",
        "OTEL_LOG_USER_PROMPTS": "0", "OTEL_LOG_ASSISTANT_RESPONSES": "0", "OTEL_LOG_TOOL_DETAILS": "0",
        "OTEL_LOG_TOOL_CONTENT": "0", "OTEL_LOG_RAW_API_BODIES": "0",
        "OTEL_RESOURCE_ATTRIBUTES": ",".join(f"{k}={v}" for k, v in attrs.items() if v),
    })
    return out


# --- the relay -------------------------------------------------------------------------------------------------------
class _Handler(http.server.BaseHTTPRequestHandler):
    timeout = 10

    def do_POST(self):      # noqa: N802 - http.server's name
        known = secrets.compare_digest(self.path.encode(), self.server.relay.path.encode())
        try:
            body = self._body() if known else None
        except (OSError, ValueError):
            body = None
        self.close_connection = True
        try:
            self.send_response(200 if known else 404)       # 200 whatever came: a session never tries again
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")
        except OSError:
            pass
        if body:
            self.server.relay.take(body)

    def _body(self):
        if "chunked" not in (self.headers.get("Transfer-Encoding") or "").lower():
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(n) if 0 < n <= MAX_BODY else None
        out = b""
        while True:
            n = int(self.rfile.readline(64).split(b";")[0], 16)
            if n <= 0 or len(out) + n > MAX_BODY:
                return out if n == 0 else None
            out += self.rfile.read(n)
            self.rfile.readline(8)

    def log_message(self, *a):
        pass


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def server_bind(self):          # HTTPServer's own looks up the host's name: slow, and not needed
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        pass


class Relay:
    """Bound at once (`endpoint`); its threads start with `start`: a pane's host forks in between. `labels`: task, plan
    and role, given by ccbridge, never read from what a session sends."""

    def __init__(self, url, labels, instance):
        self.host, self.port, self.base = split(url)
        self.labels, self.instance = {k: v for k, v in labels.items() if v}, instance
        self.path = f"/{secrets.token_hex(16)}/v1/metrics"      # no other local process adds to these sums
        self.sums, self.last, self.lock = {}, {}, threading.Lock()
        self.sending, self.wake = threading.Lock(), threading.Event()
        self.dirty = self.ended = False
        self.began = self.stamp = time.time_ns()
        self.server = _Server(("127.0.0.1", 0), _Handler)
        self.server.relay = self
        self.endpoint = f"http://127.0.0.1:{self.server.server_port}{self.path}"
        self.threads = []

    def start(self):
        for target in (self.server.serve_forever, self._pass_on):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self.threads.append(t)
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
            "resource": {"attributes": _items({"service.name": SERVICE, "service.instance.id": self.instance})},
            "scopeMetrics": [{"scope": {"name": SERVICE}, "metrics": [
                {"name": n, "sum": {"aggregationTemporality": 2, "isMonotonic": True, "dataPoints": p}}
                for n, p in by.items()]}]}]}

    def send(self, timeout=SEND_TIMEOUT):
        """-> True when the receiver took the sums. No proxy, no redirect: it goes to this address or nowhere."""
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
            if self.threads:
                self.server.shutdown()
            self.server.server_close()
            if self.dirty:
                self.send(END_TIMEOUT)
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
class _Off:
    """Metrics off, or the relay could not start."""
    instance = None

    def start(self):
        return self

    def close(self):
        pass


OFF = _Off()


def _open(env, cfg, facts):
    """-> (the child's environment, its relay). Off, or anything wrong: `env` itself. `facts()` -> (labels, model,
    instance), asked only when metrics are on."""
    try:
        from . import config
        url = (config.load() if cfg is None else cfg).get(KEY)
        if not url:
            return env, OFF
        labels, model, instance = facts()
        relay = Relay(url, labels, instance)
        return environment(env, relay.endpoint, dict(relay.labels, model_kind=model_kind(model))), relay
    except (Exception, SystemExit):  # noqa: BLE001 - no metric is worth a start
        return env, OFF


def for_job(meta, job_id, env, review=None, cfg=None):
    """`review(task id)` -> whether it is a review task (`runner.is_review_task`)."""
    def facts():
        from . import config, jobs
        task = str(meta.get("task") or "")
        d = jobs.read_json(config.tasks_dir() / task / "task.json", {}) if task else {}
        plan = d.get("plan") if isinstance(d, dict) else None
        role = "job" if not task else "reviewer" if review and review(task) else "worker"
        return {"task": short_id(task), "plan": short_id(str(plan or "")), "role": role}, meta.get("model"), instance_of(job_id)
    return _open(env, cfg, facts)


def for_pane(argv, env, label):
    """`label`: the pane's CCBRIDGE_TERM_PANE (`termlaunch.describe`); a shell pane has none and sends nothing."""
    def facts():
        role = "overview" if label == "overview" else "eureka" if ":eureka" in label else "pane"
        model = argv[argv.index("--model") + 1] if "--model" in argv[:-1] else ""
        return {"role": role}, "" if model == "default" else model, \
            f"pane-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    return _open(env, None, facts) if label else (env, OFF)
