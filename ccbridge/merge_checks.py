# -*- coding: utf-8 -*-
"""The two runs around a merge by rule. Both take minutes: never call them inside a lock (start lock, a task's, the queue's,
`step.lock`), they take none.

`run_again(cfg, t)`: before queueing, the check command of every done problem once more on exactly this tree, the way beacon
ran it (its folder, its environment, its candidate, the run's time limit). -> the entry's `rule` part, or why not.
`whose_red(cfg, t, ids)`: do the tests that were red in the queue, run alone, fail with this task and pass on main?"""
import os
import shlex
import shutil
import time

from . import config, handoff_wrap, jobs, ledgerio, merge_own, merge_rule, mergeq, mergeq_clones, mergeq_patch, mergetry, orch_problems, review_need, suite_scope
from .orch_base import ledger_state, refuse_inside_worker

FAILED = "its checks could not run again"      # no answer: `next_merge` tries it again
WHOLE = 1800            # s for all runs of `whose_red` together


def _command(t, p):
    """The problem's own check (never the coach's wrapper), with the candidate beacon gave it."""
    cmd = p["verify_cmd"]
    if handoff_wrap.is_wrapped(cmd):
        cmd = (t.data.get("handoff_verify") or {})[p["id"]]
    return f"BEACON_CANDIDATE={shlex.quote(str(p.get('candidate') or ''))}; export BEACON_CANDIDATE\n{cmd}"


def run_again(cfg, t):
    """-> (`rule` for `orch_merge.enqueue`, "") or (None, why the task waits for its orchestrator)."""
    refuse_inside_worker()
    try:
        since, last = time.time(), merge_rule.last_review(t, review_need.reviews_of(t.id))
        if last is None:
            return None, "no independent review of it is closed"
        before = merge_own.look(cfg, t)
        wd, limit = orch_problems._check_where(cfg, t)
        if os.path.realpath(wd) != os.path.realpath(t.data["workdir"]):
            return None, "its checks run in another folder than its work"
        env = orch_problems.check_env(cfg, t)
        for p in ledger_state(cfg, t)["problems"]:
            if p["status"] != "done" or not p.get("verify_cmd"):
                continue
            r = ledgerio.run_check(_command(t, p), wd, limit, env=env)
            if r["timed_out"]:
                return None, f"the check of {p['id']} did not end within {limit:g} s when it ran again"
            if r["exit"] != 0:
                said = r["tail"].splitlines()[-1:] or ["no output"]
                return None, f"the check of {p['id']} fails when it runs again (exit {r['exit']}: {merge_rule._line(said[0])})"
        after = merge_own.look(cfg, t)
        if (after.tree, after.base) != (before.tree, before.base):
            return None, "its work changed while its checks ran again"
        return merge_rule.rule_of(after, last.id, since), ""
    except (Exception, SystemExit) as e:  # noqa: BLE001 - not known is never yes
        return None, f"{FAILED} ({type(e).__name__}: {merge_rule._line(e)})"


# --- whose red is it --------------------------------------------------------------------------------------------------------------
class _Alone:
    """What `mergeq_patch._failing_on` needs of a run, in a scratch folder of its own (the runner may use the queue's)."""

    def __init__(self, cfg, repo, top, seconds):
        self.cfg, self.repo, self.top, self.wt = cfg, repo, top, top / "wt"
        self.n, self.out, self.end = 0, None, time.monotonic() + seconds

    def show(self, _base, _merged, kind=""):
        self.out = self.top / f"run-{self.n}{kind}.out"

    def left(self):
        s = self.end - time.monotonic()
        if s <= 0:
            raise TimeoutError("the time limit is over")
        return s


def _scratch(t):
    """A new folder beside the check lint's; those of dead processes for the same task go."""
    root = config.home() / "vlint"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    for old in root.glob(f"red-{t.id}-*"):
        pid = old.name.rsplit("-", 1)[-1]
        if pid.isdigit() and not jobs.pid_alive(int(pid)):
            _drop(t.data["repo"], old)
    top = root / f"red-{t.id}-{os.getpid()}"
    top.mkdir(mode=0o700)           # there already: this process asks twice at once, refused
    return top


def _drop(repo, top):
    suite_scope.end_left(top / "wt")        # of a check that was killed: its record goes with the folder
    mergeq_patch.drop_worktree(repo, top / "wt")
    shutil.rmtree(str(top), ignore_errors=True)


def whose_red(cfg, t, ids, seconds=WHOLE):
    """-> ("yes" | "no" | "not clear", one sentence). yes: at least one of the tests `ids`, run without the rest of the suite,
    fails on main + this task and none of those fails on main alone (a test main does not have cannot fail there). no: they
    pass alone with the task, or main is red by itself. Anything else, a time limit too, is not clear."""
    refuse_inside_worker()
    ids = mergeq_patch.sample(list(dict.fromkeys(ids or ())))
    if not ids:
        return "not clear", "no failing test is named"
    top = None
    try:
        d = t.data
        repo, main = d["repo"], d["base_branch"]
        if not mergeq.suite_command(cfg, repo):
            return "not clear", "its repository has no suite command"
        top = _scratch(t)
        run = _Alone(cfg, repo, top, seconds)
        base = mergeq_clones.main_of(repo, main)
        entry = {"task": t.id, "head": mergetry.commit_of(d["workdir"], d, cfg), "msg": f"try {t.id}"}
        bad = mergeq_patch._failing_on(run, base, [entry], ids)[0]
        if bad is None:
            return "not clear", f"with the task on {main} the tests gave no clear answer"
        if not bad:
            return "no", "the tests pass when they run alone with the task"
        red = mergeq_patch._failing_on(run, base, [], bad)[0]
        if red is None:
            return "not clear", f"on {main} alone the tests gave no clear answer"
        if red:
            return "no", f"{main} is red by itself: {', '.join(red[:5])}"
        return "yes", f"fails with the task and not on {main} alone: {', '.join(bad[:5])}"
    except Exception as e:  # noqa: BLE001 - Stop all, git, the time limit: no answer, never a guess
        return "not clear", f"the tests could not be tried ({type(e).__name__}: {merge_rule._line(e)})"
    finally:
        if top is not None:
            _drop(t.data["repo"], top)
