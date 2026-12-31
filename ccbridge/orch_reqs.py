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

from . import eureka_owner, eureka_role, eureka_sleep, eureka_store as store, jobs, orch_reqchain, repoid, repoid_now, req_fast, req_plan, req_titles, tasks, worktree
from .orch_base import OperationFailed, OrchestratorError
from .eureka_store import RULE_KEYS, check_rule  # noqa: F401 - the pure rule schema lives in the store
from .orch_problems import MIN_REASON
from .orch_trigger import label as _label    # the caller's pane in history / ack rows (G-11 F)

KINDS = ("discovery", "experiment")
VERDICTS = ("adopt", "adopt_conditional", "reject", "inconclusive")


def req_key(kind, repo, anchor, question, base) -> str:
    q = " ".join((question or "").casefold().split())
    text = "\0".join([kind, os.path.realpath(repo), anchor or "", q, base])
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def _repo(repo):
    real = os.path.realpath(os.path.expanduser(repo or ""))
    if not repo or not os.path.isdir(real) or not worktree.is_repo(real):
        raise OrchestratorError(f"not a git repository: {repo}")
    return repoid.main(real)            # as `orch_goals._repo`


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


def req_new(cfg, repo, kind, question, decision, goal=None, from_task=None, base=None, budget_sessions=None,
            budget_usd=None, default=None, blocks=(), follow_up=None, approved_by=None, words=None, claimed=None,
            title=None, plan=None, fast=False):
    """-> (req.json, created, lines). An existing REQ with the same key (not canceled) is returned instead.
    `follow_up`: the inconclusive REQ followed (`orch_reqchain`); then `title` may be None (`req_titles.new_title`).
    `claimed`: `--owner` / `--as` (refused under a pane); the owner is the caller's identity, not in the key."""
    owner = eureka_owner.owner_for_new(claimed)
    real = _repo(repo)
    if kind not in KINDS:
        raise OrchestratorError(f"--kind must be one of {', '.join(KINDS)}")
    _text(question, "--question"), _text(decision, "--decision")
    gid = store.resolve_goal(goal) if goal else None
    if gid:
        g = store.read_goal(gid)
        if repoid_now.of(g) != real:
            raise OrchestratorError(f"refused: {gid} is a goal of {g.get('repo')}, not of {real}")
        if g.get("state") == "superseded":
            raise OrchestratorError(f"refused: {gid} is superseded by {g.get('superseded_by')}")
    tid = tasks.resolve(from_task).id if from_task else None
    if kind == "discovery" and not (gid and store.read_goal(gid).get("state") == "locked"):
        raise OrchestratorError("refused: a discovery REQ needs a locked goal (--goal G; `ccbridge goal lock G`)")
    if kind == "discovery" and (ex := store.read_goal(gid).get("exit")) != "research":
        raise OrchestratorError(f"refused: {gid} was locked with exit {ex}: a discovery REQ needs a goal locked with "
                                "--exit research (a build goal goes straight to the Factory)")
    budget_sessions, budget_usd = req_fast.budget(cfg, fast, kind, budget_sessions, budget_usd)
    if kind == "experiment" and not fast and not ((tid or gid) and (default or "").strip()):
        raise OrchestratorError("refused: an experiment REQ needs --from-task T or --goal G, and --default D (what "
                                "the Factory does when the answer is inconclusive)")
    sessions, usd = _number(budget_sessions, "--budget-sessions", int), _number(budget_usd, "--budget-usd", float)
    prev, need, words = orch_reqchain.follow_up(follow_up, real, sessions, usd, cfg, approved_by, words, _number)
    title, plan, asked = req_titles.new_title(title, prev), req_plan.for_new(plan, real, prev), plan
    blocked = [tasks.resolve(b).id for b in (blocks or ())]
    sha = _commit(real, base)
    pane = _label()                         # asks `ps`: before the lock
    anchor = (tid or gid or "") + (f"+follow-up:{prev}" if prev else "") + ("+fast" if fast else "")      # the normal REQ of the same question is another one
    key = req_key(kind, real, anchor, question, sha)
    with store.reqs_lock():
        found = (req_fast.open_normal(real, question, base and sha) if fast else None) or orch_reqchain.known(real, [key, *(req_key(kind, p, anchor, question, sha) for p in repoid_now.had(real))])
        if found is None:
            approval = orch_reqchain.approve(cfg, prev, need, words)
            now = jobs.now_iso()
            doc = {"id": store.next_id("req"), "key": key, "kind": kind, "repo": real, "question": question,
                   "title": title, "decision": decision, "goal": gid, "from_task": tid, "base": sha,
                   "budget": {"sessions": sessions, "usd": usd}, "default": default or None, "blocks": blocked,
                   "state": "submitted", "created": now, "created_ts": time.time(), "updated": now,
                   "history": [{"at": now, "from": None, "to": "submitted", "actor": "factory", "why": "req new",
                                "pane": pane}],
                   "verdict": None, "override": None, "ack": None, "tasks": [], "rule_sha256": None,
                   "analysis_sha256": None, "input": [], "follow_up_of": prev, "approval": approval, "owner": owner, "plan": plan, **({"fast": True} if fast else {})}
            store.create_req(doc)
    held = eureka_owner.owner_of(found) if found is not None else owner    # the first owner keeps a found REQ
    pane = _open_pane(cfg, real, owner=held)
    if found is not None:
        by = f", owner {held}" if held else ""
        return found, False, [f"existing {found['id']} ({found['state']}{by})", pane, *req_plan.existing(found, plan, asked)]
    return doc, True, [f"{doc['id']} created (submitted)", pane, *req_plan.hint(doc)]


