# -*- coding: utf-8 -*-
"""Token audit state: where it lives, one lock for all of it, atomic writes.

`~/.ccbridge/audits/<repo-key>.json` per repo (the policy's state: checks, analyses, audits, auto_off) and
`~/.ccbridge/audits/<repo-key>/<UTC stamp>.json` + `<UTC stamp>/` (analysis.md, the worker's audit.md) per analysis.
`_global.json` holds the last alert check's time. Every write of any of these files happens while ONE flock is held
(`audits/.lock`: `held()`): `tick`, `audit run` and `audit reset` take it, so two ticks never race; tick takes it
without waiting (a busy lock skips the round). Writes go through `jobs.write_json` (temp file + rename).
`excluded()` names the runs whose tokens never count toward a repo's alerts (the audits' follow-up tasks)."""
import contextlib
import errno
import fcntl
import hashlib
import json
import os
import re
import time

from . import config, jobs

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
        for a in load(n[:-5]).get("audits") or []:
            for k in ("task", "run", "job"):
                if isinstance(a.get(k), str) and a[k]:
                    ids.add(a[k])
    _excl.update(sig=sig, ids=frozenset(ids))
    return _excl["ids"]
