# -*- coding: utf-8 -*-
"""The Terminal tab's one poll (`GET /api/term/panes?repo=K`, every 15 s while a repo is open): the panes' entries
plus `repos_version`, a cheap fingerprint of the repo registry files, so the page re-reads the repo list only when a
pane created, renamed or deleted a repo (no poll of its own: Ve does not want a fast timer), `waiting`, every
repo's Claude panes that wait for Ve's answer (`termwait.all_waiting`: {key: [{pane, kind, at}]}), and `quiet`, each
repo's quiet state as of `termidle`'s last look: {key: null | {"kind": "done"|"waiting", "since", "open_tasks", "open_reqs", "asks"}} for
the asked repo and every one with a running Claude pane (a key not in it: null), and `running`, what runs per repo of
the repo list (`termidle.running`: {key: counts}; a key not in it: nothing known to run), and `slots`, the state of
each repo's own panes (`slots`: {key: {"0".."6": word}}: the repo list's marks and the pane headers' word), and
`names`, the plan names of the Claude panes among them (`names_of`: the repo list's lines).

While no repo is open the page asks `GET /api/term/panes?markers=1` instead (same rules): the markers alone.

`repos_version` = sha1 of (st_ino, st_size, st_mtime_ns) of `term/repos.json` (create / rename / delete rewrite it
atomically) and `term/rename_status.json` (renaming / failed / renamed / deleting records): two `stat` calls, no
directory walk, no git, no JSON parse. It also rides on the 404 of a repo that is gone (the open repo was renamed or
deleted): the page re-reads the list and follows a rename (`renamed_from`). Standard library only."""
import hashlib
import os
import re

from . import eureka_ids, eureka_names, names, termclose, termctx, termidle, termrestart, termscan, termsess, termwait, webread


def repos_version():
    """A short opaque string that changes whenever a repo registry file is replaced or rewritten; never raises."""
    parts = []
    try:
        from . import termrepos
        paths = (termrepos.registry_path(), termrepos.status_path())
    except Exception:  # noqa: BLE001 - no registry (termrepos missing): one constant version
        paths = ()
    for p in paths:
        try:
            st = os.stat(p)
            parts.append(f"{st.st_ino}:{st.st_size}:{st.st_mtime_ns}")
        except OSError:
            parts.append("-")
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def markers_answer(listing):
    """(status, doc) of `GET /api/term/panes?markers=1`; `listing`: the repo list ([{"key", "path"}])."""
    return 200, {"repos_version": repos_version(), "waiting": eureka_waiting(termwait.all_waiting(), listing),
                 "quiet": termidle.states(),
                 "running": termidle.running(listing), **slots_and_names(listing)}


def panes_answer(key, repo_path, listing=()):
    """(status, doc) of `GET /api/term/panes?repo=key`; `repo_path(key)` -> the repo's path or None; `listing`: the
    repo list, for `running`."""
    if not key:
        return 400, {"error": "repo required"}
    rp = repo_path(key)
    if rp is None:
        return 404, {"error": "unknown repo", "repos_version": repos_version()}
    try:
        with termscan.one_table():                        # one `ps` however many stale panes
            panes = [termctx.pane_entry(key, rp, p) for p in termsess.listed(key)]
            idle = {w["pane"]: w for w in termwait.no_watch(key)}
    except (termsess.TermError, OSError) as e:
        return 500, {"error": f"{type(e).__name__}: {e}"[:300]}
    for e in panes:
        e.update(pane_name(rp, e.get("pane")))
        if e.get("pane") in idle:                         # its own ended or waiting task, and nothing wakes it
            e["no_watch"] = {k: idle[e["pane"]][k] for k in ("since", "tasks")}
    return 200, {"repo": key, "panes": panes, "plan_labels": plan_labels(rp), "repos_version": repos_version(),
                 "waiting": eureka_waiting(termwait.all_waiting(), listing, {key: rp}),
                 "quiet": dict({key: None}, **termidle.states()),
                 "running": termidle.running(listing), **slots_and_names([{"key": key, "path": rp}, *listing])}


def slots_and_names(listing):
    s = slots(listing)
    return {"slots": s, "names": names_of(listing, s)}


def names_of(listing, slots):
    """{repo key: {pane: {"name", "plans"}}} of the Claude panes in `slots`, named as their cards are (`pane_name`: what
    `names` caches, no dossier read when nothing changed); a pane without a name is left out. Never raises."""
    out = {}
    for r in listing:
        key, rp = r.get("key"), r.get("path")
        if key in out or key not in slots or not isinstance(rp, str) or not rp:
            continue
        got = {p: n for p in slots[key] if p != "0" for n in [pane_name(rp, int(p))] if n}
        if got:
            out[key] = got
    return out


def slots(listing):
    """{repo key: {pane: word}} of the repos of `listing` that have panes: the terminal ("0") "open" while it runs; a
    Claude pane that exists "working" (its turn or a subagent runs), "idle", "running" (no hook record: unknown) or
    "stopped". Who waits for Ve is `waiting`'s. Small files, read again only when they changed,
    and the pid check, no process; never raises."""
    out = {}
    for r in listing:
        key, got = r.get("key"), {}
        if not isinstance(key, str) or key in out:
            continue
        for p in (*termclose.CLAUDE, 0):
            try:
                if p and not termclose.exists(key, p):
                    continue
                d = termsess.pane_path(key, p)
                runs = termwait.alive(webread.read_json(str(d / "state.json")) or {}, ps=False)
                act = p and runs and webread.read_json(str(d / "activity.json"))
                if p or runs:
                    got[str(p)] = ("open" if not p else "stopped" if not runs else "running" if not act else
                                   "working" if act.get("agents") or termrestart._turn(act) else "idle")
            except (OSError, ValueError, termsess.TermError):
                pass
        if got:
            out[key] = got
    return out


