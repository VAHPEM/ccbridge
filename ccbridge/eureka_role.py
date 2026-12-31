# -*- coding: utf-8 -*-
"""Who calls: the Factory (Cowork, a Terminal-tab Claude pane 1-6, Ve's shell) or a repo's Eureka pane (pane 7,
`"role": "eureka"`), and what each may run (docs/design/EUREKA.md "State machine", role table).

`cli.main` calls `gate(args)` after parsing, before the handler. `caller_role()` decides by process ancestry (the
pane's PTY host: pid + start time) and the pane dir's identity (its name is the hash of (repo key, 7 or
`e:<owner>`); role.json names repo and owner; G-13: each owner's Eureka only its owner's REQs), never env: while an Eureka pane host is alive every caller is
checked, CLAUDECODE / a kill tag or not (F01); Ve's shell and Cowork otherwise pay one glob of pane states. For
Eureka the gate is fail-closed: a command not in its allow list is refused. Workers stay refused by
`refuse_inside_worker` as before."""
import os

from . import eureka_release, eureka_sleep, eureka_store, jobs, orch_base, proctree, repoid, repoid_now, watch_round
from .orch_base import OrchestratorError

# Factory: everything but Eureka's own REQ transitions
EUREKA_ONLY = {"req take", "req ask", "req sleep", "req rule", "req result", "req fail", "req reject"}
# Eureka: reads of anything (reads = list / show / board / graph / status / tail / questions / problems)
READS = {"board", "graph", "status", "tail", "list", "wait", "digest", "resources", "questions", "problems", "watch", "find",
         "task list", "task show", "req list", "req show", "goal show", "goal list", "plan decisions",
         "account list", "rules show", "rules step", "rules list", "rules check", "ask list", "ask show"}
EUREKA_REQ = {"req take", "req ask", "req sleep", "req rule", "req result", "req fail", "req reject", "req cancel",
              "eureka analyze"}                          # on a REQ of its own repo
EUREKA_REQ_TASK = {"task continue", "task finish", "task abandon", "task note", "task hold", "answer", "verify",
                   "accept", "reject", "pick", "reopen", "lead", "problem add", "problem set-verify"}  # its --req tasks
TURN = {"req take", "req ask", "req rule", "req result", "task new"}  # these move a submitted REQ: its turn first
UNSURE = "eureka?"                   # a Eureka pane host whose owner cannot be told: owns nothing (reads, `log`)
EUREKAS = ("eureka", UNSURE)
KNOWS_OWNERS = True                  # the gate maps `e:<owner>` dirs: owner Eurekas may open (`eureka_ids.gate_ready`)
_SUB = ("task_cmd", "goal_cmd", "req_cmd", "eureka_cmd", "idea_cmd", "problem_cmd", "plan_cmd", "account_cmd", "ask_cmd", "op")


def active():
    """CLAUDECODE or a kill tag is set: the gate applies the whole role table (Factory side included)."""
    return bool(os.environ.get("CLAUDECODE") or os.environ.get(proctree.TAG_VAR))


def _eureka_pane():
    from . import termsess
    return getattr(termsess, "EUREKA_PANE", 7)


class Owned(tuple):
    """A tuple as before (equality, unpacking, slicing unchanged) that also carries the caller Eureka's `owner`
    (None = shared, also for a plain tuple: `owner_of_role`)."""
    owner = None


def with_owner(values, owner):
    t = Owned(values)
    t.owner = owner
    return t


def owner_of_role(t):
    return getattr(t, "owner", None)


def _pane_role(d):
    """(role, repo) of `_pane_role_owner(d)`, as before G-13 (`eureka_alive` reads its role)."""
    return _pane_role_owner(d)[:2]


