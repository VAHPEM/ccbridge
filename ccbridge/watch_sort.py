# -*- coding: utf-8 -*-
"""Which line of `ccbridge watch` wakes its pane: the one table (`TABLE`) that sorts each line into ACT or INFORM.

ACT: somebody has to do something now; `watch --once` prints it and ends. INFORM: no orchestrator has a next action after
it (a rule started or did it, or a rule goes on with the task); `watch_digest` keeps it and shows it later. The first row
that fits wins; no row, or a row that cannot be judged: ACT, so no line is ever lost to a guess.

A row looks at records and at the task's state, not at the words of a line: a worker's text cannot make a line quiet. The one
exception is a question (`way`, docs/design/DISPATCH.md section 5: fixed words): `later` is a delay of `LATER_S` at most.
An INFORM line whose reason is gone (the rule stopped, the job ended, the time is over) is sorted anew each round and is ACT
then: its key in the cursor is another one (`quiet_key`), so it is printed although its digest line was shown."""
import collections
import re
import time

from . import watch_cursor

ACT, INFORM = "act", "inform"
LATER_S = 1800.0        # a question of the way `later` waits this long at most, then it is an ACT line
GOES_S = 3 * 3600.0     # a task that a rule, a review or the queue "has" this long without an end: an ACT line after all
LAND_S = 300.0          # the first merge results of a batch wait this long at most for the others
SETTLED = ("done", "abandoned", "blocked", "proposed", "pending_verification")     # a problem its worker does not work on now

# --- a question: the rules of DISPATCH.md section 5 ---------------------------------------------------------------------
SAID = re.compile(            # the worker says that nothing waits for the answer, or what it does without one
    r"\b(not blocking|no answer (is )?needed|no (reply|action)( is)? needed|nothing (here )?(waits|blocks)|for the record|"
    r"hand-?(off|over)|optional:|neither blocks|stays? as (it is|verified|proposed)|(work|review|code|it) (here )?(is|stands|stays) "
    r"(complete|as)|orchestrator (logs|runs) it|please log|default|unless (you|told)|meanwhile|I('ll| will)? proceed|"
    r"I('m| am) (continuing|carrying on))\b", re.I)
VE = re.compile(r"\bVe('s)? (must|has to|only|alone|decides?|needs? to)\b|\b(password|licen[cs]e|payment|purchase|invoice|"
                r"subscription|sign[- ]?in|log[- ]?in|2FA|sudo|account|publish|make .{0,20}public|budget)\b", re.I)
TOOL = re.compile(r"\bverify('s)?( command)?\b.{0,120}\b(cannot|can't|never|fails?|broken|wrong|does not|doesn't|deselected|"
                  r"exit [1-9]|times? out)\b|\bdeselected\b|\bhook\b.{0,60}\b(refus|block|den)", re.I | re.S)
HARD = re.compile(            # one of these words and it is not for later, whatever else the message says
    r"\b(may I|USD|I (do )?wait|waits?|stopped|outside my write set|allow me|battery|swap|(spec )?conflict|unreachable|time[sd]? ?-?out|"
    r"refuse[sd]?|safeguards|security|untrusted|password|live server|please (run|start|send|chmod|fix|change|log on)|accept P\d+|"
    r"should I build|only you|verify('s)? command|the check|deny|denies|denied|delete)\b", re.I)
MARKS = {"tool": " (the check, not the work)", "ve": " (words for Ve)"}


def way(text):
    """tool | later | ve | now, by the words alone."""
    text = str(text or "")
    if TOOL.search(text):
        return "tool"
    if SAID.search(text) and not HARD.search(text):
        return "later"
    return "ve" if VE.search(text) else "now"


def asked(v):
    """{question id: its way} of a board view. `later` only while its job runs, the worker has another open problem to go on
    with, and it is the task's only question."""
    out = {}
    for q in v.get("questions") or ():
        w = way(q.get("question")) if q.get("kind") == "need_info" else "now"
        if w == "later":
            on = str(q.get("node_id") or "").split(".")[0]
            others = [p for p in v.get("problems") or () if p.get("status") not in SETTLED and p.get("id") != on]
            if v.get("status") != "running" or len(v["questions"]) > 1 or len(others) < (1 if on else 2):
                w = "now"
        out[str(q["id"])] = w
    return out


