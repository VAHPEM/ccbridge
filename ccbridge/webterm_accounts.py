# -*- coding: utf-8 -*-
"""The app's side of the Claude accounts (docs/ARCHITECTURE.md "Claude accounts"): which one each repository uses, and Ve's change of it. Answered by the
terminal server of the person who asks (`boardforward`), never by the board.

GET  /api/term/accounts -> {"several", "why"?, "accounts": [{"name", "default", "email"?, "state": "ready" | "missing" | "limit" | "unknown" (its limit),
     "missing": [{"what", "command"}], "until", "repos": [name]}], "repos": [{"key", "name", "path", "account" (null: "why"), "changing", "held"}]}.
     With `?repo=KEY` that repository has "cannot" {account: what it misses there} too.
     Any login. The email is read for this answer alone and goes nowhere else. `changing`: how many panes still run on another account.
POST {"account", "repos": [key]} -> the preview {"preview": true, "account", "id", "repos": [{"key", "name", "path", "from", "refused", "also": [name],
     "panes": {"idle", "busy", "api"}, "held": [{"name", "panes", "why"}], "waiting": [{"id", "title"; "ended": its job ended at the limit}], "stay", "working": [{"title"}]}]}. `also`: other folders of the same repository,
     which change with it. `api`: Eureka panes billed to the API, which take the new account at their next ordinary start.
     `held`: panes of a folder where the account cannot start, by folder: they stay on their account and are not in `panes`.
POST {"account", "repos", "confirm": the account's name, "id", "jobs": [id]} (what the preview showed) -> {"account", "repos": [{"key", "name", "done",
     "refused"?, "moved", "notes": [text]}]}: each for itself, one refusal undoes no other. A waiting job that is not in `jobs` is left alone.

POST needs the login of the app's window (`termauth.may_switch`): 403 for any other. A repository is looked up in the Terminal's list, an account
in the state: neither is ever used as a path. One that is not on the list is answered in its place, without its key. The change is `cli_account.switch`, the body of `ccbridge account use`."""
import os
import shlex
import threading
import time
from urllib.parse import parse_qs, urlsplit

from . import accountlimit, accounts, billing, boardsock, config, termaccount, termauth, watch_round

ONLY = "Only the app's own window changes Claude accounts: close it and open it from its icon, not from a pane or a chat."
GONE = "this repository is not on the list any more"
REPOS_MAX, JOBS_MAX = 200, 200
_one = threading.Lock()                 # one change at a time


def route(h, method, person):
    from .webterm import read_body, repos, send_json
    try:
        if method != "POST":
            send_json(h, 200, shown(config.load(), repos(h.directory), person, parse_qs(urlsplit(h.path).query).get("repo", [""])[0]), store=True)
            return True
        doc = read_body(h)
        if not termauth.may_switch(h.headers.get(boardsock.LOGIN)):
            send_json(h, 403, {"error": ONLY}, store=True)
        elif isinstance(doc, tuple):
            send_json(h, doc[0], {"error": doc[1]}, store=True)
        elif why := _wrong(doc):
            send_json(h, 400, {"error": why}, store=True)
        else:
            listed = {r["key"]: r for r in repos(h.directory)}
            do = change if "confirm" in doc else preview
            send_json(h, 200, do(config.load(), doc, listed, person), store=True)
    except accounts.AccountError as e:
        send_json(h, 409, {"error": str(e)[:600]}, store=True)
    except Exception as e:  # noqa: BLE001 - never a traceback page; the type alone: nothing of an account's file gets out
        send_json(h, 500, {"error": f"accounts: {type(e).__name__}"}, store=True)
    return True


def _strings(v, most):
    return isinstance(v, list) and len(v) <= most and all(isinstance(x, str) and x for x in v) and len(set(v)) == len(v)


def _wrong(doc):
    """Why the body is not one of the two calls, else ""."""
    name = doc.get("account")
    if not accounts.valid_name(name) or name not in accounts.names(accounts.state()):
        return "there is no such Claude account"
    if not _strings(doc.get("repos"), REPOS_MAX) or not doc["repos"]:
        return "repos: a list of repositories, each once"
    if "confirm" not in doc:
        return ""
    if doc["confirm"] != name:
        return "confirm: the account's name"
    return "" if isinstance(doc.get("id"), str) and _strings(doc.get("jobs"), JOBS_MAX) else "id and jobs: as the preview gave them"


