# -*- coding: utf-8 -*-
"""The next step starts by itself when there is only one right one (config `next_step`: off | review (default) | shadow | all).

Run by every Factory `tick` (so by every pane's `watch` round), the place that already notices a job's end; no daemon, no
model. For a task whose last job ended by itself with every problem settled and no question, candidate or proposed
problem open (`_calm`; a step without a check command waits for its review, not the other way round: `review_steps`):
  1. it needs a review (`review_need.check`): `review_new` with the focus given at creation (`task new --review-focus`);
     a fix round gets `--since-review`; past `review_rounds_max` of the repository's WORKFLOW.md a question for Ve with three options instead (`_ask`).
     Never for a task of the short path (`small_path`): it has no separate review.
  2. its review ended with nothing that counts: closed. No finding: `review_apply` (it only finishes the review). From
     the third reviewed tree on (`review_late_rounds`) only low findings: finished, the findings listed in decisions.md,
     none made a problem or skipped (`review apply` by hand still works). Findings that count: `orch_auto`, as before.
Then the task waits for its orchestrator (`off`, `review`), or `next_merge.turn` has it: `shadow` records that a rule would merge
it, `all` puts it into the merge queue; what does not merge there `next_back.turn` sends back to its worker.

Never: accept or reject a candidate (one exception, only with `next_step=all`: a step without a check command that the review
of exactly this tree says holds, `review_steps.settle`), problem or finding, answer, push, change a spec or a check. Pause, Stop all,
the usage limit, `orch_auto.held_back` (held, needs_ve, error, stall) win; a start goes through `create_task` / `continue_task`, so
the start lock and `max_parallel` hold. A person wins: `by_hand` (every writing CLI command on the task) holds two
flocks, `step.want` (taken first) and `step.lock`, both shared: commands never hold up each other; a rule needs `step.lock`
alone, at once, and `step.want` free, else it leaves the round. No step within `auto_round_grace` s of the last
decision (the orchestrator may be between two ops).
At most once: `task.json` `next_steps` holds one record per step key, written under `step.lock` before the step; a record
without `text` under that lock is a process that died in it: the step looks at what exists, then finishes it."""
import collections
import contextlib
import fcntl
import os
import time

from . import billing, digest, model_table, orch_auto, orch_trigger, pause, review_check, review_need, review_steps, small_path, \
    stopall, tasks, watch_round, workflow_file
from .orch_base import OrchestratorError, ledger_state

MODES = ("off", "review", "shadow", "all")
KEY = "next_steps"
LOW = "low_left"    # task.json: {review closed with only low findings: how many}
KEEP = 60           # step records kept per task
EVENT_MIN = 60      # a step is a tick / watch / board event this long
RECHECK = 60        # s: a task with no step now is looked at again after this, or when its files changed
HAND_WAIT = 120     # s a command by hand waits for a rule's step on its task
ENDED = ("done", "needs_human", "ended")        # a job stopped by a person, failed or lost is no rule's business
_SEEN = {}          # (task id, job, file times, mode) -> not before (this process)

# key: once per task; what: the board's words; instead: the command waited for; go(again) -> text; when: epoch;
# locks: further tasks whose step.lock it needs
Step = collections.namedtuple("Step", "key what instead go when locks", defaults=(0.0, ()))


def mode(cfg):
    m = cfg.get("next_step", "review")
    return m if m in MODES else "off"


# --- one step per task at a time; a command by hand first ------------------------------------------------------------
def _open(t, name):
    return os.open(str(t.p(name)), os.O_RDWR | os.O_CREAT, 0o600)


