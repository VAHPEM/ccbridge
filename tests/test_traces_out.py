# -*- coding: utf-8 -*-
"""Every job in Langfuse (`traceon`, `otlp`, `otlp_spans`, `tracetree`, `jobversion`): the tree and its ids, what may leave
the machine, tokens and cost, the versions kept with every job, and that nothing starts or waits when it is off or Langfuse
is away. Hermetic: a scratch CCBRIDGE_HOME, a fake receiver on a free loopback port, `trace_session.py` as Claude Code."""
import hashlib
import http.client
import http.server
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from ccbridge import config, contract, jobs, jobversion, otlp, otlp_spans, otlp_traces, traceon, tracetree  # noqa: E402
import trace_session as session  # noqa: E402

STAND_IN = str(ROOT / "tests" / "trace_session.py")
RECORDED = ROOT / "tests" / "fixtures" / "claude_spans.json"
PLAN, TASK = "t1225-000100-planted-plan", "t1225-000200-planted-title"


def sha(text, n):
    return hashlib.sha256(text.encode()).hexdigest()[:n]


class Receiver:
    """A fake Langfuse: keeps the spans, answers `status`, after `wait` seconds."""

    def __init__(self, status=200, wait=0.0, answer=b"{}"):
        me = self
        self.spans, self.raw, self.heads, self.status = [], [], [], status

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):      # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"]))
                time.sleep(wait)
                if me.status == 200:
                    me.raw.append(body.decode())
                    me.heads.append((self.path, dict(self.headers)))
                    me.spans += [s for rs in json.loads(body)["resourceSpans"] for ss in rs["scopeSpans"] for s in ss["spans"]]
                try:
                    self.send_response(me.status)
                    self.send_header("Content-Length", str(len(answer)))
                    self.end_headers()
                    self.wfile.write(answer)
                except OSError:
                    pass

            def log_message(self, *a):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads, self.server.block_on_close = True, False
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def named(self, name):
        return [dict(s, at=otlp_spans.attributes(s["attributes"])) for s in self.spans if s["name"] == name]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.work = self.tmp / "planted-work"
        self.work.mkdir()
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.tmp / "home"), "CLAUDE_CONFIG_DIR": str(self.tmp / "user")})
        p.start()
        self.addCleanup(p.stop)

    def receiver(self, **kw):
        r = Receiver(**kw)
        self.addCleanup(r.close)
        return r

    def cfg(self, url="", **kw):
        self.put("config.json", dict({"traces_otlp_url": url, "notify": False}, **kw))

    def put(self, path, doc):
        path = self.tmp / "home" / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc))

    def task(self, tid=TASK, ids=(), **kw):
        self.put(f"tasks/{tid}/task.json", dict({"id": tid, "title": "planted-title", "plan": PLAN, "jobs": list(ids)}, **kw))

    def job(self, jid="20261225-000300-planted-job", **meta):
        meta = dict({"id": jid, "kind": "claude", "cwd": str(self.work), "repo": "/planted-path/theirs/ccbridge", "claude": STAND_IN,
                     "permission_mode": "auto", "session_id": session.PRIVATE["user.account_uuid"], "status": "starting"}, **meta)
        self.put(f"jobs/{jid}/meta.json", meta)
        job = jobs.Job(self.tmp / "home" / "jobs" / jid)
        job.p("brief.md").write_text("planted-brief: write to someone@example.com")
        return job

    def run_job(self, job):
        """The runner itself, in a process of its own -> how long it took."""
        t0 = time.monotonic()
        r = subprocess.run([sys.executable, "-m", "ccbridge.runner", str(job.dir)], cwd=str(ROOT), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(job.meta["status"], "done", job.p("result.json").read_text())
        return time.monotonic() - t0

    def place(self, **labels):
        return tracetree.Place("a" * 32, "b" * 16, labels, {})


class Tree(Case):
    def test_traces_out_one_tree_with_computed_ids_over_a_resume(self):
        rx = self.receiver()
        self.cfg(rx.url)
        one, two = "20261225-000300-planted-job", "20261225-000400-planted-job"
        self.task(ids=[one, two])
        a, b = self.job(one, task=TASK), self.job(two, task=TASK, resume=True, parent=one)
        self.run_job(a)
        self.run_job(b)
        trace, tops = sha("task:" + TASK, 32), [sha("job:" + one, 16), sha("job:" + two, 16)]
        self.assertEqual({s["traceId"] for s in rx.spans}, {trace})
        self.assertEqual([s["spanId"] for s in rx.named("job")], tops)
        self.assertEqual([s.get("parentSpanId") for s in rx.named("job")], [None, None])
        self.assertEqual([s["parentSpanId"] for s in rx.named("claude_code.interaction")], tops)
        ids = {s["spanId"] for s in rx.spans}
        self.assertEqual([s["name"] for s in rx.spans if s.get("parentSpanId") and s["parentSpanId"] not in ids], [])
        for s in rx.spans:                          # Langfuse filters by these; the session is the plan
            at = otlp_spans.attributes(s["attributes"])
            self.assertEqual(at["session.id"], "t1225-000100-" + sha(PLAN, 6))
            self.assertEqual([at["langfuse.trace.metadata." + k] for k in ("plan", "task", "repo")], ["t1225-000100", "t1225-000200", "ccbridge"])
        self.assertEqual([s["at"]["langfuse.observation.metadata.attempt"] for s in rx.named("claude_code.llm_request")], ["1", "1", "2", "2"])
        self.assertEqual(rx.heads[0][0], "/v1/traces")
        self.assertEqual({k.lower(): v for k, v in rx.heads[0][1].items()}["x-langfuse-ingestion-version"], "4")
        self.assertEqual([a.meta["traced"], a.meta["trace_dropped"]], ["yes", 0])

    def test_traces_out_a_review_hangs_in_the_reviewed_task(self):
        self.task()
        review = "t1225-000500-review-planted"
        self.task(review, ids=["20261225-000600-r"], review_of=TASK, plan=None, title="Review: planted")
        deeper = "t1225-000700-review-planted"
        self.task(deeper, review_of=review, plan=None)
        for tid in (review, deeper):
            p = tracetree.of_job(self.job("20261225-000600-r", task=tid))
            self.assertEqual(p.trace, sha("task:" + TASK, 32))
            self.assertEqual(p.labels["langfuse.observation.metadata.role"], "reviewer")
            self.assertEqual(p.labels["session.id"], "t1225-000100-" + sha(PLAN, 6))
            self.assertEqual(p.labels["langfuse.observation.metadata.job_task"], tid[:12])
        self.task(TASK, review_of=deeper)               # a circle ends
        tracetree.of_job(self.job(task=review))

    def test_traces_out_a_job_without_a_task_and_its_resumes_share_a_trace(self):
        first = self.job("20261225-010000-a")
        second = self.job("20261225-010100-b", resume=True, parent=first.id)
        third = self.job("20261225-010200-c", resume=True, parent=second.id)
        places = [tracetree.of_job(j) for j in (first, second, third)]
        self.assertEqual({p.trace for p in places}, {sha("job:" + first.id, 32)})
        self.assertEqual([p.labels["langfuse.observation.metadata.attempt"] for p in places], [1, 2, 3])
        self.assertEqual(len({p.job for p in places}), 3)

    def test_traces_out_a_folder_named_after_a_task_gives_its_short_id(self):
        p = tracetree.of_job(self.job(repo=None, cwd="/x/worktrees/t1225-000200-planted-title"))
        self.assertEqual(p.labels["langfuse.trace.metadata.repo"], "t1225-000200")

    def test_traces_out_panes_have_a_trace_per_turn_and_the_shell_none(self):
        rx = self.receiver()
        self.cfg(rx.url)
        for label, role in (("ccbridge:1", "orchestrator"), ("", None)):
            d = self.tmp / f"pane{role}"
            d.mkdir()
            env = dict(os.environ, PYTHONPATH=str(ROOT), CCBRIDGE_TERM_PANE=label)
            (d / "spec.json").write_text(json.dumps({"argv": [sys.executable, STAND_IN], "cwd": str(self.tmp), "sock": str(d / "s"),
                                                     "cols": 80, "rows": 24, "env": env}))
            subprocess.run([sys.executable, "-m", "ccbridge.ptyhost", str(d)], cwd=str(ROOT), timeout=30, check=True,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            until = time.monotonic() + 20
            while time.monotonic() < until and "trace_dropped" not in (st := jobs.read_json(d / "state.json", {}) or {}) \
                    and not (role is None and st.get("ended")):
                time.sleep(0.05)
        turns = rx.named("claude_code.interaction")
        self.assertEqual(len(turns), 1)                 # the shell sent nothing
        self.assertNotIn("parentSpanId", turns[0])
        self.assertEqual(turns[0]["at"]["langfuse.observation.metadata.role"], "orchestrator")
        self.assertEqual(turns[0]["at"]["session.id"], turns[0]["at"]["langfuse.observation.metadata.session"])


class Private(Case):
    def test_traces_out_no_planted_value_comes_out(self):
        rx = self.receiver()
        self.cfg(rx.url)
        self.task(ids=["20261225-000300-planted-job"])
        self.run_job(self.job(task=TASK))
        out = "\n".join(rx.raw).lower()
        self.assertGreater(len(rx.spans), 7)
        for value in session.PRIVATE.values():
            if value != session.PRIVATE["user.account_uuid"]:       # here also the session's id, which passes
                self.assertNotIn(value.lower(), out)
        for word in ("planted", "someone", "@", str(self.tmp).lower(), "/home/", "events", "links"):
            self.assertNotIn(word, out)

    def test_traces_out_a_listed_attribute_passes_only_in_its_form(self):
        bad = ["someone@example.com", "/home/someone/x.txt", "rm -rf planted", "11111111-2222-3333-4444-555555555555", "Planted title",
               "planted-word", {"a": 1}, None, "x" * 500, "1e999", "nan"]
        for name, (_type, keys) in otlp_spans.SPANS.items():
            for value in bad:
                keep = [] if str(value).startswith("1111") else ["session.id"]          # a session's id is a UUID and passes
                at = dict.fromkeys([*keys, *keep, "app.version", "model", *(k for k, _ in otlp_spans.TOKENS)], value)
                s = session.span("c" * 32, "d" * 16, None, name, 1, 1)
                s["attributes"] = [{"key": k, "value": v if isinstance(v, dict) else {"stringValue": v}} for k, v in at.items()]
                got, unknown = otlp_spans.translate(s, {}, self.place())
                self.assertIsNone(unknown)
                text = json.dumps(got).lower()
                for part in ("someone", "planted", "rm -", "1111", "xxxx", "1e999"):
                    self.assertNotIn(part, text, (name, value))

    def test_traces_out_an_unknown_span_passes_with_name_and_times_only(self):
        s = session.span("c" * 32, "d" * 16, "e" * 16, "claude_code.brand_new_kind", 5, 1, duration_ms=3)
        got, unknown = otlp_spans.translate(s, {}, self.place(k="v"))
        self.assertEqual(unknown, "claude_code.brand_new_kind")
        self.assertEqual(otlp_spans.attributes(got["attributes"]), {"k": "v", "langfuse.observation.type": "span"})
        self.assertEqual((got["traceId"], got["parentSpanId"], got["startTimeUnixNano"]), ("a" * 32, "e" * 16, "5"))
        got, unknown = otlp_spans.translate(dict(s, name="cat /home/someone/planted"), {}, self.place())
        self.assertEqual((got["name"], unknown), ("other", "other"))
        rows = []
        otlp_traces.doctor_rows(lambda *a: rows.append(a), [{"trace_dropped": 2, "trace_unknown": ["claude_code.brand_new_kind"]}, {}])
        self.assertEqual([r[0] for r in rows], ["WARN", "WARN"])
        self.assertIn("2 span(s) dropped in the last 1 job", rows[0][2])
        self.assertIn("claude_code.brand_new_kind", rows[1][2])

    @unittest.skipUnless(RECORDED.exists(), "no recorded spans")
    def test_traces_out_the_recorded_spans_of_the_installed_version_are_known(self):
        doc = json.loads(RECORDED.read_text())
        self.assertLessEqual({"claude_code.interaction", "claude_code.llm_request", "claude_code.tool"}, set(doc["spans"]))
        for name, at in doc["spans"].items():
            got, unknown = otlp_spans.translate(session.span("c" * 32, "d" * 16, None, name, 1, 1, **at), {}, self.place())
            self.assertIsNone(unknown, name)
        at = otlp_spans.attributes(otlp_spans.translate(session.span(
            "c" * 32, "d" * 16, None, "claude_code.llm_request", 1, 1, **doc["spans"]["claude_code.llm_request"]), {}, self.place())[0]["attributes"])
        self.assertGreater(sum(json.loads(at["langfuse.observation.usage_details"]).values()), 0)
        self.assertNotEqual(at["langfuse.observation.model.name"], "other")

    def test_traces_out_the_environment_turns_all_text_off(self):
        inherited = {"PATH": "/bin", "OTEL_EXPORTER_OTLP_HEADERS": "authorization=planted", "OTEL_LOG_USER_PROMPTS": "1",
                     "TRACEPARENT": "planted", "BETA_TRACING_ENDPOINT": "http://planted", "OTEL_EXPORTER_OTLP_ENDPOINT": "http://planted"}
        env = otlp.environment(inherited, {"task": "t1225-000200", "plan": ""}, traces="http://127.0.0.1:1/x", parent="00-a-b-01")
        self.assertNotIn("planted", json.dumps(env))
        self.assertEqual({v for k, v in env.items() if k.startswith("OTEL_LOG_")}, {"0"})
        self.assertEqual([env["OTEL_METRICS_EXPORTER"], env["OTEL_LOGS_EXPORTER"], env["OTEL_TRACES_EXPORTER"]], ["none", "none", "otlp"])
        self.assertEqual((env["TRACEPARENT"], env["OTEL_RESOURCE_ATTRIBUTES"], env["PATH"]), ("00-a-b-01", "task=t1225-000200", "/bin"))

    def test_traces_out_the_address_must_be_loopback(self):
        for url in ("http://10.0.0.1:4318", "https://127.0.0.1:4318", "http://langfuse.example.com", "http://u:p@127.0.0.1", "127.0.0.1:4318", 5, None):
            self.cfg(url)
            with self.assertRaises(SystemExit, msg=url):
                config.load()
        for url in ("", "http://127.0.0.1:4318", "http://localhost:4318/", "http://[::1]:4318/base"):
            self.cfg(url)
            self.assertEqual(config.load()["traces_otlp_url"], url)
        self.cfg("", traces_page_url="javascript:alert(1)")
        with self.assertRaises(SystemExit):
            config.load()

    def test_traces_out_another_process_cannot_add_to_a_trace(self):
        relay = otlp.Relay(traces=otlp_traces.Spans("http://127.0.0.1:1", self.place())).start()
        self.addCleanup(relay.close)
        with self.assertRaises(OSError):            # urllib's HTTPError
            session.post(relay.traces.endpoint.replace(relay.traces.path, "/v1/traces"), session.export(session.turn("s")))
        self.assertEqual(len(relay.traces.queue), 0)


class Counts(Case):
    def test_traces_out_tokens_by_langfuses_names_and_one_owner_of_the_cost(self):
        rx = self.receiver()
        self.cfg(rx.url)
        ids = ["20261225-000300-planted-job", "20261225-000400-planted-job"]
        self.task(ids=ids)
        first, second = self.job(ids[0], task=TASK), self.job(ids[1], task=TASK, resume=True, parent=ids[0])
        self.run_job(first)
        self.run_job(second)
        steps = rx.named("claude_code.llm_request")
        self.assertEqual([s["at"]["langfuse.observation.type"] for s in steps], ["generation"] * 4)
        self.assertEqual(json.loads(steps[0]["at"]["langfuse.observation.usage_details"]),
                         {"input": 100, "output": 40, "cache_read_input_tokens": 5000, "cache_creation_input_tokens": 200})
        self.assertEqual({s["at"]["langfuse.observation.cost_details"] for s in steps}, {'{"total": 0}'})
        self.assertEqual([s["at"]["langfuse.observation.model.name"] for s in steps[:2]], [session.OPUS, session.HAIKU])
        for job in (first, second):                 # the second's result is a running total: only its own part counts
            top = sha("job:" + job.id, 16)
            cost = {s["at"]["langfuse.observation.model.name"]: json.loads(s["at"]["langfuse.observation.cost_details"])["total"]
                    for s in rx.named("cost") if s["parentSpanId"] == top}
            self.assertEqual(cost, {session.OPUS: 0.25, session.HAIKU: 0.05})
        self.assertEqual({s["at"]["langfuse.observation.type"] for s in rx.named("cost")}, {"span"})
        self.assertEqual([int(s["at"]["langfuse.observation.metadata.tokens_total"]) for s in rx.named("job")], [session.TURN_TOKENS] * 2)

    def test_traces_out_the_end_sent_twice_has_the_same_ids(self):
        self.cfg()
        self.task()
        job = self.job(task=TASK)
        self.run_job(job)
        ends = [tracetree.end_spans(tracetree.of_job(job), job, "done") for _ in range(2)]
        self.assertEqual(ends[0], ends[1])
        self.assertEqual([s["name"] for s in ends[0]], ["job", "cost", "cost"])


class Versions(Case):
    def test_traces_out_versions_are_kept_with_traces_off(self):
        self.cfg()
        (self.work / "CLAUDE.md").write_text("rules one, see @more.md\n")
        (self.work / "more.md").write_text("more\n")
        job = self.job(model="opus")
        self.run_job(job)
        self.assertEqual((job.meta["claude_version"], job.meta["model_ran"]), (session.VERSION, session.OPUS))
        self.assertRegex(job.meta["instructions"], r"^[0-9a-f]{64}$")
        self.assertNotIn("traced", job.meta)
        seen = {job.meta["instructions"]}
        for name, text in (("CLAUDE.md", "rules two, see @more.md\n"), ("more.md", "changed\n"), (".claude/rules/x.md", "a rule\n")):
            (self.work / name).parent.mkdir(parents=True, exist_ok=True)
            (self.work / name).write_text(text)
            seen.add(jobversion.instructions(job, str(self.work)))
        self.assertEqual(len(seen), 4)
        self.assertEqual(jobversion.instructions(job, str(self.work)), jobversion.instructions(job, str(self.work)))

    def killed(self, job, stream, later=0):
        """The real runner over a program that writes one message to `stream`, once that is noted `later` more by another
        model, and waits; both killed once the model that wrote most is noted."""
        def said(n, model):
            return json.dumps({"type": "assistant", "session_id": "s1", "message": {
                "id": f"m{n}", "model": model, "content": [], "usage": {"input_tokens": 1, "output_tokens": 5}}}) + "\n"
        first = json.dumps({"type": "system", "subtype": "init", "session_id": "s1",
                            "claude_code_version": session.VERSION}) + "\n" + said(0, session.OPUS)
        go, fake = self.tmp / "go", self.tmp / "program"
        fake.write_text(f"#!{sys.executable}\nimport os, time\nwith open({stream!r}, 'w') as f:\n"
                        f"    f.write({first!r})\n    f.flush()\n"
                        f"    while not os.path.exists({str(go)!r}):\n        time.sleep(0.05)\n"
                        f"    f.write({''.join(said(n + 1, session.HAIKU) for n in range(later))!r})\ntime.sleep(60)\n")
        fake.chmod(0o755)
        code = ("import sys\nfrom ccbridge import runner\n"
                "runner.beacon_command = lambda *a: [sys.argv[2]]\nrunner.main(sys.argv[1])")
        p = subprocess.Popen([sys.executable, "-c", code, str(job.dir), str(fake)], cwd=str(ROOT), stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            for model in (session.OPUS, session.HAIKU)[:2 if later else 1]:
                until = time.monotonic() + 20
                while time.monotonic() < until and job.meta.get("model_ran") != model:
                    time.sleep(0.05)
                self.assertEqual(job.meta.get("model_ran"), model)
                go.write_text("")
        finally:
            p.kill()
            p.wait()
            if job.child_pid:
                os.killpg(job.child_pid, signal.SIGKILL)
        self.assertEqual(job.status(), "lost")
        self.assertEqual((job.meta.get("claude_version"), job.meta.get("model_ran")), (session.VERSION, model))
        go.unlink()

    def a_lost_job_keeps_the_model_that_did_the_work(self):
        self.cfg()
        self.killed(self.job(claude=str(self.tmp / "program")), "/dev/stdout", later=20)

    def versions_are_kept_when_the_runner_dies(self):
        self.cfg()
        self.killed(self.job(claude=str(self.tmp / "program")), "/dev/stdout")
        run = self.tmp / "run"
        (run / "sessions").mkdir(parents=True)
        self.killed(self.job("20261225-000301-b", kind="beacon", beacon_run=str(run)), str(run / "sessions" / "0001.jsonl"))

    def test_traces_out_the_end_corrects_the_model_noted_first(self):
        job = self.job()
        old, new = {"claude_version": "2.9.41"}, {"claude_version": "2.9.41", "model_ran": session.HAIKU}
        looks, seen = iter([old, old, new, {}, new, new]), threading.Event()

        def ran(_job):
            got = next(looks, None)
            if got is None:
                seen.set()
            return got or new
        with mock.patch.object(jobversion, "NOTE_S", 0.01), mock.patch.object(jobversion, "AGAIN_S", 0.01), \
                mock.patch.object(jobversion, "ran", ran), mock.patch.object(job, "update", wraps=job.update) as update:
            noting = jobversion.Noting(job)
            noting.start()
            self.assertTrue(seen.wait(10))
            noting.stop()
        self.assertFalse(noting.is_alive())
        self.assertEqual([c.kwargs for c in update.call_args_list], [old, new])         # only a change is written
        self.run_job(job)
        self.assertEqual(job.meta["model_ran"], session.OPUS)

    def test_traces_out_a_worker_jobs_version_is_the_hash_of_its_real_text(self):
        def of(*parts):
            return hashlib.sha256(b"".join(b"%d\n" % len(p.encode()) + p.encode() for p in parts)).hexdigest()
        self.cfg()
        (self.work / "CLAUDE.md").write_text("the rules\n")
        single = self.job()
        self.run_job(single)                    # through the runner, as every job
        self.assertEqual(single.meta["instructions"], of(contract.CONTRACT, "CLAUDE.md\nthe rules\n"))
        self.task()
        (self.tmp / "home" / "tasks" / TASK / "spec.md").write_text("Do one thing.")
        worker = self.job("20261225-000301-planted-worker", kind="beacon", task=TASK)
        worker.p("append_prompt.txt").write_text(contract.beacon_prompt(TASK, "Do one thing.", note="a note"))
        text = contract.beacon_prompt("{task_id}", "{spec}").rstrip("\n")
        self.assertIn("beacon", text)
        self.assertEqual(jobversion.instructions(worker, str(self.work)), of(text, "CLAUDE.md\nthe rules\n"))

    def test_traces_out_a_job_without_instructions_has_no_version(self):
        job = self.job(contract=False)
        self.assertIsNone(jobversion.instructions(job, str(self.work)))
        (self.work / "CLAUDE.md").write_text(" \n")
        self.assertIsNone(jobversion.instructions(job, str(self.work)))
        self.assertNotIn("langfuse.version", tracetree.of_job(job).labels)

    def test_traces_out_two_tasks_with_the_same_rules_have_one_version(self):
        got = []
        for tid, spec, note in ((TASK, "Do one thing.", ""), ("t1225-000900-other", "Do another " * 3000, "a note")):
            self.task(tid)
            (self.tmp / "home" / "tasks" / tid / "spec.md").write_text(spec)
            job = self.job("20261225-000300-" + tid[-5:], kind="beacon", task=tid)
            job.p("append_prompt.txt").write_text(contract.beacon_prompt(tid, spec, note=note))
            got.append(jobversion.instructions(job, str(self.work)))
        self.assertEqual(got[0], got[1])
        with mock.patch.object(contract, "TEST_RULE", "another rule"):
            job.p("append_prompt.txt").write_text(contract.beacon_prompt(tid, spec))
        self.assertNotEqual(jobversion.instructions(job, str(self.work)), got[0])


class Off(Case):
    def test_traces_out_off_starts_and_imports_nothing(self):
        self.cfg()
        job = self.job()
        code = ("import os, sys, threading\nfrom ccbridge import config, jobs, ptyhost, runner, traceon\n"
                "config.load()\nenv = {'OTEL_X': '1', 'CCBRIDGE_TERM_PANE': 'r:1'}\n"
                f"job = jobs.Job({str(job.dir)!r})\nbefore = job.meta\n"
                "for j in (job, None):\n    got, relay = traceon.start(env, j)\n    assert got is env and relay is None\n"
                "traceon.end_job(None, job, 'done')\nassert job.meta == before\nassert threading.active_count() == 1\n"
                "print(sorted(m for m in sys.modules if m in ('ccbridge.otlp', 'ccbridge.otlp_metrics', 'ccbridge.otlp_traces', 'ccbridge.otlp_spans', 'ccbridge.otlp_usage', 'ccbridge.tracetree')))")
        r = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True, timeout=30)
        self.assertEqual((r.stdout, r.stderr), ("[]\n", ""))

    def test_traces_out_langfuse_away_slow_or_refusing_costs_no_job(self):
        with socket.socket() as silent:                     # takes the connection, never answers
            silent.bind(("127.0.0.1", 0))
            silent.listen(8)
            urls = [f"http://127.0.0.1:{free_port()}", f"http://127.0.0.1:{silent.getsockname()[1]}"] + \
                [self.receiver(status=s).url for s in (302, 401, 429, 500)]
            for i, url in enumerate(urls):
                self.cfg(url)
                job = self.job(f"20261225-00030{i}-j")
                self.assertLess(self.run_job(job), 15, url)
                self.assertEqual((job.meta["trace_dropped"], job.meta["traced"]), (10, "no"), url)      # 7 spans, the job, 2 costs
                self.assertEqual(job.result["status"], "done")

    def test_traces_out_a_full_queue_drops_and_counts(self):
        relay = otlp_traces.Spans(f"http://127.0.0.1:{free_port()}", self.place())
        one = json.dumps(session.export(session.turn("s"))).encode()
        with mock.patch.object(otlp_traces, "QUEUE_MAX", 10):
            relay.take(one)
            relay.take(one)
            self.assertEqual((len(relay.queue), relay.dropped), (10, 4))
            self.assertFalse(relay.send(0.5))               # nobody there: kept for later
            self.assertEqual((len(relay.queue), relay.dropped), (10, 4))
        rx = self.receiver()
        relay.port = rx.server.server_port
        self.assertTrue(relay.send())
        self.assertEqual((len(rx.spans), relay.sent, len(relay.queue)), (10, 10, 0))
        self.assertEqual(relay.close()["trace_dropped"], 4)

    def test_traces_out_what_the_receiver_rejects_is_counted(self):
        rx = self.receiver(answer=b'{"partialSuccess": {"rejectedSpans": 3}}')
        relay = otlp_traces.Spans(rx.url, self.place())
        relay.take(json.dumps(session.export(session.turn("s"))).encode())
        self.assertTrue(relay.send())
        self.assertEqual((relay.sent, relay.dropped), (4, 3))
        for body in (b"", b"[]", b"{", b'{"resourceSpans": 5}', b'{"resourceSpans": [{"scopeSpans": [{"spans": [{}, 7]}]}]}'):
            relay.take(body)                                # never raises
        relay.close()

    def what_cannot_be_read_is_counted(self):
        turn = session.turn("s")
        good = session.export(turn)["resourceSpans"][0]
        n, scopes = len(turn), good["scopeSpans"]
        cases = [       # (the export, spans kept, spans counted as dropped)
            ({"resourceSpans": [dict(good, resource={"attributes": ["new form"]}), good]}, 2 * n, 0),
            ({"resourceSpans": ["new form", good]}, n, 1),
            ({"resourceSpans": [dict(good, scopeSpans={"all": scopes}), good]}, n, n),
            ({"resourceSpans": [{"resource": {}, "scopes": scopes}, good]}, n, n),
            ({"resourceSpans": [dict(good, scopeSpans=[7, {"spans": {"all": turn}}] + scopes)]}, n, 1 + n),
            ({"resourceSpans": [{"scopeSpans": [{"spans": [dict(turn[0], attributes=["new form"]), 7] + turn}]}]}, n, 2),
            ({"spans": turn}, 0, n), ({"resourceSpans": 5}, 0, 1), ([], 0, 1),
            ({}, 0, 0), ({"resourceSpans": []}, 0, 0), ({"resourceSpans": [{"resource": {}}]}, 0, 0)]
        for doc, kept, lost in [(json.dumps(d).encode(), k, x) for d, k, x in cases] + [
                (b"", 0, 1), (b"{", 0, 1), (b"\xff", 0, 1), (b"[" * 200000, 0, 1)]:
            relay = otlp_traces.Spans(f"http://127.0.0.1:{free_port()}", self.place())
            relay.take(doc)
            self.assertEqual((len(relay.queue), relay.dropped), (kept, lost), doc[:200])

    def test_traces_out_a_refused_body_is_counted(self):
        relay = otlp.Relay(traces=otlp_traces.Spans(f"http://127.0.0.1:{free_port()}", self.place())).start()
        self.addCleanup(relay.close)
        for i, (path, head, body) in enumerate((
                (relay.traces.path, {"Content-Length": str(otlp.MAX_BODY + 1)}, b""), (relay.traces.path, {"Content-Length": "x"}, b""),
                (relay.traces.path, {}, b"no json"), ("/v1/traces", {}, b"no json"))):
            conn = http.client.HTTPConnection("127.0.0.1", relay.server.server_port, timeout=10)
            conn.request("POST", path, body or None, head)
            self.assertEqual(conn.getresponse().status, 200 if i < 3 else 404)
            conn.close()
            self.assertEqual(relay.traces.dropped, min(i + 1, 3))      # another process's request is no span of ours

    def test_traces_out_a_broken_start_leaves_the_session_as_it_is(self):
        self.cfg(self.receiver().url)
        env = {"A": "1"}
        with mock.patch.object(tracetree, "of_job", side_effect=RuntimeError("x")):
            got, relay = traceon.start(env, self.job())
        self.assertEqual((got, relay), (env, None))


class Trial(Case):
    def test_traces_out_the_trial_script_checks_all_four(self):
        (self.tmp / "user").mkdir()
        (self.tmp / "user" / ".claude.json").write_text(json.dumps({"oauthAccount": {
            "emailAddress": session.PRIVATE["user.email"], "organizationUuid": session.PRIVATE["organization.id"]}}))
        r = subprocess.run([sys.executable, str(ROOT / "tests/tools/trace_trial.py"), "--plain", "--program", STAND_IN,
                            "--record", str(self.tmp / "rec.json")], capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout.count("PASS")), (0, 4), r.stdout + r.stderr)
        self.assertNotIn("someone@", r.stdout)
        text = (self.tmp / "rec.json").read_text()
        self.assertIn("claude_code.llm_request", text)
        for word in ("planted", "someone", "1111"):
            self.assertNotIn(word, text)


# asked for by these names, outside a class; `debug` runs setUp, the test and the cleanups
def test_traces_out_what_cannot_be_read_is_counted():
    Off("what_cannot_be_read_is_counted").debug()


def test_traces_out_versions_are_kept_when_the_runner_dies():
    Versions("versions_are_kept_when_the_runner_dies").debug()


def test_traces_out_a_lost_job_keeps_the_model_that_did_the_work():
    Versions("a_lost_job_keeps_the_model_that_did_the_work").debug()


if __name__ == "__main__":
    unittest.main()
