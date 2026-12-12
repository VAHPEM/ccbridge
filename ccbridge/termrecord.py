# -*- coding: utf-8 -*-
"""The intended-running record of the Terminal panes (task t1210-165853; tmux-continuum's save): which panes should
be running, read by `termrestore` after a Mac restart. `<home>/term/intended.json` {"<key>#<pane>": {"key", "repo",
"pane", "at", "watch"}}, written under `intended.lock` (atomic `jobs.write_json`).

- Added by every `termsess.start` that leaves a host running (`note("add")`): the page's Start / Restart, the
  auto-start when a repo is opened, a rules / context restart, `repo rename`'s restart, a restore; never a Eureka
  (7, `e:<owner>`: G-13, not restored past the memory guard). The Overview pane is: `"<key>#ov"`.
- Dropped only by a deliberate stop (`note("drop")`): Ve's Stop (`termrestart.page_stop`), a close
  (`termsess.forget`: the page's Close, Eureka's close and idle reap; "kept" drops nothing), `repo delete`
  (`drop_repo`, once the folder moved) and `repo forget`. `repo rename` moves its entries (`move`).
- Left by a rules restart (stop + start) and by a host that dies (shutdown signal, crash, power loss).
- `seed()` (board start) adds the panes running then; `save_watch()` keeps each Claude pane's "watch armed" flag
  (no process is left to scan after a crash). Every writer here never raises. Standard library only."""
import json
import os
import sys
import time

from . import config

NAME, LOCK = "intended.json", "intended.lock"
OVERVIEW = "ov"                     # = eureka_ids.OVERVIEW: recorded and restored like a Claude pane
_now = time.time


def _warn(what, e):
    print(f"termrecord: {what}: {type(e).__name__}: {e}", file=sys.stderr)


def record_path():
    return config.home() / "term" / NAME


def _ok(e):
    return (isinstance(e, dict) and isinstance(e.get("key"), str) and isinstance(e.get("repo"), str)
            and (type(e.get("pane")) is int and 0 <= e["pane"] <= 6       # 7: a Eureka, never restored (G-13)
                 or e.get("pane") == OVERVIEW))                            # the Overview pane "ov" (overview_pane)


def _pane(pane):
    return OVERVIEW if pane == OVERVIEW else int(pane)


def read_record():
    """{rid: entry} (well-formed entries only); {} when missing or broken. Never creates anything."""
    try:
        with open(record_path(), encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in doc.items() if _ok(v)} if isinstance(doc, dict) else {}


def _edit(fn, adds=False):
    from . import jobs, termsess
    if not adds and not record_path().exists():     # nothing to drop or move: creates nothing (no term/ dir)
        return {}
    d = termsess.term_dir()
    with jobs.locked(d / LOCK):
        rec = read_record()
        before = json.dumps(rec, sort_keys=True)
        fn(rec)
        if json.dumps(rec, sort_keys=True) != before:
            jobs.write_json(d / NAME, rec)
    return rec


def rid(key, pane):
    return f"{key}#{_pane(pane)}"


def _put(rec, key, repo, pane):
    old = rec.get(rid(key, pane)) or {}
    rec[rid(key, pane)] = dict(old, key=key, repo=os.path.realpath(str(repo)), pane=_pane(pane), at=_now())


def note(op, key, repo, pane, result=None):
    """A start ("add": only when `result` is "running") or a deliberate stop ("drop": unless "kept"). Never raises.
    -> `result`, so a caller wraps its own return value. A Eureka (7, `e:<owner>`) is never recorded: a reboot never
    restores Eurekas past the memory guard (G-13); Ve or tick reopens them."""
    from . import eureka_ids
    try:
        if eureka_ids.kind(pane) == "eureka":
            return result
        if op == "add" and result == "running":
            _edit(lambda r: _put(r, key, repo, pane), adds=True)
        elif op == "drop" and result != "kept":
            _edit(lambda r: r.pop(rid(key, pane), None))
    except Exception as e:  # noqa: BLE001 - the record never breaks a start or a stop
        _warn(f"{op} pane {pane}", e)
    return result


def _keys(paths):
    from . import termrepos
    return {k for p in paths for q in {p, os.path.realpath(p)} for k in termrepos.pane_keys(q)}