def _open_pane(cfg, repo, owner=None) -> str:
    """The scheduler's round for the repo (`eureka_sched.round`, after the REQ is written, outside `reqs_lock`); its
    last line is the owner's: `Eureka of owner X: running | waiting: <why>` (the shared one: `Eureka pane of R: ..`)."""
    from . import eureka_sched
    try:
        lines = eureka_sched.round(cfg, repo, owner=owner)
    except Exception as e:  # noqa: BLE001 - the REQ is written: a warning, never a failed `req new`
        more = f" --owner {owner}" if owner else ""
        lines = [f"WARNING: no Eureka pane: {e} (`ccbridge eureka open --repo {repo}{more}` once fixed)"]
    return "\n".join(lines) or f"Eureka pane of {os.path.basename(repo)}: no open REQ"


# --- transitions --------------------------------------------------------------------------------
def _from(rid, want, what):
    """A `_check` that refuses unless the REQ is in state `want` (take and reply both lead to working)."""
    def check(d):
        if d.get("state") != want:
            raise OrchestratorError(f"refused: {rid} is {d.get('state')}; `req {what}` needs {want}")
    return check


def req_take(req_id) -> dict:
    rid = store.resolve_req(req_id)
    eureka_role.own(rid, "req take")        # a Eureka: its owner's REQ, oldest first, one at a time
    return store.transition(rid, "working", "eureka", "req take", _check=_from(rid, "submitted", "take"))


def req_ask(req_id, question, handoff=None) -> dict:
    rid = store.resolve_req(_text(question, "--question") and req_id)
    return store.transition(rid, "input_required", "eureka", "req ask",
                            _check=eureka_sleep.asking(rid, question, handoff))


def req_reply(req_id, answer) -> dict:
    _text(answer, "--answer")
    rid = store.resolve_req(req_id)

    def check(d):
        _from(rid, "input_required", "reply")(d)
        pending = [i for i in d.get("input") or [] if i.get("answer") is None]
        if pending:
            pending[-1]["answer"] = answer
        eureka_sleep.wake(d, f"an answer to question {len(d.get('input') or [])}")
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
    rid = store.resolve_req(req_id)
    eureka_role.require("eureka", "req rule", rid)
    try:
        rule = json.loads(rule_text or "")
    except ValueError as e:
        raise OrchestratorError(f"refused: rule.json is not JSON: {e}")
    probs = check_rule(rule)
    if probs:
        raise OrchestratorError("refused: invalid rule: " + "; ".join(probs))
    sha = store.sha256_text(rule_text)

    def change(d):
        if d.get("state") not in store.OPEN:
            raise OrchestratorError(f"refused: {rid} is {d.get('state')}")
        req_fast.no_rule(rid, d)
        if d.get("rule_sha256"):
            raise OrchestratorError(f"refused: the rule of {rid} is already locked (sha256 {d['rule_sha256']})")
        store.put_text(rid, "rule.json", rule_text, locked=True)
        d["rule_sha256"] = sha
        if d["state"] == "submitted":
            d["state"] = "working"
            d.setdefault("history", []).append({"at": jobs.now_iso(), "from": "submitted", "to": "working",
                                                "actor": "eureka", "why": "rule locked"})
    store.update_req(rid, change)
    return sha


