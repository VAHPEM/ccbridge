# -*- coding: utf-8 -*-
"""Requests to Eureka (REQ): creation (validation, idempotency key, base commit), the A2A transitions, the locked
decision rule, the analysis, the result checks, the Factory's single ack, observations, and opening / closing the
repo's Eureka pane (docs/design/EUREKA.md). Files are written only through `eureka_store`.

Seams the tests patch: `_open_pane` (lazy `eureka_pane`) and `_analyze` (lazy `eureka_analyze`)."""
import hashlib
import json
import math
import os
import time

from . import eureka_role, eureka_store as store, jobs, tasks, worktree
from .orch_base import OperationFailed, OrchestratorError
from .eureka_store import RULE_KEYS, check_rule  # noqa: F401 - the pure rule schema lives in the store
from .orch_problems import MIN_REASON
from .orch_trigger import label as _label    # the caller's pane in history / ack rows (G-11 F)

KINDS = ("discovery", "experiment")
VERDICTS = ("adopt", "adopt_conditional", "reject", "inconclusive")


def req_key(kind, repo, anchor, question, base) -> str:
    q = " ".join((question or "").casefold().split())
    return hashlib.sha256("\0".join([kind, os.path.realpath(repo), anchor or "", q, base]).encode("utf-8")).hexdigest()


def _repo(repo):
    real = os.path.realpath(os.path.expanduser(repo or ""))
    if not repo or not os.path.isdir(real) or not worktree.is_repo(real):
        raise OrchestratorError(f"not a git repository: {repo}")
    return real


def _commit(real, base):
    rev = base or "HEAD"
    p = worktree.git(["rev-parse", "--verify", "-q", f"{rev}^{{commit}}"], real, check=False)
    if p.returncode != 0 or not p.stdout.strip():
        raise OrchestratorError(f"base {rev} is not a commit of {real}" if base else f"{real} has no commit yet")
    return p.stdout.strip()


def _text(value, what):
    if not (value or "").strip():
        raise OrchestratorError(f"{what} is empty")
    return value


def _number(value, what, kind):
    """A budget: int sessions >= 1 / float usd > 0 (bools, nan, inf and fractions of a session refused)."""
    ok = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value > 0
    if not ok or (kind is int and value != int(value)):
        raise OrchestratorError(f"{what} must be {'a whole number >= 1' if kind is int else 'a number above 0'}")
    return kind(value)


def _follow_up(prev_ref, real, sessions, usd, cfg, approved_by, words):
    """A follow-up of a terminal REQ whose verdict is inconclusive, same repo. -> (REQ id, reasons Ve's approval is
    needed so far, his words). A follow-up of a follow-up, or a budget above the config default, needs Ve's approval
    (`approved_by` "ve" + his `words`); `_approve` adds the sibling check under `reqs.lock`."""
    if not prev_ref:
        if approved_by or words:
            raise OrchestratorError("--approved-by / --words go with --follow-up (Ve approves a follow-up REQ)")
        return None, [], ""
    prev = store.resolve_req(prev_ref)
    p = store.read_req(prev)
    if p.get("state") not in store.TERMINAL or p.get("verdict") != "inconclusive":
        raise OrchestratorError(f"refused: {prev} is {p.get('state')} with verdict {p.get('verdict')}: a follow-up "
                                "needs a finished REQ whose verdict is inconclusive")
    if os.path.realpath(p.get("repo") or "") != real:
        raise OrchestratorError(f"refused: {prev} is a REQ of {p.get('repo')}, not of {real}")
    need = []
    if p.get("follow_up_of"):
        need.append(f"{prev} is itself a follow-up of {p['follow_up_of']}")
    if sessions > _number(cfg.get("eureka_budget_sessions", 6), "eureka_budget_sessions", int) or \
            usd > _number(cfg.get("eureka_budget_usd", 20.0), "eureka_budget_usd", float):
        need.append("the budget is above the config default")
    words = (words or "").strip()
    if (approved_by or words) and not (approved_by == "ve" and words):
        raise OrchestratorError("Ve's approval is --approved-by ve --words W (his words, not empty)")
    return prev, need, words


def _approve(prev, need, words):
    """Under `reqs.lock`: at most one follow-up per inconclusive REQ without Ve's words (F02: another follow-up of
    `prev` that is not canceled counts, siblings as well as a chain). -> approval record or None."""
    if not prev:
        return None
    sibs = sorted(r["id"] for r in store.all_reqs() if r.get("follow_up_of") == prev and r.get("state") != "canceled")
    need = need + ([f"{prev} already has a follow-up ({', '.join(sibs)})"] if sibs else [])
    if need and not words:
        raise OrchestratorError("refused: " + "; ".join(need) + ": a follow-up like this needs Ve's approval "
                                "(--approved-by ve --words W)")
    return {"by": "ve", "words": words, "for": need, "at": jobs.now_iso()} if words else None


