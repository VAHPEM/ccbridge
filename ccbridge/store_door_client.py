# -*- coding: utf-8 -*-
"""The caller's side of the door (`store_door`; docs/design/STORE.md 3.2). With config `door` on, a command, a pane and a round open no
database connection and read no password: a listed function of a store module (`store_door_list`) is sent to the core instead of run here.

- `wrap(globals())`, the last line of such a module, puts the sending in front of its listed functions. Whether it sends is asked at each
  call (`store_door_switch.away`).
- A task that is a draft is not in the store: its functions run here.
- What is not listed and still asks for the database fails (`store.open_connection`), it does not go round the door.
- One line per thread, never kept over a fork. What was asked when the core ended is asked again of the next one, but never once
  `commit` was said: whether that is saved, the transaction's id tells (`store_door`)."""
import contextlib
import functools
import os
import threading
import time

from . import store_door_list, store_door_switch, store_door_wire
from .store_door_switch import away
from .store_door_wire import Bad, Cut, Records, pack, raised, receive, send, unpack

PROTOCOL = 1
ANSWER = 60.0                   # s for one answer; a page or a list of panes that waits for no server: `HURRIED`
HURRIED = 5.0
WAIT = 5.0                      # s a command waits for a core that is starting
RUNNERS = ("store_jobs.update", "store_jobs.end")          # a runner's own job: here, `store_jobrun.Own` sends what it writes
ROUNDS = 50                     # how often a change starts over because somebody was faster
OTHER = ("the board runs another version of ccbridge than this command: nothing was changed. Restart it from the main checkout: `ccbridge serve`")


class _Here(threading.local):
    pid = sock = person = None
    depth = 0                   # blocks open on the line
    lost = False                # the line of the open block is gone
    repos = False               # the core has changed the list of repositories for this thread: `_moved`
    wrote = None                # a function of a call's caller is running: how many changes it made itself


class _Together(BaseException):
    """The caller's function changes something itself: the call and that are one transaction, a block (`call`)."""


_here = _Here()
_runner = {}                    # {"pid", "job"}: this process is that job's runner (`store_jobwriter`)


# --- the line ----------------------------------------------------------------------------------------------------------
def _down(why="", **more):
    from . import corehome, store, watch_round
    e = store.Down("the core is down" + (f" ({why})" if why else "") + (". `ccbridge factory status` says more, and the administrator starts it"
                                                                        if corehome.is_person() else ". Start it: `ccbridge serve`"))
    for k, v in more.items():
        setattr(e, k, v)
    return watch_round.noted(e)


def _closed(why):
    """No door: is it the whole board that is away, or did the board not open it?"""
    from . import boardsock, store, watch_round
    try:
        boardsock._open(2.0, "board").close()
    except (OSError, boardsock.NotOwn):
        return _down(why)
    return watch_round.noted(store.Down("the board runs, but its door to the store is not open: `ccbridge doctor` says why; when it finds nothing, "
                                        "restart the board: `ccbridge serve`"))


def drop():
    """Close this thread's line. What was not saved is undone by the core."""
    s, _here.sock = _here.sock if _here.pid == os.getpid() else None, None
    if s is not None:
        s.close()


def _connect(wait):
    from . import boardsock, corehome, store_door
    end = time.monotonic() + wait
    while True:
        s = None
        try:
            s = boardsock._open(2.0, store_door.NAME)
            if boardsock.peer(s)[1] != corehome.owner(store_door.NAME):
                raise _down("another account holds its socket")
            return s
        except boardsock.NotOwn as e:
            if s is not None:
                s.close()
            if time.monotonic() >= end:
                raise _closed(str(e) if not isinstance(e, boardsock.Stopped) else "nobody listens at its socket") from None
        except OSError as e:
            if s is not None:
                s.close()
            raise _down(e.strerror or type(e).__name__) from None
        except BaseException:
            if s is not None:
                s.close()
            raise
        time.sleep(0.05)


def _patience():
    """s to wait for a core that starts anew. A person cannot start it: as long as a click does. A runner has its spool."""
    from . import boardsock, corehome, store, watch_round
    if watch_round.hurried() or store._local.patience():
        return 0.0 if watch_round.hurried() else float("inf")
    return store_door_switch.patience(boardsock.CORE_WAIT if corehome.is_person() and _runner.get("pid") != os.getpid() else WAIT, WAIT)


def _line(fresh=False, wait=None):
    """This thread's line, open and known to the core. -> (it, whether it was opened just now)"""
    if _here.pid != os.getpid():
        _here.pid, _here.sock, _here.depth, _here.lost = os.getpid(), None, 0, False
    if fresh:
        drop()
    if _here.sock is not None:
        return _here.sock, False
    with store_door_switch.waiting(_patience() if wait is None else wait, WAIT) as end:
        while (got := _greeted(end)) is None:       # it was cut off by a core that just ended: the next one
            time.sleep(0.05)
    return got, True


