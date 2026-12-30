# -*- coding: utf-8 -*-
"""`ccbridge factory update` and `--back`, in the core (docs/design/STORE.md 5.1, "Updates"): merged main of ccbridge becomes the version that the core
and every person's commands run.

    1 try      the new folder beside the old one, its programs started, without the store
    2 dump     only with a migration: the door refuses, then a dump and the position of the server's log
    3 migrate  with the new code
    4 read     once with the new code; the link moves; the core ends itself and systemd starts it again

The first person asks by a file in their own folder of /srv/factory-in (`factory_cli`), not through the door: it is shut meanwhile, and stays shut when a
migration was saved and the rest failed. `H/update.json` says how far it came, for everybody to read. It is written before each step, so a core that
died in the middle knows what is true: before step 3 nothing was changed; from there on `factory update` goes on where it stopped."""
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import boardpeople, config, corehome, factory_core, jobs, mergeq_bare, store, store_door, store_factory

FILE = "update.json"
UNDER_WAY = "an update of ccbridge is under way: nothing was changed, try again in a minute"
SAVED = ("migrate", "read")             # steps after which the store may have the new version
KEEP = 3                                # versions of ccbridge that stay in app/
_lock = threading.Lock()


class Failed(Exception):
    """Why the update stopped."""


def state():
    d = jobs.read_json(config.home() / FILE, {})
    return d if isinstance(d, dict) else {}


def _put(**more):
    p = config.home() / FILE
    new = dict(state(), at=jobs.now_iso(), **more)
    corehome.write_open(p, new)
    return new


def _folder(commit):
    return factory_core.app() / f"ccbridge-{commit}"


def running():
    """The commit that the link names."""
    try:
        name = os.readlink(factory_core.app() / "ccbridge")
    except OSError:
        return None
    m = re.fullmatch(r"ccbridge-([0-9a-f]{40,64})", name)
    return m and m[1]


