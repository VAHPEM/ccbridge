# -*- coding: utf-8 -*-
"""The door: how a person's commands, panes and rounds reach the store (docs/design/STORE.md 3.2). The board server holds the socket
(`<home>/run/door.sock`), only while config `door` is on. The caller's side is `store_door_client`, the messages `store_door_wire`, what may be
called `store_door_list`, whose rows a caller may change `store_door_rights`, the look for workers `store_door_worker`.

- **Who calls** is the account the kernel names (`SO_PEERCRED`) and its row in `people`, asked again for every change; no row: refused. A caller
  gives only the name it has among that person's (`as`), and one of another person is refused.
- **A call** is the name of a listed function and its arguments, never SQL. Inside the core it runs as it is, in one transaction, for that person.
- **A change is saved only when the caller says so.** The answer goes out first, with the transaction's id; then the caller says `commit`. A line
  that is cut before that rolls all back. One cut after it is settled by the id (`saved`), also with a core that was started anew: nothing is ever sent twice.
- **A function among the arguments stays with the caller** (`_Told`): the core runs the call up to where the function is needed, rolls back and
  says what it would be given. The caller works that out while no row is locked and sends the call again with what it saw and what came out. The rows
  say something else by then: a conflict, and the caller starts over with the new ones.
- **A block** (`tasks.together`) is one transaction on one line, held between the calls: `IDLE` s at most from one to the next, `TOTAL` s in all.
- Each line has a thread, each call one of `SLOTS` sets of connections (`EACH` for one person): who sends garbage, half a message or
  nothing holds up nobody else."""
import contextlib
import fcntl
import importlib
import inspect
import os
import sys
import threading
import time

from . import boardsock, orch_ident, store, store_door_client, store_door_switch, store_door_end, store_door_list, store_door_panes, store_door_rights, store_door_runner, store_door_wire, store_door_worker, store_freeze, store_paused, store_people, store_repos, store_tasks, store_version
from .store_door_wire import Bad, Cut, pack, receive, send, unpack

NAME = "door"
HELLO, IDLE, TOTAL = 5.0, 10.0, 60.0            # s for the first message; between two of a block; for all of it
SLOTS, EACH, LINES, BUSY = 16, 12, 256, 5.0     # calls at once; of one person; lines of one person; s a call waits for its turn
BIGS = 4                                        # messages above `store_door_wire.BIG` of one person in memory at once
_slots, _persons, _big = threading.BoundedSemaphore(SLOTS), {}, {}
_pool, _lines, _guard = [], {}, threading.Lock()
_shut = {"why": None}                           # an update is under way: what every caller is told


class _Undo(BaseException):
    """The caller takes its change back."""


class _Ask(BaseException):
    """The call needs what the caller's function says. No `Exception`: a function of the store that catches those must not catch this."""

    def __init__(self, n, given, kept):
        super().__init__()
        self.answer = {"ask": n, "with": given, "kept": kept}


def shut(why):
    """Refuse every new line and call with the sentence `why`; None: open again (5.1, "Updates")."""
    _shut["why"] = why


# --- whose, and with which connections -----------------------------------------------------------------------------------
@contextlib.contextmanager
def _connections(person):
    """A set of connections for this thread, from the pool: as many are open as calls ran at once."""
    with _guard:
        own = _persons.setdefault(person, threading.BoundedSemaphore(EACH))
    if not own.acquire(timeout=BUSY):
        raise store.Held("too many of your calls are under way in the core: nothing was changed, try again")
    try:
        if not _slots.acquire(timeout=BUSY):
            raise store.Held("the core is busy: nothing was changed, try again")
        try:
            store._mine()
            was, was_busy = store._local.open, store._local.busy
            try:
                store._local.open = _pool.pop()
            except IndexError:
                store._local.open = {}
            store._local.busy = set()
            try:
                yield
            finally:
                _pool.append(store._local.open)
                store._local.open, store._local.busy = was, was_busy
        finally:
            _slots.release()
    finally:
        own.release()


@contextlib.contextmanager
def _acting(uid, person, name):
    """This thread works for the caller: `orch_ident.identity`, `person` and `store_people.me` say so."""
    with orch_ident.acting(uid, person, name):
        yield


