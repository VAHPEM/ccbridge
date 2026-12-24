# -*- coding: utf-8 -*-
"""Claude Code's own telemetry (OpenTelemetry) on its way out of a job or pane: metrics to Prometheus (config
`metrics_otlp_url`), spans to Langfuse (`traces_otlp_url`); "" = off, each for itself. Both off: nobody imports this
module (`traceon`, the switch).

Claude Code puts the e-mail address and the organization's id on everything it sends and has no switch for them. So a
session never sends to a receiver itself: whoever starts it (`runner`, `ptyhost`) runs one `Relay` on a free loopback port
for as long as it lives, with a secret path for each signal that is on. What may pass is an allow-list: `otlp_metrics`
adds sums up, `otlp_traces` translates spans. It answers 200 at once, whether anybody listens behind it or not. `start` is
the only place that sets a session's telemetry variables. Logs are always off. Nothing here ever raises into a start.
"""
import http.server
import ipaddress
import re
import secrets
import socketserver
import threading
from urllib.parse import urlsplit

METRICS, TRACES, PAGE = "metrics_otlp_url", "traces_otlp_url", "traces_page_url"    # receivers' bases; the project's pages
SERVICE = "ccbridge"            # service.name of what is passed on: Prometheus' label `job`
INTERVAL_MS = 15000             # how often a session sends its metrics (Claude Code's default: 60000)
SEND_TIMEOUT, END_TIMEOUT = 5.0, 2.0
MAX_BODY = 8 << 20
# variables besides OTEL_* that turn on or redirect what is not asked for, put text on spans or hang them elsewhere
DROP = ("CLAUDE_CODE_ENHANCED_TELEMETRY_BETA", "ENABLE_ENHANCED_TELEMETRY_BETA", "ENABLE_BETA_TRACING_DETAILED",
        "BETA_TRACING_ENDPOINT", "CLAUDE_CODE_OTEL_DIAG_STDERR", "TRACEPARENT", "TRACESTATE")


# --- the addresses ---------------------------------------------------------------------------------------------------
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
        raise ValueError("must be an http URL on a loopback address, such as http://127.0.0.1:4318 or, for "
                         "Prometheus, http://127.0.0.1:9090/api/v1/otlp")
    return host, u.port or 80, u.path.rstrip("/")


def check_config(cfg):
    for key in (METRICS, TRACES, PAGE):
        url = cfg.get(key, "")
        try:
            if not isinstance(url, str):
                raise ValueError("must be a string")
            if url and key != PAGE:
                split(url)
            elif url and not re.fullmatch(r"https?://[A-Za-z0-9.:\[\]-]+(?:/[A-Za-z0-9._~-]+)*/?", url):
                raise ValueError("must be the address of the project's pages, such as http://10.43.0.203/project/factory")
        except ValueError as e:
            raise SystemExit(f"ccbridge: {key}: {e}")


# --- the environment -------------------------------------------------------------------------------------------------
def environment(env, attrs, metrics="", traces="", parent=None):
    """`env` with Claude Code's metrics sent to the endpoint `metrics` and its spans to `traces`, these hung below `parent`
    (a TRACEPARENT); "" = that signal off. Every other signal and all text off. Inherited OTEL_* go: a header or an endpoint
    of another collector would come along."""
    out = {k: v for k, v in env.items() if not k.startswith("OTEL_") and k not in DROP}
    out.update({
        "CLAUDE_CODE_ENABLE_TELEMETRY": "1", "OTEL_LOGS_EXPORTER": "none",
        "OTEL_METRICS_EXPORTER": "otlp" if metrics else "none", "OTEL_TRACES_EXPORTER": "otlp" if traces else "none",
        "OTEL_METRICS_INCLUDE_ACCOUNT_UUID": "false", "OTEL_METRICS_INCLUDE_VERSION": "true" if traces else "false",
        "OTEL_METRICS_INCLUDE_ENTRYPOINT": "false", "OTEL_METRICS_INCLUDE_REPOSITORY": "false",
        "OTEL_RESOURCE_INCLUDE_HOST": "0",
        "OTEL_LOG_USER_PROMPTS": "0", "OTEL_LOG_ASSISTANT_RESPONSES": "0", "OTEL_LOG_TOOL_DETAILS": "0",
        "OTEL_LOG_TOOL_CONTENT": "0", "OTEL_LOG_RAW_API_BODIES": "0",
        "OTEL_RESOURCE_ATTRIBUTES": ",".join(f"{k}={v}" for k, v in attrs.items() if v),
    })
    for signal, endpoint in (("METRICS", metrics), ("TRACES", traces)):     # each signal's own: the others have no address
        if endpoint:
            out.update({f"OTEL_EXPORTER_OTLP_{signal}_PROTOCOL": "http/json", f"OTEL_EXPORTER_OTLP_{signal}_ENDPOINT": endpoint,
                        f"OTEL_EXPORTER_OTLP_{signal}_COMPRESSION": "none"})
    if metrics:
        out.update({"OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE": "delta", "OTEL_METRIC_EXPORT_INTERVAL": str(INTERVAL_MS)})
    if traces:
        out["CLAUDE_CODE_ENHANCED_TELEMETRY_BETA"] = "1"
    else:           # a pane's turns are joined by it in Langfuse; the metrics' relay drops it either way
        out["OTEL_METRICS_INCLUDE_SESSION_ID"] = "false"
    if traces and parent:
        out["TRACEPARENT"] = parent
    return out


