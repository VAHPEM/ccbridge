# -*- coding: utf-8 -*-
"""What goes over the door's socket (`store_door`, docs/design/STORE.md 3.2): one message = 4 bytes of length and that much JSON.

JSON knows no date, tuple, set or task: such a value is `{"~<letter>": ...}`. What can be named is this list and nothing else, so a message
never makes an object of the sender's choosing. A task or job is its id alone: the other side makes its own from its own folder. A function
stays where it is (`{"~f": n}`, the n-th of the call) and a transaction is the one that is open (`{"~x": 1}`)."""
import base64
import datetime
import decimal
import json
import socket
import struct
import threading
import time

MOST = 64 * 1024 * 1024         # bytes of an answer of the core's: all short names, or the books of a run, may be asked at once
ASK = 4 * 1024 * 1024           # ... of a caller's message. The largest text there is has 92 kB (STORE.md 1), and a change carries its row three times
BIG = 128 * 1024                # above it a message waits for its turn: Python stands still while it takes one apart (4 MB: 0.1 s), so one at a time
FIRST = 4096                    # ... of a line's first one
PART = 10.0                     # s for the rest of a message that has begun
_HEAD = struct.Struct(">I")
_parsing = threading.Lock()


class Bad(Exception):
    """Not a message: garbage, too long, or it stopped halfway."""


class Cut(Exception):
    """The other side is gone, or said nothing for too long (`slow`)."""
    slow = False


def _cut(slow=False):
    e = Cut("no answer in time" if slow else "the line was cut")
    e.slow = slow
    return e


# --- messages ----------------------------------------------------------------------------------------------------------
def send(sock, message, wait=PART, most=None):
    raw, most = json.dumps(message, separators=(",", ":")).encode("ascii"), most or MOST
    if len(raw) > most:
        raise Bad(f"a message of {len(raw)} bytes is too long for the door (at most {most})")
    try:
        sock.settimeout(wait)
        sock.sendall(_HEAD.pack(len(raw)) + raw)
    except socket.timeout:
        raise _cut(True) from None
    except OSError:
        raise _cut() from None


def _exactly(sock, n, end):
    """`end`: until when, None: as long as it takes."""
    parts = []
    while n:
        left = None if end is None else end - time.monotonic()
        if left is not None and left <= 0:
            raise _cut(True)
        try:
            sock.settimeout(left)
            got = sock.recv(min(n, 1 << 20))
        except socket.timeout:
            raise _cut(True) from None
        except OSError:
            raise _cut() from None
        if not got:
            raise _cut()
        parts.append(got)
        n -= len(got)
    return b"".join(parts)


def receive(sock, wait=None, most=None, places=None):
    """The next message, a dict. `wait`: seconds until it begins (None: for ever); its rest has `PART` seconds. `places`: a semaphore, how many
    big ones of this sender are in memory at once."""
    most = most or MOST
    first = _exactly(sock, 1, None if wait is None else time.monotonic() + wait)
    end = time.monotonic() + PART
    try:
        size = _HEAD.unpack(first + _exactly(sock, 3, end))[0]
        if size > most:
            raise Bad(f"a message of {size} bytes is announced, at most {most} are taken")
        if size <= BIG or places is None:
            message = _parsed(_exactly(sock, size, end))
        elif not places.acquire(timeout=PART):
            raise Bad("too many big messages of this sender are under way")
        else:
            try:
                raw = _exactly(sock, size, time.monotonic() + PART)
                with _parsing:
                    message = _parsed(raw)
            finally:
                places.release()
    except Cut as e:
        if e.slow:
            raise Bad("a message stopped halfway") from None
        raise
    if not isinstance(message, dict):
        raise Bad("that is no message")
    return message


def _parsed(raw):
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise Bad("that is no message") from None


# --- values ------------------------------------------------------------------------------------------------------------
def pack(v, functions=None):
    """`v` as JSON. `functions`: the list that takes its functions; None: it may have none. TypeError: something the door does not carry."""
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, list):
        return [pack(x, functions) for x in v]
    if isinstance(v, dict):
        if all(type(k) is str for k in v) and not any(k[:1] == "~" for k in v):
            return {k: pack(x, functions) for k, x in v.items()}
        return {"~m": [[pack(k, functions), pack(x, functions)] for k, x in v.items()]}
    if isinstance(v, tuple):
        return {"~t": [pack(x, functions) for x in v]}
    if isinstance(v, (set, frozenset)):
        return {"~s": sorted((pack(x, functions) for x in v), key=lambda x: json.dumps(x, sort_keys=True))}
    if isinstance(v, datetime.datetime):
        return {"~d": v.isoformat()}
    if isinstance(v, decimal.Decimal):
        return {"~n": str(v)}
    if isinstance(v, (bytes, memoryview)):
        return {"~b": base64.b64encode(bytes(v)).decode("ascii")}
    from . import jobs, store, tasks
    if isinstance(v, tasks.Task):
        return {"~task": v.id} if v.draft is None else {"~task": v.id, "draft": pack(v.draft, functions)}
    if isinstance(v, jobs.Job):
        return {"~job": v.id}
    if isinstance(v, store.Tx) or getattr(v, "stands_for_tx", False):
        return {"~x": 1}
    if callable(v) and functions is not None:
        functions.append(v)
        return {"~f": len(functions) - 1}
    raise TypeError(f"the store's door carries no {type(v).__name__}")


