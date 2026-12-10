# -*- coding: utf-8 -*-
"""Token audit state: where it lives, one lock for all of it, atomic writes.

`~/.ccbridge/audits/<repo-key>.json` per repo (the policy's state: checks, analyses, audits, auto_off) and
`~/.ccbridge/audits/<repo-key>/<UTC stamp>.json` + `<UTC stamp>/` (analysis.md, the worker's audit.md) per analysis.
`_global.json` holds the last alert check's time. Every write of any of these files happens while ONE flock is held
(`audits/.lock`: `held()`): `tick`, `audit run` and `audit reset` take it, so two ticks never race; tick takes it
without waiting (a busy lock skips the round). Writes go through `jobs.write_json` (temp file + rename).
After `ccbridge repo rename` a repo's state goes to its new path's file (`placed`; the reports stay where they were
written): `termrename` takes the lock once for it, and so does whoever takes it next (a killed rename, a busy lock).
`excluded()` names the runs whose tokens never count toward a repo's alerts (the audits' follow-up tasks)."""
import contextlib
import errno
import fcntl
import hashlib
import json
import os
import re
import time

from ccbridge import config, jobs, termalias

SCHEMA = "ccbridge.tokaudit/1"
_KEY = re.compile(r"[^A-Za-z0-9._-]+")
_excl = {"sig": None, "ids": frozenset()}


class Busy(Exception):
    """Another process holds the audits lock."""


def root():
    return config.home() / "audits"


def repo_key(repo):
    """`<basename>-<8 hex of the real path's sha256>`: readable, and two repos of one name never share it."""
    real = os.path.realpath(config.expand(repo))
    base = _KEY.sub("-", os.path.basename(real))[:40].strip("-.") or "repo"
    return f"{base}-{hashlib.sha256(real.encode('utf-8', 'surrogateescape')).hexdigest()[:8]}"


def state_path(key):
    return root() / f"{key}.json"


def utc_stamp(now):
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))


