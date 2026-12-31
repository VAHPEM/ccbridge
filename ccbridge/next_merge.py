# -*- coding: utf-8 -*-
"""A task with nothing left but its merge, by config `next_step`: `all` puts it into the merge queue, `shadow` only records
that it would (`next_shadow`). `merge_rule.why_not` decides; docs/ARCHITECTURE.md, "Into the queue by rule".

`turn` (one task in the round of `next_step.run`) is cheap: the answer of `why_not` stays in task.json `next_merge` with a
digest of all it was made from, and is asked again only when that changed. A task without a reason gets a process of its
own (`main`, detached; at most SLOTS on the machine, each holds the flock of `mergecheck-<n>.lock` for its life, none starts
while a job waits for a slot): the checks run again under no lock, then the task is queued under its `step.lock`.

Once per task and work: the record in `next_steps` (key: tree, last review, job, number of decisions by hand) is written
before each act: started, `rule` (the checks passed), `text` (over). A process that died is followed by another one, which
goes on from there and first looks whether the queue has the entry already (`_left`). A record with `text` is never done
again; a new decision, review, job or tree is another key. Never: a push, an answer, a change of a spec or a check."""
import fcntl
import hashlib
import json
import os
import signal
import subprocess
import sys
import time

from . import box, config, harness, jobs, merge_checks, merge_own, merge_rule, mergeq, mergetry, next_back, next_step, orch_auto, orch_person, \
    orch_review, orch_trigger, repoid, review_delta, review_need, small_path, tasks, watch_round, workflow_file
from .orch_base import OrchestratorError, refuse_inside_worker

ASKED = ("shadow", "all")       # the values of `next_step` for which this module does anything
ANSWER = "next_merge"           # task.json: {"for": [job, decisions by hand], "inputs", "why" ("": may merge), "key", "at"}
SLOTS = 2                       # check runs at a time on the machine
STARTS = 3                      # a check run that ended this often without a word is a refusal
LOOKS = 8                       # new answers a round works out (each about 0.2 s of git); the other tasks wait for the next one
LOCK_WAIT = 60                  # s the process waits for a command by hand on its task; then a later round goes on
# reasons of a moment (`merge_rule`): neither kept nor told, the next look asks again
MOMENT = ("a command by hand is running on it", "its last decision by hand is only a moment old", "nothing starts by rule now",
          "it is in the merge queue already")
_OWN = (ANSWER, next_step.KEY, "rule_shadow", "updated")        # what this module writes is no news to it
_DETACH = ("import subprocess, sys; p = subprocess.Popen(sys.argv[2:], start_new_session=True, pass_fds=[int(sys.argv[1])]); "
           "p.returncode = 0")
_DECIDES = (merge_rule, merge_own, mergeq, mergetry, next_step, orch_auto, orch_review, orch_trigger, review_delta, review_need,
            small_path, harness, repoid, next_back, workflow_file)
FAILED = "it could not be checked"      # `merge_rule.why_not`: git or the ledger failed at that moment
BY_RULE = "does not merge by rule: "    # `orch_merge.enqueue` / `would_refuse`: `why_not`'s sentence follows


class Cut(BaseException):
    """Stop all or a Pause ended this process (SIGTERM). No Exception: nobody takes it for a check that failed."""


