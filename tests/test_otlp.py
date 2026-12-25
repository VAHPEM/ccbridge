"""Claude Code's own metrics: what a session is told to send and what of it leaves the machine's job (`otlp`:
test_otlp_env_*), and the figures read back for the board and doctor (`otlp_usage`: test_otlp_usage_*).
Hermetic: a scratch CCBRIDGE_HOME, a fake receiver and a fake Prometheus on free loopback ports."""
import http.client
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import ports  # noqa: E402
from ccbridge import config, jobs, otlp, otlp_metrics, otlp_usage, ptyhost, runner, traceon  # noqa: E402

NODE = shutil.which("node")
# what Claude Code puts on every metric and cannot be told to leave out, and things no metric should hold anyway
PRIVATE = {"user.email": "someone@example.com", "user.id": "c0ffee" * 8, "organization.id": "11111111-2222-3333-4444-555555555555",
           "user.account_uuid": "99999999-0000-0000-0000-000000000000", "session.id": "77777777-aaaa-bbbb-cccc-dddddddddddd",
           "terminal.type": "tmux-of-someone", "skill.name": "secret-skill", "agent.name": "secret-agent",
           "language": "Klingon", "file_path": "/somewhere/secret.txt", "host.name": "secret-host"}


def attrs(d):
    return [{"key": k, "value": {"stringValue": v}} for k, v in d.items()]


def export(points, temporality=1, start="1"):
    """An OTLP/JSON export as Claude Code writes it. `points`: [(metric, attributes, value)]."""
    ms = [{"name": n, "unit": "tokens", "sum": {"aggregationTemporality": temporality, "isMonotonic": True, "dataPoints": [
        {"attributes": attrs({**PRIVATE, **a}), "startTimeUnixNano": start, "timeUnixNano": "2", "asDouble": v}]}}
        for n, a, v in points]
    return {"resourceMetrics": [{"resource": {"attributes": attrs({"service.name": "claude-code", **PRIVATE})},
                                 "scopeMetrics": [{"scope": {"name": "com.anthropic.claude_code"}, "metrics": ms}]}]}


TOKEN, COST = "claude_code.token.usage", "claude_code.cost.usage"
TURN = [(TOKEN, {"type": "input", "model": "claude-opus-5-6", "query_source": "main"}, 100),
        (TOKEN, {"type": "cacheRead", "model": "claude-opus-5-6", "query_source": "main"}, 5000),
        (TOKEN, {"type": "output", "model": "claude-haiku-5-5", "query_source": "subagent"}, 40),
        (TOKEN, {"type": "input", "model": "claude-haiku-5-5", "query_source": "auxiliary"}, 7),
        (COST, {"model": "claude-opus-5-6", "query_source": "main"}, 0.25),
        ("claude_code.active_time.total", {"type": "cli"}, 12.5),
        ("claude_code.code_edit_tool.decision", {"tool_name": "Edit", "decision": "reject", "source": "config"}, 1),
        ("claude_code.lines_of_code.count", {"type": "added"}, 3)]

# a stand-in session: sends what $OTLP_TEST_BODY holds to the metrics endpoint of its environment, says what came back
SESSION = """import os, sys, urllib.request
r = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(urllib.request.Request(
    os.environ["OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"], open(os.environ["OTLP_TEST_BODY"], "rb").read(),
    {"Content-Type": "application/json"}), timeout=10)
print("status", r.status)
"""


class Receiver:
    """A fake Prometheus: keeps what is sent to its OTLP path and answers `query` with `result`."""

    def __init__(self, status=200, result=()):
        me = self
        self.got, self.asked, self.status, self.result = [], [], status, list(result)

        class H(http.server.BaseHTTPRequestHandler):
            def answer(self, status, body=b""):
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", "http://192.0.2.1/")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):      # noqa: N802
                me.got.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.answer(me.status)

            def do_GET(self):       # noqa: N802
                me.asked.append(parse_qs(urlsplit(self.path).query)["query"][0])
                self.answer(me.status, json.dumps({"status": "success", "data": {"result": me.result}}).encode())

            def log_message(self, *a):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}/api/v1/otlp"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def points(self):
        """The last export's {(name, sorted labels): value}, its resource."""
        rm = self.got[-1][1]["resourceMetrics"][0]
        return {(m["name"], tuple(sorted(otlp_metrics._attributes(p["attributes"]).items()))): p["asDouble"]
                for m in rm["scopeMetrics"][0]["metrics"] for p in m["sum"]["dataPoints"]}, \
            otlp_metrics._attributes(rm["resource"]["attributes"])


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.tmp)})
        p.start()
        self.addCleanup(p.stop)

    def receiver(self, **kw):
        r = Receiver(**kw)
        self.addCleanup(r.close)
        return r

    def cfg(self, url):
        (self.tmp / "config.json").write_text(json.dumps({"metrics_otlp_url": url}))

    def put(self, path, doc):
        path = self.tmp / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc))

    def job(self, name="20261224-120000-a-title", **meta):
        self.put(f"jobs/{name}/meta.json", {"id": name, "kind": "claude", "cwd": str(self.tmp), **meta})
        return jobs.Job(self.tmp / "jobs" / name)