# --- what is shown -------------------------------------------------------------------------------------------------------------
def _steps(name, missing):
    """`cli_account.look`'s words -> [{"what", "command" (to copy) or None}]"""
    from .cli_account import NOTICE, _start, chrome
    out = []
    for m in missing:
        if m.startswith("sign-in: "):
            out.append({"what": "not signed in", "command": m[len("sign-in: "):]})
        elif m.startswith("setup: "):
            out.append({"what": "not set up yet: start claude once", "command": _start(name)})
        elif m.startswith(NOTICE):
            out.append({"what": "Claude Code's notice about Chrome was not seen yet: start claude once and press Enter at it", "command": chrome(name)})
        else:
            out.append({"what": m, "command": None})
    return out


def _untrusted(name, path):
    """What the repository `path` misses on an account that is itself complete, else None."""
    from .cli_account import _start
    why = termaccount.unready(name, path)
    return {"what": f"{os.path.basename(path)}: start claude there once and trust the folder",
            "command": f"cd {shlex.quote(path)} && {_start(name)}"} if why else None


def shown(cfg, listed, person, about=""):
    """`about`: the key of the repository whose menu is open: it also gets `cannot`."""
    from . import cli_account
    try:
        st = accounts.state()
    except accounts.AccountError as e:
        return {"several": False, "why": str(e), "accounts": [], "repos": []}
    rows, by, live = [], {}, _live() if accounts.several(st) else []
    for r in listed:
        row = {"key": r["key"], "name": r["name"], "path": os.path.realpath(r["path"]), "account": None, "changing": 0, "held": ""}
        try:
            row["account"] = accounts.for_repo(r["path"])
            by.setdefault(row["account"], []).append(r)
            if live:
                rid, want = accounts.key(r["path"]), accounts.ident(row["account"])
                row["changing"] = sum(p["rid"] == rid and p["id"] != want and not p["api"] for p in live)
                row["held"] = termaccount.unready(row["account"], r["path"]) if row["changing"] else ""
        except accounts.AccountError as e:
            row["why"] = str(e)
        rows.append(row)
    with watch_round.one():
        limits, out = accountlimit.limits(cfg, time.time(), person), []
    for name in accounts.names(st):
        got, mine = cli_account.look(name, st, [], email=True), by.get(name, [])
        at, until = limits.get(accounts.ident(name), (None, None))
        missing = _steps(name, got["missing"]) or [m for r in mine if (m := _untrusted(name, r["path"]))]
        out.append({"name": name, "default": got["default"], "state": "missing" if got["missing"] else "limit" if at else "unknown" if at is None else "ready",
                    "missing": missing, "until": until, "repos": [r["name"] for r in mine], **({"email": got["email"]} if "email" in got else {})})
    for row in rows:
        if about and row["key"] == about:
            row["cannot"] = {a["name"]: m["what"] for a in out if a["state"] != "missing" and (m := _untrusted(a["name"], row["path"]))}
    return {"several": accounts.several(st), "accounts": out, "repos": rows}


def _live():
    """The running Claude and Eureka panes whose own file fits a repository: [{"rid", "path", "id" (its account's), "busy", "api"}]."""
    from . import eureka_ids, termrepos, termrestart, termsess
    out = []
    for d in sorted(termsess.term_dir().iterdir()):
        rec = termaccount._json(d / "started.json")
        key, pane, repo = rec.get("key"), rec.get("pane"), rec.get("repo")
        if not (isinstance(key, str) and isinstance(repo, str) and eureka_ids.valid(pane) and pane != 0) or d != termsess.pane_path(key, pane) \
                or key not in termrepos.pane_keys(os.path.realpath(repo)) or termsess.status(key, pane)["state"] != "running":
            continue
        api = termsess.kind(pane) == "eureka" and termsess.read_state(d).get("billing") == billing.API
        out.append({"rid": accounts.key(repo), "path": os.path.realpath(repo), "id": accounts.owner(rec), "busy": termrestart.busy(d) != "", "api": api})
    return out