def _greeted(end):
    """A new line whose greeting is done; None: it was cut meanwhile, and `end` is not reached."""
    from . import store
    s = _connect(max(0.0, end - time.monotonic()))
    try:
        hello = {"door": PROTOCOL, "schema": store.LATEST}
        send(s, dict(hello, runner=_runner["job"]) if _runner.get("pid") == os.getpid() else hello)
        m = receive(s, ANSWER)
        if "error" in m:
            raise raised(m["error"])
    except (Cut, Bad) as e:
        s.close()
        if isinstance(e, Cut) and not e.slow and time.monotonic() < end:
            return None
        raise _down(str(e)) from None
    except BaseException:
        s.close()
        raise
    _here.sock, _here.person = s, m.get("person")
    return s


def _wait():
    from . import watch_round
    return HURRIED if watch_round.hurried() else ANSWER


def _ask(message):
    """Send one message, return its answer; the error it says is raised. A first one (no block is open) is sent again on a new line when
    this one was dead or is cut: nothing can have been saved without a `commit`, and a core that ends begins nothing more (`store_door_end`)."""
    if _here.depth and (_here.lost or _here.pid != os.getpid()):
        raise _down("it ended this change, nothing was changed")
    end = time.monotonic() + _patience()
    while True:
        s, new = _line()
        try:
            send(s, message, most=store_door_wire.ASK)
            m = receive(s, _wait())
        except Cut as e:
            drop()
            if _here.depth:
                _here.lost = True
                raise _down(f"{e} in the middle of a change: nothing was changed", begun=True) from None
            if e.slow or new and time.monotonic() >= end:
                raise _down(f"{e}, nothing was changed") from None
            time.sleep(0.05 * new)
            continue
        except TypeError:
            raise
        except BaseException as e:
            drop()                          # the rest of an answer may still come: nobody reads this line any more
            _here.lost = bool(_here.depth)
            if isinstance(e, Bad):
                from . import store
                raise store.StoreError(f"the door: {e}: nothing was changed") from None
            raise
        _heard(m)
        if "error" in m:
            raise raised(m["error"])
        return m


def _heard(m):
    """The core's database is another one now, or was started anew: what this thread kept of it is old (`store_tasks._look`)."""
    _here.repos = _here.repos or bool(m.get("repos"))
    if m.get("epoch"):
        from . import store_tasks
        now = store_tasks._now
        if getattr(now, "epoch", None) != m["epoch"]:
            now.epoch, now.looks = m["epoch"], now.looks + 1
            for k in [k for k in list(store_tasks._docs) if k[0] == "door"]:
                store_tasks._docs.pop(k, None)


# --- calls -------------------------------------------------------------------------------------------------------------
def _told(functions, m):
    """Run the function the core asked for, here. -> what it saw and said."""
    records, was = Records(), _here.wrote
    args = unpack(m["with"], None, records)
    _here.wrote = 0
    try:
        v = functions[m["ask"]](*args)
        wrote = _here.wrote
    finally:
        _here.wrote = was
    if was is not None:
        _here.wrote += wrote
    return {"fn": m["ask"], "saw": m["with"], "after": pack(args), "v": pack(v), "events": records.events}, wrote


def _called(message, args, kw):
    """The core's answer to a call; the functions among its arguments run here, as often as the rows changed meanwhile."""
    functions = []
    message = dict(message, args=pack(list(args), functions), kw={k: pack(v, functions) for k, v in kw.items()})
    if functions:
        message["told"] = []
    from . import store
    wrote = []
    for _ in range(ROUNDS):
        m = _ask(message)
        if "ask" not in m:
            return m
        if any(wrote[m["kept"]:]):              # what that run changed is in this block: it cannot run again beside it
            raise store.Conflict("somebody changed that row meanwhile: nothing was changed, try again")
        t, n = _told(functions, m)
        message["told"], wrote = message["told"][:m["kept"]] + [t], wrote[:m["kept"]] + [n]
    raise store.Conflict("others change that row all the time: nothing was changed, try again")


def _signed(message, name=None):
    """A change says which of its person's names the caller has (`name`: who asked, for a helper that cannot tell any more), and whether it
    holds the freeze's lock."""
    from . import orch_ident, store_freeze
    return dict(message, held=bool(store_freeze._mine.depth), **{"as": name if orch_ident.valid(name) else orch_ident.identity()})


def _forget(args=()):
    """This thread changed something: what a round, a page or a job kept of the store is old (the functions do it where they run)."""
    for a in args:
        if hasattr(a, "at"):
            a.at = None
    from . import store_names, watch_round
    kept = watch_round.kept() or {}
    for k in ("tasks", "jobs", "names", "merge", "eureka"):
        kept.pop(k, None)
    (store_names._look.kept or {}).clear()


def _moved():
    """A change is over: were repositories among it, the list this process keeps is old. Only then: each look at it is a question more."""
    if _here.repos:
        _here.repos = False
        from . import store_repos
        store_repos._count[0] += 1