def req_new(cfg, repo, kind, question, decision, goal=None, from_task=None, base=None, budget_sessions=None,
            budget_usd=None, default=None, blocks=(), follow_up=None, approved_by=None, words=None):
    """-> (req.json, created, lines). An existing REQ with the same key (not canceled) is returned instead.
    `follow_up`: the inconclusive REQ this one follows (see `_follow_up`; recorded as `follow_up_of`)."""
    real = _repo(repo)
    if kind not in KINDS:
        raise OrchestratorError(f"--kind must be one of {', '.join(KINDS)}")
    _text(question, "--question")
    _text(decision, "--decision")
    gid = store.resolve_goal(goal) if goal else None
    if gid:
        g = store.read_goal(gid)
        if g.get("repo") != real:
            raise OrchestratorError(f"refused: {gid} is a goal of {g.get('repo')}, not of {real}")
        if g.get("state") == "superseded":
            raise OrchestratorError(f"refused: {gid} is superseded by {g.get('superseded_by')}")
    tid = tasks.resolve(from_task).id if from_task else None
    if kind == "discovery" and not (gid and store.read_goal(gid).get("state") == "locked"):
        raise OrchestratorError("refused: a discovery REQ needs a locked goal (--goal G; `ccbridge goal lock G`)")
    if kind == "discovery" and store.read_goal(gid).get("exit") != "research":
        raise OrchestratorError(f"refused: {gid} was locked with exit {store.read_goal(gid).get('exit')}: a discovery "
                                "REQ needs a goal locked with --exit research (a build goal goes straight to the "
                                "Factory)")
    if kind == "experiment" and not ((tid or gid) and (default or "").strip()):
        raise OrchestratorError("refused: an experiment REQ needs --from-task T or --goal G, and --default D (what "
                                "the Factory does when the answer is inconclusive)")
    sessions = _number(cfg.get("eureka_budget_sessions", 6) if budget_sessions is None else budget_sessions,
                       "--budget-sessions", int)
    usd = _number(cfg.get("eureka_budget_usd", 20.0) if budget_usd is None else budget_usd, "--budget-usd", float)
    prev, need, words = _follow_up(follow_up, real, sessions, usd, cfg, approved_by, words)
    blocked = [tasks.resolve(b).id for b in (blocks or ())]
    sha = _commit(real, base)
    key = req_key(kind, real, (tid or gid or "") + (f"+follow-up:{prev}" if prev else ""), question, sha)
    with store.reqs_lock():
        found = store.find_by_key(key)
        if found is None:
            approval = _approve(prev, need, words)
            now = jobs.now_iso()
            doc = {"id": store.next_id("req"), "key": key, "kind": kind, "repo": real, "question": question,
                   "decision": decision, "goal": gid, "from_task": tid, "base": sha,
                   "budget": {"sessions": sessions, "usd": usd}, "default": default or None, "blocks": blocked,
                   "state": "submitted", "created": now, "created_ts": time.time(), "updated": now,
                   "history": [{"at": now, "from": None, "to": "submitted", "actor": "factory", "why": "req new",
                                "pane": _label()}],
                   "verdict": None, "override": None, "ack": None, "tasks": [], "rule_sha256": None,
                   "analysis_sha256": None, "input": [], "follow_up_of": prev, "approval": approval}
            store.create_req(doc)
    pane = _open_pane(cfg, real)
    if found is not None:
        return found, False, [f"existing {found['id']} ({found['state']})", pane]
    return doc, True, [f"{doc['id']} created (submitted)", pane]


def _open_pane(cfg, repo) -> str:
    from . import eureka_pane
    try:
        return f"Eureka pane of {os.path.basename(repo)}: {eureka_pane.ensure_open(cfg, repo)}"
    except eureka_pane.PaneError as e:
        return f"WARNING: no Eureka pane: {e} (`ccbridge eureka open --repo {repo}` once fixed)"


# --- transitions --------------------------------------------------------------------------------
def _from(rid, want, what):
    """A `_check` that refuses unless the REQ is in state `want` (take and reply both lead to working)."""
    def check(d):
        if d.get("state") != want:
            raise OrchestratorError(f"refused: {rid} is {d.get('state')}; `req {what}` needs {want}")
    return check


