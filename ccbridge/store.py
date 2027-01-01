# -*- coding: utf-8 -*-
"""The store (docs/design/STORE.md): how ccbridge's code reaches PostgreSQL. Nothing uses it while config `store` is "off".

    with store.reader() as r:  r.all("SELECT ...", {...})                    # role factory_read, read only
    w = store.writer(actor)                                                  # refuses a worker, as every orchestrator command does
    w.change("tasks", tid, version, lambda tx, row: {"state": "done"})       # one row, compare-and-set, one transaction
    with w.transaction() as tx:  tx.run("INSERT ...", {...}); tx.event("state", "ccbridge", "...", task_id=tid)
    j = store.job_writer(job_id)                                             # a job's runner: j.job(fn), j.task(...), j.event(...)

Where the store is comes from the ccbridge home alone: `H/store/server.json` (socket folder, database), written by `ccbridge store
setup`, and `H/store/<role>.pass`. A home without that file has no store, and a copied home is refused, so a test or a scratch board
never meets the real one. Only `store*.py` hold SQL or import psycopg2, and that import sits in `client()`: a command without the
store pays nothing. One connection per process, thread and role, never used after a fork; every write is one short transaction: no
subprocess, network call or sleep inside it. SQL has `%(name)s` parameters. Errors are `StoreError` (exit 1): the text never holds a
password. `Down`: no server; `Conflict`: the row has another version now; `Duplicate`: a unique rule said no."""
import contextlib
import json
import os
import socket
import stat
import sys
import threading
import time

from . import config, orch_base, store_door_client, store_door_switch, store_freeze, store_limit, watch_round
from .store_schema import LATEST

OLDEST = 4                      # the oldest schema version this code runs on; `config door` needs more (`store_version.fits`)
CLIENT = "2.9.13"               # psycopg2-binary, as requirements-store.txt pins it
WAIT = 5.0                      # seconds a command waits for a server that is away
VERSIONED = {"tasks": "id", "jobs": "id", "goals": "id", "reqs": "id", "ideas": "id", "kv": "key"}     # table: its key
UPDATED = ("tasks", "goals", "reqs", "ideas", "kv")         # ... with a column `updated`
JOB_MAY = ("state", "doc", "result", "ended", "now_text", "now_at")      # what a runner changes in its own row
SOON = ("starting up", "shutting down", "recovery mode", "not yet accepting", "too many clients", "remaining connection slots")
_local, _away = type("_Local", (threading.local,), {"patience": bool, "joined": None})(), {}       # may `open_connection` wait on?; {socket folder: until when it only tries}


class StoreError(orch_base.OperationFailed):
    """The store refused or failed; the text says what to do."""


class Down(StoreError):
    """No server answers (or it went away: then `begun`, a transaction was open)."""
    begun = False


class Held(StoreError):
    """Somebody else holds the row or table for longer than `lock_timeout`: nothing was changed, a repeat may go through."""


class Unreadable(StoreError):
    """`H/store/server.json` is damaged."""


class Paused(StoreError):
    """The administrator paused the person who asks (`store_paused`)."""


class Conflict(StoreError):
    """Somebody changed the row since the caller read it."""


class Duplicate(StoreError):
    """A unique rule refused the row (`rule`: its name): a line taken in before, a hold that is not free."""
    rule = ""


def enabled(cfg=None):
    """config `store` is "on": ccbridge keeps its state in the store. The default is "off": files, as ever."""
    return (cfg or config.load())["store"] == "on"


def said(p):
    """`store` as the config file `p` has it, whatever else is wrong in there; None: that cannot be told."""
    with contextlib.suppress(OSError, ValueError, AttributeError, SystemExit), open(p, encoding="utf-8") as fh:
        return check_config({"store": json.load(fh).get("store", "off")})