def _named(message, person):
    """The caller's name among its person's; the store writes it as `actor`."""
    name = message.get("as") or orch_ident.UNKNOWN
    if name != orch_ident.UNKNOWN and (not isinstance(name, str) or not orch_ident.valid(name) or orch_ident.person_of(name) != person):
        raise store.StoreError(f"refused: this account is {person}'s, and that name is not one of {person}'s: nothing was changed")
    return name


def _epoch_of(connections):
    """{"epoch"} when a reading connection answered: the server's start, asked once per connection."""
    for (_run, db, role), c in connections.items():
        if role == "look" and not c.closed:
            if c not in _epochs:
                with c.cursor() as k:
                    k.execute("SELECT pg_postmaster_start_time()::text || ' ' || (SELECT oid::text FROM pg_database WHERE datname = current_database())")
                    _epochs[c] = f"{db} {k.fetchone()[0]}"
                for old in [x for x in list(_epochs) if x.closed]:
                    _epochs.pop(old, None)
            return {"epoch": _epochs[c]}
    return {}


_epochs = {}


# --- one call ----------------------------------------------------------------------------------------------------------
class _Told:
    """What stands in the core for the caller's functions: `told` has what each run of one saw and said, in their order."""

    def __init__(self, told, person):
        self.told, self.at, self.person = told if isinstance(told, list) else [], 0, person

    def function(self, n):
        def run(*args):
            tx = next((a for a in args if isinstance(a, store.Tx)), None)
            given = pack(list(args))
            t = self.told[self.at] if self.at < len(self.told) else None
            if not isinstance(t, dict) or t.get("fn") != n or t.get("saw") != given:
                raise _Ask(n, given, self.at)
            self.at += 1
            after = unpack(t.get("after"), None, tx)
            if not isinstance(after, list) or len(after) != len(args):
                raise Bad("what the function made of its arguments is missing")
            for old, new in zip(args, after):               # a function may change what it is given instead of returning it
                if isinstance(old, dict) and isinstance(new, dict):
                    old.clear()
                    old.update(new)
                elif isinstance(old, list) and isinstance(new, list):
                    old[:] = new
            for e in t.get("events") or ():
                store_door_rights.event(tx, self.person, e)
            return unpack(t.get("v"), None, tx)
        return run


def _listed(message, key):
    """(the function, its `Call`) for the name in the message. Only what is on the list is ever looked up."""
    name = message.get(key)
    mod, _, fn = name.partition(".") if isinstance(name, str) else ("", "", "")
    spec = {**store_door_list.CALLS, **store_door_list.RUNNER}.get(mod, {}).get(fn)
    if spec is None:
        raise store.StoreError("refused: the door has no such function; when the command is right, the board runs another version of ccbridge: "
                               "restart it (`ccbridge serve`)")
    return getattr(importlib.import_module(f"{__package__}.{mod}"), fn), spec


def _run(message, key, person, tx, told):
    """Call it. `tx`: the open transaction, None for a read by itself."""
    fn, spec = _listed(message, key)
    a, kw = message.get("args") or [], message.get("kw") or {}
    if not isinstance(a, list) or not isinstance(kw, dict):
        raise Bad("the arguments are missing")
    at = tx or store_tasks._Rows()                          # a read that takes a transaction
    a, kw = unpack(a, told.function, at), {k: unpack(v, told.function, at) for k, v in kw.items()}
    try:
        bound = inspect.signature(fn).bind(*a, **kw).arguments
    except TypeError:
        raise store.StoreError(f"{message[key]} takes other arguments here: the board runs another version of ccbridge, restart it (`ccbridge serve`)") from None
    store_door_rights.check(spec, bound, person, tx)
    return fn(*a, **kw)