# --- the relay -------------------------------------------------------------------------------------------------------
class _Handler(http.server.BaseHTTPRequestHandler):
    timeout = 10

    def do_POST(self):      # noqa: N802 - http.server's name
        part = next((p for path, p in self.server.paths.items()
                     if secrets.compare_digest(self.path.encode(), path.encode())), None)
        known = part is not None
        try:
            body = self._body() if known else None
        except (OSError, ValueError):
            body = None
        self.close_connection = True
        if known:
            part.take(body or b"")             # memory only; before the answer, so that a session that ends now is complete
        try:
            self.send_response(200 if known else 404)       # 200 whatever came: a session never tries again
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")
        except OSError:
            pass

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
    """One session's receiver, bound at once; its threads start with `start`: a pane's host forks in between. `metrics`:
    an `otlp_metrics.Sums`, `traces`: an `otlp_traces.Spans`; None = that signal is off and has no path."""

    def __init__(self, metrics=None, traces=None):
        self.metrics, self.traces, self.parts = metrics, traces, [p for p in (metrics, traces) if p]
        self.server = _Server(("127.0.0.1", 0), _Handler)
        self.server.paths = {}
        for p in self.parts:                    # secret: no other local process adds to these sums or to this trace
            p.path = f"/{secrets.token_hex(16)}/v1/{p.signal}"
            p.endpoint = f"http://127.0.0.1:{self.server.server_port}{p.path}"
            self.server.paths[p.path] = p
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        for p in self.parts:
            p.start()
        return self

    def close(self, spans=()):
        """After the last process of the session: what waits goes now, both signals at the same time, for a few seconds
        whatever the receivers do. `spans`: the job's end. -> what the traces lost (`otlp_traces.Spans.close`), else {}."""
        try:
            if self.thread:
                self.server.shutdown()
            self.server.server_close()
            t = threading.Thread(target=self.metrics.close, daemon=True) if self.metrics else None
            if t:
                t.start()
            lost = self.traces.close(spans) if self.traces else {}
            if t:
                t.join(3 * END_TIMEOUT)
            return lost
        except Exception:  # noqa: BLE001 - telemetry never costs a job or a pane its end
            return {}


# --- the two that start sessions ------------------------------------------------------------------------------------
def _part(make, *a):
    """One signal's part. Wrong: None, and the other signal goes on."""
    try:
        return make(*a)
    except (Exception, SystemExit):  # noqa: BLE001 - no telemetry is worth a start
        return None


def start(env, cfg, job=None, argv=(), metered=True):
    """-> (the session's environment, its relay). `job` None: a pane, whose host starts the relay after its fork; a shell
    pane has no label (`termlaunch.PANE_VAR`) and sends nothing. `metered` False: no metrics (a job on the local model).
    Off, or anything wrong: `env` itself and None."""
    label, metrics, traces, relay = env.get("CCBRIDGE_TERM_PANE"), None, None, None
    if not job and not label:
        return env, None
    try:
        if cfg[METRICS] and metered:
            from . import otlp_metrics
            metrics = _part(otlp_metrics.of_job, cfg, job) if job else _part(otlp_metrics.of_pane, cfg, label, argv)
        if cfg[TRACES]:
            from . import otlp_traces
            traces = _part(otlp_traces.of_job, cfg, job) if job else _part(otlp_traces.of_pane, cfg, label)
        if not metrics and not traces:
            return env, None
        relay = Relay(metrics, traces)
        out = environment(env, {**(traces.place.names if traces else {}), **(metrics.names if metrics else {})},
                          metrics.endpoint if metrics else "", traces.endpoint if traces else "", traces and traces.parent)
        if job:
            relay.start()
            job.update(**({"metrics_instance": metrics.instance} if metrics else {}),      # `otlp_usage`: its sums in Prometheus
                       **({"traced": "no"} if traces else {}))              # `yes` once Langfuse has something of it
        return out, relay
    except (Exception, SystemExit):  # noqa: BLE001
        if relay:
            relay.close()
        return env, None