def _sha(*what):
    return hashlib.sha256(json.dumps(what, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _line(e, n=400):
    return " ".join(str(e).split())[:n] or type(e).__name__


def _code():
    """A digest of the code that decides, as this process loaded it (taken at import): an answer of other code is no answer."""
    h = hashlib.sha256()
    for f in (__file__, *(m.__file__ for m in _DECIDES)):
        with open(f, "rb") as fh:
            h.update(fh.read())
    return h.hexdigest()[:16]


CODE = _code()


def by_hand(t):
    """The headings ("op target") of decisions.md that are no rule's own, in order. The book only grows, so their number
    says whether something was decided since."""
    return [head for _ts, head in orch_trigger.entries(t) if not head.startswith("by rule")]


def _now_for(t):
    j = t.last_job
    return [j.id if j else "", len(by_hand(t))]


# --- the answer, kept -----------------------------------------------------------------------------------------------------
def _wiring(cfg, wd):
    """The state of the paths `now_tree` leaves out and a finish may commit (`.claude/`, `finish_exclude`, ...): HEAD, what git says of
    them (with the staged blobs), size and time of each changed file."""
    out = review_need._git(["--no-optional-locks", "status", "--porcelain=v2", "--branch", "-z", "-uall", "--no-renames", "--",
                            *(f":(top){x.rstrip('/')}" for x in (*review_need.WIRING, *review_need._exclude(cfg)) if x.strip("/"))], wd)
    seen = [out.hex()]
    for rec in out.split(b"\0"):
        fields = {b"1": 8, b"u": 10, b"?": 1}.get(rec[:1])
        if fields:
            try:
                st = os.lstat(os.path.join(os.fsencode(wd), rec.split(b" ", fields)[-1]))
                seen.append([st.st_size, st.st_mtime_ns])
            except OSError:
                seen.append(None)
    return seen


def _inputs(cfg, t, reviews, s):
    """A digest of all that `why_not` reads and that can change: equal digests, equal answers."""
    d = t.data
    return _sha(CODE, _now_for(t), {k: v for k, v in d.items() if k not in _OWN}, t.last_job.status(), s,
                sorted((r.id, r.status(), r.data.get("review_base"), r.data.get("review_since")) for r in reviews),
                review_need.now_tree(cfg, t), _wiring(cfg, d["workdir"]), review_delta.own_base(d), repoid.key(d["repo"]), repoid.name(d["repo"]),
                workflow_file.stamp(d["repo"]), box.on(cfg), [cfg.get(k) for k in ("next_step", "merge_queue", "merge_suite", "review_risk_paths")])


def _key(cfg, t, reviews):
    """The one step for this work: what would be committed, its last review, its job, the decisions so far."""
    return f"{'merge' if next_step.mode(cfg) == 'all' else 'shadow'}:" + _sha(
        merge_own.look(cfg, t).tree, merge_rule.last_review(t, reviews).id, *_now_for(t))


def ask(cfg, t):
    """`merge_rule.why_not`, in `shadow` as if it were `all`."""
    return merge_rule.why_not(dict(cfg, next_step="all") if next_step.mode(cfg) == "shadow" else cfg, t)


def _answer(cfg, t, reviews, s):
    """-> (the kept or new answer, True when its reason is a new one)."""
    was, inputs = t.data.get(ANSWER) or {}, _inputs(cfg, t, reviews, s)
    if was.get("inputs") == inputs:
        return was, False
    kept = watch_round.kept()
    if kept is not None:
        if kept.get("next_merge.looks", 0) >= LOOKS:
            return {"why": "not looked at yet"}, False
        kept["next_merge.looks"] = kept.get("next_merge.looks", 0) + 1
    try:
        why = ask(cfg, t) or ""
        key = "" if why else _key(cfg, t, reviews)
    except Exception as e:  # noqa: BLE001 - as `why_not` says it
        why, key = f"{FAILED} whether it may merge by rule ({type(e).__name__}: {_line(e)})", ""
    if why.startswith(MOMENT):
        return {"why": why}, False
    got = {"for": _now_for(t), "inputs": inputs, "why": why, "key": key, "at": time.time()}
    if why.startswith(FAILED):
        got["inputs"] = ""              # asked again, not kept
    t.update(**{ANSWER: got})
    return got, bool(why) and why != was.get("why")


def looked(t):
    """For the order of a round: 0, or when its answer was worked out. So the longest ago comes first, and tasks asked again every
    time (a look that fails; two processes with other `CODE`) never take the `LOOKS` of the others."""
    return (t.data.get(ANSWER) or {}).get("at") or 0


# --- one task in a round ----------------------------------------------------------------------------------------------------
def turn(cfg, t, ts, s=None):
    """The step for `t`, for which no other rule has one. `s()`: its ledger. -> a tick line, or None."""
    d, j = t.data, t.last_job
    if next_step.mode(cfg) not in ASKED or d.get("review_of") or d.get("mode") != "beacon" or d.get("token_audit") \
            or j is None or j.status() not in next_step.ENDED or orch_auto.held_back(t):
        return None
    from .orch_merge import merge_pending
    reviews = review_need.reviews_of(t.id, ts)
    if t.id in merge_pending() or any(r.status() not in tasks.FINAL for r in reviews) or next_step.quiet_from(cfg, t) > time.time():
        return None
    s = s() if s else next_step.ledger_state(cfg, t)
    if not next_step._calm(cfg, t, s):
        return None
    from . import next_shadow
    next_shadow.edited(cfg, t)
    got, new = _answer(cfg, t, reviews, s)
    if got["why"]:
        return f"{t.id}: {_waits(cfg, got['why'])}" if new else None
    rec = next_step.record(t.data, got["key"])
    if (rec or {}).get("text") or running(t) or _no_room(ts):
        return None
    return _start(cfg, t, got["key"])


def _no_room(ts):
    """A job waits for a slot (not one that waits for a machine): it needs the CPU more."""
    return any(t.status() == "queued" and not t.data.get("waiting_for") for t in ts)


def _slot_path(n):
    return str(config.home() / f"mergecheck-{n}.lock")


def _slot():
    """-> the fd of a free slot, locked, or None."""
    for n in range(SLOTS):
        fd = os.open(_slot_path(n), os.O_RDWR | os.O_CREAT, 0o600)
        if next_step._try(fd, fcntl.LOCK_EX):
            return fd
        os.close(fd)
    return None


def _live():
    """[(task id, pid or None: not begun yet)] of the check runs that live: a slot that names one is locked (the kernel drops the
    lock with the process)."""
    out = []
    for n in range(SLOTS):
        try:
            fd = os.open(_slot_path(n), os.O_RDWR)
        except OSError:
            continue
        try:
            tid, _, pid = os.pread(fd, 400, 0).decode("utf-8", "replace").partition("\n")
            if tid and not next_step._try(fd, fcntl.LOCK_SH):
                out.append((tid, int(pid) if pid.strip().isdigit() else None))
        finally:
            os.close(fd)
    return out


def running(t):
    """A check run for `t` lives."""
    return any(tid == t.id for tid, _pid in _live())


def _start(cfg, t, key):
    fd = _slot()
    if fd is None:
        return None
    try:
        os.ftruncate(fd, 0)             # whom it named before: `running` must not take that for a live one
        with next_step._rule_lock([t]) as mine:
            rec = next_step.record(t.data, key) or {}
            if not mine or rec.get("text") or running(t):       # another pane's round may have started it since `turn` looked
                return None
            if int(rec.get("n") or 0) >= STARTS:
                return _over(t, key, f"its checks ended {STARTS} times without a result (see {t.where('merge-checks.log')})", False)
            next_step._put(t, key, ts=rec.get("ts") or time.time(), n=int(rec.get("n") or 0) + 1)
            os.pwrite(fd, t.id.encode("utf-8"), 0)
        _spawn(t, key, fd)
    finally:
        os.close(fd)                    # the process has its own: the slot is free when it ends
    return f"{t.id}: by rule: its checks run again" + (
        ", then it goes into the merge queue" if key.startswith("merge:") else " (shadow: nothing is queued)")


def _spawn(t, key, fd):
    """`python -m ccbridge.next_merge <task> <key> <fd>`, detached as the merge runner is (`mergeq.spawn`), with the slot's fd."""
    from . import ledgerio, termlaunch, traceon
    drop = set(termlaunch.SESSION_MARKERS + termlaunch.API_KEYS + ledgerio.PANE_VARS + mergeq.GUARDED)
    env = dict({k: v for k, v in traceon.clean(os.environ).items() if k not in drop}, CCBRIDGE_HOME=str(config.home()))    # `reqbg_stopall._home`
    env["PYTHONPATH"] = os.pathsep.join(x for x in (str(config.repo_root()), env.get("PYTHONPATH")) if x)
    with open(t.p("merge-checks.log"), "wb") as log:
        subprocess.Popen([sys.executable, "-I", "-S", "-c", _DETACH, str(fd), sys.executable, "-m", "ccbridge.next_merge", t.id, key,
                          str(fd)], cwd=str(config.home()), stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
                         start_new_session=True, pass_fds=[fd]).wait(timeout=60)


# --- the process of its own ---------------------------------------------------------------------------------------------------
def main(argv=None):
    refuse_inside_worker()
    ref, key, *fd = sys.argv[1:] if argv is None else argv
    print(f"{jobs.now_iso()} {ref} {key}", flush=True)
    t = tasks.resolve(ref)
    try:
        if fd:                          # from here on Stop all finds it (`live_checks`); before, `work` sees Stop all
            signal.signal(signal.SIGTERM, _cut)
            os.pwrite(int(fd[0]), f"{t.id}\n{os.getpid()}\n".encode("utf-8"), 0)
        said = (next_back.work if key.startswith(next_back.PREFIX) else work)(t, key)
    except Cut:                         # its check was killed on the way out (`ledgerio.run_check`)
        said = _later(t, key)
    print(f"{jobs.now_iso()} {said or 'not now: a later round goes on'}", flush=True)
    return 0


def _cut(_sig, _frame):
    signal.signal(signal.SIGTERM, lambda *_: None)      # once: the way out is not cut again
    raise Cut()


def live_checks():
    """Stop all's (and a Pause's) items of background work (`reqbg_stopall`): the check runs that live now."""
    from . import stopall_bg
    began = [(tid, pid) for tid, pid in _live() if pid]
    table = stopall_bg.osl.ps(False) if began else {}
    if table is None:
        raise RuntimeError("ps failed: could not look")
    return [{"kind": "rulecheck", "name": f"rulecheck:{tid}:{pid}", "task": tid, "pid": pid, "start": table[pid][2],
             "tree": stopall_bg._tree(table, pid)}
            for tid, pid in began if pid in table and f"-m ccbridge.next_merge {tid} " in table[pid][3]]


def _over(t, key, text, ok):
    """The step is over: recorded, and a refusal or a shadow answer logged (the queue logs its own entry)."""
    instead = f"`ccbridge merge enqueue {t.id}`"
    if key.startswith("shadow:"):
        text, instead = f"shadow: {text}", ""
    elif not ok:
        text = f"not put into the merge queue: {text}" + ("" if next_back.is_conflict(text, t.id) else "; left to the orchestrator")
    next_step._put(t, key, text=text, ok=ok, done_ts=time.time(), instead=instead)
    if not ok or not instead:
        t.log_decision("by rule:", key.split(":")[0], f"by rule: {text}", "config next_step=" + ("all" if instead else "shadow"))
    return f"{t.id}: by rule: {text}"


def _left(t, rec):
    """The queue has, or had since this step began, the entry this step makes: a process died right after it."""
    st, since = mergeq.read(mergeq.folder_of(t.data["repo"])), float(rec.get("ts") or 0)
    return any(e["task"] == t.id and e.get("rule") for e in list(st["queue"]) + mergeq.in_batch(st)) or any(
        r["task"] == t.id and r.get("rule") and float(r.get("ts") or 0) >= since for r in st.get("results") or ())


def _not_now(cfg, t, key):
    """Something else than the step this process began is due: rules are held or off, it was given to another person, or its work or decisions are other ones."""
    if next_step.mode(cfg) != ("all" if key.startswith("merge:") else "shadow") or next_step.held(cfg, t) or not orch_person.mine(t):
        _later(t, key)
        return True
    if _key(cfg, t, review_need.reviews_of(t.id)) == key:
        return False

    def other(d):                       # the kept answer led here: the next round asks again. `n` stays, so this ends
        if (d.get(ANSWER) or {}).get("key") == key:
            d[ANSWER]["inputs"] = ""
    t.update(other)
    return True


def _later(t, key):
    """Not over, and no fault of the step: a later round starts it again."""
    next_step._put(t, key, n=0)
    return ""


def _refused(cfg, t, key, text):
    """It may not merge: over, unless the reason is one of this moment only. A look that failed is tried again, at most
    STARTS times in all."""
    why = text.partition(BY_RULE)[2] or text
    if why.startswith(MOMENT) or next_step.held(cfg, t) or next_step._wanted([t]):
        return _later(t, key)
    if why.startswith((FAILED, merge_checks.FAILED)) and int((next_step.record(t.data, key) or {}).get("n") or 0) < STARTS:
        return ""
    return _over(t, key, text, False)


def work(t, key):
    """The checks, then the queue. -> what came of it, "" = not over: a later round goes on (or never, for other work)."""
    rec = next_step.record(t.data, key)
    if rec is None or rec.get("text"):
        return ""
    if key.startswith("merge:") and _left(t, rec):
        return _over(t, key, "queued for the merge", True)
    cfg = config.load()
    if _not_now(cfg, t, key):
        return ""
    rule, why = rec.get("rule"), ""
    if not rule:
        rule, why = merge_checks.run_again(cfg, t)          # minutes; no lock is held
        if rule:
            next_step._put(t, key, rule=rule)
    end = time.time() + LOCK_WAIT
    while True:
        with next_step._rule_lock([t]) as mine:
            if mine:
                with watch_round.anew():
                    return _decide(t, key, rule, why)
        if time.time() > end:
            return _later(t, key)
        time.sleep(0.5)


def _decide(t, key, rule, why):
    """Under the task's `step.lock`, everything looked at anew."""
    rec, cfg = next_step.record(t.data, key), config.load()
    if rec is None or rec.get("text") or _not_now(cfg, t, key):         # over: another process did it meanwhile
        return ""
    if not rule:
        return _refused(cfg, t, key, why)
    from . import next_shadow, orch_merge
    try:
        if key.startswith("shadow:"):
            orch_merge.would_refuse(t, dict(cfg, next_step="all"), rule)
            next_shadow.add(t, key, rule)
            return _over(t, key, "would merge; its orchestrator queues it", True)
        low = next_step.low_left(t.data)
        orch_merge.enqueue(t, cfg, trailers=[f"Low-findings-left: {low}"] if low else None, rule=rule)
        return _over(t, key, "queued for the merge", True)
    except OrchestratorError as e:
        return _refused(cfg, t, key, _line(e))
    except Exception as e:  # noqa: BLE001 - recorded: never retried by itself
        if key.startswith("merge:") and _left(t, next_step.record(t.data, key)):       # it failed after the entry was made
            return _over(t, key, "queued for the merge", True)
        return _over(t, key, f"{type(e).__name__}: {_line(e)}", False)


# --- seen -------------------------------------------------------------------------------------------------------------------------
def _waits(cfg, why):
    return f"shadow: by rule it would wait for its orchestrator: {why}" if next_step.mode(cfg) == "shadow" \
        else f"waits for its orchestrator: {why}"


def _said(cfg, t):
    """What comes next, or why the task waits, from what the last round wrote. No git, no ledger. "" when that is not of now."""
    d = t.data
    if next_step.mode(cfg) not in ASKED or t.status() not in ("review", "needs_orchestrator"):
        return ""
    got = d.get(ANSWER) or {}
    if not got.get("for") or got["for"] != _now_for(t):
        return ""
    if got["why"]:
        return _waits(cfg, got["why"])
    if not got["key"].startswith("merge:" if next_step.mode(cfg) == "all" else "shadow:"):
        return ""
    rec, shadow = next_step.record(d, got["key"]) or {}, next_step.mode(cfg) == "shadow"
    from .orch_merge import merge_pending
    if rec and not shadow and t.id in merge_pending():
        return "in the merge queue by rule"
    if rec.get("text"):
        if shadow:
            return rec["text"]
        if back := next_back.said(cfg, t):
            return back
        return "waits for its orchestrator: " + ("it was queued by rule and did not merge (`ccbridge merge status`)" if rec.get("ok")
                                                 else rec["text"])
    when = "its checks run again now" if running(t) else f"once this ends: {held}" if (held := next_step.held(cfg, t)) else \
        f"its checks run again first (at most {SLOTS} tasks at a time, none while a job waits for a slot)"
    return f"shadow: a rule would queue it if its checks pass again; {when}; its orchestrator queues it" if shadow \
        else f"goes into the merge queue by rule: {when}"


def said(cfg, t):
    try:
        return _said(cfg, t)
    except Exception:  # noqa: BLE001 - a hint only: the board never fails for it
        return ""


def say(cfg, t):
    """For the board line of a settled task, or ""."""
    held = t.data.get("hold_merge")
    if held and next_step.mode(cfg) not in ASKED:
        return "; marked to wait before its merge" + (f": {_line(held)}" if isinstance(held, str) else "")
    return f"; {got}" if (got := said(cfg, t)) else ""


def signals(cfg, t):
    """{signal: line} for `tick` and `watch`: why the task waits, one signal per reason."""
    got = said(cfg, t)
    return {f"auto:waits:{t.id}:{_sha(got)[:8]}": f"{t.id}: {got}"} if "waits for its orchestrator" in got or "would wait" in got else {}


def show(cfg, t):
    """`task show`."""
    held = t.data.get("hold_merge")
    out = [f"hold-merge: {_line(held) if isinstance(held, str) else 'yes'} (no rule merges it; `ccbridge merge hold {t.id} --clear`)"] \
        if held else []
    got = said(cfg, t)
    return out + ([f"next: {got}"] if got else [])


if __name__ == "__main__":
    sys.exit(main())