class _Line:
    """One connection of a caller, in a thread of its own."""

    def __init__(self, sock, uid, person, runner=None):
        self.sock, self.uid, self.person, self.runner, self.end = sock, uid, person, runner, 0.0
        self.spoiled = None                     # what refused a change of the block that is open

    def say(self, message):
        send(self.sock, dict(message, repos=1) if store_repos.moved() else message)

    def hear(self):
        """The next message of a block; Cut when the caller takes too long."""
        return self.next(max(0.01, min(IDLE, self.end - time.monotonic())))

    def next(self, wait=None):
        with _guard:
            places = _big.setdefault(self.person, threading.BoundedSemaphore(BIGS))
        return receive(self.sock, wait, store_door_wire.ASK, places)

    def serve(self):
        while True:
            m = store_door_end.first(self.sock, self.next)
            try:
                store_paused.check(_shut["why"], self.person, self.runner)
                with _acting(self.uid, self.person, _named(m, self.person)), _connections(self.person):
                    answer = self.one(m)
            except _Ask as e:
                answer = e.answer
            except _Undo:
                answer = {"undone": 1}
            except (Cut, Bad):
                raise
            except Exception as e:  # noqa: BLE001 - said to the caller, and the line goes on
                answer = self.failed(e)
            self.say(answer)

    @staticmethod
    def failed(e):
        if isinstance(e, store.client().Error):
            e = store._error(e, store.place())
        d = store_door_wire.error(e)
        if d["text"].startswith("the core failed"):
            sys.stderr.write(f"door: a call failed: {type(e).__name__}\n")
        return {"error": d}

    def one(self, m):
        if "saved" in m:
            return {"v": self.saved(m["saved"])}
        key = "begin" if "begin" in m else "call"
        store_door_runner.may(self.runner, m.get(key))
        kind = _listed(m, key)[1].kind
        if (key == "begin") != (kind in ("block", "look")):
            raise Bad("a block is begun, a function is called")
        if kind == "round":                     # the core's own work, done for whoever asks: each file a transaction of its own
            with orch_ident.acting(None, None, None):
                return {"v": pack(_listed(m, key)[0]())}
        told = _Told(m.get("told"), self.person)
        if kind == "read":
            return dict({"v": pack(_run(m, key, self.person, None, told))}, **_epoch_of(store._local.open))
        self.end = time.monotonic() + TOTAL
        if kind == "look":
            with _run(m, key, self.person, None, told) as r:
                self.say({"v": pack(r)})
                self.inside(r, look=True)
            return {"done": 1}
        self.spoiled = None
        with _freeze(m.get("held")), store_tasks.transaction() as tx:
            store._local.joined = tx
            try:
                xid = store_door_rights.enter(tx, self.person)
                if kind == "block":
                    self.block(m, tx, told, xid)
                else:
                    self.say({"v": pack(_run(m, key, self.person, tx, told)), "xid": xid})
                    if "commit" not in self.hear():
                        raise _Undo
            finally:
                store._local.joined = None
        return {"done": 1}

    def saved(self, xid):
        if not isinstance(xid, str) or not xid.isdigit():
            raise Bad("that is no transaction")
        return store.Writer("ccbridge").saved(xid)

    # --- a block -------------------------------------------------------------------------------------------------------
    def block(self, m, tx, told, xid=None):
        with _run(m, "begin", self.person, tx, told) as v:
            self.say({"v": pack(v), "xid": xid})
            self.inside(tx)

    def inside(self, tx, look=False):
        """The calls of a block until its end."""
        while True:
            m = self.hear()
            if "commit" in m or "end" in m:
                if self.spoiled:
                    raise store.StoreError(f"a change in this block was refused, so none of it is saved: {self.spoiled}")
                return
            if "undo" in m:
                raise _Undo
            try:
                self.say(self.step(m, tx, look))
            except _Undo:                       # of a block in this one
                self.say({"undone": 1})
            except (Cut, Bad):
                raise
            except Exception as e:  # noqa: BLE001 - said to the caller; a change may have written before it was refused, so nothing of the block is saved
                answer = self.failed(e)
                if not look and _listed(m, "begin" if "begin" in m else "call")[1].kind != "read":
                    self.spoiled = self.spoiled or answer["error"]["text"]
                self.say(answer)

    def step(self, m, tx, look):
        key = "begin" if "begin" in m else "call"
        kind = _listed(m, key)[1].kind
        if look and kind != "read":
            raise store.StoreError("refused: a block that reads changes nothing")
        told = _Told(m.get("told"), self.person)
        if key == "begin":
            self.block(m, tx, told)
            return {"done": 1}
        if kind in ("block", "look", "round", "runner"):
            raise Bad("that is not called in a block")
        mark = "told" in m                      # the call has functions: up to where one is needed it is undone alone
        if mark and not look:
            tx.run("SAVEPOINT door")
        try:
            out = {"v": pack(_run(m, key, self.person, tx, told))}
        except _Ask as e:
            if not look:
                tx.run("ROLLBACK TO SAVEPOINT door")
            return e.answer
        return out