def _commit(xid):
    """Say that the change is to be saved. Its answer is lost: the core is asked by the transaction's id, nothing is sent again."""
    from . import store, watch_round
    try:
        send(_here.sock, {"commit": 1})
        m = receive(_here.sock, ANSWER)
    except BaseException as e:
        drop()
        if not isinstance(e, (Cut, Bad)):
            raise
    else:
        if "error" in m:
            raise raised(m["error"])
        return
    end = time.monotonic() + max(WAIT, _patience())
    while True:
        try:
            if saved(xid):
                return
            break
        except Exception:  # noqa: BLE001 - nobody at the socket, an update under way, another version: each says nothing about this change
            if time.monotonic() >= end:
                e = store.Down("the line to the core was cut while it saved, and it does not say whether it did: look whether the change is there "
                               "before you repeat it")
                e.unsure = e.begun = True
                raise watch_round.noted(e) from None
        time.sleep(0.05)
    raise _down("the line was cut before it saved: nothing was changed", begun=True)


def saved(xid):
    """Was the transaction `xid` of the core's saved?"""
    return _ask({"saved": xid})["v"]


def _wrote():
    if _here.wrote is not None:
        if not _here.depth:
            raise _Together
        _here.wrote += 1


def call(name, kind, args, kw):
    if kind not in ("read", "round"):
        _wrote()
    if _here.depth or kind == "read":
        try:
            return _value(_called({"call": name}, args, kw))
        finally:
            if kind != "read":
                _forget(args)
    if kind == "round":
        return _round(name)
    from . import store_freeze, store_tasks
    store_tasks._writer()                               # refuses a worker, here too
    with store_freeze.write():
        try:
            m = _called(_signed({"call": name}), args, kw)
        except _Together:
            m = None
        if m is None:
            with block("store_tasks.transaction", "block"):
                return call(name, kind, args, kw)
        try:
            v = _value(m)
        except BaseException:
            drop()
            raise
        try:
            _commit(m["xid"])
        finally:
            _forget(args)
            _moved()
        return v


def as_runner(job_id):
    """From here on this process's lines are those of the runner of `job_id` (`store_door_runner`)."""
    if (_runner.get("pid"), _runner.get("job")) != (os.getpid(), job_id):
        drop()
        _runner.update(pid=os.getpid(), job=job_id)


def _round(name):
    """The core does its own round now. As the function itself: a core that is away is `later`, no error."""
    from . import store
    try:
        return _value(_ask({"call": name}))
    except store.Down as e:
        return {"taken": 0, "now": 0, "refused": [], "later": str(e)}
    finally:
        _moved()


def _value(m):
    return unpack(m["v"], None, Records(m.get("xid")))


@contextlib.contextmanager
def block(what, kind, args=(), kw=None, name=None):
    """A block of the core's, held on this thread's line. -> what the context manager gives; a transaction is a stand-in without SQL."""
    if kind == "block":
        _wrote()
    outer = _here.depth and not _here.lost
    m = {"begin": what}
    if not outer:
        _here.depth, _here.lost = 0, False
        if kind == "block":
            m = _signed(m, name)
    m = _called(m, args, kw or {})
    _here.depth += 1
    from . import store_tasks
    now = store_tasks._now
    was = now.tx, now.who
    try:
        v = _value(m)
        if kind == "block":                 # as in the core: nothing read in here is kept, a `take` waits for its end
            now.tx, now.who = now.tx or Records(), _here.person
        try:
            yield v
        finally:
            now.tx, now.who = was
            if kind == "block":
                _forget()
    except BaseException:
        with contextlib.suppress(Exception):
            if not _here.lost:
                _ask({"undo": 1})
        _here.depth -= 1
        raise
    if _here.lost:
        _here.depth -= 1
        raise _down("the line was cut in the middle of a change: nothing was changed", begun=True)
    if outer or kind == "look":
        try:
            _ask({"end": 1})
        finally:
            _here.depth -= 1
        return
    _here.depth -= 1
    try:
        _commit(m["xid"])
    finally:
        _moved()


def person():
    """Whose this thread's line is, as the core said."""
    return _here.person


# --- in front of the store's functions ----------------------------------------------------------------------------------
def _draft(args):
    from . import tasks
    return any(isinstance(a, tasks.Task) and a.draft is not None for a in args)


def _saved(args):
    """The draft is a task now, as the core's own copy says (or it cannot be told: `store_tasks.save`)."""
    for a in args:
        if hasattr(a, "draft"):
            a.draft = None


def _sent(name, spec, fn):
    if spec.kind in ("block", "look"):
        @functools.wraps(fn)
        def run(*args, **kw):
            return block(name, spec.kind, args, kw) if away() else fn(*args, **kw)
        return run

    @functools.wraps(fn)
    def run(*args, **kw):
        if not away() or not spec.draft and _draft(args) or name in RUNNERS and _runner.get("pid") == os.getpid():
            return fn(*args, **kw)
        try:
            v = call(name, spec.kind, args, kw)
        except BaseException as e:
            if spec.draft and getattr(e, "unsure", False):
                _saved(args)
            raise
        if spec.draft:
            _saved(args)
        return v
    return run


def wrap(module):
    """`module`: a store module's `globals()`, at its end."""
    mod = module["__name__"].rpartition(".")[2]
    for name, spec in store_door_list.CALLS.get(mod, {}).items():
        module[name] = _sent(f"{mod}.{name}", spec, module[name])