class Env(Case):
    def test_otlp_env_off_changes_nothing(self):
        env = {"A": "1", "OTEL_LOGS_EXPORTER": "otlp"}
        self.assertEqual(config.DEFAULTS[otlp_metrics.KEY], "")
        self.cfg("")
        job = self.job()
        got, relay = traceon.start(env, job)
        self.assertIs(got, env)
        self.assertIsNone(relay)
        self.assertNotIn("metrics_instance", job.meta)
        traceon.end_job(relay, job, "done")
        env["CCBRIDGE_TERM_PANE"] = "repo:1"
        self.assertIs(traceon.start(env, argv=["claude"])[0], env)

    def test_otlp_env_loopback_only(self):
        for url in ("http://127.0.0.1:9090/api/v1/otlp", "http://localhost:9090", "http://[::1]:9090/x", "http://127.8.8.8"):
            otlp.check_config({otlp_metrics.KEY: url})
        self.assertEqual(otlp.split("http://localhost:9/x/"), ("127.0.0.1", 9, "/x"))
        for url in ("http://192.168.1.2:9090", "http://example.com", "https://127.0.0.1", "127.0.0.1:9090", "http://0.0.0.0:1",
                    "http://127.0.0.1.example.com", "http://user@127.0.0.1", "http://127.0.0.1@example.com/", "file:///x",
                    "http://127.0.0.1:99999", "http://127.0.0.1/?a=b", "http://127.0.0.1/a b", "http://", 7, None):
            with self.assertRaises(SystemExit, msg=url):
                otlp.check_config({otlp_metrics.KEY: url})
        self.cfg("http://example.com/api/v1/otlp")
        with self.assertRaises(SystemExit):
            config.load()
        env = {}
        self.assertIs(traceon.start(env, self.job())[0], env)
        cfg = {otlp.METRICS: "http://example.com", otlp.TRACES: ""}
        self.assertIs(otlp.start(env, cfg, self.job())[0], env)

    def test_otlp_env_metrics_only_and_nothing_inherited(self):
        self.put("tasks/t1224-110000-a-secret-title/task.json", {"plan": "t1224-100000-the-plan"})
        self.cfg("http://127.0.0.1:1/api/v1/otlp")
        env, relay = traceon.start(
            {"PATH": "/bin", "OTEL_EXPORTER_OTLP_HEADERS": "Authorization=x", "OTEL_EXPORTER_OTLP_ENDPOINT": "http://192.0.2.1",
             "OTEL_LOG_USER_PROMPTS": "1", "CLAUDE_CODE_ENHANCED_TELEMETRY_BETA": "1", "BETA_TRACING_ENDPOINT": "http://192.0.2.1"},
            self.job("20261224-120000-a-secret-title", task="t1224-110000-a-secret-title", model="claude-sonnet-5-6"))
        self.addCleanup(relay.close)
        self.assertEqual((env["PATH"], env["CLAUDE_CODE_ENABLE_TELEMETRY"], env["OTEL_METRICS_EXPORTER"]), ("/bin", "1", "otlp"))
        self.assertEqual((env["OTEL_LOGS_EXPORTER"], env["OTEL_TRACES_EXPORTER"]), ("none", "none"))
        self.assertEqual([k for k in env if "ENDPOINT" in k], ["OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"])
        self.assertRegex(env["OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"], r"^http://127\.0\.0\.1:\d+/[0-9a-f]{32}/v1/metrics$")
        self.assertFalse([k for k in env if "HEADERS" in k or "BETA" in k])
        for k in env:
            if k.startswith("OTEL_LOG_") or "_INCLUDE_" in k:
                self.assertIn(env[k], ("0", "false"), k)
        for k in ("SESSION_ID", "ACCOUNT_UUID", "REPOSITORY"):
            self.assertEqual(env[f"OTEL_METRICS_INCLUDE_{k}"], "false")
        self.assertEqual(env["OTEL_RESOURCE_ATTRIBUTES"],
                         "task=t1224-110000,plan=t1224-100000,role=worker,model_kind=sonnet")
        self.assertNotIn("secret", json.dumps(env))

    def test_otlp_env_only_the_allow_list_is_passed_on(self):
        rx = self.receiver()
        relay = otlp_metrics.Sums(rx.url, {"task": "t1224-110000", "plan": "", "role": "worker"}, "i-1").start()
        relay.take(json.dumps(export(TURN)).encode())
        relay.close()
        self.assertEqual(rx.got[-1][0], "/api/v1/otlp/v1/metrics")
        text = json.dumps(rx.got)
        for k, v in PRIVATE.items():
            self.assertNotIn(k, text)
            self.assertNotIn(v, text)
        points, resource = rx.points()
        self.assertEqual(resource, {"service.name": "ccbridge", "service.instance.id": "i-1"})
        self.assertEqual({k for _, ls in points for k, _ in ls}, {"task", "role", "type", "model", "source", "decision"})
        self.assertEqual({n for n, _ in points}, {otlp_metrics.TOKENS, otlp_metrics.COST, otlp_metrics.ACTIVE, otlp_metrics.DECISIONS})
        same = (("role", "worker"), ("task", "t1224-110000"))
        self.assertEqual(points[(otlp_metrics.TOKENS, tuple(sorted((*same, ("model", "opus"), ("source", "main"), ("type", "input")))))], 100)

    def test_otlp_env_an_unknown_value_is_never_a_label(self):
        relay = otlp_metrics.Sums("http://127.0.0.1:1", {}, "i")
        self.addCleanup(relay.close)
        for n in range(300):
            relay.take(json.dumps(export([(TOKEN, {"type": f"/home/x{n}", "model": f"m{n}", "query_source": f"q{n}"}, 1)])).encode())
        self.assertEqual(list(relay.sums), [(otlp_metrics.TOKENS, (("model", "other"), ("source", "other"), ("type", "other")))])
        self.assertEqual(sum(relay.sums.values()), 300)

    def test_otlp_env_sums_over_sessions_and_running_totals(self):
        relay = otlp_metrics.Sums("http://127.0.0.1:1", {}, "i")
        self.addCleanup(relay.close)
        one = [(TOKEN, {"type": "input", "model": "opus", "query_source": "main"}, 10)]
        relay.take(json.dumps(export(one)).encode())
        relay.take(json.dumps(export(one)).encode())                            # deltas: 20
        for n, start in ((10, "5"), (15, "5"), (4, "9")):                       # running totals of two sessions: 15 + 4
            relay.take(json.dumps(export([(*one[0][:2], n)], temporality=2, start=start)).encode())
        self.assertEqual(list(relay.sums.values()), [39.0])
        for bad in (b"", b"[]", b"{", b"null", b'{"resourceMetrics": 7}', b'{"resourceMetrics": [{"scopeMetrics": [7]}]}',
                    json.dumps(export([(*one[0][:2], -5)])).encode(), json.dumps(export([(*one[0][:2], float("nan"))])).encode()):
            relay.take(bad)
        self.assertEqual(list(relay.sums.values()), [39.0])

    def test_otlp_env_only_the_right_path_and_chunked_bodies(self):
        relay = otlp.Relay(otlp_metrics.Sums("http://127.0.0.1:1", {}, "i")).start()
        self.addCleanup(relay.close)
        sums = relay.metrics
        body = json.dumps(export(TURN[:1])).encode()

        def post(path, data, **kw):
            c = http.client.HTTPConnection("127.0.0.1", relay.server.server_port, timeout=5)
            try:
                c.request("POST", path, data, {"Content-Type": "application/json"}, **kw)
                return c.getresponse().status
            finally:
                c.close()
        self.assertEqual(post("/v1/metrics", body), 404)
        self.assertEqual(post(sums.path[:-1], body), 404)
        self.assertEqual(sums.sums, {})
        self.assertEqual(post(sums.path, iter([body[:50], body[50:]]), encode_chunked=True), 200)
        self.assertEqual(post(sums.path, b"not json"), 200)        # a session never learns of it, never tries again
        for _ in range(100):
            if sums.sums:
                break
            time.sleep(0.02)
        self.assertEqual(list(sums.sums.values()), [100.0])

    def session(self, url):
        """A job through `runner.spawn_child` whose child sends one export -> (job, its output, seconds)."""
        self.cfg(url)
        (self.tmp / "body").write_text(json.dumps(export(TURN)))
        job, state, t0 = self.job(model="opus"), {"tag": None}, time.monotonic()
        with mock.patch.dict(os.environ, {"OTLP_TEST_BODY": str(self.tmp / "body")}):
            child = runner.spawn_child(job, [sys.executable, "-c", SESSION], str(self.tmp), subprocess.PIPE, state)
            out, err = child.communicate(timeout=30)
        state["watch"].stop()
        state["noting"].stop()
        traceon.end_job(state["relay"], job, "done")
        self.assertEqual((child.returncode, err), (0, ""))
        return job, out, time.monotonic() - t0

    def test_otlp_env_a_job_sends_through_its_runner(self):
        rx = self.receiver()
        job, out, _ = self.session(rx.url)
        self.assertEqual(out, "status 200\n")
        points, resource = rx.points()
        self.assertEqual(resource["service.instance.id"], job.meta["metrics_instance"])
        self.assertTrue(re.fullmatch(r"20261224-120000-[0-9a-f]{6}", job.meta["metrics_instance"]))
        self.assertEqual({dict(ls)["role"] for _, ls in points}, {"job"})

    def test_otlp_env_nobody_listens_and_the_worker_does_not_notice(self):
        _, out, took = self.session(f"http://127.0.0.1:{ports.closed_port(self.addCleanup)}/api/v1/otlp")
        self.assertEqual(out, "status 200\n")
        self.assertLess(took, 10)

    def test_otlp_env_a_silent_or_refusing_receiver_costs_no_time(self):
        with socket.create_server(("127.0.0.1", 0), backlog=8) as s:      # takes the connection, never answers
            with mock.patch.object(otlp, "SEND_TIMEOUT", 0.5), mock.patch.object(otlp, "END_TIMEOUT", 0.5):
                _, out, took = self.session(f"http://127.0.0.1:{s.getsockname()[1]}")
        self.assertEqual(out, "status 200\n")
        self.assertLess(took, 10)
        for status in (302, 404, 500):
            self.assertEqual(self.session(self.receiver(status=status).url)[1], "status 200\n")

    def test_otlp_env_sums_kept_until_the_receiver_is_back(self):
        port = ports.closed_port(self.addCleanup)
        relay = otlp_metrics.Sums(f"http://127.0.0.1:{port}/api/v1/otlp", {}, "i")
        relay.take(json.dumps(export(TURN[:1])).encode())
        self.assertFalse(relay.send())
        rx = self.receiver()
        relay.port = rx.server.server_port
        relay.take(json.dumps(export(TURN[:1])).encode())
        self.assertTrue(relay.send())
        self.assertEqual(list(rx.points()[0].values()), [200.0])
        relay.close()
        self.assertEqual(len(rx.got), 1)                    # nothing new: nothing sent at the end

    def test_otlp_env_panes_but_not_the_shell(self):
        rx = self.receiver()
        self.cfg(rx.url)
        self.assertEqual(traceon.start({"A": "1"}, argv=["/bin/bash", "-l"])[0], {"A": "1"})
        for label, role in (("repo:1", "pane"), ("repo:eureka", "eureka"), ("repo:eureka:app", "eureka"), ("overview", "overview")):
            env, relay = traceon.start({"CCBRIDGE_TERM_PANE": label}, argv=["claude", "--model", "opus"])
            relay.close()
            self.assertEqual(env["OTEL_RESOURCE_ATTRIBUTES"], f"role={role},model_kind=opus")
            self.assertNotIn("repo", relay.metrics.instance)

    def test_otlp_env_a_pane_host_passes_its_session_on(self):
        rx = self.receiver()
        self.cfg(rx.url)
        (self.tmp / "body").write_text(json.dumps(export(TURN)))
        d = self.tmp / "pane"
        d.mkdir()
        (d / "spec.json").write_text(json.dumps({
            "argv": [sys.executable, "-c", SESSION], "cwd": str(self.tmp), "sock": str(d / "s"), "cols": 80, "rows": 24,
            "env": dict(os.environ, CCBRIDGE_TERM_PANE="repo:1", OTLP_TEST_BODY=str(self.tmp / "body"))}))
        subprocess.run([sys.executable, "-m", "ccbridge.ptyhost", str(d)], cwd=str(ROOT), timeout=30, check=True,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(300):
            if rx.got and (jobs.read_json(d / "state.json") or {}).get("ended"):
                break
            time.sleep(0.05)
        self.assertIn(b"status 200", (d / "replay.bin").read_bytes())
        self.assertEqual({dict(ls)["role"] for _, ls in rx.points()[0]}, {"pane"})
        self.assertEqual(ptyhost.HOST_TAG_VAR, "CCBRIDGE_TERM_HOST_TAG")

    def test_otlp_env_a_host_that_ends_before_its_start(self):
        """No relay yet: the end is still recorded and the host leaves as always."""
        d = self.tmp / "pane"
        d.mkdir()
        h = ptyhost.Host(str(d), {"sock": str(d / "s")})
        self.assertIsNone(h.relay)
        h.master, h.child, h.tag, h.state = None, mock.Mock(pid=999999, returncode=0), "t", {}
        h.lsock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        with mock.patch.object(ptyhost.proctree, "kill_tree"), self.assertRaises(SystemExit):
            h.finish("stopped")
        self.assertEqual(jobs.read_json(d / "state.json")["state"], "stopped")

    def test_otlp_env_a_host_that_fails_before_its_program_runs(self):
        """The relay is up and the program waits for the pane's record: the host still ends, and starts no program."""
        rx = self.receiver()
        self.cfg(rx.url)
        d, ran, pid = self.tmp / "pane", self.tmp / "ran", self.tmp / "pid"
        d.mkdir()
        (d / "spec.json").write_text(json.dumps({
            "argv": ["/bin/sh", "-c", f"touch '{ran}'"], "cwd": str(self.tmp), "sock": str(d / "s"), "cols": 80, "rows": 24,
            "env": dict(os.environ, CCBRIDGE_TERM_PANE="repo:1")}))
        code = ("import os, sys, threading, time\nfrom ccbridge import ptyhost\ndef fail():\n    time.sleep(0.5)\n"
                "    with open(sys.argv[2] + '.t', 'w') as f:\n        f.write(f'{os.getpid()} {threading.active_count()}')\n"
                "    os.replace(sys.argv[2] + '.t', sys.argv[2])\n    raise OSError('no table')\n"
                "ptyhost.proctree.ps_table = fail\nptyhost.main(sys.argv[1])")
        subprocess.run([sys.executable, "-c", code, str(d), str(pid)], cwd=str(ROOT), timeout=30, check=True,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def gone():
            try:
                os.kill(int(pid.read_text().split()[0]), 0)
            except FileNotFoundError:
                return False
            except ProcessLookupError:
                return True
        end = time.time() + 20
        while not gone() and time.time() < end:
            time.sleep(0.05)
        self.assertTrue(gone(), "the host still runs")
        self.assertGreater(int(pid.read_text().split()[1]), 1)              # its relay was at work
        state = jobs.read_json(d / "state.json")
        self.assertEqual((state["state"], state["error"]), ("exited", "OSError: no table"))
        time.sleep(0.5)
        self.assertFalse(ran.exists())


def series(instance, name, value, **labels):
    return {"metric": {"__name__": name, "job": "ccbridge", "instance": instance, **labels}, "value": [1, str(value)]}


def answer(i, inp=100, read=900, usd=0.5):
    return [series(i, otlp_metrics.TOKENS, inp, type="input", model="opus", source="main"),
            series(i, otlp_metrics.TOKENS, read, type="cacheRead", model="haiku", source="subagent"),
            series(i, otlp_metrics.TOKENS, 5555, type="input", model="haiku", source="auxiliary"),
            series(i, otlp_metrics.COST, usd, model="opus", source="main"),
            series(i, otlp_metrics.COST, 9, model="haiku", source="auxiliary"),
            series(i, otlp_metrics.ACTIVE, 61.5, type="cli"),
            series(i, otlp_metrics.DECISIONS, 2, decision="reject"), series(i, otlp_metrics.DECISIONS, 8, decision="accept")]


class Both(Case):
    """Metrics and traces at once: one receiver on one port, one environment, each signal for itself."""
    SEND = """import os, urllib.request
for sig in ("METRICS", "TRACES"):
    url = os.environ.get(f"OTEL_EXPORTER_OTLP_{sig}_ENDPOINT")
    if url:
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(urllib.request.Request(
            url, open(os.environ["OTLP_TEST_" + sig], "rb").read(), {"Content-Type": "application/json"}), timeout=10)
        print(sig, url)
"""

    def both(self, metrics, traces):
        self.put("config.json", {"metrics_otlp_url": metrics, "traces_otlp_url": traces})

    def session(self, job):
        sys.path.insert(0, str(ROOT / "tests"))
        import trace_session
        self.put("m", export(TURN))
        self.put("t", trace_session.export(trace_session.turn("s")))
        state, t0 = {"tag": None}, time.monotonic()
        with mock.patch.dict(os.environ, {"OTLP_TEST_METRICS": str(self.tmp / "m"), "OTLP_TEST_TRACES": str(self.tmp / "t")}):
            child = runner.spawn_child(job, [sys.executable, "-c", self.SEND], str(self.tmp), subprocess.PIPE, state)
            out, err = child.communicate(timeout=30)
        state["watch"].stop()
        state["noting"].stop()
        self.assertEqual((child.returncode, err), (0, ""))
        traceon.end_job(state["relay"], job, "done")
        return dict(line.split() for line in out.splitlines()), time.monotonic() - t0

    def test_otlp_both_signals_through_one_receiver(self):
        prom, langfuse, job = self.receiver(), self.receiver(), self.job(model="opus")
        self.both(prom.url, langfuse.url)
        urls, _ = self.session(job)
        self.assertEqual(sorted(urls), ["METRICS", "TRACES"])
        self.assertEqual(len({urlsplit(u).port for u in urls.values()}), 1)             # one receiver
        self.assertEqual(len({urlsplit(u).path.split("/")[1] for u in urls.values()}), 2)   # a secret path each
        self.assertEqual({p for p, _ in prom.got}, {"/api/v1/otlp/v1/metrics"})
        self.assertEqual({p for p, _ in langfuse.got}, {"/api/v1/otlp/v1/traces"})
        self.assertEqual(prom.points()[1]["service.instance.id"], job.meta["metrics_instance"])
        names = {s["name"] for _, d in langfuse.got for s in d["resourceSpans"][0]["scopeSpans"][0]["spans"]}
        self.assertLessEqual({"job", "claude_code.llm_request"}, names)
        self.assertEqual((job.meta["traced"], job.meta["trace_dropped"]), ("yes", 0))

    def test_otlp_both_environment_of_each_setting(self):
        url, job = "http://127.0.0.1:1", self.job()
        for metrics, traces in ((url, url), (url, ""), ("", url)):
            self.both(metrics, traces)
            env, relay = traceon.start({"TRACEPARENT": "inherited", "OTEL_LOGS_EXPORTER": "otlp"}, job)
            relay.close()
            self.assertEqual([env[f"OTEL_{x}_EXPORTER"] for x in ("METRICS", "TRACES", "LOGS")],
                             ["otlp" if metrics else "none", "otlp" if traces else "none", "none"])
            self.assertEqual(sorted(k for k in env if "ENDPOINT" in k),
                             [f"OTEL_EXPORTER_OTLP_{n}_ENDPOINT" for n, u in (("METRICS", metrics), ("TRACES", traces)) if u])
            self.assertEqual("CLAUDE_CODE_ENHANCED_TELEMETRY_BETA" in env, bool(traces))
            self.assertRegex(env.get("TRACEPARENT", ""), r"^00-[0-9a-f]{32}-[0-9a-f]{16}-01$" if traces else "^$")
            self.assertEqual({v for k, v in env.items() if k.startswith("OTEL_LOG_")}, {"0"})

    def test_otlp_both_one_signal_failing_leaves_the_other(self):
        prom, job = self.receiver(), self.job()
        self.both(prom.url, prom.url)
        for broken, left in (("tracetree.of_job", "METRICS"), ("otlp_metrics.instance_of", "TRACES")):
            with mock.patch("ccbridge." + broken, side_effect=RuntimeError("x")):
                self.assertEqual(list(self.session(job)[0]), [left])
        with mock.patch.object(otlp, "Relay", side_effect=OSError("no port")):
            env = {"A": "1"}
            self.assertEqual(traceon.start(env, job), (env, None))

    def test_otlp_both_receivers_away_or_silent_cost_no_time(self):
        with socket.create_server(("127.0.0.1", 0), backlog=8) as s:      # takes the connection, never answers
            silent = f"http://127.0.0.1:{s.getsockname()[1]}"
            for metrics, traces in ((silent, silent), (f"http://127.0.0.1:{ports.closed_port(self.addCleanup)}",) * 2):
                job = self.job()
                self.both(metrics, traces)
                urls, took = self.session(job)
                self.assertEqual(sorted(urls), ["METRICS", "TRACES"])
                self.assertLess(took, 10)
                self.assertGreater(job.meta["trace_dropped"], 0)

    def test_otlp_both_a_local_job_is_traced_but_not_metered(self):
        self.both("http://127.0.0.1:1", "http://127.0.0.1:1")
        env, relay = traceon.start({}, self.job(), metered=False)
        relay.close()
        self.assertEqual((env["OTEL_METRICS_EXPORTER"], env["OTEL_TRACES_EXPORTER"], relay.metrics), ("none", "otlp", None))
        self.both("http://127.0.0.1:1", "")
        self.assertIs(traceon.start(env, self.job(), metered=False)[0], env)

    def test_otlp_both_a_pane_sends_both(self):
        self.both("http://127.0.0.1:1", "http://127.0.0.1:1")
        env, relay = traceon.start({"CCBRIDGE_TERM_PANE": "repo:1"}, argv=["claude", "--model", "opus"])
        self.assertEqual(relay.parts, [relay.metrics, relay.traces])
        self.assertIsNone(relay.thread)                     # its threads start after the host's fork
        self.assertEqual(relay.close()["trace_dropped"], 0)
        self.assertNotIn("TRACEPARENT", env)                # each turn is a trace of its own


class Usage(Case):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(otlp_usage, "live", otlp_usage.Live())
        p.start()
        self.addCleanup(p.stop)

    def usage(self, inp, read, usd):
        return {"usage": {"input": inp, "cache_read": read, "output": 0, "cache_write": 0, "usd": usd, "sessions": 1,
                          "usd_own_by_session": {"sid:a": usd}}}

    def test_otlp_usage_query_sums_a_job(self):
        rx = self.receiver(result=answer("i-1"))
        got = otlp_usage.query(rx.url, 7, ["i-1", 'x"} or vector(1)'])["i-1"]
        self.assertEqual((got["input"], got["cache_read"], got["total"], got["usd"]), (100, 900, 1000, 0.5))
        self.assertEqual((got["active_s"], got["refused"], got["models"]), (61.5, 2, {"opus": 100, "haiku": 900}))
        self.assertIn('job="ccbridge",instance=~"i-1"}[7d]', rx.asked[0])
        for bad in ([{}], [7], [{"metric": {}, "value": ["x"]}]):
            rx.result = bad
            with self.assertRaises((ValueError, OSError)):
                otlp_usage.query(rx.url, 7)
        with self.assertRaises(ValueError):
            otlp_usage.query("http://127.0.0.1:1/other", 7)

    def rows(self):
        def row(rid, jid, jobs_=(), plan=None):
            return {"id": rid, "plan": plan}, None, {"jid": jid, "d": {"jobs": list(jobs_)}}
        states = {"j1": ({"metrics_instance": "i-1"}, "running"), "j2": ({"metrics_instance": "i-2"}, "running"),
                  "j3": ({"metrics_instance": "i-3"}, "done"), "j4": ({}, "running")}
        return [row("a", "j1", ("j0", "j1"), "p"), row("b", "j2", ("j2",), "p"), row("c", "j3", ("j3",), "p"),
                row("d", "j4", ("j4",)), row("p", None)], states

    def annotate(self, url, done=lambda runs: "live" in runs["a"], tries=200):
        for _ in range(tries):
            rows, states = self.rows()
            t0 = time.monotonic()
            otlp_usage.annotate(url, rows, states, ("starting", "running"), str(self.tmp / "jobs"))
            self.assertLess(time.monotonic() - t0, 1.0)         # never waits for Prometheus
            runs = {r["id"]: r for r, _, _ in rows}
            if done(runs):
                break
            time.sleep(0.02)
        return runs

    def test_otlp_usage_live_per_task_and_plan(self):
        self.put("jobs/j0/result.json", self.usage(10, 20, 1.0))
        rx = self.receiver(result=answer("i-1") + answer("i-2") + answer("i-3"))
        runs = self.annotate(rx.url)
        self.assertEqual(runs["a"]["live"], {"total": 1030, "usd": 1.5, "active_s": 61, "refused": 2,
                                             "models": {"opus": 100, "haiku": 900}})
        self.assertEqual((runs["b"]["live"]["total"], runs["p"]["live"]["total"], runs["p"]["live"]["usd"]), (1000, 2030, 2.0))
        self.assertEqual((runs["p"]["live"]["active_s"], runs["p"]["live"]["refused"]), (123, 4))
        self.assertNotIn("live", runs["c"])                     # ended: its transcripts are the truth
        self.assertNotIn("live", runs["d"])                     # started without metrics
        self.assertEqual(len(rx.asked), 1)                      # builds in between used the kept answer

    def test_otlp_usage_plan_counts_finished_tasks(self):
        self.put("jobs/j0/result.json", self.usage(10, 20, 1.0))
        self.put("jobs/j2/result.json", self.usage(5, 0, 5.0))      # just ended, its state read before: not twice
        self.put("jobs/j3/result.json", self.usage(1000000, 0, 9.0))
        runs = self.annotate(self.receiver(result=answer("i-1") + answer("i-2")).url)
        self.assertEqual((runs["p"]["live"]["total"], runs["p"]["live"]["usd"]), (1002030, 11.0))
        self.assertEqual(runs["b"]["live"]["total"], 1000)
        self.assertNotIn("live", runs["c"])
        # a run at work that Prometheus has no answer for: the plan has the others; none answered: nothing is shown
        self.assertEqual(self.annotate_new(answer("i-1"))["p"]["live"]["total"], 1001030)
        self.assertNotIn("live", self.annotate_new(answer("i-3"), tries=5)["p"])

    def annotate_new(self, result, **kw):
        with mock.patch.object(otlp_usage, "live", otlp_usage.Live()):
            return self.annotate(self.receiver(result=result).url, **kw)

    def test_otlp_usage_no_receiver_and_off_show_nothing(self):
        for url in ("", f"http://127.0.0.1:{ports.closed_port(self.addCleanup)}/api/v1/otlp"):
            runs = self.annotate(url, tries=5)
            self.assertFalse([r for r in runs.values() if "live" in r])

    def test_otlp_usage_an_old_answer_is_not_shown(self):
        rx = self.receiver(result=answer("i-1"))
        self.annotate(rx.url)
        with mock.patch.object(otlp_usage, "STALE", 0.0):
            self.assertNotIn("live", self.annotate(rx.url, tries=1)["a"])

    def doctor(self, url):
        got = []
        otlp_usage.doctor_rows({otlp_metrics.KEY: url}, lambda *a: got.append(a), self.tmp / "jobs")
        return got

    def test_otlp_usage_doctor_shows_a_difference_over_two_percent(self):
        now = time.time()
        for name, i, inp in (("good", "i-1", 101), ("bad", "i-2", 200), ("gone", "i-9", 100)):
            self.job(name, metrics_instance=i, ended_ts=now)
            self.put(f"jobs/{name}/result.json", self.usage(inp, 900, 0.5))
        self.job("old", metrics_instance="i-1", ended_ts=now - 30 * 86400)
        self.put("jobs/old/result.json", self.usage(1, 1, 9.0))
        self.job("without", ended_ts=now)
        self.put("jobs/without/result.json", self.usage(1, 1, 9.0))
        got = self.doctor(self.receiver(result=answer("i-1") + answer("i-2")).url)
        self.assertEqual([g[:2] for g in got], [("WARN", "live metrics"), ("WARN", "metrics of bad")])
        self.assertIn("2 job(s)", got[0][2])
        self.assertIn("1 more than 2% apart; 1 left no metrics", got[0][2])
        self.assertIn("(-9.1%)", got[1][2])

    def test_otlp_usage_doctor_cost_alone_can_differ(self):
        self.job("a", metrics_instance="i-1", ended_ts=time.time())
        self.put("jobs/a/result.json", self.usage(100, 900, 0.4))
        got = self.doctor(self.receiver(result=answer("i-1")).url)
        self.assertIn("$0.50 for $0.40 (+25.0%)", got[1][2])
        self.put("jobs/a/result.json", self.usage(100, 900, 0.5))
        got = self.doctor(self.receiver(result=answer("i-1")).url)
        self.assertEqual([g[0] for g in got], ["OK"])

    def test_otlp_usage_doctor_off_away_and_no_jobs(self):
        self.assertEqual(self.doctor("")[0][0], "INFO")
        got = self.doctor(f"http://127.0.0.1:{ports.closed_port(self.addCleanup)}/api/v1/otlp")
        self.assertEqual((len(got), got[0][0]), (1, "WARN"))
        self.assertIn("workers go on", got[0][2])
        self.assertEqual(self.doctor(self.receiver().url)[0][0], "OK")

    @unittest.skipUnless(NODE, "needs node")
    def test_otlp_usage_board_text(self):
        js = ("const B = require('./ccbridge/web/board_base.js');"
              "const l = B.normLive({total: 1234567, usd: 3.4, active_s: 720, refused: 1, models: {opus: 1200000, '<b>': 5}});"
              "console.log(JSON.stringify([B.liveText(l), B.liveText(l, true), B.normLive(null), B.normLive({usd: 1})]));")
        r = subprocess.run([NODE, "-e", js], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        self.assertEqual(json.loads(r.stdout), ["live 1.2M · $3.40",
                                                "live 1.2M · $3.40 · active 12 min · 1 edit refused · opus 1.2M", None, None], r.stderr)

    @unittest.skipUnless(NODE, "needs node")
    def test_otlp_usage_board_page_shows_and_updates_it(self):
        sys.path.insert(0, str(ROOT / "tests"))
        from test_web_board import app
        out = app("""
          const body = JSON.parse(JSON.stringify(H.fixture("runs.json")));
          const run = body.runs.find((r) => r.project === "ccbridge" && r.kind !== "plan" && r.open);
          run.live = {total: 1200000, usd: 3.4, active_s: 30, refused: 2, models: {opus: 1200000}};
          const t = await H.boot({routes: {"/api/runs.json": {status: 200, body}}});
          await t.go("#/r/ccbridge");
          const btn = () => cls(t.$("page"), "tokb").find((b) => b.getAttribute("data-k") === "tk:live:" + run.id);
          const res = {tag: btn().tagName, before: txt(btn())};
          run.live = Object.assign({}, run.live, {total: 2500000});
          await t.timers.fire(); await t.timers.fire();
          res.after = txt(btn());
          btn().click(); await t.settle();
          res.dialog = t.doc.body.byClass("dsec").map(txt);
          delete run.live;
          await t.timers.fire(); await t.timers.fire();
          res.gone = btn() === undefined;
          return res;
        """)
        self.assertEqual((out["tag"], out["before"], out["after"]), ("BUTTON", "live 1.2M · $3.40", "live 2.5M · $3.40"))
        self.assertIn("live 2.5M · $3.40 · active 30 s · 2 edits refused · opus 1.2M", out["dialog"])
        self.assertTrue(out["gone"])

    def test_otlp_usage_an_earlier_job_counts_its_own_cost(self):
        u = self.usage(10, 20, 1.0)
        u["usd"] = u["usage"]["usd"] = 7.0                      # the resumed session's running total
        self.put("jobs/j0/result.json", u)
        self.assertEqual(self.annotate(self.receiver(result=answer("i-1")).url)["a"]["live"]["usd"], 1.5)


if __name__ == "__main__":
    unittest.main()