def _try(fd, how):
    try:
        fcntl.flock(fd, how | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


@contextlib.contextmanager
def by_hand(t, what=""):
    """Around a command a person or orchestrator typed on `t`: no rule acts on it meanwhile; a rule already in its step is
    waited for (HAND_WAIT). `what` = "review new": refused when that step just started one."""
    began, want, lock = time.time(), _open(t, "step.want"), _open(t, "step.lock")
    try:
        fcntl.flock(want, fcntl.LOCK_SH)
        waited = False
        while not _try(lock, fcntl.LOCK_SH):
            waited = True
            if time.time() - began > HAND_WAIT:
                raise OrchestratorError(f"task {t.id}: a step by rule (config next_step) works on it right now; "
                                        " nothing was changed, try again")
            time.sleep(0.1)
        if waited and what == "review new":
            new = [r for r in records(t.data) if r["key"].startswith("review:") and r.get("done_ts", 0) >= began]
            if new:
                raise OrchestratorError(f"refused: a review just started at the same moment, {new[-1].get('text')}; "
                                        "nothing more was created")
        yield
    finally:
        os.close(lock)
        os.close(want)


@contextlib.contextmanager
def _rule_lock(ts):
    """-> True when this process may do a step on `ts` now (no other step, no command by hand waiting or running)."""
    fds, ok = [], True
    try:
        for t in ts:
            fds.append(_open(t, "step.lock"))
            ok = ok and _try(fds[-1], fcntl.LOCK_EX)
        yield ok and not _wanted(ts)
    finally:
        for fd in fds:
            os.close(fd)


def _wanted(ts):
    for t in ts:
        fd = _open(t, "step.want")
        try:
            if not _try(fd, fcntl.LOCK_EX):
                return True
        finally:
            os.close(fd)
    return False


# --- the records -----------------------------------------------------------------------------------------------------
def records(d):
    return [r for r in d.get(KEY) or () if isinstance(r, dict) and isinstance(r.get("key"), str)]


def record(d, key):
    return next((r for r in records(d) if r["key"] == key), None)


def taken(d, key):
    """The step `key` ended once (done or refused): never again."""
    return bool((record(d, key) or {}).get("text"))


def _put(t, key, also=None, **fields):
    """`also(d)`: a change of task.json in the same write."""
    def change(d):
        rs = records(d)
        r = next((r for r in rs if r["key"] == key), None)
        if r is None:
            rs.append(dict({"key": key}, **fields))
        else:
            r.update(fields)
        d[KEY] = rs[-KEEP:]
        also and also(d)
    t.update(change)


# --- what the rules would do -----------------------------------------------------------------------------------------
def _calm(cfg, t, s):
    """Every problem settled and nothing waiting for anybody (`s`: the ledger's state or a board view)."""
    from .orch_board import verifying
    s = ledger_state(cfg, t) if s is None else s
    busy = s["verifying"] if "verifying" in s else verifying(s)
    return orch_auto._settled(s.get("problems") or []) and orch_auto._quiet(s) and not busy


def _ledger(cfg, t):
    """`ledger_state`, once per task and round (it starts a process); a step looks again (`watch_round.anew`)."""
    kept = watch_round.kept()
    if kept is None:
        return ledger_state(cfg, t)
    kept = kept.setdefault("next_step.ledger", {})
    if t.id not in kept:
        kept[t.id] = ledger_state(cfg, t)
    return kept[t.id]


def quiet_from(cfg, t):
    """No step before this: `auto_round_grace` s after the last decision that is not a rule's own."""
    end = orch_trigger.job_end(t) or 0
    last = max((ts for ts, head in orch_trigger.entries(t) if ts >= int(end) and not head.startswith("by rule")),
               default=None)
    return 0.0 if last is None else last + float(cfg.get("auto_round_grace", 120))


def next_of(cfg, t, ts, s=None):
    """The one Step the rules would do for `t` now or at `.when`, else None. Reads only. `ts`: every task."""
    d, j = t.data, t.last_job
    if mode(cfg) == "off" or d.get("mode") != "beacon" or t.status() not in ("review", "needs_orchestrator") or j is None \
            or j.status() not in ENDED or orch_auto.held_back(t) or d.get("token_audit"):
        return None
    if d.get("review_of"):
        step = _close(cfg, t, ts, s)
    elif small_path.is_small(d):        # it has no separate review: over its limits the board says so, the orchestrator decides
        return None
    else:
        reviews = review_need.reviews_of(t.id, ts)
        from .orch_merge import merge_pending
        if any(r.status() not in tasks.FINAL for r in reviews) or t.id in merge_pending() \
                or not _calm(cfg, t, review_steps.without(_ledger(cfg, t) if s is None else s)):
            return None
        from . import next_back
        # raises: no step (never "no review needed")
        need = next_back.need(cfg, t, reviews) or review_need.check(cfg, t, reviews)
        step = None
        if need and need["kind"] != "none":
            n = workflow_file.rounds_over(t, reviews)
            step = _ask(cfg, t, n) if n else _review(cfg, t, need)
    if step is None or taken((step.locks[0] if step.locks else t).data, step.key):
        return None
    return step._replace(when=quiet_from(cfg, t))


def _review(cfg, t, need):
    since = need["rev"] if need["kind"] == "fix" else ""
    cmd = model_table.review_cmd(cfg, t, since)

    def go(again, window):
        from . import orchestrator
        d = t.data
        rec = record(d, f"review:{need['tree']}") or {}
        if again:           # the process died in this step: its review may exist
            made = [r for r in review_need.reviews_of(t.id) if review_steps.taken_at(t, r.id) >= float(rec.get("ts") or 0)]
            if made:
                return f"review {made[-1].id} started"
        rev, lines = orchestrator.review_new(
            cfg, t, focus=d.get("review_focus") or "", window=window, since_review=tasks.resolve(since) if since else None,
            billing=billing.SUB if billing.untrusted(d) else None)
        return f"review {rev.id} " + ("queued" if rev.status() == "queued" else "started") \
            + (f" of the fix round since {since}" if since else "")
    return Step(f"review:{need['tree']}", "an independent review starts" + (f" (fix round since {since})" if since else ""),
                f"`{cmd}`", go)


def _ask(cfg, t, n):
    """After `n` review rounds, the most the repository's WORKFLOW.md allows: one question for Ve instead of one more review, with
    options and a recommendation (`workflow_file.rounds_ask`)."""
    def go(again, window):          # again: the question of this round that waits is kept, whatever it recommends (`askq_mark.ask`)
        from . import orchestrator
        text, options, parks = workflow_file.rounds_ask(cfg, t, n, review_need.reviews_of(t.id))
        line = orchestrator.ask_ve(t, text, options=options, parks=parks, rounds=n)[0]
        return f"no further review after {n} round{'s' * (n != 1)}: {line}"
    return Step(f"rounds:{n}", f"Ve is asked: it has had {n} review round{'s' * (n != 1)}, the most {workflow_file.NAME} allows",
                "`ccbridge ask new`", go)


def reviewed_trees(t, reviews):
    return {review_need.pre_tree(t, r.id) for r in reviews}


def counting(cfg, impl, rev, found, ts):
    """The findings of `rev` that count in its round: all; from the third reviewed tree on not the low ones."""
    if not cfg.get("review_late_rounds", True):
        return found
    before = [r for r in review_need.reviews_of(impl.id, ts) if r.status() == "done" and r.id != rev.id]
    late = len(reviewed_trees(impl, before) | {review_need.pre_tree(impl, rev.id)}) >= 3
    return [f for f in found if not (late and f.get("severity") == "low")]


def _close(cfg, rev, ts, s):
    try:
        impl = tasks.resolve(rev.data["review_of"])
    except LookupError:
        return None
    claim = rev.data.get(orch_auto.REVIEW_CLAIM)
    if impl.status() in tasks.FINAL or (claim and not claim.get("next_step")):      # the automatic round has it
        return None
    from . import orch_review
    dest = str(impl.p("reviews") / rev.id)
    src = dest if orch_review._copied(dest) else orch_review._source(rev)
    if not src or not os.path.isdir(src):
        return None
    found, errs = review_check.check(src)
    if errs or counting(cfg, impl, rev, found, ts) or not _calm(cfg, rev, s):
        return None

    def go(again, window):
        from . import jobs, orchestrator
        if not claim and not orch_auto._claim(rev, orch_auto.REVIEW_CLAIM, {"impl": impl.id, "next_step": True}):
            return f"review {rev.id} left to the automatic round"
        if not found:
            orchestrator.review_apply(cfg, impl, rev, window=window)
            text = f"review {rev.id} closed: no findings"
        else:
            with jobs.locked(impl.p("review.lock")):
                orch_review._copy(src, dest)
            review_steps.read(impl, rev, found)
            with tasks.together([impl]):
                impl.update(lambda d: d.setdefault(LOW, {}).update({rev.id: len(found)}))
                for f in found:
                    impl.finding(rev, f, "left")
            review_steps.settle(cfg, impl, rev)
            orchestrator.finish_task(rev, cfg, commit=False)
            text = (f"review {rev.id} closed: only low findings in a late round, no problem made of them: "
                    + "; ".join(f"{f['id']} {' '.join(f['title'].split())[:100]}" for f in found[:8])
                    + (f"; {len(found) - 8} more" if len(found) > 8 else "") + f" (in {dest})")
        text += review_steps.told(impl, rev.id)
        orch_auto._result(rev, orch_auto.REVIEW_CLAIM, text)
        return text
    return Step(f"close:{rev.id}", f"the review {rev.id} is closed (nothing that counts)",
                f"`ccbridge review apply {impl.id} --review {rev.id}`", go, 0.0, (impl,))


def low_left(d):
    """`N low findings left (...)`: the ones a review closed by rule left, without those decided since; or ""."""
    done, n, revs = d.get("reviews") or {}, 0, []
    for rid, k in (d.get(LOW) or {}).items():
        if left := max(0, k - sum(not str(v).startswith("undecided") for v in ((done.get(rid) or {}).get("findings") or {}).values())):
            n, revs = n + left, revs + [rid]
    return f"{n} low finding{'s' * (n != 1)} left (in decisions.md; review {', '.join(revs)})" if n else ""


# --- a round -----------------------------------------------------------------------------------------------------------
def blocked(cfg):
    """Why no rule acts at all now, or ""."""
    if stopall.stopped():
        return "Stop all is on"
    if held := pause.line(cfg):
        return held
    from . import orch_board
    lim = orch_board.usage_waits(cfg)
    return digest.usage_text(lim[0]["usage"]) if lim else ""


def held(cfg, t):
    """`blocked` for a step on task `t`: a usage limit holds it only when it is that of its repository's Claude account."""
    from . import accountlimit
    return accountlimit.per_task(cfg, blocked(cfg))(t)


def _stamp(t, m):
    j = t.last_job
    return (t.id, m, *t.stamp(), j.id if j else "")


def run(cfg, window=True):
    """One round: at most one step per task, reviews first (a closed one frees its implementer). -> tick lines."""
    from . import accountlimit, orch_person
    m = mode(cfg)
    if m == "off" or (why := blocked(cfg)) and not accountlimit.second():
        return []
    why = accountlimit.per_task(cfg, why)
    from . import next_back, next_merge
    ts, out = tasks.all_tasks(), []
    for t in sorted(ts, key=lambda t: (not t.data.get("review_of"), next_merge.looked(t) if m in next_merge.ASKED else 0)):
        if t.data.get("mode") != "beacon" or t.status() not in ("review", "needs_orchestrator") or why(t):
            continue
        k, now = _stamp(t, m), time.time()
        if _SEEN.get(k, 0) > now:
            continue
        try:
            mine = orch_person.mine(t)
            step = next_of(cfg, t, ts) if mine else None
            if step is None and mine and m in next_merge.ASKED and (
                    line := next_back.turn(cfg, t, ts, lambda t=t: _ledger(cfg, t), window)
                    or not next_back.stuck(cfg, t) and next_merge.turn(cfg, t, ts, lambda t=t: _ledger(cfg, t))):
                out.append(line)
                continue
            if step is None or step.when > now:
                _SEEN[k] = now + RECHECK if step is None else min(step.when, now + RECHECK)
                continue
            line = _act(cfg, t, step, window)
        except Exception as e:  # noqa: BLE001 - one task's trouble never stops the tick
            _SEEN[k] = now + RECHECK
            out.append(f"by rule: skipped {t.id}: {' '.join(str(e).split())[:200]}")
            continue
        if line:
            out.append(line)
    return out


def _act(cfg, t, first, window):
    """`first`, looked at again under its locks, claimed, done and logged. -> its tick line, None = not now."""
    with _rule_lock([t, *first.locks]) as mine, watch_round.anew():
        if not mine:
            return None
        # as it is now: a pause or Stop all since the round began; under the lock no other rule or command changes it
        step = None if held(cfg, t) else next_of(cfg, t, tasks.all_tasks())
        if step is None or step.key != first.key or step.when > time.time():
            return None
        to = step.locks[0] if step.locks else t         # the implementer keeps its review's record
        again = record(to.data, step.key) is not None
        if not again:
            _put(to, step.key, ts=time.time(), pid=os.getpid())
        if _wanted([t, *step.locks]):           # a command came at this moment: it wins, the record goes
            _forget(to, step.key, again)
            return None
        try:
            with orch_trigger.given(f"by rule: {step.key.split(':')[0]}"):
                text, ok = step.go(again, window), True
        except OrchestratorError as e:
            text, ok = f"could not do it ({step.what}): {' '.join(str(e).split())[:400]}; left to the orchestrator", False
        except Exception as e:  # noqa: BLE001 - recorded: never retried by itself
            text, ok = f"failed ({step.what}): {type(e).__name__}: {' '.join(str(e).split())[:300]}", False
        _put(to, step.key, text=text, ok=ok, done_ts=time.time(), instead=step.instead)
        to.log_decision("by rule:", step.key.split(":")[0], f"by rule: {text} (instead of waiting for {step.instead})",
                        f"config next_step={mode(cfg)}")
        return f"{to.id}: by rule: {text}"


def _forget(t, key, again):
    if not again:
        t.update(lambda d: d.update({KEY: [r for r in records(d) if r["key"] != key]}))


# --- seen ---------------------------------------------------------------------------------------------------------------
def items(ts, now=None):
    """Board items: each open task's steps of the last EVENT_MIN minutes, one signal per step."""
    now, out = now or time.time(), []
    for t in ts:
        for r in records(t.data)[-3:]:
            if r.get("text") and now - float(r.get("done_ts") or 0) < EVENT_MIN * 60 and t.status() not in tasks.FINAL:
                out.append({"id": t.id, "status": "auto", "waits_for_finish": False,
                            "attention": f"by rule: {r['text']}" + (f" (instead of waiting for {r['instead']})" if r.get("instead") else ""),
                            "signals": [f"auto:next:{t.id}:{r['key']}"]})
    return out


def say(cfg, t, v, ts):
    """`; N low findings left`, the reviewer's verdicts on open steps, `; by rule ...`: what the rules do next with a settled task (board view `v`) and when, or ""."""
    low = ""
    try:
        low = f"; {low}" if (low := low_left(t.data)) else ""
        low += review_steps.say(cfg, t, v)
        if not review_need.settled(review_steps.without(v)):
            return low
        if not (step := next_of(cfg, t, ts, v)):
            from . import next_merge
            return low + next_merge.say(cfg, t)
        left = step.when - time.time()
        when = f"once this ends: {why}" if (why := held(cfg, t)) else "at the next tick / watch round" if left <= 0 \
            else f"in {int(left) + 1} s, at the next tick / watch round after it"
        return f"{low}; by rule, {when}: {step.what}"
    except Exception:  # noqa: BLE001 - a hint only: the board never fails for it
        return low