def _pane_role_owner(d):
    """What the live pane host's dir `d` is: ("eureka", repo realpath, owner) when its name is the Eureka pane's dir
    of a repo and owner it records (repo: role.json, else state.json / spec.json; owner: role.json's, plus None =
    the shared pane 7); ("factory", None, None) when its name is another pane's dir of such a repo; (None, None,
    None) when it cannot be told (callers treat that as possibly Eureka). The dir name decides (G-13 "Role gate"):
    `pane_path(key(repo), of_owner(owner)).name` is recomputed, so a role.json naming another owner or repo than
    its dir's hash proves nothing; a pane-7 dir is the shared Eureka even without role.json. The Overview pane's dir
    (`overview_ids.is_overview_dir`: its name, the hash of its fixed pseudo-repo and pane "ov") is a Factory pane."""
    from . import eureka_ids, overview_ids, termsess, webterm
    if overview_ids.is_overview_dir(d):
        return "factory", None, None
    repos, owners = [], [None]
    for name in ("role.json", "state.json", "spec.json"):
        doc = jobs.read_json(d / name, {})
        doc = doc if isinstance(doc, dict) else {}
        repo, owner = doc.get("repo"), doc.get("owner")
        if isinstance(repo, str) and repo and repo not in repos:
            repos.append(repo)
        if eureka_ids.valid_owner(owner) and owner not in owners:
            owners.append(owner)
    ep, other = _eureka_pane(), False
    for repo in repos:
        try:
            key = webterm.repo_key(repo)
            for owner in owners:
                if termsess.pane_path(key, ep if owner is None else eureka_ids.of_owner(owner)).name == d.name:
                    return "eureka", os.path.realpath(repo), owner
            other = other or any(termsess.pane_path(key, p).name == d.name for p in range(16) if p != ep)
        except Exception:  # noqa: BLE001 - a term_dir refusal or a bad repo: this repo tells nothing
            continue
    return ("factory", None, None) if other else (None, None, None)


def eureka_alive():
    """A live pane host that is (or cannot be told from) an Eureka pane: a glob of pane states, no process snapshot."""
    return any(_maybe_eureka(d) for d, _t, _s in orch_base._known_pane_hosts().values())


def _maybe_eureka(d):
    return _pane_role(d)[0] != "factory"


def may_be_under_one():
    """Is `caller_role` worth a look: an Eureka pane host lives, or one may (a failed `ps`: unknown is not "none")."""
    return eureka_alive() or bool(orch_base.perhaps_above(_maybe_eureka))


def caller_role(snapshot=None):
    """(role, repo) of `caller_role_owner()`, its owner carried as `.owner` (`Owned`): the seam `_role` reads."""
    role, repo, owner = caller_role_owner(snapshot)
    return with_owner((role, repo), owner)


def caller_role_owner(snapshot=None):
    """-> ("eureka", repo realpath, owner) under a live Eureka pane host (owner None = the shared Eureka);
    ("factory", None, None) under no pane host or a Claude / shell pane's; ("eureka?", None, None) when the host
    maps to >= 2 dirs or to a dir that cannot be told, or when a failed look (`ps`) leaves open whether an Eureka's
    host is above (`orch_base.perhaps_above`): a Eureka owning nothing (reads and `log` only)."""
    with watch_round.one():                  # one look for all its questions
        tag = orch_base.pane_host_ancestor(snapshot)
        dirs = [d for d, t, _start in orch_base._known_pane_hosts().values() if t == tag] if tag else []
        if not dirs:
            return UNSURE if orch_base.perhaps_above(_maybe_eureka, snapshot) else "factory", None, None
    if len(dirs) > 1:
        return UNSURE, None, None
    role, repo, owner = _pane_role_owner(dirs[0])
    return (role, repo, owner) if role == "eureka" else ("factory", None, None) if role == "factory" else (
        UNSURE, None, None)


def _role():
    """-> (role, repo, full), the caller Eureka's owner as `.owner` (`Owned`): full = apply the Factory side too
    (CLAUDECODE / a kill tag). Without them the caller is still checked by ancestry while an Eureka pane runs (F01:
    unsetting env vars must not lift Eureka's limits); Ve's shell and Cowork pay one glob, and one process snapshot
    only while an Eureka pane host is alive."""
    if active():
        c = caller_role()
        return with_owner(tuple(c) + (True,), owner_of_role(c))
    if may_be_under_one():
        c = caller_role()
        if c[0] in EUREKAS:
            return with_owner(tuple(c) + (False,), owner_of_role(c))
    return with_owner(("factory", None, False), None)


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