def req_take(req_id) -> dict:
    rid = store.resolve_req(req_id)
    return store.transition(rid, "working", "eureka", "req take", _check=_from(rid, "submitted", "take"))


def req_ask(req_id, question) -> dict:
    _text(question, "--question")
    entry = {"at": jobs.now_iso(), "question": question, "answer": None}
    return store.transition(store.resolve_req(req_id), "input_required", "eureka", "req ask",
                            _check=lambda d: d.setdefault("input", []).append(entry))


def req_reply(req_id, answer) -> dict:
    _text(answer, "--answer")

    rid = store.resolve_req(req_id)

    def check(d):
        _from(rid, "input_required", "reply")(d)
        pending = [i for i in d.get("input") or [] if i.get("answer") is None]
        if pending:
            pending[-1]["answer"] = answer
    return store.transition(rid, "working", "factory", "req reply", _check=check)


def req_fail(req_id, why) -> dict:
    return store.transition(store.resolve_req(req_id), "failed", "eureka", _text(why, "--why"))


def req_reject(req_id, why) -> dict:
    return store.transition(store.resolve_req(req_id), "rejected", "eureka", _text(why, "--why"))


def req_cancel(req_id, why, actor) -> dict:
    return store.transition(store.resolve_req(req_id), "canceled", actor, _text(why, "--why"))


# --- rule, analysis, result ---------------------------------------------------------------------
def req_rule(req_id, rule_text) -> str:
    """Lock the decision rule of an open REQ (once; an experiment needs one, a discovery may lock one for the tests it
    runs, C2); submitted -> working. -> sha256 of rule.json."""
    eureka_role.require("eureka", "req rule")
    rid = store.resolve_req(req_id)
    try:
        rule = json.loads(rule_text or "")
    except ValueError as e:
        raise OrchestratorError(f"refused: rule.json is not JSON: {e}")
    probs = check_rule(rule)
    if probs:
        raise OrchestratorError("refused: invalid rule: " + "; ".join(probs))
    sha = store.sha256_text(rule_text)
    path = store.req_dir(rid) / "rule.json"

    def change(d):
        if d.get("state") not in store.OPEN:
            raise OrchestratorError(f"refused: {rid} is {d.get('state')}")
        if d.get("rule_sha256"):
            raise OrchestratorError(f"refused: the rule of {rid} is already locked (sha256 {d['rule_sha256']})")
        store.write_file(path, rule_text, mode=0o444)
        d["rule_sha256"] = sha
        if d["state"] == "submitted":
            d["state"] = "working"
            d.setdefault("history", []).append({"at": jobs.now_iso(), "from": "submitted", "to": "working",
                                                "actor": "eureka", "why": "rule locked"})
    store.update_req(rid, change)
    return sha


def _locked_rule(rid, d):
    path = store.req_dir(rid) / "rule.json"
    if not d.get("rule_sha256") or not path.is_file():
        raise OrchestratorError(f"refused: {rid} has no locked rule (`ccbridge req rule {rid} --file rule.json`)")
    if store.sha256_file(path) != d["rule_sha256"]:
        raise OrchestratorError(f"refused: rule.json of {rid} does not match its locked sha256")
    return json.loads(path.read_text(encoding="utf-8"))


def _analyze(rule, runs_text) -> dict:
    from . import eureka_analyze
    return eureka_analyze.analyze(rule, eureka_analyze.parse_runs(runs_text))


def req_analyze(req_id, runs_text) -> dict:
    """Run the analysis of runs.jsonl against the locked rule; analysis.json written (open REQs only)."""
    rid = store.resolve_req(req_id)
    d = store.read_req(rid)
    if d.get("state") not in store.OPEN:
        raise OrchestratorError(f"refused: {rid} is {d.get('state')}")
    rule = _locked_rule(rid, d)
    try:
        analysis = dict(_analyze(rule, runs_text or ""))
    except ValueError as e:
        raise OrchestratorError(f"refused: malformed runs: {e}")
    analysis["rule_sha256"] = d["rule_sha256"]
    analysis["runs_sha256"] = store.sha256_text(runs_text or "")
    text = json.dumps(analysis, indent=2, ensure_ascii=False, sort_keys=True) + "\n"

    def change(cur):
        if cur.get("state") not in store.OPEN or cur.get("rule_sha256") != analysis["rule_sha256"]:
            raise OrchestratorError(f"refused: {rid} changed while analysing ({cur.get('state')})")
        store.write_file(store.req_dir(rid) / "analysis.json", text)
        cur["analysis_sha256"] = store.sha256_text(text)
    store.update_req(rid, change)
    return analysis


