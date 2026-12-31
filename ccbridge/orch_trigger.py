# -*- coding: utf-8 -*-
"""Every `continue` (manual `task continue`, `review apply`'s, the automatic round's) is logged in the task's
decisions.md with what triggered it (REQ-16 C1): the last mechanical op logged since the task's last job ended
(`TRIGGERS`), `auto|manual`, seconds since the job ended and since the trigger, and the Terminal pane that did it
(found by the PTY-host ancestry `refuse_inside_worker` uses). One entry per continue, its body ONE line of
`key=value` pairs joined by `; ` (Eureka's flowstats reads them: keep the keys):

    ## <ISO time> · continue <task id>
    trigger=answer #2; mode=auto; job_end_s=130; trigger_s=125; pane=ccbridge:3; pane_id=<pane dir name>

`trigger=manual (no logged trigger)` when no mechanical op was logged since the job ended; `job_end_s=-` /
`trigger_s=-` / `pane=-` when there is none."""
import contextlib
import datetime
import os
import re
import threading
import time

from . import proctree

# decisions.md ops that are a mechanical step before a continue: an answer, a verify (accept / reject of a candidate),
# a proposed problem accepted / rejected, an orchestrator problem, a new verify, a review round
TRIGGERS = ("answer #", "verify", "reject", "accept problem", "reject problem", "problem add", "set verify",
            "review apply")
NO_TRIGGER = "manual (no logged trigger)"
IN_FLIGHT = 900     # s: an automatic claim older than this (or of a dead pid) no longer holds a manual continue off
CLAIM = "auto_continue"     # task.json: {"job", "pid", "ts", "result"|"manual"[, "auto"]}: this job end was continued once
_HEAD = re.compile(r"^## (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4}) · (.+?)\s*$", re.M)
UNSURE = "(not known)"      # after the op: the ledger call broke off, it may or may not have been made
_BREAK = r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]"        # all that some reader of the book takes for a line's end
_LIKE_HEAD = re.compile(rf"(\A|{_BREAK})(?=##)")
_auto = threading.local()


def body(text, heading=False):
    """`text` as it goes into decisions.md: it may hold a worker's words, so no line of it can pass for an entry's heading (it is
    indented by one blank). `heading`: `op target`, one line."""
    return re.sub(_BREAK, " ", text) if heading else _LIKE_HEAD.sub(r"\1 ", text)


@contextlib.contextmanager
def auto_mode():
    """The automatic round (`orch_auto`): every continue started inside is logged `mode=auto`."""
    prev = getattr(_auto, "on", False)
    _auto.on = True
    try:
        yield
    finally:
        _auto.on = prev


@contextlib.contextmanager
def given(trig, **fields):
    """An automatic continue with a trigger of its own (the restart recovery: `auto: lost-after-restart`, `boot=`,
    `job=`): every continue started inside is logged `trigger=<trig>; mode=auto; <k>=<v>...; pane=..`."""
    prev = getattr(_auto, "given", None)
    _auto.given = (trig, fields)
    try:
        with auto_mode():
            yield
    finally:
        _auto.given = prev


def entries(t):
    """[(epoch seconds, "op target")] of the task's decisions.md, in file order."""
    return [e[:2] for e in entries_text(t)]