# --- what a row asks ----------------------------------------------------------------------------------------------------
class Look:
    """One round's view for the rows. `first(item, sig)`: when the pane's watch first kept this line quiet (None: now)."""

    def __init__(self, cfg=None, all_t=None, merging=(), first=None):
        self.cfg, self.all_t, self.merging = cfg or {}, all_t or {}, merging
        self.first = first or (lambda item, sig: None)

    def later(self, item, sig):
        if (item.get("asked") or {}).get(sig.partition(":")[2]) != "later":
            return False
        at = self.first(item, sig)
        return at is None or 0 <= time.time() - at < LATER_S

    def rule_did(self, item, sig):
        """The step of a rule ended well, and it leaves nothing to the orchestrator."""
        from . import next_step
        tid, _, key = sig[len("auto:next:"):].partition(":")
        r = next_step.record(self.all_t[tid].data, key) or {}
        return r.get("ok") is True and not key.startswith("shadow:")

    def applied(self, item, sig):
        """The automatic round applied a review, and each finding's demo reproduced it (or it was skipped by hand)."""
        if not str(item.get("attention") or "").startswith("auto: applied review "):
            return False
        rec = (self.all_t[item["id"]].data.get("reviews") or {}).get(sig[len("auto:review:"):]) or {}
        return not any(str(res).startswith(("not reproduced", "undecided")) for res in (rec.get("findings") or {}).values())

    def _still(self, item, sig):
        at = self.first(item, sig)
        return at is None or 0 <= time.time() - at < GOES_S

    def _calm(self, t):
        """Can a rule act on `t` at all: its job ended by itself, everything settled, nothing open, no reason to hold it back."""
        from . import next_step, orch_auto
        return t.last_job is not None and t.last_job.status() in next_step.ENDED and not orch_auto.held_back(t) \
            and next_step._calm(self.cfg, t, next_step._ledger(self.cfg, t))

    def goes_on(self, item, sig):
        """Something that ends with a line of its own, or a rule, has the settled task: a queue, an open review, the next step."""
        from . import next_merge, next_step, orch_auto, review_need, tasks
        t = self.all_t[item["id"]]
        if t.status() not in ("review", "needs_orchestrator") or orch_auto.held_back(t) or not self._still(item, sig):
            return False
        if any(str(res).startswith("undecided") for rec in (t.data.get("reviews") or {}).values()
               for res in (rec.get("findings") or {}).values()):
            return False                    # the orchestrator's to settle
        ts = list(self.all_t.values())
        if item.get("waits_for_finish") and (
                t.id in self.merging or any(r.status() not in tasks.FINAL for r in review_need.reviews_of(t.id, ts))):
            return True
        if next_step.next_of(self.cfg, t, ts):
            return True
        return self._calm(t) and next_merge.said(self.cfg, t).startswith(("in the merge queue by rule", "goes into the merge queue by rule", "did not merge ("))

    def sent_back(self, item, sig):
        """What did not merge goes, or went, back to its worker by rule."""
        from . import next_back, next_step
        t, (_, state, rest) = self.all_t[item["id"]], sig.split(":", 2)
        cause = {"conflict": "conflict", "failed": "red"}[state]
        if (next_step.record(t.data, f"{next_back.PREFIX}{cause}:{rest.rpartition(':')[2]}") or {}).get("ok") is True:
            return True
        return next_back.said(self.cfg, t).startswith("did not merge (") and self._still(item, sig) and self._calm(t)

    def review_over(self, item, sig):
        t = self.all_t.get(item["id"])
        return t is not None and bool(t.data.get("review_of")) and t.status() == "done"


def _says(start):
    return lambda look, item, sig: str(item.get("attention") or "").startswith(start)


