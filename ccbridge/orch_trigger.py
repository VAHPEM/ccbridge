# -*- coding: utf-8 -*-
"""Every `continue` (manual `task continue`, `review apply`'s, the automatic round's) is logged in the task's
decisions.md with what triggered it (REQ-16 C1): the last mechanical op logged since the task's last job ended
(`TRIGGERS`), `auto|manual`, seconds since the job ended and since the trigger, and the Terminal pane that did it
(found by the PTY-host ancestry `refuse_inside_worker` uses). One entry per continue, its body ONE line of
`key=value` pairs joined by `; ` (Eureka's flowstats reads them: keep the keys):

    ## <ISO time> · continue <task id>
    trigger=answer #2; mode=auto; job_end_s=130; trigger_s=125; pane=3; pane_id=<pane dir name>

`trigger=manual (no logged trigger)` when no mechanical op was logged since the job ended; `job_end_s=-` /
`trigger_s=-` / `pane=-` when there is none."""
import contextlib
import datetime
import os
import re
import threading
import time

# decisions.md ops that are a mechanical step before a continue: an answer, a verify (accept / reject of a candidate),
# a proposed problem accepted / rejected, an orchestrator problem, a new verify, a review round
TRIGGERS = ("answer #", "verify", "reject", "accept problem", "reject problem", "problem add", "set verify",
            "review apply")
NO_TRIGGER = "manual (no logged trigger)"
IN_FLIGHT = 900     # s: an automatic claim older than this (or of a dead pid) no longer holds a manual continue off
CLAIM = "auto_continue"     # task.json: {"job", "pid", "ts", "result"|"manual"}: this job end was continued once
_HEAD = re.compile(r"^## (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4}) · (.+?)\s*$", re.M)
_auto = threading.local()


@contextlib.contextmanager
def auto_mode():
    """The automatic round (`orch_auto`): every continue started inside is logged `mode=auto`."""
    prev = getattr(_auto, "on", False)
    _auto.on = True
    try:
        yield
    finally:
        _auto.on = prev


def entries(t):
    """[(epoch seconds, "op target")] of the task's decisions.md, in file order."""
    out = []
    for m in _HEAD.finditer(t.read("decisions.md")):
        try:
            out.append((datetime.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S%z").timestamp(), m.group(2)))
        except ValueError:
            continue
    return out


def _op(head):
    """`answer #2 P3` -> `answer #2`; `accept problem P4` -> `accept`; None for a non-trigger op."""
    if head.startswith("answer #"):
        return " ".join(head.split(" ")[:2])
    for op in sorted(TRIGGERS, key=len, reverse=True):      # `reject problem` before `reject`
        if head == op or head.startswith(op + " "):
            return "accept" if op == "accept problem" else op
    return None


def job_end(t):
    """The end time (epoch) of the task's last job, None without one or while it has not ended."""
    j = t.last_job
    ts = (j.meta.get("ended_ts") if j else None)
    return float(ts) if ts else None


def trigger(t, since=None):
    """-> (op name, its epoch) of the last trigger op logged at or after `since` (default: the last job's end);
    (None, None) without one."""
    since = job_end(t) if since is None else since
    found = (None, None)
    for ts, head in entries(t):
        if since is not None and ts < int(since):     # decisions.md has whole seconds
            continue
        op = _op(head)
        if op:
            found = (op, ts)
    return found


def last_decision(t, since):
    """Epoch of the last decisions.md entry (of any kind) at or after `since`, None without one."""
    return max((ts for ts, _ in entries(t) if ts >= int(since)), default=None)


def pane():
    """-> (pane number, pane dir name) of the Terminal pane whose PTY host runs this process, (None, None) else."""
    from . import orch_base, termsess
    try:
        tag = orch_base.pane_host_ancestor()
        if not tag:
            return None, None
        for d, htag, _start in orch_base._known_pane_hosts().values():
            if htag == tag:
                return termsess.read_state(d).get("pane"), d.name
    except Exception:  # noqa: BLE001 - attribution only: never fails a continue
        pass
    return None, None


def capture(t, auto=False):
    """Before the continue starts anything: what it will log. -> a Logger (`.log(job, lines)` after the start).
    No job end (never ran, held, lost without an end time): no trigger. A manual continue also claims the job end
    (`CLAIM`, under the task's flock) so the automatic round leaves it alone."""
    auto = auto or getattr(_auto, "on", False)
    ended, j = job_end(t), t.last_job
    if j is not None and not auto:
        busy = []

        def change(d):
            cur = d.get(CLAIM)
            if not (isinstance(cur, dict) and cur.get("job") == j.id):
                d[CLAIM] = {"job": j.id, "manual": True, "pid": os.getpid(), "ts": time.time()}
            elif in_flight(cur):
                busy.append(1)
        t.update(change)
        if busy:        # else the automatic start fills max_parallel and this one queues a second continue
            from .orch_base import OrchestratorError
            raise OrchestratorError(f"task {t.id}: the automatic round is continuing it right now; see `ccbridge "
                                    "watch` / `ccbridge task show`")
    return Logger(t, auto, ended, trigger(t, ended) if ended is not None else (None, None))


def in_flight(claim, now=None):
    """An automatic claim whose process is still at work: no result yet, its pid alive, under IN_FLIGHT s old."""
    if claim.get("manual") or "result" in claim:
        return False
    if (time.time() if now is None else now) - float(claim.get("ts") or 0) > IN_FLIGHT:
        return False
    try:
        os.kill(int(claim.get("pid") or 0), 0)
    except (OSError, ValueError):
        return False
    return True


def void(claim):
    """A manual claim whose `task continue` process has exited while the task still sits at that job end: that
    continue was refused (a started or queued one moves the task off it), so it no longer holds the round off."""
    if not claim.get("manual"):
        return False
    try:
        os.kill(int(claim.get("pid") or 0), 0)
    except ProcessLookupError:
        return True
    except (OSError, ValueError):
        return False
    return False


class Logger:
    def __init__(self, t, auto, ended, trig):
        self.t, self.auto, self.ended, self.trig = t, auto, ended, trig

    def line(self, now=None):
        now = time.time() if now is None else now
        op, ts = self.trig
        num, pid = pane()
        secs = (lambda x: "-" if x is None else str(max(0, int(round(now - x)))))
        return (f"trigger={op or NO_TRIGGER}; mode={'auto' if self.auto else 'manual'}; job_end_s={secs(self.ended)}; "
                f"trigger_s={secs(ts)}; pane={'-' if num is None else num}"
                + (f"; pane_id={pid}" if pid else ""))

    def log(self, job, lines):
        """Log the continue (once), -> (job, lines) unchanged."""
        try:
            self.t.log_decision("continue", self.t.id, self.line(),
                                "automatic round (config auto_round)" if self.auto else "")
        except OSError:
            pass
        return job, lines


def repo_on(cfg, t):
    """config `auto_round` is true for the task's repo name (off by default)."""
    from .mergeq import name_of
    repo = t.data.get("repo") or ""
    return bool(repo) and (cfg.get("auto_round") or {}).get(name_of(repo)) is True