def _locked_rule(rid, d):
    data = store.text(rid, "rule.json")
    if not d.get("rule_sha256") or data is None:
        raise OrchestratorError(f"refused: {rid} has no locked rule (`ccbridge req rule {rid} --file rule.json`)")
    if hashlib.sha256(data).hexdigest() != d["rule_sha256"]:
        raise OrchestratorError(f"refused: rule.json of {rid} does not match its locked sha256")
    return json.loads(data.decode("utf-8"))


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
        store.put_text(rid, "analysis.json", text)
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
    rid = store.resolve_req(req_id)
    eureka_role.require("eureka", "req result", rid)
    if verdict not in VERDICTS:
        raise OrchestratorError(f"--verdict must be one of {', '.join(VERDICTS)}")
    _text(result_md, "result.md")
    rj, extra = None, {}
    if result_json is not None:
        try:
            rj = json.loads(result_json)
        except ValueError as e:
            raise OrchestratorError(f"refused: result.json is not JSON: {e}")
        if not isinstance(rj, dict) or rj.get("verdict", verdict) != verdict:
            raise OrchestratorError("refused: result.json must be an object whose verdict is --verdict")
        arms = orch_reqchain.next_arms(rj)      # optional: the arms that could still decide it
        if arms is not None:
            extra["next_arms"] = arms
    why = (override_why or "").strip()
    if override_why is not None and len(why) < MIN_REASON:
        raise OrchestratorError(f"refused: --why must say why in at least {MIN_REASON} characters")
    if evidence is not None:
        _text(evidence, "the judgment evidence")

    def check(d):
        req_fast.check_result(rid, d, verdict, result_md)
        ruled = (d.get("kind") == "experiment" and not d.get("fast")) or d.get("rule_sha256")
        method = store.rule_defaults(_locked_rule(rid, d))["method"] if ruled else None
        if evidence is not None and method != "judgment":
            raise OrchestratorError(f"refused: --evidence is for a REQ whose rule has method judgment "
                                    f"({rid}: {method or d.get('kind')})")
        if method == "judgment":
            if evidence is None:
                raise OrchestratorError(f"refused: {rid} is judged (rule method judgment): give --evidence FILE "
                                        "(what was shown, who judged, the choice)")
            store.write_file(store.req_dir(rid) / "evidence" / "judgment.md", evidence)
            extra["judgment_sha256"] = store.sha256_text(evidence)
        elif method == "stats":
            data = store.text(rid, "analysis.json")
            if data is None or not d.get("analysis_sha256"):
                raise OrchestratorError(f"refused: {rid} has no analysis (`ccbridge eureka analyze {rid} --runs F`)")
            if hashlib.sha256(data).hexdigest() != d["analysis_sha256"]:
                raise OrchestratorError(f"refused: analysis.json of {rid} does not match its recorded sha256")
            a = json.loads(data) or {}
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
        store.put_text(rid, "result.md", result_md)
        if rj is not None:
            store.put_text(rid, "result.json", json.dumps(rj, indent=2, ensure_ascii=False) + "\n")
        d.update(extra)
    return store.transition(rid, "completed", "eureka", why or "req result", _check=check, verdict=verdict)


# --- the Factory's side -------------------------------------------------------------------------
def _ack_line(ack):
    who = f"task {ack['task']}" if ack.get("task") else "none"
    return f"already acked {ack.get('at')}: {who}: {ack.get('why')}"