def _who(owner):
    return f"owner {owner}" if owner else "no owner (shared)"


def _own_req(ref, repo, what, owner=None):
    """The REQ `ref` of the caller Eureka's repo AND owner (the shared Eureka: owner None), else refused."""
    from .eureka_owner import owner_of
    rid, r = _req_repo(ref)
    if repoid_now.of(r) != repoid.main(repo):
        raise OrchestratorError(f"refused: {rid} belongs to another repo ({r.get('repo')}); Eureka of {repo} may "
                                f"not run `{what}` on it")
    if owner_of(r) != owner:
        raise OrchestratorError(f"refused: {rid} belongs to {_who(owner_of(r))}; the Eureka of {_who(owner)} may "
                                f"not run `{what}`")
    if r.get("state") == "submitted":        # one REQ per conversation: this one ended its own
        eureka_release.refuse(rid, repo, owner)
    eureka_sleep.refuse(rid, r, repo, owner)     # one that sleeps, or woke: its own fresh pane's
    return rid, r


def turn(rid, r, owner):
    """One REQ at a time, oldest first, per Eureka (G-13 "Scheduler"): taking the submitted REQ `r` is refused while
    another REQ of the same repo and owner is working / input_required, or an older one is still submitted."""
    from .eureka_owner import owner_of
    if r.get("state") != "submitted":
        return
    real = repoid_now.of(r)

    def age(x):
        return (x.get("created_ts") or 0, eureka_store._num(x["id"], "REQ"))
    for x in eureka_store.all_reqs(dirs_only=True):
        if x["id"] == rid or owner_of(x) != owner or repoid_now.of(x) != real:
            continue
        if eureka_sleep.waits(x):                 # it sleeps, or waits for its own pane
            continue
        if x.get("state") in ("working", "input_required") or (x.get("state") == "submitted" and age(x) < age(r)):
            raise OrchestratorError(f"refused: work {x['id']} first (oldest first, one at a time)")


def _req_task(ref, repo, what, owner=None):
    from . import tasks
    t = tasks.resolve(ref)
    rid = t.data.get("req")
    if not rid:
        raise OrchestratorError(f"refused: task {t.id} is not an Eureka task (`task new --req`); Eureka may not run "
                                f"`{what}` on it")
    _own_req(rid, repo, what, owner)
    return t


ORCH_TALK = frozenset({"orch list", "orch status", "orch msg", "orch inbox", "orch thread"})  # pane 7 may talk


# The Overview pane (G-15 "Contract: pane" / "Contract: relay"): reads, `log`, `overview` (incl. `overview watch`),
# talk, and `plan priority` (its own `--ve-words` guard); never a task, ledger, merge or REQ act of any repo.
OVERVIEW_OK = READS | ORCH_TALK | {"log", "overview", "plan priority"}


def overview_caller() -> bool:
    """This process runs under the live Overview pane's PTY host (`overview_ids.caller`, ancestry only, never env).
    One glob first: no live Overview pane host, no process snapshot. A failed look that leaves it open: yes."""
    from . import overview_ids
    with watch_round.one():
        hosts = orch_base._known_pane_hosts()
        if any(overview_ids.is_overview_dir(d) for d, _t, _s in hosts.values()) and overview_ids.caller() is True:
            return True
        return bool(orch_base.perhaps_above(overview_ids.is_overview_dir))


def _refuse_overview(what):
    raise OrchestratorError(f"refused: `ccbridge {what}` is not for the Overview pane: it reports and relays only "
                            "(reads, `overview`, `orch msg`, `plan priority --ve-words`; docs/overview.md \"Contract: "
                            "pane\"); ask the repo's orchestrator pane to do it")


def _refuse(what, who="Eureka"):
    raise OrchestratorError(f"refused: `ccbridge {what}` is not for the {who} "
                            + ("pane (docs/design/EUREKA.md role table)" if who == "Eureka"
                               else "(it is Eureka's own REQ step)"))


