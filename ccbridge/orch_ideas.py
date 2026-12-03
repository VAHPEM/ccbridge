# -*- coding: utf-8 -*-
"""Ideas parked for later (spec Round 2): something worth trying that came up during a task or a brainstorm but is out
of its scope. The Factory parks it (`~/.ccbridge/eureka/ideas/I-<n>/idea.json`), later promotes it (records the REQ it
created from it) or drops it with a reason. Factory only: the role gate refuses Eureka (fail-closed). Files are
written only through `eureka_store`.

idea.json: {"id", "repo", "from_task": id|null, "text", "state": "parked"|"promoted"|"dropped", "created",
"created_ts" (exact, for `termalias`), "updated", "req": "REQ-<n>"|null, "why": str|null}. parked -> promoted | dropped; both final."""
import os
import time

from . import eureka_store as store, jobs, tasks
from .orch_base import OrchestratorError
from .orch_goals import _repo
from .orch_problems import MIN_REASON


def idea_park(repo, text, from_task=None) -> dict:
    real = _repo(repo)
    text = (text or "").strip()
    if not text:
        raise OrchestratorError("an idea needs a text (--text)")
    tid = tasks.resolve(from_task).id if from_task else None    # LookupError (exit 2) for an unknown task
    now = jobs.now_iso()
    doc = {"id": store.next_id("idea"), "repo": real, "from_task": tid, "text": text, "state": "parked",
           "created": now, "created_ts": time.time(), "updated": now, "req": None, "why": None}
    return store.create_idea(doc)


def _parked(iid, d, what):
    if d.get("state") != "parked":
        more = f" ({d['req']})" if d.get("req") else (f": {d['why']}" if d.get("why") else "")
        raise OrchestratorError(f"refused: {iid} is already {d.get('state')}{more}; only a parked idea can be {what}")


def idea_promote(idea_id, req_id) -> dict:
    """Record the REQ the Factory created from a parked idea (the same repo's); parked -> promoted."""
    iid = store.resolve_idea(idea_id)
    rid = store.resolve_req(req_id)

    def change(d):
        _parked(iid, d, "promoted")
        r = store.read_req(rid)
        if os.path.realpath(r.get("repo") or "") != d.get("repo"):
            raise OrchestratorError(f"refused: {rid} is a REQ of {r.get('repo')}, {iid} an idea of {d.get('repo')}")
        d.update(state="promoted", req=rid, updated=jobs.now_iso())
    return store.update_idea(iid, change)


def idea_drop(idea_id, why) -> dict:
    """parked -> dropped, with why (>= MIN_REASON characters)."""
    iid = store.resolve_idea(idea_id)
    why = " ".join((why or "").split())
    if len(why) < MIN_REASON:
        raise OrchestratorError(f"refused: --why must say why in at least {MIN_REASON} characters")

    def change(d):
        _parked(iid, d, "dropped")
        d.update(state="dropped", why=why, updated=jobs.now_iso())
    return store.update_idea(iid, change)


def idea_show(idea_id) -> dict:
    return store.read_idea(store.resolve_idea(idea_id))


def idea_list(repo=None, open_only=False) -> list:
    """Every idea, oldest first; `repo`: that repo's; `open_only`: parked ones."""
    want = os.path.realpath(os.path.expanduser(repo)) if repo else None
    return [i for i in store.all_ideas() if (want is None or i.get("repo") == want)
            and (not open_only or i.get("state") == "parked")]