@contextlib.contextmanager
def held(wait=10.0):
    """The audits lock. `wait` 0: raise Busy at once when another process holds it."""
    d = root()
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(d / ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        end = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as e:
                if e.errno not in (errno.EAGAIN, errno.EACCES) or time.monotonic() >= end:
                    raise Busy("another ccbridge process is working on the token audits") from None
                time.sleep(0.05)
        _settle()
        yield
    finally:
        os.close(fd)


def new_state(key, repo):
    return {"schema": SCHEMA, "key": key, "repo": os.path.realpath(config.expand(repo)), "alert_since": None,
            "alert_kinds": [], "last_check": None, "last_analysis": None, "pending_worker": None, "audits": [],
            "auto_off": None}


def load(key, repo=None):
    """The repo's state (a fresh one when missing or unreadable: never fatal)."""
    try:
        with open(state_path(key), encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict) and st.get("schema") == SCHEMA:
            for k, v in new_state(key, repo or st.get("repo") or "").items():
                st.setdefault(k, v)
            return st
    except (OSError, ValueError):
        pass
    return new_state(key, repo or "")


def save(st):
    root().mkdir(parents=True, exist_ok=True, mode=0o700)
    jobs.write_json(state_path(st["key"]), st)


def all_states():
    """[state] of every repo with an audit state file."""
    out = []
    try:
        names = sorted(os.listdir(root()))
    except OSError:
        return out
    for n in names:
        if n.endswith(".json") and not n.startswith("_"):
            st = load(n[:-5])
            if st.get("repo"):
                out.append(st)
    return out


# --- after a rename ------------------------------------------------------------------------------
SINGLES = ("last_analysis", "pending_worker", "auto_off")


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _raw(e):
    return _num(e.get("started", e.get("ts")))


def _at(e):
    """Since when the entry `e` is under its state's path: its own time, or the rename that brought it there (`moved`)."""
    t = _raw(e)
    return t if t is None else max(t, _num(e.get("moved")) or 0)


def _events(st):
    return [*(st.get("audits") or []), *(st.get("resets") or []), *(st[k] for k in SINGLES if st.get(k))]


def _latest(st):
    return max([_raw(e) or 0 for e in _events(st)] or [0])


def _streak(st):
    return {"ts": st.get("last_check"), "moved": st.get("moved")}


def _split(st, rows):
    """Take out of `st` what belongs to a repo that was renamed since -> {its path now: a part of a state}."""
    src, parts, latest = st["repo"], {}, _latest(st)

    def goes(e):
        """The part `e` belongs to, or None: it stays. Marks `e` with the rename that brought it where it is."""
        t = _at(e)
        to, at = termalias.place(src, t, rows)
        if t is not None and at > t:
            e["moved"] = at
        return None if to == src else parts.setdefault(to, {"audits": [], "resets": []})
    for k in ("audits", "resets"):
        stay = []
        for e in st.get(k) or []:
            part = goes(e)
            (stay if part is None else part[k]).append(e)
            if part is not None and k == "audits" and e.get("stamp"):
                e.setdefault("dir", str(root() / st["key"] / e["stamp"]))     # its worker may still write there
        if k in st:
            st[k] = stay
    for k in SINGLES:
        part = goes(st[k]) if st.get(k) else None
        if part is not None:
            part[k], st[k] = st[k], None
    streak = _streak(st)
    part = goes(streak)
    if streak["moved"]:
        st["moved"] = streak["moved"]
    if part is not None:
        part.update({k: st.get(k) for k in ("alert_since", "alert_kinds", "last_check", "moved")})
        st.update(alert_since=None, alert_kinds=[], last_check=None)
    for to, part in parts.items():
        if part.get("auto_off"):                            # its reason names the command with the path
            off = part["auto_off"]
            off["reason"] = str(off.get("reason") or "").replace(f"audit reset {src}`", f"audit reset {to}`")
        if _latest(part) and _latest(part) >= latest:
            part.update(note=st.pop("note", ""), waiting=st.pop("waiting", None))
    return parts


def _set_apart(st, rows):
    """What another repo (deleted, moved by hand) left at the path before a rename brought this one there rules nothing
    here: its audits go to `earlier` (`excluded` still reads them), the rest is dropped."""
    came = max([ts for _, new, ts, _ in rows if termalias._tail(os.path.normpath(st["repo"]), (new,)) is not None] or [0])
    mine = {id(e) for e in _events(st) if _at(e) is None or _at(e) >= came}
    if any(id(e) not in mine for e in _events(st)):
        if not mine:
            st.update(note="", waiting=None)
        st["earlier"] = (st.get("earlier") or []) + [a for a in st.get("audits") or [] if id(a) not in mine]
        for k in ("audits", "resets"):
            st[k] = [e for e in st.get(k) or [] if id(e) in mine]
        st.update({k: None for k in SINGLES if st.get(k) and id(st[k]) not in mine})
    if (_at(_streak(st)) or came) < came:
        st.update(alert_since=None, alert_kinds=[], last_check=None)


def _merge(st, part):
    """Add `part` (`_split`) to the state of the path it belongs to now; of two the later one counts."""
    def key(e):
        return (_at(e) or 0, _raw(e) or 0) if e else (0, 0)
    if _latest(part) and _latest(part) >= _latest(st):
        st.update(note=part.get("note", ""), waiting=part.get("waiting"))
    for k in ("audits", "resets"):
        have = {(e.get("stamp"), _raw(e)) for e in st.get(k) or []}          # there already: a crash between two writes
        more = [e for e in part[k] if (e.get("stamp"), _raw(e)) not in have]
        if more:
            st[k] = sorted([*(st.get(k) or []), *more], key=lambda e: _raw(e) or 0)
    if part.get("last_analysis") and key(part["last_analysis"]) >= key(st.get("last_analysis")):
        st.update(last_analysis=part["last_analysis"], pending_worker=part.get("pending_worker"))
    off = part.get("auto_off")
    if off and key(off) >= key(st.get("auto_off")) and not any((_raw(r) or 0) > _raw(off) for r in st.get("resets") or []):
        st["auto_off"] = off
    if key(_streak(part)) > key(_streak(st)):
        st.update({k: part.get(k) for k in ("alert_since", "alert_kinds", "last_check", "moved")})


def placed(states, rows):
    """`states` with everything under the path its repo has now (`rows`: `termalias.renames()`), each entry by its own
    time: the next repo at an old path keeps what it made there. A state left empty is dropped. Changes `states`."""
    out = {st["key"]: st for st in states}
    moves = []
    for st in states:
        parts = _split(st, rows) if termalias.touched(st["repo"], rows) else {}
        moves += [(st["key"], to, part) for to, part in parts.items()]
    for st in states:
        _set_apart(st, rows)
    for _, to, part in moves:
        key = repo_key(to)
        if key not in out:
            out[key] = new_state(key, to)
        _merge(out[key], part)
    for key in {k for k, _, _ in moves}:
        if not (_events(out[key]) or out[key].get("alert_kinds") or out[key].get("earlier")):
            del out[key]
    return list(out.values())


def _settle():
    """Write `placed` (the lock is held). Never raises: an unreadable state must not stop its caller."""
    try:
        rows = termalias.renames()
        states = all_states() if rows else []
        if not states:
            return
        before = {st["key"]: json.dumps(st, sort_keys=True) for st in states}
        size = {st["key"]: len(_events(st)) for st in states}
        after = placed(states, rows)
        changed = [st for st in after if json.dumps(st, sort_keys=True) != before.get(st["key"])]
        for st in sorted(changed, key=lambda s: size.get(s["key"], 0) - len(_events(s))):      # those that gain first
            save(st)
        for key in set(before) - {st["key"] for st in after}:
            os.unlink(state_path(key))
    except Exception:  # noqa: BLE001 - the next one to take the lock tries again
        pass


def follow():
    """After a successful rename (no other lock held: a tick takes the start lock inside this one). Never raises: when
    the lock is busy or a Ctrl-C comes, the next tick does it."""
    try:
        if root().is_dir():
            with held(wait=2.0):
                pass
    except (Exception, KeyboardInterrupt):  # noqa: BLE001 - the rename is done
        pass


def global_state():
    try:
        with open(root() / "_global.json", encoding="utf-8") as f:
            g = json.load(f)
        return g if isinstance(g, dict) else {}
    except (OSError, ValueError):
        return {}


def save_global(g):
    root().mkdir(parents=True, exist_ok=True, mode=0o700)
    jobs.write_json(root() / "_global.json", g)


def excluded():
    """Run / task ids whose tokens never count toward a repo's alerts: every audit's follow-up task (its id and its
    beacon run's name). Re-read only when the audits folder or a state file changed (one listdir + stats)."""
    d = root()
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".json") and not n.startswith("_"))
        sig = tuple((n, os.stat(d / n).st_mtime_ns) for n in names)
    except OSError:
        return frozenset()
    if sig == _excl["sig"]:
        return _excl["ids"]
    ids = set()
    for n in names:
        st = load(n[:-5])
        for a in [*(st.get("audits") or []), *(st.get("earlier") or [])]:
            for k in ("task", "run", "job"):
                if isinstance(a.get(k), str) and a[k]:
                    ids.add(a[k])
    _excl.update(sig=sig, ids=frozenset(ids))
    return _excl["ids"]