# what: the line; sig: how its signal begins; only: (look, item, sig) -> does the row fit (None: always); sort
Row = collections.namedtuple("Row", "what sig only sort")
TABLE = (
    Row("a question that says that nothing waits for it", "q:", Look.later, INFORM),
    Row("a question", "q:", None, ACT),
    Row("a candidate to check by hand", "v:", None, ACT),
    Row("a problem that a worker proposes", "p:", None, ACT),
    Row("a waiting task's job started", "started:", None, INFORM),
    Row("a job waits for the usage limit and goes on by itself", "usage:", None, INFORM),
    Row("a token alert", "tokens:", None, ACT),
    Row("a finding of the token audit", "audit:", None, ACT),
    Row("a rule started or closed a review, queued a merge, sent work back", "auto:next:", Look.rule_did, INFORM),
    Row("a step by rule that was refused, or only recorded", "auto:next:", None, ACT),
    Row("the automatic round applied a review", "auto:review:", Look.applied, INFORM),
    Row("an applied review with a finding that was not reproduced", "auto:review:", _says("auto: applied review "), ACT),
    Row("the automatic round continued a task", "auto:continue:", _says("auto: continued "), INFORM),
    Row("the short path's second try started", "auto:small:", _says("auto: the local attempt did not pass ("), INFORM),
    Row("any other automatic step: it failed, or a step or merge waits", "auto:", None, ACT),
    Row("a settled task that a rule, a review or the queue has", "state:", Look.goes_on, INFORM),
    Row("a task that ended, stalled, failed or waits for its finish", "state:", None, ACT),
    Row("a review is needed and a rule starts it, or it runs", "review:", Look.goes_on, INFORM),
    Row("a review is needed, or no further one", "review:", None, ACT),
    Row("merged: main is to be scanned and pushed", "merge:done:", None, ACT),
    Row("a conflict that a rule sends back", "merge:conflict:", Look.sent_back, INFORM),
    Row("a red merge that a rule sends back", "merge:failed:", Look.sent_back, INFORM),
    Row("any other merge result", "merge:", None, ACT),
    Row("a plan's decision warning", "decision:", None, ACT),
    Row("a plan without an owner", "plan:", None, ACT),
    Row("a request's event", "req:", None, ACT),
    Row("a locked goal", "goal:", None, ACT),
    Row("a pane that an error stopped", "pane:", None, ACT),
    Row("what a restart left", "recover:", None, ACT),
    Row("a watched review task is over", "end:", Look.review_over, INFORM),
    Row("a watched task is over", "end:", None, ACT),
    Row("Stop all or a pause", "halt:", None, ACT),
    Row("a next plan is free", "nextplan:", None, ACT),
    Row("a WORKFLOW.md that is refused", "workflow:", None, ACT),
    Row("a message", "msg:", None, ACT),
    Row("a reply is due", "reply:", None, ACT),
    Row("Ve answered", "answer:", None, ACT),
)


def sort(look, item, sig):
    """ACT or INFORM for one signal of a board item."""
    try:
        for row in TABLE:
            if str(sig).startswith(row.sig) and (row.only is None or row.only(look, item, sig)):
                return row.sort
    except Exception:  # noqa: BLE001 - what cannot be judged wakes the pane
        pass
    return ACT


CLOSED = "~closed:"


def key_of(look, item, sig):
    """`watch_cursor.item_key`; a task's state line also names the last review of it that a rule closed. That close is INFORM
    because the state line says what comes next: told before the review (or while it lasted), it is new again after it."""
    key = watch_cursor.item_key(item, sig)
    t = look.all_t.get(item["id"]) if str(sig).startswith("state:") else None
    if t is None:
        return key
    from . import orch_auto, review_need, tasks
    over = [(watch_cursor._num(r.data[orch_auto.REVIEW_CLAIM].get("ts")), r.id) for r in review_need.reviews_of(t.id, look.all_t.values())
            if isinstance(r.data.get(orch_auto.REVIEW_CLAIM), dict) and r.status() in tasks.FINAL]
    return f"{key}{CLOSED}{max(over)[1]}" if over else key


def quiet_key(key):
    """The cursor key of a line while it is INFORM: one, whichever review was closed meanwhile."""
    return key.partition(CLOSED)[0] + "~inform"


def landing(now=None):
    """The tasks of a batch that is on main while not all of its results are written: their lines wait for the last one, so
    a batch wakes its orchestrator once. `LAND_S` at most: a runner that died costs no event."""
    from . import mergeq
    now, out = time.time() if now is None else now, set()
    try:
        for _name, st in mergeq.states():
            b = st.get("running") or {}
            at = (b.get("ff") or {}).get("ts")
            if at and 0 <= now - float(at) < LAND_S and mergeq.in_batch(st):
                out.update(e["task"] for e in b.get("entries") or ())
    except Exception:  # noqa: BLE001 - then nothing waits
        return set()
    return out
