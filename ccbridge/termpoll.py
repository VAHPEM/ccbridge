# -*- coding: utf-8 -*-
"""The Terminal tab's one poll (`GET /api/term/panes?repo=K`, every 15 s while a repo is open): the panes' entries
plus `repos_version`, a cheap fingerprint of the repo registry files, so the page re-reads the repo list only when a
pane created, renamed or deleted a repo (no poll of its own: Ve does not want a fast timer), `waiting`, every
repo's Claude panes that wait for Ve's answer (`termwait.all_waiting`: {key: [{pane, kind, at}]}), and `quiet`, each
repo's quiet state as of `termidle`'s last look: {key: null | {"kind": "done"|"waiting", "since", "open_tasks"}} for
the asked repo and every one with a running Claude pane (a key not in it: null), and `running`, what runs per repo of
the repo list (`termidle.running`: {key: counts}; a key not in it: nothing known to run).

While no repo is open the page asks `GET /api/term/panes?markers=1` instead (same rules): the markers alone.

`repos_version` = sha1 of (st_ino, st_size, st_mtime_ns) of `term/repos.json` (create / rename / delete rewrite it
atomically) and `term/rename_status.json` (renaming / failed / renamed / deleting records): two `stat` calls, no
directory walk, no git, no JSON parse. It also rides on the 404 of a repo that is gone (the open repo was renamed or
deleted): the page re-reads the list and follows a rename (`renamed_from`). Standard library only."""
import hashlib
import os

from . import termctx, termidle, termscan, termsess, termwait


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
    return 200, {"repos_version": repos_version(), "waiting": termwait.all_waiting(), "quiet": termidle.states(),
                 "running": termidle.running(listing)}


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
    except (termsess.TermError, OSError) as e:
        return 500, {"error": f"{type(e).__name__}: {e}"[:300]}
    return 200, {"repo": key, "panes": panes, "repos_version": repos_version(), "waiting": termwait.all_waiting(),
                 "quiet": dict({key: None}, **termidle.states()),
                 "running": termidle.running(listing)}
