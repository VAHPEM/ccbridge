# -*- coding: utf-8 -*-
"""The writer of a job's runner (`store.job_writer`; docs/design/STORE.md 3): one job's row and nothing of another's."""
import contextlib
import os

from . import store, store_freeze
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