def entries_text(t):
    """As `entries`, with each entry's text: [(epoch seconds, "op target", text)]."""
    book, out = t.read("decisions.md"), []
    heads = list(_HEAD.finditer(book))
    for m, end in zip(heads, [n.start() for n in heads[1:]] + [len(book)]):
        try:
            out.append((datetime.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S%z").timestamp(), m.group(2), book[m.end():end]))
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


_since = trigger         # `capture`'s argument `trigger` shadows the name


def last_decision(t, since):
    """Epoch of the last decisions.md entry (of any kind) at or after `since`, None without one."""
    return max((ts for ts, _ in entries(t) if ts >= int(since)), default=None)


def _caller():
    """-> (repo name or "?", pane number, pane dir name) of the Terminal pane whose PTY host runs this process, else
    None. The number: the pane dir is sha256(key, pane) of a key of the host's repo (`termrepos.pane_keys`); else what
    the dir's started.json / state.json say (state.json has no pane number of its own: G-11 F)."""
    from . import orch_base, termlaunch, termrepos, termsess
    try:
        tag = orch_base.pane_host_ancestor()
        if not tag:
            return None
        for d, htag, _start in orch_base._known_pane_hosts().values():
            if htag != tag:
                continue
            st, rec = termsess.read_state(d), _json(d / "started.json")
            repo = next((r for r in (st.get("repo"), rec.get("repo")) if isinstance(r, str) and r), None)
            num = next((n for k in (termrepos.pane_keys(repo) if repo else ()) for n in range(8)
                        if termsess.pane_path(k, n) == d), None)
            if num is None:
                num = next((n for n in (st.get("pane"), rec.get("pane")) if type(n) is int), None)
            return (termlaunch.repo_name(repo) if repo else "?"), num, d.name
    except Exception:  # noqa: BLE001 - attribution only: never fails a decision
        pass
    return None


def _json(path):
    import json
    try:
        with open(path) as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def pane():
    """-> (pane number, pane dir name) of the Terminal pane whose PTY host runs this process, (None, None) else."""
    got = _caller()
    return (got[1], got[2]) if got else (None, None)


def label():
    """`<repo name>:<n>` of the Terminal pane running this process, "-" else (a REQ history row's `pane`)."""
    return attribution().split(";")[0].partition("=")[2]


def attribution():
    """The decision entry's attribution, one line of `key=value`: `pane=<repo name>:<n>; pane_id=<pane dir name>`
    (another person's: `pane=<person>:<repo name>:<n>`)
    when a Terminal pane runs this process (its PTY host an ancestor, as `refuse_inside_worker` finds it), `pane=-`
    otherwise (the board, a job's runner, a shell outside the Terminal tab)."""
    got = _caller()
    if not got:
        return "pane=-"
    name, num, pid = got
    from . import orch_ident
    return f"pane={orch_ident.join(orch_ident.person(), name)}:{'?' if num is None else num}; pane_id={pid}"


def capture(t, auto=False, trigger=None):
    """Before the continue starts anything: what it will log. -> a Logger (`.log(job, lines)` after the start).
    No job end (never ran, held, lost without an end time): no trigger, unless one is given (`trigger` = (text,
    {fields}) or `given(...)`: automatic). A manual continue also claims the job end (`CLAIM`, under the task's
    flock) so the automatic round leaves it alone."""
    trigger = trigger or getattr(_auto, "given", None)
    auto = auto or bool(trigger) or getattr(_auto, "on", False)
    ended, j = job_end(t), t.last_job
    if j is not None and not auto:
        busy = []

        def change(d):
            cur = d.get(CLAIM)
            cur = cur if isinstance(cur, dict) and cur.get("job") == j.id else None
            if cur and in_flight(cur):
                busy.append(1)
            elif not cur or cur.get("pid") == os.getpid() or not in_flight(dict(cur, manual=False)):
                # no other continue is at work: one that was refused leaves its claim, and this one needs its own
                d[CLAIM] = {"job": j.id, "manual": True, "pid": os.getpid(), "ts": time.time()}
                if cur and (cur.get("auto") or not cur.get("manual")):
                    d[CLAIM]["auto"] = True         # the automatic round had its one try at this job end: never `void`
        t.update(change)
        if busy:        # else the automatic start fills max_parallel and this one queues a second continue
            from .orch_base import OrchestratorError
            raise OrchestratorError(f"task {t.id}: the automatic round is continuing it right now; see `ccbridge "
                                    "watch` / `ccbridge task show`")
    if trigger:
        return Logger(t, True, ended, (None, None), given=trigger)
    return Logger(t, auto, ended, _since(t, ended) if ended is not None else (None, None))


def in_flight(claim, now=None):
    """An automatic claim whose process is still at work: no result yet, its pid alive, under IN_FLIGHT s old."""
    if claim.get("manual") or "result" in claim:
        return False
    if (time.time() if now is None else now) - float(claim.get("ts") or 0) > IN_FLIGHT:
        return False
    try:
        proctree.probe(int(claim.get("pid") or 0))
    except (OSError, ValueError):
        return False
    return True


def void(claim):
    """A manual claim whose `task continue` process has exited while the task still sits at that job end: that
    continue was refused (a started or queued one moves the task off it), so it no longer holds the round off."""
    if not claim.get("manual") or claim.get("auto"):
        return False
    try:
        proctree.probe(int(claim.get("pid") or 0))
    except ProcessLookupError:
        return True
    except (OSError, ValueError):
        return False
    return False


class Logger:
    def __init__(self, t, auto, ended, trig, given=None):
        self.t, self.auto, self.ended, self.trig, self.given = t, auto, ended, trig, given

    def line(self, now=None):
        if self.given:
            text, fields = self.given
            return "; ".join([f"trigger={text}", "mode=auto"] + [f"{k}={v}" for k, v in fields.items()]
                             + [attribution()])
        now = time.time() if now is None else now
        op, ts = self.trig
        if ts is not None and self.ended is not None:
            ts = max(ts, self.ended)         # logged in whole seconds: an op just after the end can read as before it
        secs = (lambda x: "-" if x is None else str(max(0, int(round(now - x)))))
        return (f"trigger={op or NO_TRIGGER}; mode={'auto' if self.auto else 'manual'}; job_end_s={secs(self.ended)}; "
                f"trigger_s={secs(ts)}; {attribution()}")

    def log(self, job, lines):
        """Log the continue (once), -> (job, lines) unchanged."""
        from .orch_base import OperationFailed
        try:
            self.t.log_decision("continue", self.t.id, self.line(),
                                "restart recovery (config recover_after_boot)" if self.given else
                                "automatic round (config auto_round)" if self.auto else "", attr=False)
        except (OSError, OperationFailed):      # it is started or queued by now; the store may be down
            pass
        return job, lines


def repo_on(cfg, t):
    """config `auto_round` is true for the task's repo name; when it says nothing, the repository's WORKFLOW.md (off without one)."""
    from . import repoid, workflow_file
    repo = t.data.get("repo") or ""
    said = repoid.setting(cfg.get("auto_round"), repo, strict=False) if repo else False
    return said is True or said is None and workflow_file.get(repo, "auto_round") is True