def req_result(req_id, verdict, result_md, result_json=None, override_why=None, evidence=None) -> dict:
    """-> completed. An experiment needs its locked rule; a discovery uses its rule when it locked one (C2), else
    completes with its spec. Method stats: an analysis.json made against it, and a verdict other than its
    `suggested_verdict` needs `override_why` (>= MIN_REASON characters), except inconclusive while the analysis says
    `continue` (stopping early, on budget, may always be inconclusive); adopt / reject while it says `continue` (an
    intermediate look that did not decide) need the override too. Method judgment: no analysis; `evidence` (what was
    shown, who judged, the choice) is copied to evidence/judgment.md and the verdict is free."""
    eureka_role.require("eureka", "req result")
    rid = store.resolve_req(req_id)
    if verdict not in VERDICTS:
        raise OrchestratorError(f"--verdict must be one of {', '.join(VERDICTS)}")
    _text(result_md, "result.md")
    rj = None
    if result_json is not None:
        try:
            rj = json.loads(result_json)
        except ValueError as e:
            raise OrchestratorError(f"refused: result.json is not JSON: {e}")
        if not isinstance(rj, dict) or rj.get("verdict", verdict) != verdict:
            raise OrchestratorError("refused: result.json must be an object whose verdict is --verdict")
    why = (override_why or "").strip()
    if override_why is not None and len(why) < MIN_REASON:
        raise OrchestratorError(f"refused: --why must say why in at least {MIN_REASON} characters")
    if evidence is not None:
        _text(evidence, "the judgment evidence")
    rd = store.req_dir(rid)
    extra = {}

    def check(d):
        ruled = d.get("kind") == "experiment" or d.get("rule_sha256")
        method = store.rule_defaults(_locked_rule(rid, d))["method"] if ruled else None
        if evidence is not None and method != "judgment":
            raise OrchestratorError(f"refused: --evidence is for a REQ whose rule has method judgment "
                                    f"({rid}: {method or d.get('kind')})")
        if method == "judgment":
            if evidence is None:
                raise OrchestratorError(f"refused: {rid} is judged (rule method judgment): give --evidence FILE "
                                        "(what was shown, who judged, the choice)")
            store.write_file(rd / "evidence" / "judgment.md", evidence)
            extra["judgment_sha256"] = store.sha256_text(evidence)
        elif method == "stats":
            path = rd / "analysis.json"
            if not path.is_file() or not d.get("analysis_sha256"):
                raise OrchestratorError(f"refused: {rid} has no analysis (`ccbridge eureka analyze {rid} --runs F`)")
            if store.sha256_file(path) != d["analysis_sha256"]:
                raise OrchestratorError(f"refused: analysis.json of {rid} does not match its recorded sha256")
            a = jobs.read_json(path, {}) or {}
            if a.get("rule_sha256") != d["rule_sha256"]:
                raise OrchestratorError(f"refused: the analysis of {rid} was made against another rule")
            suggested = a.get("suggested_verdict")
            early = verdict == "inconclusive" and suggested == "continue"     # stopping early: no override needed
            if verdict != suggested and (why or not early):
                if not why and suggested == "continue":
                    raise OrchestratorError(f"refused: the analysis of {rid} says continue (an intermediate look "
                                            "that did not decide: run to the next look), or give --override --why "
                                            f"(at least {MIN_REASON} characters)")
                if not why:
                    raise OrchestratorError(f"refused: the analysis suggests {suggested}, not {verdict}: give "
                                            f"--override --why (at least {MIN_REASON} characters)")
                extra["override"] = {"why": why, "suggested": suggested}
        store.write_file(rd / "result.md", result_md)
        if rj is not None:
            store.write_file(rd / "result.json", json.dumps(rj, indent=2, ensure_ascii=False) + "\n")
        d.update(extra)
    return store.transition(rid, "completed", "eureka", why or "req result", _check=check, verdict=verdict)


# --- the Factory's side -------------------------------------------------------------------------
def _ack_line(ack):
    who = f"task {ack['task']}" if ack.get("task") else "none"
    return f"already acked {ack.get('at')}: {who}: {ack.get('why')}"