def _python(commit, *argv, timeout=1800):
    """A program of the version `commit`. -> its output; `Failed` with its last line."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    try:
        p = subprocess.run([sys.executable, *argv], cwd=str(_folder(commit)), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Failed(f"{type(e).__name__} in the version {commit[:10]}") from None
    if p.returncode:
        raise Failed(((p.stderr or p.stdout).strip().splitlines() or ["no output"])[-1][:300])
    return p.stdout.strip()


def _schema(commit):
    """(oldest, newest) version of the store that this version runs on."""
    out = _python(commit, "-c", "from ccbridge import store, store_schema; print(store.OLDEST, store_schema.LATEST)", timeout=60)
    old, new = out.split()
    return int(old), int(new)


def _link(commit):
    new = factory_core.app() / "ccbridge.new"
    if os.path.lexists(new):
        os.unlink(new)
    os.symlink(f"ccbridge-{commit}", new)
    os.replace(new, factory_core.app() / "ccbridge")


def _make(commit, copy):
    def go(d):
        factory_core.git(["clone", "-q", "--no-checkout", str(copy), str(d)])
        factory_core.git(["checkout", "-q", "--detach", commit], d)
        for top, _, files in os.walk(d):                        # everybody's commands run from it, and the core's umask is 077
            os.chmod(top, 0o755)
            for f in files:
                p = os.path.join(top, f)
                if not os.path.islink(p):
                    os.chmod(p, 0o755 if os.stat(p).st_mode & 0o100 else 0o644)
    factory_core._new_folder(_folder(commit), go)


def _source():
    """(the bare copy of ccbridge, the commit of its main)"""
    for r in mergeq_bare.table().values():
        if r["dir"] == "ccbridge.git":
            d = config.home() / "repos" / r["dir"]
            return d, mergeq_bare.rev(d, f"refs/heads/{r['branch']}")
    raise Failed("the core has no copy of ccbridge")


# --- the way there ------------------------------------------------------------------------------------------------------
def update():
    """All steps, or those that are left. -> what to say; the core ends itself after it when the link moved."""
    was, st = running(), state()
    if st.get("step") in SAVED and st.get("to"):
        new = st["to"]                                      # it goes on where it stopped, with the same version
    else:
        copy, new = _source()
        if not new:
            raise Failed("the copy of ccbridge has no main")
        if new == was:
            return _done(f"nothing to do: {new[:10]} runs already", new)
        # `then` is what holds once the link has moved: until that the version before, and its dump, stay as they are
        _put(step="try", to=new, then={"was": was, "dump": None, "lsn": None}, error=None)
        _make(new, copy)
        _python(new, "-m", "ccbridge.factory_core", "ready")
    _, newest = _schema(new)
    have = store_factory.version()
    if have > newest:
        raise Failed(f"the store is version {have}, the new ccbridge knows {newest}")
    if have < newest:
        store_door.shut(UNDER_WAY)
        if st.get("step") not in SAVED:
            _put(step="dump")
            lsn = store_factory.wal_position()
            path = factory_core.dump_folder() / f"before-update-v{have}-{time.strftime('%Y%m%d-%H%M%S')}.dump"
            factory_core.pg_dump(str(path))
            _put(then={"was": was, "dump": str(path), "lsn": lsn})
        _put(step="migrate")
        _python(new, "-m", "ccbridge.factory_core", "migrate")
    _put(step="read")
    _python(new, "-m", "ccbridge.factory_core", "look")
    _link(new)
    _moved()
    return f"{new[:10]} runs from now on" + (f"; dump before it: {state().get('dump')}" if have < newest else "")


def _moved():
    """The link has moved, there or back: only now the version before it, and the dump, are those of this move."""
    _put(**dict(state().get("then") or {}, step="link", then=None))


def back():
    """The link back to the version before, when that one knows the store as it is now."""
    st, now = state(), running()
    was = st.get("was")
    if st.get("step") in SAVED:                             # `was` and `dump` are still those of the update before it
        raise Failed(f"refused, nothing was moved: {st.get('error') or 'an update stopped after its migration was saved; `ccbridge factory update` goes on'}")
    if not was or was == now or not _folder(was).is_dir():
        raise Failed("there is no version before this one here")
    old, newest = _schema(was)
    have = store_factory.version()
    if not old <= have <= newest:
        raise Failed(f"refused, nothing was moved: the store is version {have}, the ccbridge before knows {newest}. The dump from before: "
                     f"{st.get('dump') or 'none'}. The way out is a newer version that repairs the fault, or that dump loaded by the administrator")
    _put(step="back", to=was, then={"was": now}, error=None)        # before the link moves: `settle` ends it when the core dies here
    try:
        _link(was)
    except OSError as e:
        raise Failed(_failed(f"{type(e).__name__}: {e}")) from None
    _moved()
    return f"{was[:10]} runs again"


def _done(text, commit):
    _put(step="done", to=commit, error=None, said=text)
    return text


def _failed(why):
    """After a failure: open again when the store is as it was, else shut until `factory update` is through. -> the sentence"""
    st = state()
    then = st.get("then") or {}
    saved = False
    if st.get("step") in SAVED:
        try:
            saved = store_factory.version() > _schema(running())[1]
        except (Failed, store.StoreError):
            saved = True                                    # it cannot be told: shut is the safe side
    if saved:
        text = (f"the update stopped after its migration was saved: {why}. The door stays shut; `ccbridge factory update` goes on. "
                f"Dump from before: {then.get('dump')} (log position {then.get('lsn')})")
        store_door.shut(text)
        _put(error=text)
    else:
        text = f"the {'way back' if st.get('step') == 'back' else 'update'} stopped, nothing was changed: {why}"
        _put(step="failed", then=None, error=text)
        store_door.shut(None)
    return text


def settle():
    """At the start of the core: what an update left that ended with the core."""
    st = state()
    if st.get("step") in ("read", "back") and st.get("to") and st["to"] == running():      # it ended between the link and its note
        _moved()
        st = state()
    if st.get("step") == "link":
        _done(f"{str(st.get('to'))[:10]} runs", st.get("to"))
        _tidy(st)
    elif st.get("step") in ("try", "dump", "back") + SAVED:
        _failed("the core ended in the middle")


def _tidy(st):
    """Old versions go, but the running one, the one before and the newest few."""
    stay = {f"ccbridge-{x}" for x in (st.get("to"), st.get("was"), running()) if x}
    found = sorted((p for p in factory_core.app().glob("ccbridge-*") if p.is_dir() and not p.is_symlink()), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in found[KEEP:]:
        if p.name not in stay:
            shutil.rmtree(p, ignore_errors=True)


# --- who asks ------------------------------------------------------------------------------------------------------------
def asked():
    """The order that the first person laid down, taken away: "update", "back" or None. Theirs by the owner of the file, not by what it says."""
    account = boardpeople.accounts().get(factory_core.FIRST) or state().get("first")
    if not account:
        return None
    p = Path(mergeq_bare.IN) / account / "update.json"
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    with os.fdopen(fd, encoding="utf-8", errors="replace") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != corehome.uid_of(account) or st.st_size > 1000:
            return None
        try:
            d = json.loads(fh.read(1000))
            op, n = d["op"], str(d["n"])[:80]
        except (ValueError, KeyError, TypeError):
            return None
    if op not in ("update", "back") or n == state().get("n"):       # the core cannot delete it: each order counts once
        return None
    _put(n=n, first=account, answer=None)
    return op


def look():
    """One look of the core's loop (`factory_loops`)."""
    op = asked()
    if op is None:
        return
    with _lock:
        try:
            text = update() if op == "update" else back()
        except (Failed, store.StoreError, OSError, ValueError, KeyError) as e:
            why = f"{e}" if isinstance(e, (Failed, store.StoreError)) else f"{type(e).__name__}: {e}"
            _put(answer={"n": state()["n"], "ok": False, "text": why if op == "back" else _failed(why)})
            return
        _put(answer={"n": state()["n"], "ok": True, "text": text})
        if state().get("step") == "link":
            print(f"update: {text}; the core starts again", file=sys.stderr, flush=True)
            os.kill(os.getpid(), signal.SIGTERM)            # the clicks under way get their answer first (`graphserver._serve`); then systemd
            # starts the version that the link names. Runners and suites go on