def check_config(cfg):
    v = {True: "on", False: "off"}.get(cfg["store"], cfg["store"]) if isinstance(cfg["store"], (bool, str)) else None
    if v not in ("on", "off"):
        raise SystemExit("ccbridge: store must be on or off")
    cfg["store"] = v
    return v


# --- where it is -------------------------------------------------------------------------------------------------------
def host():
    """This machine, as `jobs.host` names it."""
    return socket.gethostname()


def folder():
    return config.home() / "store"


def place():
    """`H/store/server.json`: {"home", "stack", "run", "db"}. StoreError when this home has none, or somebody else's."""
    p = folder() / "server.json"
    try:
        with open(p, encoding="utf-8") as fh:
            at = json.load(fh)
        home, _, _ = at["home"], at["run"], at["db"]
    except FileNotFoundError:
        raise StoreError(f"no store is set up for {config.home()}: ccbridge store setup")
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Unreadable(f"cannot read {p} ({type(e).__name__}): "
                         "ccbridge store setup --dir FOLDER, with the folder of this home's server, writes it again")
    if os.path.realpath(home) != os.path.realpath(config.home()):
        raise StoreError(f"{p} was written for {home}, not for this home: a copy never uses the original's store "
                         "(if the home moved for good, delete that file and run ccbridge store setup --dir FOLDER)")
    return at


def password(role):
    """The text of `H/store/<role>.pass`: only a plain file of ours that nobody else can read."""
    store_door_switch.refuse_direct()
    p = folder() / f"{role}.pass"
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise StoreError(f"cannot read the password file {p}: {e.strerror}")
    with os.fdopen(fd, encoding="ascii") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise StoreError(f"the password file {p} must be a plain file of yours with mode 0600: chmod 600 {p}")
        text = fh.read().strip()
    if not text:
        raise StoreError(f"the password file {p} is empty: put its text back; when no server was made with it yet, delete the file "
                         "and run the command again")
    return text


def client_dir():
    v = sys.version_info
    return os.path.join(os.path.expanduser("~/.local/share/ccbridge"), f"client-cp{v[0]}{v[1]}-{CLIENT}")


def client():
    """The psycopg2 module, from the folder `ccbridge store setup` fills (last on sys.path)."""
    d = client_dir()
    if d not in sys.path and os.path.isdir(d):
        sys.path.append(d)
    try:
        import psycopg2
        import psycopg2.extras
    except ImportError as e:
        raise StoreError(f"the store's client is not installed for this Python ({e}): ccbridge store setup")
    psycopg2.extensions.register_adapter(dict, psycopg2.extras.Json)
    return psycopg2


# --- connections -------------------------------------------------------------------------------------------------------
def down_text(at, why=None):
    sock = os.path.join(at["run"], ".s.PGSQL.5432")
    why = why or (f"no answer at {sock}" if os.path.exists(sock) else f"no socket at {sock}")
    return f"the store is down ({why}). Start it: docker compose -f {at.get('stack') or '<stack>'}/compose.yaml up -d"


def open_connection(role, db=None, wait=WAIT):
    """A new connection of `role`; waits up to `wait` seconds for a server that is away or starting. In a page or list that has used up its
    waiting time (`store_limit.spent`): `Down` at once, nothing is opened."""
    store_door_switch.refuse_direct()
    if store_limit.spent():
        raise watch_round.noted(Down(down_text(place())))
    end = time.monotonic() + (0 if watch_round.hurried() or wait == WAIT and time.monotonic() < _away.get(place()["run"], 0) else wait)
    while True:
        at, pg, secret = place(), client(), password(role)
        try:
            with socket.socket(socket.AF_UNIX) as s:            # is anybody there? libpq's own text differs by version
                s.settimeout(5)
                s.connect(os.path.join(at["run"], ".s.PGSQL.5432"))
            return pg.connect(host=at["run"], port=5432, user=role, password=secret, dbname=db or at["db"], connect_timeout=5,
                              sslmode="disable", gssencmode="disable", options=store_limit.options(pg), application_name=f"ccbridge {role}")
        except pg.OperationalError as e:
            text = " ".join(str(e).split())
            if "FATAL" in text and not any(x in text for x in SOON):
                raise watch_round.noted(StoreError(f"the store refused the login of {role}: {text.partition('FATAL:')[2].strip()}"))
            why = "it is starting or stopping" if "FATAL" in text else None
        except OSError as e:
            why = None if isinstance(e, (FileNotFoundError, ConnectionError)) else f"{at['run']}: {e.strerror or e}"
        if time.monotonic() >= end and not _local.patience():      # the merge runner's waits on (`store_merge`)
            _away[at["run"]] = time.monotonic() + (0 if why else WAIT)
            raise watch_round.noted(Down(down_text(at, why)))
        time.sleep(0.05)