def gate(args) -> None:
    """The role table; OrchestratorError (exit 2) on a refusal. The Factory side only when `active()`; the Eureka
    side whenever the caller descends from an Eureka pane host (whatever its environment): its REQ steps and `--req`
    tasks on REQs of its own repo and owner only; `eureka?` (owner cannot be told) reads and `log` only."""
    who = _role()
    (role, repo, full), owner = who, owner_of_role(who)
    what = command(args)
    if role not in EUREKAS:
        if overview_caller():                # whatever its environment (F01): the Overview pane's own table
            if what not in OVERVIEW_OK:
                _refuse_overview(what)
            return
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
    if what in READS or what == "log":       # log: the log's files
        return
    if role == UNSURE:
        raise OrchestratorError(f"refused: `ccbridge {what}`: the pane host above this process is not known as a repo "
                                "pane, Eureka or Overview pane by its dir name (or two pane dirs name that host), so "
                                "it counts as a Eureka that owns nothing (reads and `log` only), or `ps` could not "
                                "tell who calls (a busy machine: run it again); deleting pane dirs "
                                "does not fix this: report it to the orchestrator")
    if what in ORCH_TALK or what == "reader":     # orch: talk only; reader: its session only reads the web
        return
    if what == "req bg":                     # background runs: `list` reads; the rest its own REQ's (`orch_reqbg` again)
        if getattr(args, "bg_cmd", None) != "list" or getattr(args, "req", None):
            _own_req(getattr(args, "req", None), repo, f"req bg {getattr(args, 'bg_cmd', '')}", owner)
        return
    if what in EUREKA_REQ:
        rid, r = _own_req(getattr(args, "req", None), repo, what, owner)
        if what in TURN:
            turn(rid, r, owner)
        return
    if what == "task new":
        rq = getattr(args, "req", None)
        if not rq:
            _refuse("task new without --req")
        if repoid.main(os.path.expanduser(getattr(args, "repo", "") or "")) != repoid.main(repo):
            raise OrchestratorError(f"refused: Eureka of {repo} creates tasks on its own repo only")
        rid, r = _own_req(rq, repo, what, owner)
        if r.get("state") not in eureka_store.OPEN:
            raise OrchestratorError(f"refused: {rid} is {r.get('state')}: `task new --req` needs an open REQ")
        turn(rid, r, owner)                  # the first `--req` task takes a submitted REQ
        return
    if what in EUREKA_REQ_TASK:
        if what == "task finish" and not getattr(args, "no_commit", False):
            raise OrchestratorError("refused: Eureka finishes its tasks only with --no-commit")
        _req_task(getattr(args, "task", None), repo, what, owner)
        return
    _refuse(what)


def require(role_wanted, what, req=None) -> None:
    """Defence in depth inside `req_rule` / `req_result` / `req_ack`: the caller's role must be `role_wanted` (the
    Factory side only when `active()`, the Eureka side whatever the environment); with `req`, `own` repeats the
    gate's owner check for a Eureka."""
    who = _role()
    (role, repo, full), owner = who, owner_of_role(who)
    if role == "factory" and overview_caller():
        _refuse_overview(what)
    if role == "factory" and not full:
        return
    if role != role_wanted:
        name = {"eureka": "Eureka pane", "factory": "Factory"}[role_wanted]
        raise OrchestratorError(f"refused: `{what}` is for the {name} only (caller: {role})")
    if req is not None:
        own(req, what, (role, repo, owner))


def own(req, what, caller=None) -> None:
    """For a Eureka caller (`caller` = (role, repo, owner), else looked up): `req` must be its repo's and owner's, and for a
    TURN step its turn (one at a time, oldest first); `eureka?` owns nothing. Nothing for the Factory."""
    if caller is None:
        who = _role()
        caller = (who[0], who[1], owner_of_role(who))
    role, repo, owner = caller
    if role == "factory" and overview_caller():
        _refuse_overview(what)
    if role == UNSURE:
        raise OrchestratorError(f"refused: `{what}`: this Eureka pane's owner cannot be told: it owns nothing")
    if role == "eureka":
        rid, r = _own_req(req, repo, what, owner)
        if what in TURN:
            turn(rid, r, owner)
