# -*- coding: utf-8 -*-
"""`--model local` (`ccbridge/localmodel.py`) against a small fake model server on loopback; never the real model, never
a real claude. The fake claude writes down its whole environment and argv and asks the server it was given."""
import contextlib
import http.server
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model_args import job_of  # noqa: E402
from test_tasks import TaskBase  # noqa: E402

from ccbridge import config, jobs, jobtokens, localmodel, stream, tasks, webusage, worker_sandbox  # noqa: E402

NAME = "acme/Test-30B"
KEY = "sk-ant-api03-FAKE-local-test-key-51c2"
AWAY = "the local model server does not answer: it is away or asleep"
KEYS = {k: KEY for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "BEACON_API_KEY",
                         "ANTHROPIC_CUSTOM_HEADERS", "AWS_BEARER_TOKEN_BEDROCK", "ANTHROPIC_FOUNDRY_API_KEY")}
FAKE = '''#!{py}
import json, os, signal, sys, time, urllib.request
argv = sys.argv[1:]
with open({log!r}, "a") as f:
    f.write(json.dumps({{"env": dict(os.environ), "argv": argv}}) + "\\n")
model = argv[argv.index("--model") + 1]
sid = argv[argv.index("--session-id") + 1] if "--session-id" in argv else "s1"
req = urllib.request.Request(os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages",
    json.dumps({{"model": model, "max_tokens": 5, "messages": []}}).encode(),
    {{"Authorization": "Bearer " + os.environ["ANTHROPIC_AUTH_TOKEN"], "Content-Type": "application/json"}})
urllib.request.urlopen(req).read()
def emit(o):
    print(json.dumps(dict(o, session_id=sid)), flush=True)
u = {{"input_tokens": 100, "cache_read_input_tokens": 40, "cache_creation_input_tokens": 0, "output_tokens": 7}}
emit({{"type": "system", "subtype": "init", "model": model}})
emit({{"type": "assistant", "message": {{"id": "m1", "model": model, "usage": u, "content": [{{"type": "text", "text": "hi"}}]}}}})
signal.signal(signal.SIGINT, lambda *a: sys.exit(130))
if "HANG" in argv[argv.index("-p") + 1]:
    time.sleep(120)
emit({{"type": "result", "subtype": "success", "is_error": False, "result": "ok", "num_turns": 1, "duration_ms": 5,
      "total_cost_usd": 3.5, "usage": u, "modelUsage": {{model: {{"inputTokens": 100, "outputTokens": 7,
      "cacheReadInputTokens": 40, "cacheCreationInputTokens": 0, "costUSD": 3.5}}}}}})
'''