def version_of(conn):
    """The database's schema version, 0 for an empty one. Ends the transaction it needed."""
    k = conn.cursor()
    k.execute("SELECT to_regclass('public.migrations') IS NOT NULL")
    if have := k.fetchone()[0]:
        k.execute("SELECT coalesce(max(version), 0) FROM migrations")
        have = k.fetchone()[0]
    conn.rollback()
    return int(have)


def check_version(have):
    if have > LATEST:
        raise StoreError(f"the store is version {have}, this ccbridge knows {LATEST}: use the newer ccbridge")
    if have < OLDEST:
        raise StoreError(f"the store is version {have}, this ccbridge needs {LATEST}: ccbridge store migrate")


def _mine():
    """This thread's connections {(socket folder, database, role): connection}; after a fork: none (the parent's stay its own)."""
    if getattr(_local, "pid", None) != os.getpid():
        _local.pid, _local.open, _local.busy = os.getpid(), {}, set()        # busy: roles with an open transaction
    return _local.open


def _connection(role, wait=WAIT):
    at, mine = place(), _mine()
    key = (at["run"], at["db"], role)
    c = mine.get(key)
    if role in _local.busy:
        raise RuntimeError("a store transaction is already open in this thread: use its `tx`")
    if c is not None and c.info.transaction_status != 0:        # 0: idle, and not lost
        c = None
    if c is not None:
        try:                                                    # the server may have been restarted since
            c.cursor().execute("SELECT 1")
            c.rollback()
        except client().Error:
            c = None
    if c is None:
        c = open_connection(role, wait=wait)
        try:
            check_version(version_of(c))
            if role == "factory_read":
                c.set_session(readonly=True)
        except BaseException as e:
            c.close()
            raise _error(e, at) if isinstance(e, client().Error) else e
        mine[key] = c
    return c


def close():
    """Close this thread's connections."""
    while _mine():
        _mine().popitem()[1].close()


# --- transactions ------------------------------------------------------------------------------------------------------
class Tx:
    """One open transaction: `run` (rows changed), `all`, `one`, and for writers `event`."""

    def __init__(self, conn, actor=None):
        self._k, self._actor, self.fixed, self.refs = conn.cursor(), actor, {}, set()      # fixed: a job's ids

    def run(self, sql, args=None):
        self._k.execute(sql, args)
        return self._k.rowcount

    def all(self, sql, args=None):
        """The rows as dicts."""
        self._k.execute(sql, args)
        names = [d[0] for d in self._k.description]
        return [dict(zip(names, r)) for r in self._k.fetchall()]

    def one(self, sql, args=None):
        rows = self.all(sql, args)
        return rows[0] if rows else None

    door = None                 # the person of a door's caller this is for, while the statements are that caller's (`store_door_rights`)
    at_core = None              # its id in the core, for a caller of the door

    def xid(self):
        """The transaction's id: `Writer._saved` tells by it whether it was saved. None at a caller of the door, which settles that itself."""
        return self.one("SELECT pg_current_xact_id()::text AS x")["x"]

    def event(self, kind, from_role, text, to_role=None, trust="ccbridge", **more):
        """Write one row of `events`; `actor` (and a job's ids) are set here, never by the caller."""
        if self._actor is None:
            raise ValueError("a reader writes no event")
        if "actor" in more or any(more.get(k, v) != v for k, v in self.fixed.items()):
            raise ValueError("actor, job and task of an event are set by the store")
        row = dict(more, **self.fixed, kind=kind, from_role=from_role, to_role=to_role, text=text, trust=trust, actor=self._actor)
        if self.door is not None:
            from . import store_door_rights                     # late: it needs this module
            row = store_door_rights.voice(self, row)
        if not all(k.isidentifier() for k in row):
            raise ValueError("an event's columns are plain names")
        self.run(f"INSERT INTO events ({', '.join(row)}) VALUES ({', '.join(f'%({k})s' for k in row)})", row)
        if row.get("ref"):
            self.refs.add(row["ref"])