def drop_repo(paths):
    """`repo delete` (its folder moved) / `repo forget`: every entry of the repo, under any spelling. Never raises."""
    try:
        keys, reals = _keys(paths), {os.path.realpath(p) for p in paths}
        _edit(lambda r: [r.pop(k) for k, e in list(r.items()) if e["key"] in keys or e["repo"] in reals])
    except Exception as e:  # noqa: BLE001
        _warn("drop repo", e)


def move(spellings, dest):
    """`repo rename` done: its entries move to `dest`, same key form (as `termrestart.after_rename`). Never raises."""
    from . import termrepos
    new = termrepos.pane_keys(dest)

    def edit(r):
        for k, e in list(r.items()):
            idx = next((termrepos.pane_keys(s).index(e["key"]) for s in spellings
                        if e["key"] in termrepos.pane_keys(s)), None)
            if idx is not None:
                del r[k]
                r[rid(new[idx], e["pane"])] = dict(e, key=new[idx], repo=os.path.realpath(dest))
    try:
        _edit(edit)
    except Exception as e:  # noqa: BLE001
        _warn("move", e)


def seed():
    """Add every pane running now (its host alive by `ps`), so the first reboot after this code lands works too."""
    from . import eureka_pane, termrepos, termsess
    if not record_path().parent.is_dir():   # no pane ever ran here: nothing to seed, and a read creates no term/ dir
        return []
    paths = set(termrepos.known_paths()) | {rp for rp, _ in eureka_pane.open_panes()}
    found = []
    for p in sorted(paths):
        for key in termrepos.pane_keys(p):
            for pane in termsess.PANES:
                if termsess.kind(pane) == "eureka":
                    continue                    # never restored (see `note`)
                d = termsess.pane_path(key, pane)
                st = termsess.read_state(d)
                if st.get("state") == "running" and termsess._lives(termsess._host(st), d) is True:
                    found.append((key, st.get("repo") if isinstance(st.get("repo"), str) else p, pane, st, d))
    try:                            # the Overview pane (one per Mac, its pseudo-repo is no Terminal repo)
        from . import overview_ids
        key, d = overview_ids.key(), overview_ids.pane_dir()
        st = termsess.read_state(d)
        if st.get("state") == "running" and termsess._lives(termsess._host(st), d) is True:
            found.append((key, str(overview_ids.home()), OVERVIEW, st, d))
    except Exception as e:  # noqa: BLE001 - the others are still seeded
        _warn("seed overview", e)
    added = []

    def edit(r):                    # looked at again under the lock: a Stop drops (after its host is gone) under it
        for k, rp, n, st, d in found:
            if rid(k, n) not in r and termsess._lives(termsess._host(st), d) is True:
                _put(r, k, rp, n)
                added.append((k, rp, n))
    if found:
        _edit(edit, adds=True)
    return added


def save_watch():
    """Record, for each running Claude pane, whether its `ccbridge watch` is armed (read after a crash)."""
    from . import termscan, termsess
    rec, flags = read_record(), {}
    with termscan.one_table():
        for k, e in rec.items():
            d = termsess.pane_path(e["key"], e["pane"])
            if termsess.kind(e["pane"]) in ("claude", "overview") and termsess.read_state(d).get("state") == "running":
                got = termscan.scan(d)
                if got is not None:
                    flags[k] = bool(got["watch"])
    if any(rec[k].get("watch") != f for k, f in flags.items()):
        _edit(lambda r: [r[k].__setitem__("watch", f) for k, f in flags.items() if k in r])


def owns_open(d):
    """Does the orchestrator identity of pane dir `d` (`<repo>/p<N>`, `orch_ident.pane_of_dir`) own an open task or
    plan, by the owner `ccbridge orch list` lists it under (`orch_aware.owner_of`)? False when it cannot tell."""
    try:
        from . import jobs, orch_aware, orch_ident, tasks
        hit = orch_ident.pane_of_dir(d)
        if not hit or hit[0] == orch_ident.UNKNOWN:
            return False
        with jobs.ps_snapshot():
            return any(t.status() not in tasks.FINAL and orch_aware.owner_of(t) == hit[0] for t in tasks.all_tasks())
    except Exception as e:  # noqa: BLE001 - owners unreadable: no wake-up message, the restore goes on
        _warn("owners", e)
        return False
