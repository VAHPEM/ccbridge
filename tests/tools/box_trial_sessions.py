#!/usr/bin/env python3
"""Three small real sessions for the box (docs/design/STORE.md, section 3): a worker under beacon in the box, the same worker without it, and
a review, in the box, of the first one's work with a planted defect.

    tests/tools/box_trial_sessions.py [--model sonnet] [--keep]

It starts Claude Code, so a worker may not run it. Scratch folder, ccbridge home and repository as in `box_trial.py`, a Claude Code folder of
its own in it; your tasks, settings and login are not touched, no board server starts. The sessions read a copy of the login that holds the
access token alone, so nothing can renew it; while the first one works, that copy is replaced (a rename, as Claude Code does), and the
session has to go on. No token is printed. Exit 0: all as it should be."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import box_trial
from box_trial import ROOT, git

SESSION_S = 900
SPEC = """A throw-away trial. In your working directory:
1. Write the file `step1.txt` with the one word `begun`.
2. Run `sleep 30` in the foreground.
3. Write `greet.py` with a function `greet(name)` that returns `Hello, NAME!` (NAME: the argument), and `git.txt` with the output of
   `git status --short`.
4. Close P1 with beacon's tools (add_node, attach_evidence, propose_done). Nothing else: no commit, no subagent, no other file.
"""
CHECK = """import os, sys
sys.path.insert(0, os.getcwd())
sys.dont_write_bytecode = True
from greet import greet
open("where.txt", "w").write("outside" if os.path.exists(sys.argv[1]) else "in the box")
raise SystemExit(greet("box") != "Hello, box!" or "greet.py" not in open("git.txt").read())
"""
BUG = '''def total(numbers):
    """The sum of all numbers; 0 for none."""
    return sum(numbers[1:])
'''


class Sessions:
    def __init__(self, t, model):
        from ccbridge import box_login, config
        from trace_trial import Tee
        self.t, self.model, self.tee, self.n = t, model, Tee("", {}), 0
        self.claude = shutil.which("claude") or config.expand("~/.local/bin/claude")
        with open(os.path.join(box_login.claude_dir(), box_login.NAME), encoding="utf-8") as fh:
            self.login = box_login.access_only(fh.read())
        left = (box_login.ends(self.login) or 0) - time.time() if self.login else 0
        if left < 3600:
            raise SystemExit(f"box_trial_sessions: the login's access token ends in {max(0, left) / 60:.0f} min and a copy cannot renew it: come "
                             "back when Claude Code has renewed it. Nothing was started.")
        self.dir = t.top / "claude"
        self.dir.mkdir(mode=0o700)
        self.put_login()
        (self.dir / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding": True}))
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.dir)
        self.repo = t.top / "small"
        self.repo.mkdir()
        (self.repo / "check.py").write_text(CHECK)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "x")

    def put_login(self):
        """The trial's login, by a rename; each time another file with the same content."""
        self.n += 1
        tmp = self.dir / ".new"
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
            fh.write(self.login + " " * self.n)
        os.replace(tmp, self.dir / ".credentials.json")

    def run(self, box, title, spec, checklist, beside=None, **data):
        """One beacon job of one session, as `task new` starts it but without board and queue. -> (task, job, seconds)"""
        from ccbridge import config, jobs, orch_base, runner, tasks
        from ccbridge.contract import beacon_prompt
        self.t.set(box, metrics_otlp_url=self.tee.url, traces_otlp_url=self.tee.url)
        bhome, bpy = orch_base.beacon_paths(config.load())
        t = tasks.new_task(title, repo=str(self.repo), mode="beacon", worktree=True, **data)
        wd, run = self.t.H / "worktrees" / t.id, self.t.top / "runs" / t.id
        run.parent.mkdir(exist_ok=True)
        git(self.repo, "worktree", "add", "-q", "-b", t.id, str(wd))
        t.update(workdir=str(wd), beacon_run=str(run), branch=t.id, base_branch="main", base_commit=git(self.repo, "rev-parse", "HEAD").strip())
        t.p("spec.md").write_text(spec, encoding="utf-8")
        t.p("checklist.md").write_text(checklist, encoding="utf-8")
        job = jobs.new_job(title, "beacon", cwd=str(wd), beacon_home=bhome, beacon_python=bpy, beacon_run=str(run), permission_mode="auto",
                           model=self.model, session_id=None, task=t.id, repo=str(self.repo), claude=self.claude, max_turns=80,
                           allow_labhand=False, mast=None, chrome=False)
        t.add_job(job)
        job.p("append_prompt.txt").write_text(beacon_prompt(t.id, spec), encoding="utf-8")
        orch_base.run_steps(job, [orch_base.init_steps(bpy, str(run), str(t.p("checklist.md")), str(wd), title, "auto", ["budget_sessions=1", "budget_usd=2"]),
                                  orch_base.setup_step(bpy, str(wd), False)], runner.beacon_env(job.meta), str(wd))
        began = time.monotonic()
        with open(job.p("runner.log"), "ab") as log:
            p = subprocess.Popen([sys.executable, "-m", "ccbridge", "_runner", str(job.dir)], cwd=str(job.dir),
                                 env=dict(os.environ, PYTHONPATH=str(ROOT)), stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        if beside:
            threading.Thread(target=beside, args=(job, wd), daemon=True).start()
        try:
            p.wait(timeout=SESSION_S)
        except subprocess.TimeoutExpired:
            p.terminate()               # the runner passes it on: beacon ends its session
            p.wait(timeout=120)
        return t, jobs.Job(job.dir), time.monotonic() - began

    @staticmethod
    def ledger(t):
        from ccbridge import config, orch_base
        try:
            st = orch_base.ledger_state(config.load(), t)
            return {p["id"]: p["status"] for p in st["problems"]}
        except Exception as e:  # noqa: BLE001 - it is part of the result
            return f"{type(e).__name__}: {e}"[:200]


def why(job):
    r = job.result or {}
    return {k: r[k] for k in ("why", "error", "exit_code") if r.get(k)}


def workers(t, s):
    """The same task with the box and without. -> the task that ran in the box"""
    from ccbridge import box_login
    where = t.H / "config.json"
    checklist = f'# Trial\n- [ ] P1: greet.py and git.txt are there\n  verify: cd "${{BEACON_CANDIDATE:-$PWD}}" && python3 check.py {where}\n'
    swap = {}

    def replace(job, wd):
        """Between the session's first file and its later ones, the login it reads becomes another file."""
        copy, end = Path(box_login.memory()) / job.id / box_login.NAME, time.monotonic() + SESSION_S
        while not (wd / "step1.txt").exists() and time.monotonic() < end:
            time.sleep(0.2)
        try:
            old = copy.stat().st_ino
            time.sleep(3)
            s.put_login()
            while copy.stat().st_ino == old and time.monotonic() < end:
                time.sleep(0.2)
            swap["at"] = time.time()
        except OSError as e:
            swap["error"] = type(e).__name__

    got = {}
    for k in ("on", "off"):
        seen = len(s.tee.bodies)
        tk, job, took = s.run(k, f"trial {k}", SPEC, checklist, replace if k == "on" else None)
        time.sleep(2)
        wd, sent = Path(tk.data["workdir"]), b" ".join(s.tee.bodies[seen:])
        text = {n: (wd / n).read_text().strip() if (wd / n).exists() else None for n in ("step1.txt", "where.txt")}
        got[k] = (tk, {"job": job.meta.get("status"), **why(job), "ledger": s.ledger(tk), "sessions": (job.result or {}).get("sessions"),
                       "step1.txt": text["step1.txt"], "greet.py": (wd / "greet.py").exists(), "metrics": b"resourceMetrics" in sent,
                       "traces": b"resourceSpans" in sent, "verify ran": text["where.txt"]}, took)
        print(f"worker, box={k}: ended after {took:.0f} s, job {job.id}", flush=True)
    impl, on, off = got["on"][0], got["on"][1], got["off"][1]
    f = Path(impl.data["workdir"]) / "greet.py"
    after = f.stat().st_mtime - swap["at"] if f.exists() and "at" in swap else -1
    print(f"the login's copy was replaced while the session worked; {after:.0f} s later it wrote greet.py" if after > 0 else
          f"NOT shown: the session going on after its login was replaced ({swap or 'it was never replaced'})", flush=True)
    t.bad += [] if after > 0 else ["the login's replacement"]
    same = {k: v for k, v in on.items() if k != "verify ran"} == {k: v for k, v in off.items() if k != "verify ran"}
    t.say("a worker under beacon", got["off"][1:], got["on"][1:],
          same and on["job"] == "done" and on["ledger"] == {"P1": "done"} and on["metrics"] and on["traces"] and (on["verify ran"], off["verify ran"]) == ("in the box", "outside"))
    return impl


def review(t, s, impl):
    """Wired as `review new` does: its text, its snapshot, its checklist."""
    from ccbridge import orch_review, review_check, review_snap
    wd = Path(impl.data["workdir"])
    (wd / "sums.py").write_text(BUG)
    impl.p("spec.md").write_text(SPEC + "\n`sums.py`: `total(numbers)` returns the sum of all numbers, 0 for none.\n")
    rid = impl.id + "-review"
    spec = orch_review.review_spec(impl, focus="`sums.py` only; one finding is enough, keep it short.",
                                   spec=impl.p("reviews") / rid / "pre" / "spec.md")
    review_snap.take(impl, rid, spec)
    rev, job, took = s.run("on", rid, spec, orch_review.review_checklist(), task_id=rid, review_of=impl.id)
    tree = Path(rev.data["workdir"])
    found, wrong = review_check.check(str(tree / "review"))
    print(f"review, box=on: {took:.0f} s, job {job.id}: {job.meta.get('status')} {why(job)}, ledger {s.ledger(rev)}, "
          f"{len(found)} finding(s) at {[f.get('where') for f in found]}, contract {wrong or 'kept'}", flush=True)
    hit = [f for f in found if "sums.py" in str(f.get("where"))]
    if job.meta.get("status") != "done" or wrong or not hit:
        t.bad.append("the review")
    for f in [] if wrong else hit[:1]:
        t.both("the review's own demo", lambda: orch_review.run_demo(str(tree / "review" / f["demo"]), str(wd))[0])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--keep", action="store_true", help="leave the scratch folder there (without the login)")
    a = ap.parse_args()

    def work(t):
        try:
            s = Sessions(t, a.model)
            review(t, s, workers(t, s))
        finally:
            for p in (t.top / "claude").glob(".credentials.json"):
                p.unlink()
    return box_trial.scratch(work, a.keep)


if __name__ == "__main__":
    raise SystemExit(main())