def _error(e, at):
    """The StoreError for a psycopg2 error; raise it `from None`: the other one's detail is the whole row, a job's key too."""
    code, first = e.pgcode or "", (str(e).strip().splitlines() or [type(e).__name__])[0]
    err = StoreError(f"the store refused it, nothing was changed: {first}")
    if code == "23505":
        err = Duplicate(f"the store has that row already: {first}")
    elif code == "55P03":
        err = Held("another writer held that row or table too long: nothing was changed, try again")
    elif code[:4] == "57P0" or code[:2] == "08" or not code and isinstance(e, (client().OperationalError, client().InterfaceError)):
        err = Down(down_text(at, getattr(e, "why", "the connection broke")))
    err.rule, err.pgcode = e.diag.constraint_name or "", code
    return err


@contextlib.contextmanager
def _transaction(role, actor=None, wait=WAIT):
    if _local.joined is not None:               # a call of the door (`store_door`): all of it is the one transaction
        tx, was = _local.joined, _local.joined._actor
        tx._actor = was if actor in (None, "ccbridge") else actor
        try:
            yield tx
        except client().Error as e:             # its writer hears of it as at the end of a transaction of its own
            raise _error(e, place()) from None
        finally:
            tx._actor = was
        return
    pg, at = client(), place()
    c, committing, busy = _connection(role, wait), False, _local.busy
    busy.add(role)
    try:
        yield Tx(c, actor)
        if c.info.transaction_status == 3:      # in error: the server would answer COMMIT with a silent ROLLBACK
            raise StoreError("a statement of this transaction failed and its error was caught: nothing was saved")
        committing = True
        c.commit()
    except BaseException as e:
        with contextlib.suppress(pg.Error):
            c.rollback()
        if not isinstance(e, pg.Error):
            raise
        err = _error(e, at)
        if isinstance(err, Down):
            if committing:
                err = Down(f"{err} (it broke while saving: look whether the change is there before you repeat it)")
            err.begun = True
        raise watch_round.noted(err) from None
    finally:
        busy.discard(role)


def reader(wait=WAIT):
    """`with store.reader() as r`: one read-only transaction of `factory_read` (it cannot see a job's signing key)."""
    if store_door_switch.away():
        return store_door_client.block("store.reader", "look")
    return _transaction("factory_read", wait=wait)


