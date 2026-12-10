# -*- coding: utf-8 -*-
"""Who calls: the Factory (Cowork, a Terminal-tab Claude pane 1-6, Ve's shell) or a repo's Eureka pane (pane 7,
`"role": "eureka"`), and what each may run (docs/design/EUREKA.md "State machine", role table).

`cli.main` calls `gate(args)` after parsing, before the handler. `caller_role()` decides by process ancestry (the
pane's PTY host: pid + start time) and the pane dir's identity (its name is the hash of (repo key, EUREKA_PANE);
role.json names the repo), never by a secret or the environment: while an Eureka pane host is alive every caller is
checked, CLAUDECODE / a kill tag or not (F01); Ve's shell and Cowork otherwise pay one glob of pane states. For
Eureka the gate is fail-closed: a command not in its allow list is refused. Workers stay refused by
`refuse_inside_worker` as before."""
import os

from . import eureka_store, jobs, orch_base, proctree
from .orch_base import OrchestratorError

# Factory: everything but Eureka's own REQ transitions
EUREKA_ONLY = {"req take", "req ask", "req rule", "req result", "req fail", "req reject"}
# Eureka: reads of anything (reads = list / show / board / graph / status / tail / questions / problems)
READS = {"board", "graph", "status", "tail", "list", "wait", "digest", "resources", "questions", "problems", "watch",
         "task list", "task show", "req list", "req show", "goal show", "goal list", "plan decisions"}
EUREKA_REQ = {"req take", "req ask", "req rule", "req result", "req fail", "req reject", "req cancel",
              "eureka analyze"}                          # on a REQ of its own repo
EUREKA_REQ_TASK = {"task continue", "task finish", "task abandon", "task note", "task hold", "answer", "verify",
                   "accept", "reject", "pick", "reopen", "lead", "problem add", "problem set-verify"}  # its --req tasks
_SUB = ("task_cmd", "goal_cmd", "req_cmd", "eureka_cmd", "idea_cmd", "problem_cmd", "plan_cmd", "op")


def active():
    """CLAUDECODE or a kill tag is set: the gate applies the whole role table (Factory side included)."""
    return bool(os.environ.get("CLAUDECODE") or os.environ.get(proctree.TAG_VAR))


def _eureka_pane():
    from . import termsess
    return getattr(termsess, "EUREKA_PANE", 7)


def _pane_role(d):
    """What the live pane host's dir `d` is: ("eureka", repo realpath) when its name is the Eureka pane's dir of a
    repo it records (role.json `repo`, else state.json / spec.json `repo`); ("factory", None) when its name is
    another pane's dir of such a repo; (None, None) when it cannot be told (fail-closed callers treat that as possibly
    Eureka). role.json (`{"role": "eureka", "repo": ...}`, C1) names the repo; the dir name decides: a pane-7 dir is
    Eureka even without role.json or with another role in it, a role.json in another pane's dir is ignored."""
    from . import termsess, webterm
    repos = []
    for name in ("role.json", "state.json", "spec.json"):
        doc = jobs.read_json(d / name, {})
        repo = doc.get("repo") if isinstance(doc, dict) else None
        if isinstance(repo, str) and repo and repo not in repos:
            repos.append(repo)
    ep, other = _eureka_pane(), False
    for repo in repos:
        try:
            key = webterm.repo_key(repo)
            if termsess.pane_path(key, ep).name == d.name:
                return "eureka", os.path.realpath(repo)
            other = other or any(termsess.pane_path(key, p).name == d.name for p in range(16) if p != ep)
        except Exception:  # noqa: BLE001 - a term_dir refusal or a bad repo: this repo tells nothing
            continue
    return ("factory", None) if other else (None, None)


def eureka_alive():
    """A live pane host that is (or cannot be told from) an Eureka pane: a glob of pane states, no process snapshot."""
    return any(_pane_role(d)[0] != "factory" for d, _t, _s in orch_base._known_pane_hosts().values())


def caller_role(snapshot=None):
    """-> ("eureka", repo realpath) when this process runs under a live Eureka pane host, else ("factory", None)."""
    tag = orch_base.pane_host_ancestor(snapshot)
    if not tag:
        return "factory", None
    dirs = [d for d, t, _start in orch_base._known_pane_hosts().values() if t == tag]
    if len(dirs) != 1:
        return "factory", None
    role, repo = _pane_role(dirs[0])
    return ("eureka", repo) if role == "eureka" else ("factory", None)