def req_ack(req_id, task_id=None, why="", no_follow_up=None) -> dict:
    """Once per terminal REQ: the Factory says which task acts on it (or none). A second ack is refused, naming the
    first, except one that only adds `no_follow_up` (why no follow-up REQ opens) to an ack without it. -> req.json."""
    eureka_role.require("factory", "req ack")
    rid = store.resolve_req(req_id)
    _text(why, "--why")
    nf = orch_reqchain.no_follow_up_reason(no_follow_up, none=not task_id)
    t = tasks.resolve(task_id) if task_id else None
    if t is not None and t.data.get("req"):
        raise OrchestratorError(f"refused: task {t.id} is an Eureka task ({t.data['req']}); ack with the Factory "
                                "task that acts on the answer, or --none")

    def change(d):
        if nf and d.get("verdict") != "inconclusive":
            raise OrchestratorError(f"refused: {rid} has verdict {d.get('verdict')}: --no-follow-up is for an "
                                    "inconclusive REQ (why no follow-up REQ opens)")
        if d.get("ack") and nf and not d["ack"].get("none"):
            raise OrchestratorError(f"refused: {rid} is acked to task {d['ack'].get('task')}: --no-follow-up goes "
                                    "only with a --none ack")
        if d.get("ack") and nf and not d["ack"].get("no_follow_up"):
            d["ack"].update(no_follow_up=nf, no_follow_up_at=jobs.now_iso())     # the reason only, ack kept
            late.append(1)
            return
        if d.get("ack"):
            raise OrchestratorError(_ack_line(d["ack"]))
        if d.get("state") not in store.TERMINAL:
            raise OrchestratorError(f"refused: {rid} is {d.get('state')}; ack only a finished REQ")
        d["ack"] = {"task": t.id if t else None, "none": t is None, "at": jobs.now_iso(), "why": why, "pane": pane}
        if nf:
            d["ack"]["no_follow_up"] = nf
    pane, late = _label(), []
    d = store.update_req(rid, change)
    if late:
        return d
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
        store.observe(rid, json.dumps(line, ensure_ascii=False) + "\n")
    store.update_req(rid, change)
    return line


def req_list(repo=None, open_only=False, mine=False) -> list:
    want = repoid.main(os.path.expanduser(repo)) if repo else None
    rs = [r for r in store.all_reqs() if (want is None or repoid_now.of(r) == want)
          and (not open_only or r.get("state") in store.OPEN)]
    return eureka_owner.mine(rs) if mine else rs


def req_show(req_id) -> dict:
    rid = store.resolve_req(req_id)
    d = dict(store.read_req(rid))
    d["dir"], d["files"] = str(store.req_dir(rid)), store.files(rid)
    return d


# --- the pane -----------------------------------------------------------------------------------
def _pane_of(repo, owner):
    """(real repo, pid, line label, noun) of the Eureka of `owner` (--owner X; None = --shared, pane 7):
    `eureka_ids.of_owner`; an `e:` pane opens only once the role gate knows owners, else the board refuses it."""
    from . import eureka_ids, eureka_sched
    real = _repo(repo)
    try:
        pid = eureka_ids.of_owner(owner)
    except ValueError as e:
        raise OrchestratorError(f"refused: {e} (owners: <repo>/p<1-6> or app:<name>)")
    noun = "Eureka pane" if owner is None else f"Eureka of owner {owner}"
    return real, pid, eureka_sched.label(real, owner), noun


def eureka_open(cfg, repo, owner=None) -> str:
    real, pid, name, noun = _pane_of(repo, owner)
    from . import eureka_pane, eureka_sched     # the limit and memory guard hold for a manual open too
    try:
        return f"{name}: {eureka_sched.open_one(cfg, real, owner)}"
    except eureka_pane.PaneError as e:
        raise OperationFailed(f"no {noun} for {real}: {e}")


def eureka_restart(cfg, repo, owner=None) -> str:
    real, pid, name, noun = _pane_of(repo, owner)     # the page's Restart from the CLI (resume)
    from . import eureka_pane
    try:
        return f"{name}: restarted ({eureka_pane.restart(cfg, real, pid)})"
    except eureka_pane.Refused as e:
        raise OrchestratorError(f"refused: {e}")
    except eureka_pane.PaneError as e:
        raise OperationFailed(f"could not restart the {noun} of {real}: {e}")


def eureka_close(cfg, repo, force=False, owner=None) -> str:
    real, pid, name, noun = _pane_of(repo, owner)
    from . import eureka_pane                   # REQs this Eureka works (`mine`)
    still = [r["id"] for r in req_list(real, open_only=True) if eureka_pane.mine(r, pid)]
    if still and not force:
        raise OrchestratorError(f"refused: open REQs on {real}: {', '.join(still)} (--force closes the pane anyway)")
    try:
        return f"{name}: {eureka_pane.close(cfg, real, pid)}"
    except eureka_pane.PaneError as e:
        raise OperationFailed(f"could not close the {noun} of {real}: {e}")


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