def req_ack(req_id, task_id=None, why="") -> dict:
    """Once per terminal REQ: the Factory says which task acts on it (or none). A second ack is refused, naming the
    first. -> req.json."""
    eureka_role.require("factory", "req ack")
    rid = store.resolve_req(req_id)
    _text(why, "--why")
    t = tasks.resolve(task_id) if task_id else None
    if t is not None and t.data.get("req"):
        raise OrchestratorError(f"refused: task {t.id} is an Eureka task ({t.data['req']}); ack with the Factory "
                                "task that acts on the answer, or --none")

    def change(d):
        if d.get("ack"):
            raise OrchestratorError(_ack_line(d["ack"]))
        if d.get("state") not in store.TERMINAL:
            raise OrchestratorError(f"refused: {rid} is {d.get('state')}; ack only a finished REQ")
        d["ack"] = {"task": t.id if t else None, "none": t is None, "at": jobs.now_iso(), "why": why, "pane": pane}
    pane = _label()
    d = store.update_req(rid, change)
    if t is not None:       # after req.lock is released (no task.lock under an Eureka lock)
        t.log_decision("req ack", rid, f"{rid} {d.get('state')} verdict {d.get('verdict')}: acted on by this task",
                       why)
    from . import orch_reqtasks         # the ack releases the REQ's waiting tasks (tick starts them); task.lock only
    d["released"] = orch_reqtasks.release_waiting(None, only_req=rid)
    return d


def req_observe(req_id, metric, value, task_id=None) -> dict:
    rid = store.resolve_req(req_id)
    _text(metric, "--metric")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise OrchestratorError("--value must be a finite number")
    tid = tasks.resolve(task_id).id if task_id else None
    line = {"at": jobs.now_iso(), "metric": metric.strip(), "value": float(value), "task": tid}

    def change(d):
        if d.get("state") != "completed":
            raise OrchestratorError(f"refused: {rid} is {d.get('state')}; observations follow a completed REQ")
        store._append(store.req_dir(rid) / "observations.jsonl", json.dumps(line, ensure_ascii=False) + "\n")
    store.update_req(rid, change)
    return line


def req_list(repo=None, open_only=False) -> list:
    want = os.path.realpath(os.path.expanduser(repo)) if repo else None
    return [r for r in store.all_reqs() if (want is None or r.get("repo") == want)
            and (not open_only or r.get("state") in store.OPEN)]


def req_show(req_id) -> dict:
    rid = store.resolve_req(req_id)
    d = dict(store.read_req(rid))
    rd = store.req_dir(rid)
    d["dir"] = str(rd)
    d["files"] = sorted(p.name for p in rd.iterdir() if not p.name.endswith(".lock") and ".tmp" not in p.name)
    return d


# --- the pane -----------------------------------------------------------------------------------
def eureka_open(cfg, repo) -> str:
    real = _repo(repo)
    from . import eureka_pane
    try:
        return f"Eureka pane of {os.path.basename(real)}: {eureka_pane.ensure_open(cfg, real)}"
    except eureka_pane.PaneError as e:
        raise OperationFailed(f"no Eureka pane for {real}: {e}")


def eureka_restart(cfg, repo) -> str:
    real = _repo(repo)            # the page's Restart, from the CLI (resume); a board refusal: OrchestratorError
    from . import eureka_pane
    try:
        return f"Eureka pane of {os.path.basename(real)}: restarted ({eureka_pane.restart(cfg, real)})"
    except eureka_pane.Refused as e:
        raise OrchestratorError(f"refused: {e}")
    except eureka_pane.PaneError as e:
        raise OperationFailed(f"could not restart the Eureka pane of {real}: {e}")


def eureka_close(cfg, repo, force=False) -> str:
    real = _repo(repo)
    still = [r["id"] for r in req_list(real, open_only=True)]
    if still and not force:
        raise OrchestratorError(f"refused: open REQs on {real}: {', '.join(still)} (--force closes the pane anyway)")
    from . import eureka_pane
    try:
        return f"Eureka pane of {os.path.basename(real)}: {eureka_pane.close(cfg, real)}"
    except eureka_pane.PaneError as e:
        raise OperationFailed(f"could not close the Eureka pane of {real}: {e}")


def link_task(req_id, task_id, waits=False) -> None:
    """Record the task on its REQ (`tasks` for a `--req` task, `blocks` for an `--after` one); the first `--req` task
    of a submitted REQ takes it (submitted -> working). Called with no task.lock held."""
    key = "blocks" if waits else "tasks"

    def change(d):
        if task_id not in (d.get(key) or []):
            d[key] = list(d.get(key) or []) + [task_id]
    d = store.update_req(req_id, change)
    if not waits and d.get("state") == "submitted":
        try:
            store.transition(req_id, "working", "eureka", f"task new --req {task_id}")
        except (OrchestratorError, ValueError):
            pass        # taken meanwhile (req take): nothing to do
