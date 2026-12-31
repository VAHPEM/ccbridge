# -*- coding: utf-8 -*-
"""`req new --fast`: a question that one run can answer. The same REQ on the same path with steps taken away: no anchor or default needed, a
small budget (`eureka_fast_sessions`, `eureka_fast_usd`: also the most it may ask for), no locked decision rule, a short result. req.json: `fast` = true.
`check_result`: result.md still has a line for each of `LINES`; an `inconclusive` one also names the normal request to file (`NEXT`)."""
import re

from . import eureka_store as store, repoid_now
from .orch_base import OrchestratorError

LINES = {"Measured": "what was measured, with the numbers", "On": "on what (commit, machine, data)",
         "Runs": "how often", "Unknown": "what stays unknown"}
NEXT = "Next request"


def budget(cfg, fast, kind, sessions, usd):
    """The budget a new REQ gets where none is given; refuses a fast discovery and a fast budget above the default."""
    if fast and kind != "experiment":
        raise OrchestratorError("refused: --fast is for an experiment, not a discovery; nothing was created")
    s, u = ("eureka_fast_sessions", "eureka_fast_usd") if fast else ("eureka_budget_sessions", "eureka_budget_usd")
    most, most_usd = cfg.get(s, 2 if fast else 6), cfg.get(u, 5.0 if fast else 20.0)
    sessions, usd = most if sessions is None else sessions, most_usd if usd is None else usd
    if fast and (sessions > most or usd > most_usd):
        raise OrchestratorError(f"refused: a fast request has at most {most} sessions and {most_usd} USD (config {s}, {u}); nothing was "
                                "created. A larger question is a normal request: `req new --kind experiment` without --fast")
    return sessions, usd


def open_normal(real, question, base):
    """The open normal experiment of the repository at `real` that asks `question`: --fast must not go around its rule. Its anchor does not
    count (a fast request needs none), nor its commit unless --base named one (`base`, else None)."""
    def words(q):
        return " ".join((q or "").casefold().split())
    return next((r for r in store.all_reqs() if r.get("state") in store.OPEN and r.get("kind") == "experiment" and not r.get("fast")
                 and words(r.get("question")) == words(question) and base in (None, r.get("base")) and repoid_now.of(r) == real), None)


def no_rule(rid, d):
    if d.get("fast"):
        raise OrchestratorError(f"refused: {rid} is a fast request and takes no rule. It needs one: it is larger than it looked; answer "
                                f"`inconclusive` and name the normal request in a line `{NEXT}:`")


def check_result(rid, d, verdict, text):
    if not d.get("fast"):
        return
    want = dict(LINES, **({NEXT: "the normal request to file: its question"} if verdict == "inconclusive" else {}))
    missing = [f"`{k}:` {what}" for k, what in want.items()
               if not re.search(rf"^[ \t>*#-]*{k}[*]*:[*]*[ \t]*[^\s*]", text, re.I | re.M)]
    if missing:
        raise OrchestratorError(f"refused: the result of the fast request {rid} lacks a line for " + "; ".join(missing))
