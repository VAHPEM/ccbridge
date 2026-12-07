# -*- coding: utf-8 -*-
"""Race mode (`task new --race N`): N sibling tasks on the same spec and checklist, each in its own worktree. The
first sibling whose problems are all settled wins; the decision is made once, from ledger state, under the race's
lock. The losers are stopped and dequeued, marked lost, and abandoned only when the winner is finished; abandoning
the winner reopens the race.

<home>/races/<race id>.json   {id, n, title, siblings: [ids], winner, won, history: [{event, task, ts, why}]}
<home>/races/<race id>.lock   flock: deciding, reopening and finishing a race are serialised between processes
"""
import contextlib
import fcntl
import os
import time

from . import config, jobs, ledgerio, tasks, worktree
from .contract import race_paragraph
from .orch_base import OperationFailed, OrchestratorError, ledger_state, refuse_inside_worker
from .orch_finish import teardown, worktree_backups
from .orch_tasks import create_task

RACE_MIN, RACE_MAX = 2, 5


# --- the race record -----------------------------------------------------------------------------
def races_dir():
    return config.home() / "races"


def read(rid):
    return jobs.read_json(races_dir() / f"{rid}.json", None) if rid else None


def _write(rec):
    races_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    jobs.write_json(races_dir() / f"{rec['id']}.json", rec)