def _role():
    """-> (role, repo, full): full = apply the Factory side too (CLAUDECODE / a kill tag). Without them the caller is
    still checked by ancestry while an Eureka pane runs (F01: unsetting env vars must not lift Eureka's limits); Ve's
    shell and Cowork pay one glob, and one process snapshot only while an Eureka pane host is alive."""
    if active():
        return caller_role() + (True,)
    if eureka_alive():
        role, repo = caller_role()
        if role == "eureka":
            return role, repo, False
    return "factory", None, False


def command(args) -> str:
    """"req take", "task finish", "board", ...: the command and its subcommand."""
    name = getattr(args, "command", "") or ""    # top-level dest; "cmd" is `problem set-verify`'s CMD
    for dest in _SUB:
        sub = getattr(args, dest, None)
        if isinstance(sub, str) and sub:
            return f"{name} {sub}"
    return name


def _req_repo(ref):
    rid = eureka_store.resolve_req(ref)
    return rid, eureka_store.read_req(rid)


def _own_req(ref, repo, what):
    rid, r = _req_repo(ref)
    if os.path.realpath(r.get("repo") or "") != repo:
        raise OrchestratorError(f"refused: {rid} belongs to another repo ({r.get('repo')}); Eureka of {repo} may "
                                f"not run `{what}` on it")
    return rid, r


def _req_task(ref, repo, what):
    from . import tasks
    t = tasks.resolve(ref)
    rid = t.data.get("req")
    if not rid:
        raise OrchestratorError(f"refused: task {t.id} is not an Eureka task (`task new --req`); Eureka may not run "
                                f"`{what}` on it")
    _own_req(rid, repo, what)
    return t


ORCH_TALK = frozenset({"orch list", "orch status", "orch msg", "orch inbox", "orch thread"})  # pane 7 may talk


def _refuse(what, who="Eureka"):
    raise OrchestratorError(f"refused: `ccbridge {what}` is not for the {who} "
                            + ("pane (docs/design/EUREKA.md role table)" if who == "Eureka"
                               else "(it is Eureka's own REQ step)"))


def gate(args) -> None:
    """The role table; OrchestratorError (exit 2) on a refusal. The Factory side only when `active()`; the Eureka
    side whenever the caller descends from an Eureka pane host (whatever its environment)."""
    role, repo, full = _role()
    what = command(args)
    if role != "eureka":
        if not full:
            return
        if what in EUREKA_ONLY:
            _refuse(what, "Factory")
        if what == "task finish" and not getattr(args, "no_commit", False):
            from . import tasks
            t = tasks.resolve(getattr(args, "task", None))
            if t.data.get("req"):
                raise OrchestratorError(f"refused: task {t.id} is an Eureka task ({t.data.get('req')}): it finishes "
                                        "only with --no-commit")
        return
    if what in READS or what == "log" or what in ORCH_TALK:  # log: the Log tab's files; orch: talk only
        return
    if what in EUREKA_REQ:
        _own_req(getattr(args, "req", None), repo, what)
        return
    if what == "task new":
        rq = getattr(args, "req", None)
        if not rq:
            _refuse("task new without --req")
        if os.path.realpath(os.path.expanduser(getattr(args, "repo", "") or "")) != repo:
            raise OrchestratorError(f"refused: Eureka of {repo} creates tasks on its own repo only")
        rid, r = _own_req(rq, repo, what)
        if r.get("state") not in eureka_store.OPEN:
            raise OrchestratorError(f"refused: {rid} is {r.get('state')}: `task new --req` needs an open REQ")
        return
    if what in EUREKA_REQ_TASK:
        if what == "task finish" and not getattr(args, "no_commit", False):
            raise OrchestratorError("refused: Eureka finishes its tasks only with --no-commit")
        _req_task(getattr(args, "task", None), repo, what)
        return
    _refuse(what)


def require(role_wanted, what) -> None:
    """Defence in depth inside `req_rule` / `req_result` / `req_ack`: the caller's role must be `role_wanted`
    (the Factory side only when `active()`, the Eureka side whatever the environment)."""
    role, _repo, full = _role()
    if role == "factory" and not full:
        return
    if role != role_wanted:
        name = {"eureka": "Eureka pane", "factory": "Factory"}[role_wanted]
        raise OrchestratorError(f"refused: `{what}` is for the {name} only (caller: {role})")
