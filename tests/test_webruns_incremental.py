# -*- coding: utf-8 -*-
"""runs.json built incrementally (`webcache`, `webparts`, `websums`): after any change on disk, any clock jump and any
process end it equals a build with nothing kept, at the same `now`; with nothing changed it opens no run or task file.
Hermetic: a temporary home, runs root and Claude Code folder."""
import contextlib
import copy
import json
import os
import random
import shutil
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
from term_helpers import rewrite  # noqa: E402
from ccbridge import termalias, termctx, webcache, webparts, webread, webruns, websums, webterm, webusage  # noqa: E402

KEPT = ((webread, "_cache"), (webparts, "_boards"), (webcache, "_lists"), (webusage, "_cache"), (webusage, "_panes"),
        (webusage, "_series"), (webusage, "_sums"), (webusage, "_names"), (termctx, "_kinds"), (termctx, "_elsewhere"),
        (termalias, "_log_cache"), (termalias, "_starts"))
DAY = 86400.0


@contextlib.contextmanager
def nothing_kept():
    """Every cache a build uses is empty inside, and as before afterwards."""
    with contextlib.ExitStack() as st:
        for mod, name in KEPT:
            st.enter_context(mock.patch.object(mod, name, {}))
        st.enter_context(mock.patch.object(webusage, "_lists", []))
        st.enter_context(mock.patch.object(webusage, "_dirs", set()))
        yield


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + "+0000"


def text(doc):
    return json.dumps(doc, indent=1)


def local(hour, minute=0):
    """That local time on a fixed day. Past, so that what the product holds against the real clock stays old."""
    return time.mktime((2026, 6, 15, hour, minute, 0, 0, 0, -1))