class Server:
    """vLLM's two routes; `asleep`: it accepts connections, lists its model and answers no message."""

    def __init__(self):
        self.asleep, self.seen = False, []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def reply(self, code, obj):
                raw = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self.reply(200, {"data": [{"id": NAME}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append((dict(self.headers), body))
                self.reply(503 if outer.asleep else 200, {"content": []})

            def log_message(self, *a):
                pass
        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()


class LocalBase(TaskBase):
    def setUp(self):
        super().setUp()
        self.server = Server()
        self.up = True
        self.addCleanup(self.away)
        self.log = self.tmp / "local-claude.jsonl"
        fake = self.tmp / "claude-local"
        fake.write_text(FAKE.format(py=sys.executable, log=str(self.log)))
        fake.chmod(0o755)
        self.env["CCBRIDGE_CLAUDE"] = str(fake)
        self.setup_model()

    def setup_model(self, url=None, name=NAME):
        self.configure(f"support_model_url={self.server.url if url is None else url}", f"support_model_name={name}")

    def away(self):
        if self.up:
            self.up = False
            self.server.close()

    def run_local(self, *more, prompt="go", check=True, extra_env=None):
        return self.cc_done("run", "--cwd", str(self.project), "--prompt", prompt, "--model", "local", *more,
                            check=check, extra_env=extra_env)

    def calls(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def cfg(self, **more):
        return dict(config.DEFAULTS, support_model_url=self.server.url, support_model_name=NAME, **more)

    def local_task(self, *more, extra_env=None, check=True):
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--model", "local", *more, check=check, extra_env=extra_env)
        return (tasks.all_tasks() or [None])[0], p


class TestLocalModelStart(LocalBase):
    """P1: which server, which environment, who may ask for it."""

    def test_local_model_real_key_never_reaches_the_worker(self):
        self.run_local(extra_env=dict(KEYS, ANTHROPIC_BASE_URL="https://api.example.invalid",
                                      ANTHROPIC_MODEL="claude-x", CLAUDE_CODE_USE_BEDROCK="1"))
        self.assertEqual(jobs.resolve().status(), "done")
        (call,) = self.calls()
        self.assertNotIn(KEY, json.dumps(call))
        env = call["env"]
        self.assertEqual(env["ANTHROPIC_BASE_URL"], self.server.url)
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "local")
        self.assertNotIn("CLAUDE_CODE_USE_BEDROCK", env)
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        for k in ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
                  "ANTHROPIC_DEFAULT_HAIKU_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL"):
            self.assertEqual(env[k], NAME, k)
        self.assertNotIn(KEY, json.dumps(self.server.seen))
        self.assertEqual({h["Authorization"] for h, _ in self.server.seen}, {"Bearer local"})
        for p in jobs.resolve().dir.iterdir():
            if p.is_file():
                self.assertNotIn(KEY, p.read_text(errors="replace"), p.name)

    def test_local_model_sends_no_metrics(self):
        """`metrics_otlp_url` on: a local job's tokens and Claude Code's made-up price stay out of the live sums."""
        self.configure("metrics_otlp_url=http://127.0.0.1:9/api/v1/otlp")
        self.run_local()
        (call,) = self.calls()
        self.assertEqual([k for k in call["env"] if k.startswith("OTEL_") or k == "CLAUDE_CODE_ENABLE_TELEMETRY"], [])
        self.assertNotIn("metrics_instance", jobs.resolve().meta)

    def test_local_model_job_is_traced_but_not_metered(self):
        """Both receivers set: its spans go to the relay on this machine, its metrics nowhere."""
        self.configure("metrics_otlp_url=http://127.0.0.1:9/api/v1/otlp", "traces_otlp_url=http://127.0.0.1:9")
        self.run_local()
        (call,) = self.calls()
        self.assertEqual((call["env"]["OTEL_METRICS_EXPORTER"], call["env"]["OTEL_TRACES_EXPORTER"]), ("none", "otlp"))
        self.assertEqual(call["env"]["ANTHROPIC_BASE_URL"], self.server.url)
        self.assertNotIn("metrics_instance", jobs.resolve().meta)
        self.assertEqual(jobs.resolve().meta["traced"], "no")

    def test_local_model_beacon_worker_gets_the_same_environment(self):
        log = self.tmp / "beacon-env.json"
        t, _ = self.local_task("--no-window", extra_env=dict(KEYS, FAKE_BEACON_ENV=str(log)))
        self.settle_all()
        got = json.loads(log.read_text())
        self.assertNotIn("ANTHROPIC_API_KEY", got["names"])
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", got["names"])
        argv = got["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], NAME)
        self.assertEqual(argv[argv.index("--max-turns") + 1], "40")
        st = json.loads(argv[argv.index("--settings") + 1])
        self.assertEqual(st["env"]["ANTHROPIC_BASE_URL"], self.server.url)
        self.assertEqual(st["env"]["ANTHROPIC_AUTH_TOKEN"], "local")
        self.assertEqual(st["env"]["ANTHROPIC_API_KEY"], "")
        plain = json.loads(worker_sandbox.worker_settings(repo=str(self.repo)))
        self.assertLessEqual(set(plain["permissions"]["deny"]) | {"WebSearch", "WebFetch"},
                             set(st["permissions"]["deny"]))       # every deny rule of an ordinary worker
        init = next(json.loads(x) for x in self.beacon_log.read_text().splitlines() if '"init"' in x)
        self.assertIn("max_session_context_tokens=91750", json.dumps(init))
        self.assertEqual(t.data["model"], "local")

    def test_local_model_not_set_up_goes_to_the_fallback(self):
        self.setup_model(name="")
        run = job_of(self.run_local(extra_env={"CCBRIDGE_CLAUDE": str(self.fake)}))
        t, _ = self.local_task()
        self.settle_all()
        t = tasks.resolve(t.id)
        self.assertEqual((run.meta["model"], [j.meta["model"] for j in t.jobs], len(jobs.all_jobs())), ("haiku", ["sonnet"], 2))
        for d in (*[j.meta for j in jobs.all_jobs()], t.data):
            self.assertIn("the model `local` is not set up", d["model_why"])
        self.assertEqual((t.data["model"], self.calls()), ("sonnet", []))

    def test_local_model_only_a_loopback_address(self):
        for url in ("http://192.0.2.7:8000", "https://api.anthropic.com", "http://0.0.0.0:8000",
                    "http://localhost.example.com", "http://127.0.0.1@192.0.2.7", "http://[::ffff:192.0.2.7]:8000",
                    "file:///etc/passwd", "http://2130706433:8000", "127.0.0.1:8000", "http://127.0.0.1:99999"):
            with self.assertRaises(localmodel.Refused, msg=url):
                localmodel.server(dict(self.cfg(), support_model_url=url))
        for url, base in (("http://localhost:8000/", "http://localhost:8000"), ("http://[::1]:9", "http://[::1]:9")):
            self.assertEqual(localmodel.server(dict(self.cfg(), support_model_url=url))[3], base)
        self.setup_model(url="http://192.0.2.7:8000")
        p = self.run_local(check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("not a loopback address", p.stderr)
        self.assertEqual((jobs.all_jobs(), self.calls()), ([], []))

    def test_local_model_runner_checks_the_address_itself(self):
        """The config changed between the command and the runner: still nothing starts."""
        with self.assertRaises(localmodel.Refused):
            localmodel.prepare(dict(self.cfg(), support_model_url="http://192.0.2.7:1"), {"model": "local"})
        self.assertEqual(localmodel.prepare({}, {"model": "opus"}), {"model": "opus"})

    def test_local_model_review_refuses_it(self):
        t, _ = self.local_task("--no-window")
        self.settle_all()
        before = len(tasks.all_tasks())
        p = self.cc("review", "new", t.id, "--model", "local", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("a review never runs on the model `local`", p.stdout + p.stderr)
        self.assertEqual(len(tasks.all_tasks()), before)

    def test_local_model_never_a_default(self):
        for item in ("worker_model=local", "model=local"):
            p = self.cc("config", item, check=False)
            self.assertNotEqual(p.returncode, 0, item)
            self.assertIn("never as a default", p.stdout + p.stderr)

    def test_local_model_api_billing_is_refused(self):
        p = self.run_local("--billing", "api", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("exclude each other", p.stderr)

    def test_local_model_task_continue_switches_to_it_and_back(self):
        t = tasks.new_task("x", repo=str(self.repo), workdir=str(self.repo), beacon_run=str(self.tmp / "none"),
                           sets=[], model="opus")
        cfg = self.cfg()
        localmodel.set_model(t, cfg, "local")
        self.assertEqual(t.data["model"], "local")
        localmodel.set_model(t, cfg, "sonnet")
        self.assertEqual(t.data["model"], "sonnet")
        t.update(review_of="other")
        with self.assertRaises(localmodel.Refused):
            localmodel.set_model(t, cfg, "local")

    def state(self, t):
        d = tasks.resolve(t.id).data
        return d.get("model"), d.get("billing"), self.cc("config", t.id).stdout, t.read("decisions.md").count("· task ")

    def refused(self, t, why, *args):
        before = self.state(t)
        p = self.cc("task", "continue", t.id, "--no-window", *args, check=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn(why, p.stderr)
        self.assertEqual(self.state(t), before, args)

    def test_local_model_refused_continue_changes_nothing(self):
        go = self.tmp / "go-on"
        self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                "--no-window", "--model", "sonnet", extra_env={"FAKE_BEACON_WAIT_FILE": str(go)})
        t = tasks.all_tasks()[0]
        self.assertIn("150000", self.state(t)[2])        # the session limit is in what is compared
        self.refused(t, "is running", "--model", "local")
        self.refused(t, "is running", "--billing", "api")
        go.write_text("go\n")
        self.settle_all()
        self.refused(t, "exclude each other", "--billing", "api", "--model", "local")
        t.update(billing="api")
        self.refused(t, "exclude each other", "--model", "local")
        t.update(billing=None, model="local")
        self.refused(t, "exclude each other", "--billing", "api")
        t.update(model="sonnet", status="done")
        self.refused(t, "is done", "--model", "local", "--billing", "subscription")

    def test_local_model_change_is_written_after_the_last_check(self):
        t = tasks.new_task("x", repo=str(self.repo), workdir=str(self.repo), beacon_run=str(self.tmp / "none"),
                           sets=[], model="opus", billing="api")
        write = localmodel.change(t, self.cfg(), "local", "subscription")        # the pair as it will be: allowed
        self.assertEqual((t.data["model"], t.data["billing"]), ("opus", "api"))
        with mock.patch.object(jobs, "active_job_in", return_value=mock.Mock(id="j1")):
            with self.assertRaisesRegex(Exception, "j1 already runs"):
                write()
        self.assertEqual((t.data["model"], t.data["billing"]), ("opus", "api"))
        self.assertEqual(write(), ["billing: subscription for the next jobs", "model: local for the next jobs"])
        self.assertEqual((t.data["model"], t.data["billing"]), ("local", "subscription"))

    def test_local_model_settings_override_provider_switches(self):
        other = {"CLAUDE_CODE_USE_" + k: "1" for k in ("BEDROCK", "VERTEX", "FOUNDRY", "MANTLE", "ANTHROPIC_AWS",
                                                       "ANTHROPIC_GOOGLE_CLOUD", "GATEWAY")}
        other.update(ANTHROPIC_CUSTOM_HEADERS=f"x-api-key: {KEY}", ANTHROPIC_UNIX_SOCKET="/x.sock",
                     ANTHROPIC_API_KEY=KEY, CLAUDE_CODE_OAUTH_TOKEN=KEY, ANTHROPIC_AUTH_TOKEN=KEY,
                     ANTHROPIC_BASE_URL="https://api.example.invalid")
        argv = localmodel.with_settings(self.cfg(), ["claude", "--settings", "{}"])
        merged = dict(other, **json.loads(argv[2])["env"])       # Claude Code: per name, --settings wins
        self.assertEqual({k: merged[k] for k in other if merged[k]},
                         {"ANTHROPIC_BASE_URL": self.server.url, "ANTHROPIC_AUTH_TOKEN": "local"})

    def test_local_model_context_fits_the_server(self):
        env = localmodel.env_values(self.cfg())
        window, out = int(env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"]), int(env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"])
        self.assertLessEqual(window + out, 131_072)
        self.assertLess(localmodel.session_context(self.cfg()), window)
        d = {"model": "local", "sets": ["max_session_context_tokens=500000", "a=b"]}
        self.assertEqual(localmodel.sets(self.cfg(), d), ["a=b", "max_session_context_tokens=91750"])
        d["sets"][0] = "max_session_context_tokens=50000"
        self.assertEqual(localmodel.sets(self.cfg(), d), d["sets"])


class TestLocalModelEnds(LocalBase):
    """P2: a server that is away or asleep, a run that does not end, the token count."""

    def test_local_model_server_away_starts_on_the_fallback_at_once(self):
        self.away()
        start = time.monotonic()
        t, p = self.local_task()
        self.assertLess(time.monotonic() - start, 60)
        self.assertIn(AWAY, p.stdout)
        self.settle_all()
        t = tasks.resolve(t.id)
        self.assertEqual((t.data["model"], t.last_job.meta["model"]), ("sonnet", "sonnet"))
        self.assertIn(AWAY, t.data["model_why"])
        j = job_of(self.run_local(extra_env={"CCBRIDGE_CLAUDE": str(self.fake)}))
        self.settle_all()
        m = j.meta
        self.assertEqual((m["model"], self.calls()), ("haiku", []))
        self.assertIn(AWAY, m["model_why"])

    def test_local_model_server_asleep_or_other_model(self):
        self.server.asleep = True
        self.assertIn("asleep or broken (HTTP 503", localmodel.why_not(self.cfg()))
        t, _ = self.local_task()
        self.settle_all()
        t = tasks.resolve(t.id)
        self.assertEqual((t.data["model"], t.last_job.meta["model"]), ("sonnet", "sonnet"))
        self.assertIn("asleep or broken", t.data["model_why"])
        self.assertIn("does not serve other", localmodel.why_not(dict(self.cfg(), support_model_name="other")))

    def test_local_model_server_that_hangs_counts_as_away(self):
        with contextlib.closing(__import__("socket").create_server(("127.0.0.1", 0))) as s, \
                mock.patch.object(localmodel, "CONNECT_S", 0.3):
            url = f"http://127.0.0.1:{s.getsockname()[1]}"
            with mock.patch.object(localmodel._ask, "__defaults__", (None, 0.3)):
                self.assertEqual(localmodel.why_not(dict(self.cfg(), support_model_url=url)), AWAY)

    def guard(self, **more):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        g = localmodel.Guard(self.cfg(**more), child).start()
        child.wait(20)
        return g.stop()

    def test_local_model_time_limit_ends_the_run(self):
        self.assertIn("time limit of a local run", self.guard(local_max_minutes=0.01))

    def test_local_model_server_gone_during_the_run_ends_it(self):
        self.away()
        with mock.patch.object(localmodel, "LOOK_EVERY_S", 0.05):
            self.assertIn("stopped answering while the job ran", self.guard())

    def test_local_model_guard_sentence_is_the_jobs_end(self):
        st, res = localmodel.finish({"local": True}, "limit", "stopped", {"cost_usd": 2, "status": "stopped"})
        self.assertEqual((st, res["error"], res["cost_usd"]), ("failed", "limit", 0.0))
        self.assertEqual(localmodel.finish({}, "", "done", {"cost_usd": 2}), ("done", {"cost_usd": 2}))

    def test_local_model_turn_limit_from_the_config(self):
        self.configure("local_max_turns=7")
        self.run_local()
        argv = self.calls()[0]["argv"]
        self.assertEqual(argv[argv.index("--max-turns") + 1], "7")

    def test_local_model_tokens_are_counted_apart_with_cost_0(self):
        self.run_local()
        j = jobs.resolve()
        u = j.result["usage"]
        self.assertEqual(u["local"], {"input": 100, "output": 7, "cache_read": 40, "cache_write": 0, "total": 147})
        self.assertEqual((u["total"], u["input"], u["output"], u["usd"], j.result["cost_usd"]), (0, 0, 0, 0.0, 0.0))
        out = self.cc("digest", j.id).stdout
        self.assertIn("local 147 (in 100 · out 7 · cost 0)", out)
        self.assertNotIn("3.5", out)
        plan = dict(jobtokens.empty(), input=5, total=5, sessions=1, usd=0.25)
        both = jobtokens.add(plan, jobtokens.clean(u))
        self.assertEqual((both["total"], both["usd"], both["local"]["total"]), (5, 0.25, 147))
        self.assertIn("local 147", localmodel.text(both, ""))

    def test_local_model_events_stay_out_of_the_plans_usage(self):
        def lines(model):
            u = {"input_tokens": 9, "output_tokens": 2}
            return [{"type": "assistant", "message": {"id": "m", "model": model, "usage": u}},
                    {"type": "result", "usage": u, "total_cost_usd": 2.0, "modelUsage": {model: {
                        "inputTokens": 9, "outputTokens": 2, "costUSD": 2.0}}}]
        for model, usd in ((NAME, 0.0), ("claude-opus-5-5", 2.0)):
            s = webusage._Sess(time.time())
            for e in lines(model):
                s.feed(json.dumps(e).encode())
            self.assertEqual((s.usd, bool(s.msgs), bool(s.result)), (usd, usd > 0, usd > 0), model)
            self.assertEqual("2.0" in str(stream.render(lines(model)[1])), usd > 0)


if __name__ == "__main__":
    unittest.main()
