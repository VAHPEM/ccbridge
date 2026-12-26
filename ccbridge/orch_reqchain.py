# -*- coding: utf-8 -*-
"""REQ chains: a root REQ and every REQ reachable from it through `follow_up_of`, canceled ones not counted. Up to
`eureka_followups_max` (config, default 3) follow-ups per chain open without Ve's words; the next one, or a budget
above the config default, needs `--approved-by ve --words W`. A sibling (a second follow-up of one REQ) is no longer
refused on its own: it counts inside its chain's limit like any follow-up (the limit bounds what a chain spends,
wherever its REQs branch; the idempotency key already folds a repeated question into the existing REQ).

Also: a result's `next_arms` (validated here, stored on req.json) and the follow-up warning of an inconclusive REQ
(`followup_line`: tick / watch / board, never blocking), cleared by a follow-up REQ or `req ack --no-follow-up`."""

from . import eureka_store as store, jobs, repoid_now
from .orch_base import OrchestratorError
from .orch_problems import MIN_REASON

FOLLOWUPS_DEFAULT = 3


def followups_max(cfg) -> int:
    """config `eureka_followups_max`: a whole number >= 0 (else refused; json.load reads `Infinity` / `NaN` too)."""
    n = (cfg or {}).get("eureka_followups_max", FOLLOWUPS_DEFAULT)
    if isinstance(n, bool) or not isinstance(n, (int, float)) or not 0 <= n < float("inf") or n != int(n):
        raise OrchestratorError("config eureka_followups_max must be a whole number >= 0")
    return int(n)


def _by_id(reqs):
    return reqs if isinstance(reqs, dict) else {r["id"]: r for r in reqs}


def root_of(rid, reqs) -> str:
    """The first REQ of `rid`'s chain (`follow_up_of` walked up; a loop or a missing REQ ends the walk)."""
    reqs, seen = _by_id(reqs), {rid}
    while (reqs.get(rid) or {}).get("follow_up_of") and reqs[rid]["follow_up_of"] not in seen:
        rid = reqs[rid]["follow_up_of"]
        seen.add(rid)
    return rid


def chain(rid, reqs) -> tuple:
    """-> (root, [follow-up REQ ids of the chain, canceled ones left out], in id order)."""
    reqs = _by_id(reqs)
    root = root_of(rid, reqs)
    kids = {}
    for r in reqs.values():
        if r.get("follow_up_of"):
            kids.setdefault(r["follow_up_of"], []).append(r["id"])
    out, todo, seen = [], [root], {root}
    while todo:
        for k in kids.get(todo.pop(), ()):
            if k not in seen:
                seen.add(k)
                todo.append(k)
                if reqs[k].get("state") != "canceled":
                    out.append(k)
    return root, sorted(out, key=lambda i: int(i.split("-")[-1]) if i.split("-")[-1].isdigit() else 0)


def chain_text(root, ids, limit) -> str:
    return f"chain {root} has {len(ids)} follow-up(s)" + (f" ({', '.join(ids)})" if ids else "") + \
        f", limit {limit} (eureka_followups_max)"


def known(real, keys):
    """The REQ (not canceled) of the repository at `real` with one of `keys`: a key has the path in it that the repository had then."""
    return next((r for r in map(store.find_by_key, dict.fromkeys(keys)) if r and repoid_now.of(r) == real), None)


def follow_up(prev_ref, real, sessions, usd, cfg, approved_by, words, number):
    """`req new --follow-up`: a terminal REQ whose verdict is inconclusive, same repo. -> (REQ id, reasons Ve's
    approval is needed so far, his words). `approve` adds the chain limit under `reqs.lock`."""
    if not prev_ref:
        if approved_by or words:
            raise OrchestratorError("--approved-by / --words go with --follow-up (Ve approves a follow-up REQ)")
        return None, [], ""
    prev = store.resolve_req(prev_ref)
    p = store.read_req(prev)
    if p.get("state") not in store.TERMINAL or p.get("verdict") != "inconclusive":
        raise OrchestratorError(f"refused: {prev} is {p.get('state')} with verdict {p.get('verdict')}: a follow-up "
                                "needs a finished REQ whose verdict is inconclusive")
    if repoid_now.of(p) != real:
        raise OrchestratorError(f"refused: {prev} is a REQ of {p.get('repo')}, not of {real}")
    followups_max(cfg)              # a broken config value refuses before anything is written
    need = []
    if sessions > number(cfg.get("eureka_budget_sessions", 6), "eureka_budget_sessions", int) or \
            usd > number(cfg.get("eureka_budget_usd", 20.0), "eureka_budget_usd", float):
        need.append("the budget is above the config default")
    words = (words or "").strip()
    if (approved_by or words) and not (approved_by == "ve" and words):
        raise OrchestratorError("Ve's approval is --approved-by ve --words W (his words, not empty)")
    return prev, need, words