class World:
    """A ccbridge home with runs, jobs, graphs, session files and interactive transcripts, and random changes to it."""

    def __init__(self, tmp, seed):
        self.r = random.Random(seed)
        self.tmp = Path(os.path.realpath(tmp))
        self.home, self.runs, self.claude, self.work = (self.tmp / n for n in ("home", "runs", "claude", "w"))
        for d in (self.home / "tasks", self.home / "jobs", self.home / "term", self.runs, self.claude, self.work):
            d.mkdir(parents=True)
        self.now, self.n, self.procs, self.moved = local(12), 0, [], 0    # noon: an hour's step stays in the day
        self.repos = [self.repo(f"repo{i}") for i in range(4)]
        self.tids, self.msgs, self.cfg = [], [], {"usage_min_tokens": 10, "usage_burn_min": 10}
        self.config()

    def repo(self, name):
        (self.work / name).mkdir()
        old = self.now - 60 * DAY                     # sets the birth time, too: runs of the last days are this repo's
        os.utime(self.work / name, (old, old))
        return str(self.work / name)

    def config(self, **kw):
        self.cfg.update(kw)
        (self.home / "config.json").write_text(json.dumps(self.cfg))

    def next(self):
        self.n += 1
        return self.n

    # --- files -----------------------------------------------------------------------------------
    def put(self, path, doc):
        path.parent.mkdir(parents=True, exist_ok=True)
        if self.r.random() < 0.5:                     # atomically, as ccbridge does
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(doc))
            os.replace(tmp, path)
        else:                                         # in place: the folder's mtime stays
            rewrite(path, json.dumps(doc))

    def edit(self, path, **kw):
        self.put(path, dict(json.loads(path.read_text()), **kw))

    def line(self, mid=None, ago=None):
        mid = mid or f"m{self.next()}"
        self.msgs.append(mid)
        ago = self.r.choice((5, 3000, 3700, 80000, 90000, 3 * DAY, 8 * DAY, 20 * DAY)) if ago is None else ago
        e = {"type": "assistant", "message": {"id": mid, "usage": {
            "input_tokens": self.r.randrange(90), "cache_read_input_tokens": self.r.randrange(900),
            "cache_creation_input_tokens": self.r.randrange(90), "output_tokens": self.r.randrange(9)}}}
        if self.r.random() < 0.9:
            e["timestamp"] = iso(self.now - ago).replace("+0000", "Z")
        return e

    def result(self):
        return {"type": "result", "total_cost_usd": self.r.random() * 3, "usage": {
            "input_tokens": self.r.randrange(9000), "cache_read_input_tokens": self.r.randrange(9000)}}

    def append(self, path, *rows, end="\n"):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as f:
            f.write("\n".join(json.dumps(x) for x in rows) + end)

    def sessions(self, tid):
        return sorted((self.runs / tid / "sessions").glob("*.jsonl"))

    def session(self, tid):
        t = time.localtime(self.now - self.r.random() * 9 * DAY)
        self.append(self.runs / tid / "sessions" / f"{time.strftime('%Y%m%d-%H%M%S', t)}-{self.next()}.jsonl",
                    *[self.line() for _ in range(self.r.randrange(1, 4))], *[self.result()] * self.r.randrange(2))

    def job(self, tid, status="done", pid=None):
        jid = f"j{self.next()}"
        m = {"status": status, "task": tid, "created_ts": self.now - 500, "started_ts": self.now - 400}
        if status not in ("starting", "running"):
            m["ended_ts"] = self.now - 300
        self.put(self.home / "jobs" / jid / "meta.json", dict(m, holds=self.r.choice(([], ["vm"]))))
        if pid:
            (self.home / "jobs" / jid / "runner.pid").write_text(f"{pid}\n")
        return jid

    def graph(self, tid):
        st = ("done", "todo", "pending_verification", "proposed", "inconclusive", "abandoned")
        self.put(self.runs / tid / "graph.json", {
            "nodes": [{"id": f"P{i}", "kind": "problem", "status": self.r.choice(st), "title": f"p{i}"}
                      for i in range(self.r.randrange(4))],
            "questions": [{"id": i, "node": "P1", "question": "why"} for i in range(self.r.randrange(3))]})

    def folder(self, repo):
        return self.claude / "projects" / "".join(c if c.isalnum() else "-" for c in repo)

    def transcripts(self):
        return sorted(self.claude.glob("projects/*/*.jsonl"))

    # --- changes: each returns what it did ---------------------------------------------------------
    def new_run(self):
        tid = f"t{self.next()}"
        c = self.now - self.r.random() * 20 * DAY
        st = self.r.choice(("done", "done", "abandoned", "started", "new", "queued", "held", "failed_to_start"))
        d = {"id": tid, "title": f"run {tid}", "status": st, "created_ts": c, "updated": iso(c + 60),
             "jobs": [self.job(tid)] if self.r.random() < 0.7 else [], "repo": self.r.choice(self.repos),
             "beacon_run": str(self.runs / tid), "holds": self.r.choice(([], ["vm"])), "queued_ts": c}
        if st in ("done", "abandoned") and self.r.random() < 0.8:
            d["finished"] = iso(c + 4000)
        if self.r.random() < 0.15:
            d.update(mode="plan", links={"P1": self.r.choice(self.tids or ["x"])})
        self.put(self.home / "tasks" / tid / "task.json", d)
        self.tids.append(tid)
        for _ in range(self.r.randrange(3)):
            self.session(tid)
        self.graph(tid)
        return tid

    def delete_run(self):
        tid = self.tids.pop(self.r.randrange(len(self.tids)))
        shutil.rmtree(self.home / "tasks" / tid)
        if self.r.random() < 0.7:
            shutil.rmtree(self.runs / tid)
        return tid

    def delete_job(self):
        jobs = sorted((self.home / "jobs").iterdir())
        if jobs:
            shutil.rmtree(self.r.choice(jobs))

    def task(self, *status):
        ts = [t for t in self.tids if not status or json.loads((self.home / "tasks" / t / "task.json").read_text())["status"] in status]
        return self.r.choice(ts) if ts else self.new_run()

    def rewrite_task(self):
        tid = self.task()
        p = self.home / "tasks" / tid / "task.json"
        self.edit(p, **self.r.choice((
            {"title": f"Title {self.next()}"}, {"status": self.r.choice(("done", "started", "queued", "abandoned"))},
            {"updated": iso(self.now)}, {"plan": self.r.choice(self.tids)}, {"repo": self.r.choice(self.repos)},
            {"needs_ve": {"question": "which?"}}, {"worktree": True}, {"finished": iso(self.now - 5)}, {"repo": "a\0b"},
            {"jobs": 5}, {"created_ts": "nan"})))
        return tid

    def same_size_rewrite(self):
        p = self.home / "tasks" / self.task() / "task.json"
        d = json.loads(p.read_text())
        rewrite(p, json.dumps(dict(d, title=str(d.get("title"))[::-1])))

    def rewrite_graph(self):
        self.graph(self.task())

    def half_written(self):
        p = self.r.choice((self.home / "tasks" / self.task() / "task.json", self.runs / self.task() / "graph.json"))
        if not p.exists():
            return None
        raw = p.read_text()
        p.write_text(raw[:len(raw) // 2])
        self.check("half written " + p.name)
        p.write_text(raw)
        return p.name

    def done_session_grows(self):
        tid = self.task("done", "abandoned")
        if not self.sessions(tid):
            self.session(tid)
        self.append(self.r.choice(self.sessions(tid)), *self.r.choice(([self.line()], [self.result()],
                    [self.line(self.r.choice(self.msgs))])))
        return tid

    def session_rewritten_in_place(self):
        """The same file (inode) gets another, longer text: not an append."""
        tid = self.task()
        if not self.sessions(tid):
            self.session(tid)
        p = self.r.choice(self.sessions(tid))
        size, rows = p.stat().st_size, [self.line()]
        while sum(len(json.dumps(x)) for x in rows) <= size:
            rows.append(self.line())
        p.write_text("".join(json.dumps(x) + "\n" for x in rows))
        return tid

    def session_files(self):
        tid = self.task()
        if self.sessions(tid) and self.r.random() < 0.5:
            self.r.choice(self.sessions(tid)).unlink()
        else:
            self.session(tid)
        return tid

    def job_runs_then_dies(self):
        tid = self.task("started", "new")
        p = subprocess.Popen(["/bin/sleep", "600"])
        self.procs.append(p)
        jid = self.job(tid, self.r.choice(("running", "starting")), p.pid)
        self.edit(self.home / "tasks" / tid / "task.json", jobs=[jid], status="started")
        self.session(tid)
        running = self.check("job runs")["slots"]["running"]
        p.kill()
        p.wait()                                            # nothing on disk changed
        assert self.check("job died")["slots"]["running"] == running - 1
        if self.r.random() < 0.5:
            self.put(self.home / "jobs" / jid / "result.json", {"why": "killed"})
            self.edit(self.home / "jobs" / jid / "meta.json", status="failed", ended_ts=self.now)
        return jid

    def closed_run_with_a_lost_job(self):
        """The runner died without recording an end and the run was closed; its files may still grow or go."""
        tid = self.task("done", "abandoned")
        if self.r.random() < 0.5:
            self.session(tid)
        p = subprocess.Popen(["/usr/bin/true"])
        p.wait()
        jid = self.job(tid, "running", p.pid)
        if self.r.random() < 0.7:
            self.append(self.home / "jobs" / jid / "runner.log", {})
        self.edit(self.home / "tasks" / tid / "task.json", jobs=[jid])
        return tid

    def time_passes(self):
        step = self.r.choice((1.5, 61, 3601, 5 * 3600.0, DAY, 7 * DAY, 15 * DAY, -30, -2 * DAY))
        self.now += step
        return step

    def rename(self):
        i = self.r.randrange(len(self.repos))
        old, new = self.repos[i], str(self.work / f"named-{self.next()}")
        os.rename(old, new)
        self.repos[i] = new
        was = sum(r["repo"] == old for r in self.check("before the rename")["runs"])
        assert termalias.record(old, new, ts=self.now) is None
        self.moved += min(was, sum(r["repo"] == new for r in self.check("renamed")["runs"]))
        return f"{old} -> {new}"

    def settings(self):
        kw = self.r.choice(({"max_parallel": self.r.randrange(1, 9)}, {"usage_burn_hours": self.r.choice((1, 5, 24))}))
        self.config(**kw)
        return kw

    def interactive(self):
        """An interactive conversation begins, grows (its own ids, or ones another file has), gets a subagent, ends."""
        files, what = self.transcripts(), self.r.random()
        if not files or what < 0.3:
            f = self.folder(self.r.choice(self.repos)) / f"{self.next() * 7919 % 1000:04d}.jsonl"
            self.append(f, {"type": "user", "entrypoint": self.r.choice(("cli", "cli", "sdk-cli"))}, self.line())
        elif what < 0.4:
            self.r.choice(files).unlink()
        else:
            f = self.r.choice(files)
            f = f.with_suffix("") / "subagents" / "agent-1.jsonl" if what > 0.8 else f
            self.append(f, self.line(self.r.choice((None, self.r.choice(self.msgs)))))

    CHANGES = (new_run, delete_run, delete_job, rewrite_task, rewrite_task, same_size_rewrite, rewrite_graph,
               half_written, done_session_grows, done_session_grows, session_files, job_runs_then_dies,
               closed_run_with_a_lost_job, session_rewritten_in_place, time_passes,
               time_passes, rename, settings, interactive, interactive, interactive)

    # --- the comparison ------------------------------------------------------------------------------
    def check(self, what):
        kept = webruns.runs_doc(self.runs, now=self.now)
        repos = webterm.repos(str(self.runs))
        with nothing_kept():
            fresh = webruns.runs_doc(self.runs, now=self.now)
            fresh_repos = webterm.repos(str(self.runs))
        if text(kept) != text(fresh):
            a, b = text(kept).split("\n"), text(fresh).split("\n")
            at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
            raise AssertionError(f"{what}: kept {a[at - 3:at + 2]} != fresh {b[at - 3:at + 2]}")
        assert repos == fresh_repos, (what, repos, fresh_repos)
        order = [os.path.basename(r["path"]) for r in repos]                    # the list is the board's, in its order
        board = [r["project"] for r in kept["repos"] if os.path.isdir(r["repo"])]
        assert [n for n in order if n in board] == board, (what, order, board)
        return kept


class Base(unittest.TestCase):
    def world(self, seed=0):
        tmp = tempfile.mkdtemp(prefix="ccbridge-incr-")
        self.addCleanup(shutil.rmtree, tmp, True)
        w = World(tmp, seed)
        env = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(w.home), "CLAUDE_CONFIG_DIR": str(w.claude),
                                           "HOME": str(w.tmp)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(lambda: [(p.kill(), p.wait()) for p in w.procs])
        return w


class TestSameAsFresh(Base):
    def test_incremental_equals_fresh_after_random_changes(self):
        for seed in (1, 2, 3, 4):
            w = self.world(seed)
            log = []
            for _ in range(12):
                w.new_run()
            w.check("start")
            steps = list(World.CHANGES * 5)                           # every kind, in a random order
            w.r.shuffle(steps)
            for step in steps:
                try:
                    log.append(f"{step.__name__}: {step(w)}")
                    w.check(step.__name__)
                except AssertionError as e:
                    self.fail(f"seed {seed}: {e}\nlast changes: {log[-4:]}")
            self.assertGreater(w.moved, 0, seed)                  # a rename took runs along

    def test_incremental_each_kind_of_change_shows_at_once(self):
        w = self.world()
        tid = w.new_run()
        p = w.home / "tasks" / tid / "task.json"
        w.edit(p, status="done", finished=iso(w.now - 50), repo=w.repos[0], mode=None, jobs=[], title="abc",
               created_ts=w.now - 900)
        def run():
            return next(r for r in w.check("step")["runs"] if r["id"] == tid)
        before = run()
        rewrite(p, p.read_text().replace("abc", "cba"))                       # in place, the same size
        self.assertEqual(run()["title"], "cba")
        w.append(w.runs / tid / "sessions" / "s.jsonl", w.line(), w.result())
        grown = run()["tokens"]
        self.assertGreater(grown["total"], before["tokens"]["total"])
        w.append(w.runs / tid / "sessions" / "s.jsonl", {"type": "result", "usage": {"input_tokens": 10 ** 6}})
        self.assertGreater(run()["tokens"]["total"], grown["total"])          # a done run whose session grows
        w.config(max_parallel=7)
        self.assertEqual(w.check("config")["slots"]["max"], 7)
        w.now += 1
        new = str(w.work / "other")
        os.rename(w.repos[0], new)
        termalias.record(w.repos[0], new, ts=w.now)
        self.assertEqual((run()["project"], run()["repo"]), ("other", new))
        shutil.rmtree(p.parent)
        self.assertNotIn(tid, [r["id"] for r in w.check("deleted")["runs"]])

    def test_incremental_lost_job_of_a_closed_run_ends_at_its_last_activity(self):
        w = self.world()
        tid = w.new_run()
        shutil.rmtree(w.runs / tid / "sessions", ignore_errors=True)
        p = subprocess.Popen(["/bin/sleep", "600"])
        w.procs.append(p)
        jid = w.job(tid, "running", p.pid)                                    # started 400 s ago
        w.edit(w.home / "tasks" / tid / "task.json", status="done", finished=iso(w.now - 50), mode=None, jobs=[jid],
               created_ts=w.now - 900)

        def job():
            return next(r for r in w.check("step")["runs"] if r["id"] == tid)["job"]
        w.now = float(int(w.now))
        self.assertEqual((job()["state"], job()["elapsed_s"] % 60), ("running", 0))      # live: whole minutes
        p.kill()
        p.wait()
        start = json.loads((w.home / "jobs" / jid / "meta.json").read_text())["started_ts"]
        self.assertEqual(job()["state"], "lost")
        self.assertAlmostEqual(job()["elapsed_s"], 350, delta=2)              # wrote nothing: the run's finish
        log, s = w.home / "jobs" / jid / "stderr.log", w.runs / tid / "sessions" / "s.jsonl"
        log.write_text("x")
        os.utime(log, (start + 100.5,) * 2)
        self.assertEqual(job()["elapsed_s"], 100)
        s.parent.mkdir(exist_ok=True)
        s.write_text("{}\n")
        os.utime(s, (start + 200.5,) * 2)
        self.assertEqual(job()["elapsed_s"], 200)
        before = text(w.check("then"))
        for step in (1, 60, 3600):
            w.now += step
            self.assertEqual(text(w.check("later")), before, step)            # nothing changed: the same document
        w.edit(w.home / "tasks" / tid / "task.json", status="started")        # open again: as ever, until now
        self.assertGreater(job()["elapsed_s"], 3600)

    def test_incremental_lost_job_when_the_machine_is_close_to_midnight(self):
        """Activity is counted per local day: +3600 s from 23:30 rightly moves a run a day back (12:00 does not), so
        the world's clock is a fixed noon, never the machine's, which reads 23:30 here."""
        with mock.patch("time.time", return_value=local(23, 30)):
            self.test_incremental_lost_job_of_a_closed_run_ends_at_its_last_activity()

    def test_incremental_document_is_the_callers(self):
        """Changing a returned document never changes the next one: nothing kept is handed out."""
        w = self.world(5)
        for _ in range(15):
            w.new_run()
        w.interactive()
        first = webruns.runs_doc(w.runs, now=w.now)
        want = copy.deepcopy(first)

        def spoil(v):
            for x in v.values() if isinstance(v, dict) else v if isinstance(v, list) else ():
                spoil(x)
            if isinstance(v, (dict, list)):
                v.clear()
        spoil(first)
        self.assertEqual(webruns.runs_doc(w.runs, now=w.now), want)

    def test_incremental_forgets_deleted_runs(self):
        w = self.world(6)
        for _ in range(10):
            w.new_run()
        w.session(w.tids[0])
        w.check("start")
        for d in (w.home / "tasks", w.home / "jobs", w.runs):
            shutil.rmtree(d)
            d.mkdir()
        self.assertEqual(w.check("gone")["runs"], [])
        here = str(w.tmp)
        left = [k for c in (webread._cache, webusage._cache, webcache._lists) for k in c if k.startswith(here)]
        left += [k for c in (webusage._sums, webusage._names) for k in c if k[0].startswith(here) and "repo" not in k]
        self.assertEqual([k for k in left if "/claude/" not in str(k)], [])
        board = webparts.board_of(str(w.runs))
        self.assertEqual((board.tasks._kept, board.counts._kept), ({}, {}))

    def test_incremental_forgets_deleted_conversations(self):
        w = self.world(8)
        w.new_run()
        here = str(w.claude)
        for i in range(5):
            f = w.folder(w.repos[0]) / f"c{i}.jsonl"
            w.append(f, {"type": "user", "entrypoint": "cli"}, w.line())
            w.append(f.with_suffix("") / "subagents" / "agent-1.jsonl", w.line())

        def kept(part):
            return [k for c in (webusage._panes, webcache._lists, webusage._dirs) for k in c
                    if k.startswith(here) and part in k]
        w.edit(w.home / "tasks" / w.tids[0] / "task.json", repo=w.repos[0], mode=None)
        w.check("start")
        self.assertEqual(len(kept("/subagents")), 15)                         # a file, its listing, its folder
        last = str(f.with_suffix(""))                    # whole: a bare "c4" may be in the temporary folder's random name
        self.assertEqual(len(kept(last)), 4)                                  # those and its transcript
        shutil.rmtree(last)
        f.unlink()
        w.check("one gone")
        self.assertEqual((len(kept("/subagents")), kept(last)), (12, []))     # the others stay warm
        shutil.rmtree(w.home / "tasks" / w.tids[0])
        w.check("its repo is not on the board any more")
        self.assertEqual(kept(""), [])

    def test_incremental_closed_run_without_dates_has_a_duration(self):
        w = self.world()
        tid = w.new_run()
        w.now = float(int(w.now))
        p = w.home / "tasks" / tid / "task.json"
        d = {k: v for k, v in json.loads(p.read_text()).items() if k not in ("finished", "updated", "created")}
        for dates in ({}, {"updated": "yesterday"}):
            w.put(p, dict(d, status="done", mode=None, jobs=[], created_ts=w.now - 605, **dates))
            run = next(r for r in w.check("no dates")["runs"] if r["id"] == tid)
            self.assertEqual((run["duration_s"], run["finished"]), (605, None))

    def test_incremental_concurrent_builds_agree(self):
        w = self.world(7)
        for _ in range(20):
            w.new_run()
        want, got, errors = text(webruns.runs_doc(w.runs, now=w.now)), [], []

        def build():
            try:
                for _ in range(5):
                    got.append(text(webruns.runs_doc(w.runs, now=w.now)))
                    webterm.repos(str(w.runs))
            except Exception as e:  # noqa: BLE001 - reported below
                errors.append(e)
        with nothing_kept():
            ts = [threading.Thread(target=build) for _ in range(4)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(errors, [])
        self.assertEqual((len(got), set(got)), (20, {want}))


class TestWarmBuild(Base):
    def test_warm_build_opens_no_run_or_task_file(self):
        w = self.world(8)
        for _ in range(120):
            w.new_run()
        p = subprocess.Popen(["/bin/sleep", "600"])
        w.procs.append(p)
        live = w.task("started", "new")
        w.edit(w.home / "tasks" / live / "task.json", jobs=[w.job(live, "running", p.pid)], status="started")
        for _ in range(8):
            w.interactive()
        first = webruns.runs_doc(w.runs, now=w.now)
        self.assertGreaterEqual(len(first["runs"]), 100)
        self.assertGreaterEqual(first["slots"]["running"], 1)
        real, opened = open, []

        def counting(f, *a, **k):
            opened.append(str(f))
            return real(f, *a, **k)
        with mock.patch("builtins.open", counting), mock.patch("os.open", side_effect=AssertionError("os.open")):
            again = webruns.runs_doc(w.runs, now=w.now)
            webruns.repo_paths(str(w.runs))
        self.assertEqual(again, first)
        under = tuple(str(d) + os.sep for d in (w.home / "tasks", w.home / "jobs", w.runs, w.claude))
        self.assertEqual([f for f in opened if f.startswith(under)], [])

    def test_warm_build_reads_only_what_changed(self):
        w = self.world(9)
        for _ in range(30):
            w.new_run()
        webruns.runs_doc(w.runs, now=w.now)
        tid = w.task("done")
        w.session(tid)
        f = w.sessions(tid)[0]
        webruns.runs_doc(w.runs, now=w.now)
        w.append(f, w.line())
        real, opened, made = open, [], []

        def counting(p, *a, **k):
            opened.append(str(p))
            return real(p, *a, **k)
        record, run = webparts._record, websums.Run
        with mock.patch("builtins.open", counting), \
                mock.patch.object(webparts, "_record", lambda *a: made.append(a[1]) or record(*a)), \
                mock.patch.object(websums, "Run", lambda *a: made.append("sums") or run(*a)):
            webruns.runs_doc(w.runs, now=w.now)
        self.assertEqual([p for p in opened if p.startswith((str(w.runs), str(w.home / "tasks"), str(w.home / "jobs")))],
                         [str(f)])
        self.assertEqual(made, ["sums"])                          # that run's sums, no task's part


class TestPieces(unittest.TestCase):
    def test_flight_gives_only_builds_begun_after_the_request(self):
        fl, gate, begun, n = webcache.Flight(), threading.Event(), threading.Event(), []

        def slow():
            n.append(len(n) + 1)
            mine = n[-1]
            begun.set()
            gate.wait(10)
            return mine
        got = {}
        a = threading.Thread(target=lambda: got.update(a=fl.get(slow)))
        a.start()
        self.assertTrue(begun.wait(10))
        late = [threading.Thread(target=lambda i=i: got.update({i: fl.get(slow)})) for i in range(5)]
        arrived, real = threading.Semaphore(0), fl._build        # every late request has its number before the first ends

        class Seen:
            def __enter__(self):
                arrived.release()
                real.acquire()

            def __exit__(self, *a):
                real.release()
        fl._build = Seen()
        [t.start() for t in late]
        for _ in late:
            self.assertTrue(arrived.acquire(timeout=10))
        gate.set()
        [t.join() for t in (a, *late)]
        self.assertEqual(got, {"a": 1, **dict.fromkeys(range(5), 2)})         # one more build for all five
        self.assertEqual(fl.get(slow), 3)

        def boom():
            raise ValueError("x")
        with self.assertRaises(ValueError):
            fl.get(boom)
        self.assertEqual(fl.get(slow), 4)

    def test_parts_compare_by_identity_not_equality(self):
        p, made = webcache.Parts(), []

        def get(v):
            return p.get("a", (v,), lambda: made.append(v) or v)
        one = {"x": 1}
        get(one), p.end(), get(one), p.end()
        self.assertEqual(len(made), 1)
        self.assertIs(get({"x": True})["x"], True)                # == {"x": 1}, another JSON document
        self.assertEqual((p.end(), p.end()), ([], ["a"]))

    def test_spans_hold_for_the_whole_interval_they_name(self):
        r = random.Random(1)
        for _ in range(60):
            s = webusage._Series([((r.randrange(99),) * 4, r.uniform(0, 30 * DAY)) for _ in range(6)])
            now, hours = r.uniform(0, 45 * DAY), r.choice((1, 5.0, 24))
            adds, lo, hi = websums.spans(s, now, hours)
            for _ in range(20):
                t = r.uniform(max(lo, now - 9 * DAY), min(hi, now + 9 * DAY))
                if lo <= t < hi:
                    self.assertEqual(websums.spans(s, t, hours)[0], adds)


if __name__ == "__main__":
    unittest.main()
