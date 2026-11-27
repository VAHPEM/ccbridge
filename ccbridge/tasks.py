# -*- coding: utf-8 -*-
"""Tasks: one per request from Ve, each with its own dossier, so several Claude Code sessions can run
at once without their context mixing.

~/.ccbridge/tasks/<id>/
    task.json      repo, workdir (the checkout or a worktree), branch, beacon run, jobs, status
    task.lock      the flock every read-modify-write of task.json holds (`Task.update`)
    spec.md        Ve's request, his answers to the upfront questions, scope, done criteria (the
                   orchestrator writes it before the start; the worker gets it in its system prompt)
    checklist.md   the beacon checklist the run was created from
    decisions.md   append-only: every question / verification the orchestrator settled, and why
    progress.md    append-only: the orchestrator's notes at each check-in
"""
import os
import time
from pathlib import Path

from . import config, jobs

FINAL = ("done", "abandoned")


class Task:
    def __init__(self, path):
        self.dir = Path(path)
        self.id = self.dir.name

    def p(self, name):
        return self.dir / name

    @property
    def data(self):
        return jobs.read_json(self.p("task.json"), {}) or {}

    def update(self, _change=None, **fields):
        """Read, change, write task.json under its flock (`task.lock`), so two ccbridge processes never drop each
        other's fields. `_change(data)`: a change computed from the current data inside the lock."""
        with jobs.locked(self.p("task.lock")):
            d = self.data
            if _change:
                _change(d)
            d.update(fields, updated=jobs.now_iso())
            jobs.write_json(self.p("task.json"), d)
        return d

    def add_job(self, job):
        self.update(lambda d: d.update(jobs=list(d.get("jobs") or []) + [job.id]))

    @property
    def jobs(self):
        out = []
        for jid in self.data.get("jobs") or []:
            d = config.jobs_dir() / jid
            if (d / "meta.json").exists():
                out.append(jobs.Job(d))
        return out

    @property
    def last_job(self):
        js = self.jobs
        return js[-1] if js else None

    def status(self):
        """queued | running | needs_orchestrator | review | plan | done | abandoned | failed_to_start | lost (a race
        sibling that lost the race: stopped, out of the queue) | stopped (a race sibling that never started, after
        its race reopened)."""
        d = self.data
        st = d.get("status") or "new"
        if st in FINAL or st in ("queued", "failed_to_start", "lost"):
            return st
        if d.get("mode") == "plan":      # the orchestrator's own work: no Claude Code job
            return "plan"
        j = self.last_job
        if j is None:
            return st
        js = j.status()
        if js in jobs.ACTIVE:
            return "running"
        if js == "done":
            return "review"         # beacon: no open problems left -> check and finish
        return "needs_orchestrator"  # needs_human, ended, failed, stopped, lost

    def read(self, name, default=""):
        try:
            return self.p(name).read_text(encoding="utf-8")
        except OSError:
            return default

    def append(self, name, text):
        with open(self.p(name), "a", encoding="utf-8") as fh:
            fh.write(text.rstrip("\n") + "\n")

    def log_decision(self, op, target, text, why):
        self.append("decisions.md", f"\n## {jobs.now_iso()} · {op} {target}\n"
                                    f"{text.strip()}\n" + (f"Why: {why.strip()}\n" if why else ""))

    def ask_ve(self, question=None, clear=False):
        """task.json `needs_ve` = {"question", "since"} set (or removed with `clear`) under the task.json flock and
        logged in decisions.md; ValueError for a bad call. -> lines. The orchestrator's `ask_ve` guards it."""
        q = " ".join((question or "").split())
        if clear == bool(q):
            raise ValueError("give a question or --clear, not both" if clear else "give a question, or --clear")
        if q and self.status() in FINAL:
            raise ValueError(f"task {self.id} is {self.status()}: nothing waits for Ve's decision")
        old = {}

        def change(d):
            old["v"] = d.pop("needs_ve", None)
            if q:
                d["needs_ve"] = {"question": q, "since": jobs.now_iso()}
        self.update(change)
        was = old["v"].get("question") if isinstance(old["v"], dict) else None
        if clear and not was:
            return [f"task {self.id}: nothing waited for Ve"]
        self.log_decision("ask-ve", self.id, f"Ve decides: {q}" if q else f"cleared: {was}",
                          "a stop condition: only Ve decides" if q else "Ve decided, or the question no longer stands")
        return [(f"task {self.id} waits for Ve: {q}" + (f" (replaces: {was})" if was else "")) if q
                else f"task {self.id}: Ve's decision cleared ({was})"]

    def note(self, text):
        self.append("progress.md", f"\n## {jobs.now_iso()}\n{text.strip()}\n")


def new_id_base(title):
    return "t" + time.strftime("%m%d-%H%M%S") + "-" + jobs.slug(title, 24)


def new_task(title, task_id=None, **data):
    """`task_id`: exactly this id (a race sibling; FileExistsError when it is taken), else a fresh one."""
    root = config.tasks_dir()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    base = task_id or new_id_base(title)
    for i in range(1 if task_id else 100):
        d = root / (base if i == 0 else f"{base}-{i}")
        try:
            d.mkdir(mode=0o700)
        except FileExistsError:
            if task_id:
                raise
            continue
        t = Task(d)
        jobs.write_json(t.p("task.json"), dict(data, id=t.id, title=title, status="new", jobs=[],
                                               created=jobs.now_iso(), created_ts=time.time()))
        for name in ("decisions.md", "progress.md"):
            t.p(name).write_text(f"# {name[:-3]} — {title} ({t.id})\n", encoding="utf-8")
        return t
    raise RuntimeError("could not allocate a task directory")


def all_tasks():
    root = config.tasks_dir()
    if not root.is_dir():
        return []
    return sorted((Task(d) for d in root.iterdir() if (d / "task.json").exists()), key=lambda t: t.id)


def resolve(ref=None):
    ts = all_tasks()
    if not ts:
        raise LookupError("no tasks yet")
    if not ref or ref in ("last", "latest"):
        return ts[-1]
    for t in ts:
        if t.id == ref:
            return t
    for test in (lambda t: t.id.startswith(ref), lambda t: ref in t.id):
        hits = [t for t in ts if test(t)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise LookupError(f"{ref!r} matches {len(hits)} tasks: " + ", ".join(t.id for t in hits[-5:]))
    raise LookupError(f"no task matches {ref!r}")


def open_tasks_on(repo):
    """Unfinished Claude Code tasks whose repository is `repo` (any workdir). Plans are the orchestrator's
    own bookkeeping and never touch the checkout, so they do not count."""
    want = os.path.realpath(repo)
    return [t for t in all_tasks() if t.data.get("mode") != "plan" and t.status() not in FINAL
            and os.path.realpath(t.data.get("repo") or "") == want]