def approve(cfg, prev, need, words):
    """Under `reqs.lock`: the chain of `prev` may hold `eureka_followups_max` follow-ups without Ve's words (canceled
    ones not counted). -> approval record or None."""
    if not prev:
        return None
    limit = followups_max(cfg)
    root, ids = chain(prev, store.all_reqs())
    need = need + ([chain_text(root, ids, limit)] if len(ids) >= limit else [])
    if need and not words:
        raise OrchestratorError("refused: " + "; ".join(need) + ": a follow-up like this needs Ve's approval "
                                "(--approved-by ve --words W)")
    return {"by": "ve", "words": words, "for": need, "at": jobs.now_iso()} if words else None


# --- next arms ------------------------------------------------------------------------------------------------
def next_arms(rj):
    """result.json's optional `next_arms`: a list of objects with a non-empty string `name` (`value` any, `why` a
    string; unknown keys ignored). -> [{"name", "value", "why"}] or None when absent."""
    if not isinstance(rj, dict) or "next_arms" not in rj:
        return None
    arms = rj["next_arms"]
    if not isinstance(arms, list):
        raise OrchestratorError("refused: result.json next_arms must be a list of {\"name\", \"value\", \"why\"}")
    out = []
    for i, a in enumerate(arms, 1):
        if not isinstance(a, dict) or not isinstance(a.get("name"), str) or not a["name"].strip():
            raise OrchestratorError(f"refused: result.json next_arms item {i} needs a non-empty string name")
        why = a.get("why")
        if why is not None and not isinstance(why, str):
            raise OrchestratorError(f"refused: result.json next_arms item {i}: why must be a string")
        out.append({"name": a["name"].strip(), "value": a.get("value"), "why": why})
    return out


def arms_text(arms) -> str:
    return ", ".join(f"{a.get('name')}" + (f"={a['value']}" if a.get("value") is not None else "")
                     for a in arms or () if isinstance(a, dict))


def arm_lines(arms) -> list:
    """`req show`: one line per next arm."""
    return [f"next arm {a.get('name')}" + (f" = {a['value']}" if a.get("value") is not None else "")
            + (f": {a['why']}" if a.get("why") else "") for a in arms or () if isinstance(a, dict)]


# --- the ack's reason for none, the warning --------------------------------------------------------------------
def no_follow_up_reason(reason, none):
    """`req ack --none --no-follow-up WHY`: the reason, at least MIN_REASON characters, with --none only (the REQ's
    verdict, inconclusive, is checked by `req_ack` under the REQ's lock)."""
    if reason is None:
        return None
    why = reason.strip()
    if not none:
        raise OrchestratorError("--no-follow-up goes with --none (no task acts on it and no follow-up REQ opens)")
    if len(why) < MIN_REASON:
        raise OrchestratorError(f"refused: --no-follow-up must say why in at least {MIN_REASON} characters")
    return why


def followup_line(r, reqs, cfg=None):
    """The follow-up warning of REQ `r`, or None: inconclusive with `next_arms`, its chain has follow-ups left, no
    follow-up of it (not canceled) exists and its ack recorded no reason for none. `cfg`: None = config.load()."""
    if r.get("state") not in store.TERMINAL or r.get("verdict") != "inconclusive" or not r.get("next_arms"):
        return None
    if (r.get("ack") or {}).get("no_follow_up"):
        return None
    reqs = _by_id(reqs)
    rid = r["id"]
    if any(x.get("follow_up_of") == rid and x.get("state") != "canceled" for x in reqs.values()):
        return None
    if cfg is None:
        from . import config
        cfg = config.load()
    try:
        limit = followups_max(cfg)
    except OrchestratorError:
        limit = FOLLOWUPS_DEFAULT
    root, ids = chain(rid, reqs)
    if len(ids) >= limit:
        return None
    ack = r.get("ack") or {}
    none = "" if ack and not ack.get("none") else \
        f" or `ccbridge req ack {rid} --none --why ... --no-follow-up \"<why>\"`"      # a task ack: refused
    return (f"{rid}: req_follow_up: inconclusive, next arms {arms_text(r['next_arms'])}; {chain_text(root, ids, limit)}"
            f": open it (`ccbridge req new --follow-up {rid} --repo {r.get('repo')} ...`){none}")


def lines(r, reqs, cfg=None) -> dict:
    """`orch_reqtasks.eureka_items`, merged into the Factory's REQ item (watch / tick key items by REQ id):
    {"req:follow_up": line} or {}. Any REQ, of a plan or none; a plan step marked with it also gets its decision
    warning (`orch_decisions.step_warnings`)."""
    line = followup_line(r, reqs, cfg)
    return {"req:follow_up": line} if line else {}