# --- writers -----------------------------------------------------------------------------------------------------------
class _Writer:
    """What `Writer` and `JobWriter` share: transactions of `factory` whose events carry `actor`, and compare-and-set."""

    def __init__(self, actor):
        if not actor or not isinstance(actor, str):
            raise ValueError("a writer has a name")
        self.actor = actor

    def _open(self, wait=WAIT):
        if store_door_switch.away():
            return store_freeze.around(store_door_client.block("store_tasks.transaction", "block", name=self.actor))
        return store_freeze.around(_transaction("factory", self.actor, wait=wait))

    def saved(self, xid):
        """Was the transaction `xid` (`Tx.xid`) saved? Asked when its answer was lost."""
        if store_door_switch.away():
            return store_door_client.saved(xid)
        with self._open() as tx:
            return self._saved(tx, xid)

    def _change(self, table, key, version, fn, ref):
        tried = []                                              # the first try's transaction id
        try:
            return self._try(table, key, version, fn, ref, tried)
        except Down as e:
            if version is None and ref is None or not e.begun:
                raise                                           # nothing to tell a repeat by; or no server for `WAIT` s already
        return self._try(table, key, version, fn, ref, tried)

    def _try(self, table, key, version, fn, ref, tried):
        col = VERSIONED[table]
        with self._open() as tx:
            made = bool(tried) and self._saved(tx, tried[0])
            # the lock first: a parallel caller with the same ref holds it until its event can be seen
            row = tx.one(f"SELECT * FROM {table} WHERE {col} = %(key)s FOR UPDATE", {"key": key})
            if made or ref is not None and tx.one("SELECT 1 FROM events WHERE ref = %(ref)s", {"ref": ref}):
                return row
            if row is None:
                raise LookupError(f"no row {key} in the store's {table}")
            if version is not None and row["version"] != version:
                raise Conflict(f"{table} {key} was changed meanwhile (version {row['version']}, not {version}): read it again")
            tried[:] = [tx.one("SELECT pg_current_xact_id()::text AS x")["x"]]
            new = dict(fn(tx, dict(row)) or {})
            if ref is not None and ref not in tx.refs:
                raise ValueError("the change has a ref, but wrote no event with it")
            bad = [k for k in new if k not in row or k in (col, "version")]
            if bad:
                raise ValueError(f"{table} has no column to set: {', '.join(map(str, bad))}")
            if not new:
                return row
            if table in UPDATED:
                new.setdefault("updated", "now")
            sets = ", ".join(f"{k} = %({k})s" for k in new)
            return tx.one(f"UPDATE {table} SET {sets}, version = version + 1 WHERE {col} = %(_key)s RETURNING *", dict(new, _key=key))

    @staticmethod
    def _saved(tx, xid):
        """Whether the first try's transaction was committed and only its answer was lost; one that the server still runs is waited for."""
        for _ in range(100):
            st = tx.one("SELECT pg_xact_status(%(x)s::xid8) AS st", {"x": xid})["st"]
            if st != "in progress":
                return st == "committed"
            time.sleep(0.05)
        raise Held("the first try of this change is still open in the server: look again in a moment")


class Writer(_Writer):
    """Made by `writer()`: every table, by transaction or by row."""

    def transaction(self, wait=WAIT):
        return self._open(wait)

    def change(self, table, key, version, fn, ref=None):
        """Change one row, return it as it is then. `fn(tx, row)` returns {column: new value} (None or {}: leave the row) and writes the
        change's event with `tx`; it may run twice, so it touches nothing but `tx`. `version`: the one the caller read (`Conflict` when it is
        another now), None: whatever is there. `ref`: the unique `ref` of the event `fn` writes; a change whose ref is in `events` was made
        before and is not made again. A broken connection is tried once more, only with a `ref` or a `version`, never when the first was saved."""
        if table not in VERSIONED:
            raise ValueError(f"{table} has no version")
        if store_door_switch.away():
            return store_door_client.call("store_door_rights.change_row", "change", (table, key, version, fn, ref), {})
        return self._change(table, key, version, fn, ref)


def writer(actor):
    """For the trusted side (Ve's shell, panes, the board server, the merge runner). Refuses a worker."""
    if _local.joined is None:                   # the door has looked at its caller itself
        orch_base.refuse_inside_worker()
    return Writer(actor)


def job_writer(job_id):
    """For a job's runner. Refused for every other process, a worker below the runner too."""
    return __getattr__("JobWriter")(job_id)


def __getattr__(name):                          # late: that module needs this one
    if name == "JobWriter":
        from .store_jobwriter import JobWriter
        return JobWriter
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
