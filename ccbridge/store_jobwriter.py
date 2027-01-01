# -*- coding: utf-8 -*-
"""The writer of a job's runner (`store.job_writer`; docs/design/STORE.md 3): one job's row and nothing of another's. `RunnerWriter` is what the
runner holds: with config `door` on it goes to the core (`store_door_runner`), else to the server itself, asked at each step, so a job outlives the switch."""
import contextlib
import json
import os

from . import orch_base, store, store_door_client, store_freeze, store_spool
from .store_door_switch import away
from .store_door_wire import ASK, pack
from .store import JOB_MAY, WAIT, Duplicate, StoreError, _Writer, host


class JobWriter(_Writer):
    """Made by `job_writer()`: a job's runner writes its own row, its task's `state` and `doc.ledger`, and events with that job's
    ids. Every transaction asks again whether this process is the row's runner (host, pid, start time)."""

    def __init__(self, job_id):
        super().__init__(f"job {job_id}")
        self.job_id = job_id
        with self._open():
            pass

    @contextlib.contextmanager
    def _open(self, wait=WAIT):
        from . import jobs                                      # late: only a runner needs it
        with store_freeze.write(), store._transaction("factory", self.actor, wait=wait) as tx:
            row = tx.one("SELECT task_id, host, runner_pid, runner_start FROM jobs WHERE id = %(id)s", {"id": self.job_id}) or {}
            began = jobs.proc_start(os.getpid())
            if not began or (row.get("host"), row.get("runner_pid")) != (host(), os.getpid()) \
                    or " ".join((row["runner_start"] or "").split()) != " ".join(began.split()):
                raise StoreError(f"refused: this process is not the runner of job {self.job_id}")
            self.task_id = row["task_id"]
            tx.fixed = {"job_id": self.job_id, "task_id": self.task_id}
            yield tx

    def job(self, fn, version=None, ref=None):
        """`Writer.change` on this job's own row; columns: `JOB_MAY`."""
        def only(tx, row):
            new = dict(fn(tx, row) or {})
            if set(new) - set(JOB_MAY):
                raise ValueError(f"a runner sets only {', '.join(JOB_MAY)}")
            return new
        return self._change("jobs", self.job_id, version, only, ref)

    def record(self, rec, ref):
        """A record of the spool (`store_spool.apply`); one that is in already adds nothing."""
        return self.job(lambda tx, row: store_spool.apply(tx, row, rec, ref), ref=ref)

    def task(self, state=None, ledger=None, version=None):
        """The task's `state` and / or `doc.ledger`, nothing else of it; None: the job has no task."""
        if self.task_id is None:
            return None

        def set_it(tx, row):
            new = {} if state is None else {"state": state}
            return new if ledger is None else dict(new, doc=dict(row["doc"], ledger=ledger))
        return self._change("tasks", self.task_id, version, set_it, None)

    def event(self, kind, from_role, text, **more):
        """One event of this job by itself (`Tx.event`); a `ref` that is there already adds nothing: False."""
        try:
            with self._open() as tx:
                tx.event(kind, from_role, text, **more)
            return True
        except Duplicate:
            return False


class RunnerWriter:
    """For `store_jobrun.Own` and its spool: each step goes the way that is open now."""

    def __init__(self, job_id):
        self.job_id, self.key, self._own = job_id, None, None
        store_door_client.as_runner(job_id)         # also with the door off: it may be opened while the job runs

    def _direct(self):
        self._own = self._own or store.job_writer(self.job_id)
        return self._own

    def begin(self):
        """(the key for the job's spool, whether the job is over)."""
        if away():
            v = self._send("begin")
            self.key = bytes.fromhex(v["key"])
            return self.key, v["over"]
        with self._direct()._open() as tx:
            row = tx.one("SELECT spool_key, ended IS NOT NULL AS over FROM jobs WHERE id = %(id)s", {"id": self.job_id})
        self.key = bytes(row["spool_key"] or b"")
        return self.key, row["over"]

    def up(self):
        """One short look whether the store can be reached now; StoreError."""
        if not away():
            store.open_connection("factory", wait=0.0).close()
            return
        with self._line():
            store_door_client._line(fresh=True, wait=0.0)

    def fields(self, new):
        if away():
            self._send("fields", new)
        else:
            self._direct().job(lambda tx, row: {"doc": dict(row["doc"], **new)})

    def slot(self, card, n, new):
        """`store_slots.put` for a note of this job."""
        if away():
            return self._send("slot", card, n, new)
        from . import store_slots
        with self._direct()._open() as tx:
            return store_slots.put(tx, card, self.job_id, n, new)

    def record(self, rec, ref):
        if away():
            text = json.dumps(rec)
            if (size := store_spool.at_door(text)) > ASK:       # an older file: it stays, and the ones behind it go on
                raise store_spool.Large(f"too large for the store's door: {size} bytes, the limit is {ASK}")
            self._send("record", text, store_spool.sign(self.key, text))
        else:
            self._direct().record(rec, ref)

    @contextlib.contextmanager
    def _line(self):
        store_door_client.as_runner(self.job_id)
        try:
            yield
        except orch_base.OrchestratorError as e:            # an older board takes a runner for a worker: the spool has it then
            raise StoreError(str(e)) from None

    def _send(self, name, *args):
        """A change of the core's, saved when this returns. Not `store_door_client.call`: this is no command, and a runner would be refused as a worker."""
        c = store_door_client
        with self._line(), store_freeze.write():
            m = c._ask({"call": "store_door_runner." + name, "args": pack(list(args)), "held": bool(store_freeze._mine.depth)})
            v = c._value(m)
            c._commit(m["xid"])
            return v