@contextlib.contextmanager
def lock(rid):
    races_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(races_dir() / f"{rid}.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)     # drops the flock on every path


def all_ids():
    d = races_dir()
    return sorted(p.stem for p in d.glob("*.json")) if d.is_dir() else []


def siblings(rec):
    """The sibling tasks that exist, in race order."""
    out = []
    for sid in (rec or {}).get("siblings") or []:
        if (config.tasks_dir() / sid / "task.json").exists():
            out.append(tasks.Task(config.tasks_dir() / sid))
    return out


def _event(rec, event, task, why=""):
    rec.setdefault("history", []).append({"event": event, "task": task, "ts": jobs.now_iso(), "why": why})


def resolve(ref):
    """A race id (or a unique prefix of one), or a sibling task -> its race record. LookupError otherwise."""
    ids = all_ids()
    if ref in ids:
        return read(ref)
    hits = [i for i in ids if i.startswith(ref)]
    if len(hits) == 1:
        return read(hits[0])
    t = tasks.resolve(ref)
    rec = read(t.data.get("race"))
    if rec is None:
        raise LookupError(f"task {t.id} is not part of a race")
    return rec


# --- creation ------------------------------------------------------------------------------------
def check_args(n, worktree_mode="auto", holds=()):
    """The refusals of `--race N` that need nothing read: -> None or raises OrchestratorError."""
    if not isinstance(n, int) or not RACE_MIN <= n <= RACE_MAX:
        raise OrchestratorError(f"--race takes {RACE_MIN} to {RACE_MAX} workers, not {n}")
    if worktree_mode == "no":
        raise OrchestratorError("--race needs a worktree per worker: --worktree no is refused")
    if holds:
        raise OrchestratorError("--race with --hold is refused: an exclusive resource would run the workers one "
                                "after the other, which is no race")


def create_race(cfg, repo, title, spec_text, checklist_text, n, worktree_mode="auto", holds=(), **kw):
    """N sibling tasks `<race id>-r1` ... `-rN`, each in its own worktree, started like any task (within
    max_parallel, the rest queued). -> (race record, lines)."""
    refuse_inside_worker()
    check_args(n, worktree_mode, holds)
    top = config.expand(repo)
    if not os.path.isdir(top):
        raise OrchestratorError(f"--repo {top} is not a directory")
    if not (worktree.is_repo(top) and worktree.has_commits(worktree.toplevel(top))):
        raise OrchestratorError("--race needs a git repository with at least one commit (a worktree per worker)")
    if not checklist_text.strip():
        raise OrchestratorError("the checklist is empty")
    base = tasks.new_id_base(title)
    rid = base
    for i in range(1, 100):
        taken = read(rid) is not None or any((config.tasks_dir() / f"{rid}-r{k}").exists() for k in range(1, n + 1))
        if not taken:
            break
        rid = f"{base}-{i}"
    ids = [f"{rid}-r{k}" for k in range(1, n + 1)]
    rec = {"id": rid, "n": n, "title": title, "siblings": ids, "winner": None, "won": None, "history": [],
           "created": jobs.now_iso()}
    with lock(rid):
        _write(rec)
    lines = [f"race {rid}: {n} workers on the same task, each in its own worktree; the first whose problems all "
             "pass wins (`ccbridge race " + rid + "`)"]
    made = []
    for k, sid in enumerate(ids, 1):
        spec = spec_text.rstrip("\n") + "\n\n" + race_paragraph(k, n, rid)
        try:
            t, more = create_task(cfg, repo, title, spec, checklist_text, worktree_mode="yes", task_id=sid,
                                  extra={"race": rid, "race_index": k, "race_n": n}, **kw)
        except (OrchestratorError, OSError) as e:
            exists = made + ([sid] if (config.tasks_dir() / sid / "task.json").exists() else [])
            with lock(rid):       # the record names the siblings that exist (one may have failed to start)
                r = read(rid)
                r["siblings"] = exists
                if exists:
                    _write(r)
                else:             # nothing was created: no race either
                    (races_dir() / f"{rid}.json").unlink()
            # a sibling exists (the race was attempted) or the step itself failed: exit 1; a refusal
            # before anything was created stays a refusal (exit 2)
            failed = bool(exists) or isinstance(e, (OperationFailed, OSError))
            raise (OperationFailed if failed else OrchestratorError)(
                "\n".join(lines) + f"\nworker {k} ({sid}) could not be created or started: {e}"
                + (f"\nthe race goes on with {', '.join(made)}" if made else ""))
        made.append(sid)
        lines += more
    return read(rid), lines


# --- the winner ----------------------------------------------------------------------------------
def settled(problems):
    """Every problem done or abandoned, at least one done (a candidate waiting for the orchestrator is
    pending_verification, a proposal is proposed: neither is settled)."""
    return bool(problems) and all(p["status"] in ("done", "abandoned") for p in problems) \
        and any(p["status"] == "done" for p in problems)


def state_of(cfg, t):
    """The sibling's ledger state, or None when its run has no ledger yet (raises LedgerOpError)."""
    d = t.data
    if not d.get("beacon_run") or not os.path.exists(os.path.join(d["beacon_run"], "ledger.db")):
        return None
    return ledger_state(cfg, t)


def _state(cfg, t):
    try:
        return state_of(cfg, t) or {}
    except ledgerio.LedgerOpError:
        return {}


def _settled_at(rid, sid, st):
    """When the sibling's last problem became settled: the ledger's own time of that change
    (`last_change_ts`); a ledger that cannot say gets the time ccbridge first saw it settled, recorded once in
    the race record (`seen_settled`)."""
    ts = st.get("last_change_ts")
    if isinstance(ts, (int, float)):
        return float(ts)
    with lock(rid):
        rec = read(rid)
        if rec is None:
            return float("inf")
        seen = rec.setdefault("seen_settled", {})
        if sid not in seen:
            seen[sid] = time.time()
            _write(rec)
        return float(seen[sid])


def settle(cfg):
    """`tick` / `board`: for each undecided race, the first sibling whose problems are all settled wins (several
    at once: the one whose problems settled first, by its ledger's time). -> lines (empty when nothing was
    decided)."""
    out = []
    for rid in all_ids():
        rec = read(rid)
        if rec is None or rec.get("winner"):
            continue
        ready = []
        for t in siblings(rec):
            if t.status() in tasks.FINAL + ("lost",):
                continue
            st = _state(cfg, t)
            if settled(st.get("problems") or []):
                ready.append((_settled_at(rid, t.id, st), t.data.get("race_index") or 0, t))
        if ready:
            w = min(ready, key=lambda x: (x[0], x[1]))[2]
            out += declare(cfg, rid, w.id, "all its problems are settled")
    return out


def declare(cfg, rid, winner, why):
    """Make `winner` the race's winner, once: under the race's lock, only when it has none. The other unfinished
    siblings are marked lost (out of the queue), then their live jobs are stopped like `ccbridge stop`.
    -> lines (empty when the race already had a winner)."""
    losers = []
    with lock(rid):
        rec = read(rid)
        if rec is None or rec.get("winner"):
            return []
        rec.update(winner=winner, won=jobs.now_iso())
        _event(rec, "won", winner, why)
        for t in siblings(rec):
            if t.id == winner or t.status() in tasks.FINAL:
                continue
            was = t.data.get("status")
            t.update(status="lost", race_lost_to=winner, queued_reason=None, waiting_for=None)
            t.log_decision("race", t.id, f"lost the race {rid} to {winner}", why)
            losers.append((t, was))
        _write(rec)
        tasks.Task(config.tasks_dir() / winner).log_decision("race", winner, f"won the race {rid}", why)
    out = [f"race {rid}: {winner} won ({why})"]
    for t, was in losers:
        live = [j for j in t.jobs if j.status() in jobs.ACTIVE]
        for j in live:
            jobs.stop(j)
            out.append(f"  stopped {t.id} (job {j.id}, now {j.status()}): lost the race to {winner}")
        if not live:
            out.append(f"  {t.id}: " + ("removed from the queue" if was == "queued" else "not running")
                       + f": lost the race to {winner}")
    if losers:
        out.append(f"  their worktrees stay until `ccbridge task finish {winner}` (abandons them) or "
                   f"`ccbridge task abandon {winner} --why ...` (reopens the race)")
    return out


def winner_note(t):
    """For the board: (attention, signal) when `t` is its race's winner, else None."""
    rec = read(t.data.get("race"))
    if not rec or rec.get("winner") != t.id:
        return None
    return (f"won the race {rec['id']}: check its work, then `ccbridge task finish {t.id}` (abandons the losers) "
            f"or `ccbridge task abandon {t.id} --why ...` (reopens the race)", f"race:{rec['id']}:won:{t.id}")


# --- finish / abandon ----------------------------------------------------------------------------
def before_finish(cfg, t):
    """`task finish` of a sibling: refused when another sibling won; a sibling finished before any winner was
    decided becomes the winner (the others lose). -> lines."""
    rid = t.data.get("race")
    if not rid:
        return []
    rec = read(rid)
    if rec is None:
        return []
    if rec.get("winner") and rec["winner"] != t.id:
        raise OrchestratorError(f"task {t.id} lost the race {rid} to {rec['winner']}: finish {rec['winner']}, or "
                                f"abandon it to reopen the race")
    if rec.get("winner"):
        return []
    return declare(cfg, rid, t.id, "finished by the orchestrator before the race was decided")


def race_refusal(t):
    """`before_finish`'s refusal without its side effect (the merge queue declares a winner only once main holds
    it). -> why, or None."""
    rid = t.data.get("race")
    rec = read(rid) if rid else None
    if rec and rec.get("winner") and rec["winner"] != t.id:
        return f"task {t.id} lost the race {rid} to {rec['winner']}"
    return None


def after_finish(cfg, t):
    """The winner is finished: abandon every loser (teardown, worktree removed unless it holds a backup that may
    be the only copy: then it is kept and named). -> lines."""
    rid = t.data.get("race")
    if not rid:
        return []
    out = []
    with lock(rid):
        rec = read(rid)
        if rec is None or rec.get("winner") != t.id:
            return []
        _event(rec, "finished", t.id)
        _write(rec)
        losers = [s for s in siblings(rec) if s.id != t.id and s.data.get("status") == "lost"
                  and s.data.get("race_lost_to") == t.id]
    for s in losers:
        out += abandon_loser(cfg, s, t.id)
    return out


def abandon_loser(cfg, t, winner):
    why = f"lost the race to {winner}"
    out = []
    for j in t.jobs:
        if j.status() in jobs.ACTIVE:     # a tick that started it just before it lost
            jobs.stop(j)
            out.append(f"stopped {t.id} (job {j.id})")
    try:
        out += teardown(cfg, t)
    except OrchestratorError as e:
        out.append(f"({t.id}: beacon wiring not removed: {e})")
    d = t.data
    if d.get("worktree") and os.path.isdir(d.get("workdir") or ""):
        left = worktree_backups(d)
        if left:
            out.append(f"{t.id}: worktree {d['workdir']} and branch {d['branch']} kept: it holds {', '.join(left)} "
                       "(it may hold the only copy). Save what you need, then `git worktree remove --force "
                       f"{d['workdir']}` and `git branch -D {d['branch']}`")
        else:
            worktree.unlink_links(d["workdir"], d.get("linked"))
            try:
                out += [f"{t.id}: {x}" for x in worktree.remove(d["repo"], d["workdir"], d["branch"])]
            except worktree.GitError as e:
                out.append(f"{t.id}: worktree {d['workdir']} not removed: {e}")
    t.update(status="abandoned", abandoned_why=why, finished=jobs.now_iso())
    t.log_decision("abandon", t.id, why, "its race's winner was finished")
    t.note(f"abandoned: {why}")
    return out + [f"task {t.id} abandoned ({why})"]


def after_abandon(cfg, t, why=""):
    """The winner was abandoned (the orchestrator rejected it): the race reopens and its losers are ordinary
    stopped tasks again (`task continue` resumes one; nothing restarts on its own). -> lines."""
    rid = t.data.get("race")
    if not rid:
        return []
    with lock(rid):
        rec = read(rid)
        if rec is None or rec.get("winner") != t.id:
            return []
        if any(e.get("event") == "finished" for e in rec.get("history") or []):
            return [f"race {rid} stays finished: {t.id} was finished"]    # a finished race never reopens
        rec.update(winner=None, won=None)
        rec.pop("seen_settled", None)      # a reopened race: settle times are observed afresh
        _event(rec, "reopened", t.id, why)
        back = []
        for s in siblings(rec):
            if s.data.get("status") == "lost" and s.data.get("race_lost_to") == t.id:
                s.update(status="active" if s.jobs else "stopped", race_lost_to=None)
                s.log_decision("race", s.id, f"the race {rid} reopened: {t.id} was abandoned", why)
                back.append(s.id)
        _write(rec)
    if not back:
        return [f"race {rid} reopened"]
    return [f"race {rid} reopened: {', '.join(back)} are stopped tasks again (`ccbridge task continue TASK` resumes "
            "one; nothing restarts on its own)"]