@contextlib.contextmanager
def _freeze(held):
    """The caller holds the freeze's lock (`held`) since before an import asked for it: that import waits for the caller, so this change is
    still taken. Believed only while that import is alive (`waits`) and the core gets the lock too: then nobody has frozen the state yet. A dead
    one's marker refuses everybody. While there is one account."""
    fd = store_freeze._open() if held and store_freeze.marker() is not None and store_freeze.waits() else None
    try:
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                fd = None
        if fd is not None:
            store_freeze._mine.depth += 1
        try:
            yield
        finally:
            if fd is not None:
                store_freeze._mine.depth -= 1
    finally:
        if fd is not None:
            os.close(fd)


# --- the socket --------------------------------------------------------------------------------------------------------
def _person(uid, runner=False):
    """The person whose account called; StoreError: nobody's."""
    store_version.known()
    with _connections(None), store.reader() as r:
        return store_people.caller(r, uid, runner)


def _greet(sock):
    """-> `_Line`, or None: refused, and told why."""
    try:
        pid, uid = _peer(sock)
        m = receive(sock, HELLO, store_door_wire.FIRST)
        try:
            if (m.get("door"), m.get("schema")) != (store_door_client.PROTOCOL, store.LATEST):
                raise store.StoreError(store_door_client.OTHER)
            if _shut["why"]:
                raise store.StoreError(_shut["why"])
            person = _person(uid, "runner" in m)
            line = (store_door_panes.greeted(sock, pid, uid, person, _connections) if "panes" in m
                    else _Line(sock, uid, person, store_door_runner.greeted(m, pid, person, _connections)))
        except store_door_worker.Refused as e:
            send(sock, {"error": {"kind": "OrchestratorError", "text": f"refused by the core: {e}; the orchestrator's commands are not for the worker"}})
            return None
        except Exception as e:  # noqa: BLE001 - said to the caller
            send(sock, _Line.failed(e))
            return None
        send(sock, {"ok": 1, "person": person})
        return line
    except (Cut, Bad, OSError):
        return None


def _peer(sock):
    """(pid, uid) of the caller, from the kernel. The one function a test replaces."""
    return boardsock.peer(sock)


def _one_line(sock, uid):
    with store_door_switch.core_thread():
        try:
            line = _greet(sock)
            if line:
                line.serve()
        except Bad as e:
            with contextlib.suppress(Cut, Bad):
                send(sock, {"error": {"kind": "StoreError", "text": f"the door refused a message: {e}"}}, 1.0)
        except Cut:
            pass
        finally:
            store_door_end.gone(sock)
            sock.close()
            with _guard:
                _lines[uid] -= 1


class Door:
    """The listening socket and its thread."""

    def __init__(self):
        self.listening, self.stopped = boardsock.listen(NAME), False
        store_door_end.begins(self)
        self.thread = threading.Thread(target=self._accept, name="door", daemon=True)
        self.thread.start()

    def _accept(self):
        while not self.stopped:
            try:
                sock = self.listening.accept()[0]
            except OSError:                     # closed, or no more files: not in a tight loop
                time.sleep(0.05)
                continue
            try:
                uid = _peer(sock)[1]
            except OSError:                     # gone already
                sock.close()
                continue
            with _guard:
                full = _lines.get(uid, 0) >= LINES
                _lines[uid] = _lines.get(uid, 0) + (not full)
            if full:
                sock.close()
                continue
            try:
                threading.Thread(target=_one_line, args=(sock, uid), name="door line", daemon=True).start()
            except (OSError, RuntimeError):     # no thread to be had: it costs this one alone, and it is counted no longer
                sock.close()
                with _guard:
                    _lines[uid] -= 1

    def close(self):
        self.stopped = True
        with contextlib.suppress(OSError):
            self.listening.shutdown(2)
        self.thread.join(5)
        store_door_panes.forget()
        self.listening.close()
        while _pool:
            for c in _pool.pop().values():
                c.close()


def start():
    """For the board server, once its own socket is there. None: config `door` is off, or this server cannot hold it (said in its log), or the
    store is older than the door needs. A store that is away now is looked at when the first caller comes (`_person`)."""
    from . import config
    if not store_door_switch.switched(config.load()):
        return None
    try:
        with contextlib.suppress(store.Down):
            store_version.known(anew=True)
        store_door_panes.forget()
        return Door()
    except (OSError, boardsock.Busy, boardsock.NotOwn, store.StoreError) as e:
        sys.stderr.write(f"the store's door is not open: {type(e).__name__}: {e}\n")
        return None