def eureka_waiting(waiting, listing, more=None):
    """`waiting` with "label" = the Eureka's name (`eureka_names.name`) on each waiting pane 7 of a repo whose path
    `listing` ([{"key", "path"}]) or `more` ({key: path}) gives (the repo list's marker names it); nothing else read."""
    paths = dict(more or {})
    for key, ws in waiting.items() if isinstance(waiting, dict) else ():
        for w in ws if isinstance(ws, list) else ():
            if not (isinstance(w, dict) and w.get("pane") == 7):
                continue
            if key not in paths:
                paths.update((r.get("key"), r.get("path")) for r in listing if isinstance(r, dict))
            try:
                if isinstance(paths.get(key), str) and paths[key]:
                    w["label"] = eureka_names.name(paths[key], None)
            except Exception:  # noqa: BLE001 - the marker then says "pane 7"
                pass
    return waiting


_JOINED = re.compile(r"^P[0-9]+(?: \+ P[0-9]+)+$")
PLANS_MAX = 200


def _repo_name(rp):
    """The repo's name as identities carry it (`orch_ident.pane_of_dir`: basename of the realpath). `names` gets the
    name, never the path: a path lookup reads the rename record on every call, the name only the cached index."""
    real = os.path.realpath(rp)
    return os.path.basename(real) or real


def pane_name(rp, pane):
    """{"name", "plans"} of an orchestrator pane (1-6: `<repo>/p<N>`, 7: `<repo>/eureka`, the identity `orch_ident`
    gives it), all from `names` (index + the plans' task.json, each cached by its stat): `name` = `owner_label`
    with its plan's whole title (`_uncut`: the page cuts what has no room),
    `plans` = the full labels of its open plans when the name joins two or more ("P3 + P4"), else []. The shell (0)
    and anything unknown: {} (the page keeps its own title). An Eureka pane (7, `e:<owner>`): `eureka_names.pane_name`,
    plans []. Never raises (a names failure: no name)."""
    if pane == 7 or eureka_ids.is_owned(pane):
        try:
            return {"name": eureka_names.pane_name(rp, pane), "plans": []}
        except Exception:  # noqa: BLE001 - as below: the page keeps its title
            return {}
    if not isinstance(pane, int) or not 1 <= pane <= 7:
        return {}
    repo = _repo_name(rp)
    ident = f"{repo}/" + ("eureka" if pane == 7 else f"p{pane}")
    try:
        name = _uncut(names.owner_label(ident), ident)
    except Exception:  # noqa: BLE001 - a broken store / dossier must not break the poll: the page keeps its title
        return {}
    try:
        plans = _joined_labels(names.owner_label(ident, repo=True), repo) if _JOINED.match(name) else []
    except Exception:  # noqa: BLE001 - e.g. two repos of one name (RefError): the name alone, no hover list
        plans = []
    return {"name": name, "plans": plans}


_ONE = re.compile(r"^(?P<done>✓ )?(?:(?P<repo>.+?) )?(?P<p>P[0-9]+): ")


def _uncut(name, ident):
    """`owner_label` cuts a title at 60 characters; the pane's name has all of it. In doubt: `name`."""
    if not name.endswith("…"):
        return name
    m = _ONE.match(names.owner_label(ident, repo=True))
    try:
        title = names.index()["info"][names.resolve(m.group("p"), repo=m.group("repo"))]["title"] if m else ""
    except Exception:  # noqa: BLE001 - two repos of one name: the short name is still right
        title = ""
    return f"{m.group('done') or ''}{m.group('p')}: {' '.join(title.split())}" if title else name


_PART = re.compile(r"^(?:(?P<repo>.+) )?(?P<p>P[0-9]+)$")


def _joined_labels(full, home):
    """Full labels of a joined name given with its repos ("beacon P1 + ccbridge P2 + P3", `owner_label(repo=True)`):
    each P<n> is resolved in its own repo (the last one named before it), since a pane may own plans of other repos.
    When any plan is outside the pane's repo `home`, every label names its repo ("beacon P1: ...", the spec's rule
    where repos mix); else the plain "P<n>: <title>"."""
    parts, where = [], None
    for part in full.split(" + "):
        m = _PART.match(part)
        if not m or not (m.group("repo") or where):
            raise ValueError(f"unexpected joined name {full!r}")
        where = m.group("repo") or where
        parts.append((where, m.group("p")))
    mixed = any(r != home for r, _ in parts)
    return [names.label(names.resolve(p, repo=r), repo=mixed) for r, p in parts]


def plan_labels(rp):
    """The Terminal plans panel's rows: [{"id", "label": "P<n>: <title>"}] of the repo in `names.plans_order` (running
    first, then newest P first), at most PLANS_MAX; a names failure: []."""
    try:
        return [{"id": t, "label": names.label(t)} for t in names.plans_order(_repo_name(rp))[:PLANS_MAX]]
    except Exception:  # noqa: BLE001 - the poll goes on; the panel then shows the board's titles
        return []
