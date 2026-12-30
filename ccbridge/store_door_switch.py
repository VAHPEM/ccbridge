# -*- coding: utf-8 -*-
"""Whether this process reaches the store through the door (`store_door`; docs/design/STORE.md 3.2): config `door` is on, valid only with `store` on,
and this is none of the core's own processes. Those have the password and go to the server themselves (`core`): the board server, the merge
queue's runner, the wrapper of a REQ's background run, and the administrator's commands (`store_door_list.DIRECT`)."""
import contextlib
import functools
import json
import os
import threading
import time

_thread = type("_Thread", (threading.local,), {"core": False, "away": ("", 0.0)})()     # it works for the core; (door, until when it only tries)
_core, _seen = {}, {"sig": None, "on": False}
_guard, _brakes = threading.Lock(), {"n": 0, "away": False}


def check_config(cfg):
    v = {True: "on", False: "off"}.get(cfg["door"], cfg["door"]) if isinstance(cfg["door"], (bool, str)) else None
    if v not in ("on", "off"):
        raise SystemExit("ccbridge: door must be on or off")
    if v == "on" and cfg["store"] != "on":
        raise SystemExit("ccbridge: door=on needs store=on: the door is the way to the store")
    cfg["door"] = v
    return v


def switched(cfg):
    return cfg.get("door") == "on" and cfg.get("store") == "on"


def _said(p):
    """Whether the config file `p` says that the door is on, whatever else is wrong in there; None: that cannot be told."""
    with contextlib.suppress(OSError, ValueError, AttributeError, SystemExit), open(p, encoding="utf-8") as fh:
        cfg = json.load(fh)
        return check_config({"door": cfg.get("door", "off"), "store": "on"}) == "on" and cfg.get("store") in ("on", True)
    return None


def core():
    """This process is one of the core's: it has the password and goes to the server itself. Not inherited by a fork."""
    _core["pid"] = os.getpid()


def as_core(main):
    """Around the `main` of a process of the core's, or an administrator's command. In the home of a person whose core has another account none is: the
    password is not there, so a background run's wrapper goes through the door as every command."""
    @functools.wraps(main)
    def run(*args, **kw):
        from . import corehome
        if corehome.is_person():
            return main(*args, **kw)
        was = dict(_core)
        core()
        try:
            return main(*args, **kw)
        finally:
            _core.clear()
            _core.update(was)
    return run


@contextlib.contextmanager
def core_thread():
    was, _thread.core = _thread.core, True
    try:
        yield
    finally:
        _thread.core = was


def away():
    """This caller reaches the store through the door."""
    if _thread.core or _core.get("pid") == os.getpid():
        return False
    from . import config
    p = config.path()
    try:
        st = os.stat(p)
        sig = (str(p), st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        sig = (str(p),)
    if _seen["sig"] != sig:
        try:
            now = switched(config.load())
        except SystemExit:              # as `tasks.on_now`: a key of a newer ccbridge ends no process that reads
            now = _said(p)
            if now is not True and _seen["sig"] and _seen["sig"][0] == sig[0]:
                now = _seen["on"]       # what it knew stays: never the direct way after the door
            if now is None:
                raise
        _seen.update(on=now, sig=sig)
    return _seen["on"]


def refuse_direct():
    """For `store.open_connection` and `password`: nobody goes round the door."""
    if away():
        from . import store
        raise store.StoreError("with config door=on this process reaches the store only through the core, and here is no function of the door for it: "
                               "nothing was changed")


# --- how long a caller waits for a core that is away -------------------------------------------------------------------
@contextlib.contextmanager
def brake():
    """Stop all or pause runs in this process (it stops with threads): it does not wait for the core as a command does, but shortly, and once in all."""
    with _guard:
        _brakes["n"] += 1
    try:
        yield
    finally:
        with _guard:
            _brakes["n"] -= 1
            _brakes["away"] = _brakes["away"] and _brakes["n"] > 0


def patience(most, short):
    """`most`, or less for who is in a brake (`short`) or has just waited in vain (0: it only tries), so that many questions do not wait one by one."""
    from . import boardsock
    door, until = _thread.away
    if _brakes["away"] or time.monotonic() < until and door == boardsock.path("door"):
        return 0.0
    return min(most, short) if _brakes["n"] else most


@contextlib.contextmanager
def waiting(seconds, short):
    """-> when the wait for the core ends. One that ended in vain is noted for `short` s, one that did not take any time is not."""
    from . import boardsock, store
    end = time.monotonic() + seconds
    try:
        yield end
    except store.Down:
        if seconds and time.monotonic() >= end:
            _thread.away = boardsock.path("door"), time.monotonic() + short
            with _guard:
                _brakes["away"] = _brakes["n"] > 0
        raise
    _thread.away = "", 0.0
    _brakes["away"] = False