# --- before the change ---------------------------------------------------------------------------------------------------------
def _refusal(name, path):
    """Why `path` may not go over to `name` now, else ""."""
    try:
        return termaccount.unready(name, path)
    except accounts.AccountError as e:
        return str(e)


def _working(rid, new, waiting, person):
    """The person's tasks in the repository whose job works on another account: it ends there."""
    from . import jobs, orch_person, tasks
    return [{"title": t.data.get("title") or ""} for t in tasks.all_tasks()
            if (j := t.last_job) and j.id not in waiting and t.data.get("repo") and j.status() in jobs.ACTIVE
            and accounts.key(t.data["repo"]) == rid and accounts.owner(j.meta) != new and orch_person.mine(t, person)]


def preview(cfg, doc, listed, person):
    name, new, live, out = doc["account"], accounts.ident(doc["account"]), _live(), []
    with watch_round.one():
        for key in doc["repos"]:
            r = listed.get(key)
            out.append(_facts(cfg, r, name, new, live, listed, person) if r else {"name": "", "refused": GONE})
    return {"preview": True, "account": name, "id": new, "repos": out}


def _facts(cfg, r, name, new, live, listed, person):
    row = {k: r[k] for k in ("key", "name", "path")}
    try:
        row["from"] = accounts.for_repo(r["path"])
    except accounts.AccountError:                   # it names an account that has gone: a new choice is the way out
        row["from"] = None
    try:
        rid = accounts.key(r["path"])
        waiting = accountlimit.standing(r["path"], name)
        due = [p for p in live if p["rid"] == rid and p["id"] != new]
        no = {f: why for f in sorted({p["path"] for p in due}) if (why := _refusal(name, f))}         # as `termaccount.look`: by the pane's own folder
        go, called = [p for p in due if p["path"] not in no], {os.path.realpath(x["path"]): x["name"] for x in listed.values()}
        return dict(row, refused=_refusal(name, r["path"]),
                    also=[x["name"] for x in listed.values() if x["key"] != r["key"] and accounts.key(x["path"]) == rid],
                    panes={"idle": sum(not p["busy"] and not p["api"] for p in go), "busy": sum(p["busy"] and not p["api"] for p in go),
                           "api": sum(p["api"] for p in go)},
                    held=[{"name": called.get(f) or os.path.basename(f), "panes": sum(p["path"] == f for p in due), "why": why} for f, why in no.items()],
                    waiting=[{"id": j.id, "title": t.data.get("title") or "", **({"ended": True} if accountlimit.is_over(j) else {})} for t, j in waiting],
                    stay=accountlimit.kept(cfg, r["path"], name) if waiting else "",
                    working=_working(rid, new, {j.id for _t, j in waiting}, person))
    except accounts.AccountError as e:
        return dict(row, refused=str(e))


# --- the change ----------------------------------------------------------------------------------------------------------------
def change(cfg, doc, listed, _person):
    """`_person`: `accountlimit.free` looks at the tasks of this home's person, the only one this server answers."""
    seen, out = set(doc["jobs"]), []
    with _one:
        for key in doc["repos"]:
            r = listed.get(key)
            out.append(_change(cfg, r, doc["account"], doc["id"], seen) if r else {"name": "", "done": False, "refused": GONE})
    return {"account": doc["account"], "repos": out}


def _change(cfg, r, name, ident, seen):
    from .cli_account import switch
    from .cli_base import UsageError
    from .orch_base import OrchestratorError
    row, lines, why = {"key": r["key"], "name": r["name"], "done": False}, [], _refusal(name, r["path"])
    if why:
        return dict(row, refused=why)
    try:
        for line in switch(cfg, r["path"], name, seen, ident):
            lines.append(line)
    except (OrchestratorError, UsageError, accounts.AccountError) as e:
        why = str(e)[:300]
    except Exception as e:  # noqa: BLE001 - the store is away, a full disk: the other repositories are still changed
        why = type(e).__name__
    if not lines:                                   # the first line comes once the choice is written
        return dict(row, refused=why or "nothing was changed")
    notes = [x.strip() for x in lines[1:] if accountlimit.MOVED not in x] + ([f"its waiting jobs were not looked at to the end: {why}"] if why else [])
    return dict(row, done=True, moved=sum(accountlimit.MOVED in x for x in lines[1:]), notes=notes)