def _name(v):
    """An id that names one folder and nothing beside it."""
    if not isinstance(v, str) or not v or v in (".", "..") or "/" in v or "\0" in v:
        raise Bad("that is no id")
    return v


def unpack(v, function=None, tx=None):
    """`function(n)`: what stands for the caller's n-th function; `tx`: the transaction that is open."""
    if isinstance(v, list):
        return [unpack(x, function, tx) for x in v]
    if not isinstance(v, dict):
        return v
    tag = next((k for k in v if k[:1] == "~"), None)
    if tag is None:
        return {k: unpack(x, function, tx) for k, x in v.items()}
    x = v[tag]
    try:
        if tag == "~m":
            return {unpack(k, function, tx): unpack(y, function, tx) for k, y in x}
        if tag in ("~t", "~s"):
            return (tuple if tag == "~t" else set)(unpack(y, function, tx) for y in x)
        if tag == "~d":
            return datetime.datetime.fromisoformat(x)
        if tag == "~n":
            return decimal.Decimal(x)
        if tag == "~b":
            return base64.b64decode(x)
        if tag == "~f" and function is not None:
            return function(x)
        if tag == "~x" and tx is not None:
            return tx
        if tag in ("~task", "~job"):
            from . import config, jobs, tasks
            if tag == "~job":
                return jobs.Job(config.jobs_dir() / _name(x))
            t = tasks.Task(config.tasks_dir() / _name(x))
            if "draft" in v:
                t.draft = unpack(v["draft"], function, tx)
            return t
    except (TypeError, ValueError, ArithmeticError):
        pass
    raise Bad("a value of this message is none the door knows")


class Records:
    """The `tx` a function of the caller's gets: it takes events, the core checks and writes them. No SQL."""
    stands_for_tx, _actor = True, None

    def __init__(self, at_core=None):
        self.events, self.refs, self.at_core = [], set(), at_core

    def event(self, kind, from_role, text, to_role=None, trust="ccbridge", **more):
        self.events.append(pack(dict(more, kind=kind, from_role=from_role, text=text, to_role=to_role, trust=trust)))
        if more.get("ref"):
            self.refs.add(more["ref"])

    def _no(self, *_a, **_k):
        from . import store
        raise store.StoreError("no SQL goes through the store's door: nothing was changed")
    run = all = one = _no

    def xid(self):
        return None


# --- errors ------------------------------------------------------------------------------------------------------------
KEPT = ("rule", "begun", "unsure", "pgcode", "names")            # what a caller reads from an error


def _kinds():
    from . import logs, orch_base, resources, store
    return {c.__name__: c for c in (logs.LogError, resources.NotNow, store.StoreError, store.Down, store.Held, store.Unreadable, store.Conflict, store.Duplicate, store.Paused, orch_base.OrchestratorError,
                                    orch_base.OperationFailed, LookupError, KeyError, ValueError, TypeError, FileExistsError, FileNotFoundError, OSError, RuntimeError)}


def error(e):
    """An error as JSON; one that is on no list says its kind alone: its text may hold what is nobody's business."""
    kinds = _kinds()
    name = next((c.__name__ for c in type(e).__mro__ if kinds.get(c.__name__) is c), None)
    if name is None:
        return {"kind": "StoreError", "text": f"the core failed at this call ({type(e).__name__}): nothing was changed", "more": {}}
    if name == "OSError":                   # what the system said, without the core's paths
        return {"kind": name, "text": f"the core failed at this call: {e.strerror or type(e).__name__}", "more": {}}
    more = {k: getattr(e, k) for k in KEPT if isinstance(getattr(e, k, None), (bool, str, list))}
    return {"kind": name, "text": str(e.args[0]) if name == "KeyError" and e.args else str(e), "more": more}


def raised(d):
    """The error for what `error` said."""
    kinds = _kinds()
    e = kinds.get(d.get("kind"), kinds["StoreError"])(str(d.get("text")))
    for k, v in (d.get("more") or {}).items():
        if k in KEPT:
            setattr(e, k, v)
    return e
