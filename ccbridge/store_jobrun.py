# -*- coding: utf-8 -*-
"""A job's own runner and the store (docs/design/STORE.md 3, 3.1; step 6a): `begin`, then `store_jobs` sends all that `jobs.Job` does for this job
in this process to its `Own`. The key that signs the spool is read from the row once and stays in memory."""
import json
import threading
import time

from . import jobbrake, store, store_door_wire, store_jobs, store_jobwriter, store_spool

RETRY, START_WAIT, END_WAIT = 5.0, 60.0, 600.0      # seconds: between two looks for a server that is away; for the row to name us; for an end's place
MOST = 1 << 20                                      # characters of one part of a result
SPARE = 16384                                       # bytes of an end's message beside its change: the event's text (500 characters, 18 each at most), the time


def begin(job):
    """The first step of a job's runner. -> True: this process is the runner its row names. False: it was not named within `START_WAIT`, or
    the job is over: it must start nothing."""
    jobbrake.note_start(job)
    until, why = time.monotonic() + START_WAIT, "its row was over before it began"
    while True:
        try:
            w = store_jobwriter.RunnerWriter(job.id)
            key, over = w.begin()
            if not over:
                store_jobs._own[job.id] = Own(job, w, key)
                return True
            break
        except (store.StoreError, ValueError) as e:
            why = str(e)
            if time.monotonic() >= until or job.p(jobbrake.ASKED).exists():
                break
        time.sleep(0.1)
    _log(job, f"the runner starts nothing: {why}")
    return False


def _log(job, text):
    from . import jobkill
    jobkill.log(job, [text])


def _weight(v):
    """The bytes of `v` in a message of the door: JSON in a record, in a file, in the message."""
    return store_spool.at_door(json.dumps(json.dumps(v)))


def _fit(change):
    """Leave out the largest parts of an end until the door carries it: an end that is refused would leave its job running for ever."""
    note = f"left out: the end of a job was over the limit of {store_door_wire.ASK} bytes"
    while _weight(change) > store_door_wire.ASK - SPARE:
        part, k = max(((p, k) for p in (change["result"], change["doc"]) for k in p), key=lambda x: _weight(x[0][x[1]]))
        if _weight(part[k]) <= _weight(note):
            return
        part[k] = note


class Own:
    """The runner's own job. Nothing here raises because the server is away. `mine`: every field this process has set."""

    def __init__(self, job, writer, key):
        self.job, self.writer, self.spool, self.lock = job, writer, store_spool.Spool(job.id, key), threading.RLock()
        self.mine, self.row, self.away, self.why, self.owed, self.result = {}, store_jobs._ask([job.id])[job.id], None, None, [], None

    def _down(self, e):
        if self.away is None:
            _log(self.job, f"the store does not take this job's record now, the job goes on: {e}")
        self.away, self.why = time.monotonic(), e

    def refuse(self):
        """Raises `store.Down` at once while the server is known to be away: the end of a job asks several times who else runs, and
        each question would wait `store.WAIT`."""
        if isinstance(self.why, store.Down) and not self._again():
            raise store.Down(str(self.why))

    def _again(self):
        """May the server be asked? Once it was away: every `RETRY` seconds one short look, so that the job is not held up for `store.WAIT` each time.
        A brake that stopped this job found it away: the first look is a short one too, for Stop all waits for this end."""
        if self.away is None:
            if not self.job.p(jobbrake.ASKED).exists():
                return True
        elif time.monotonic() - self.away <= RETRY:
            return False
        try:
            self.writer.up()
            return True
        except store.StoreError as e:
            self._down(e)
            return False

    def _look(self):
        """The row now. -> False: no answer."""
        if self._again():
            try:
                self.row, self.away = store_jobs._ask([self.job.id]).get(self.job.id) or self.row, None
                return True
            except store.StoreError as e:
                self._down(e)
        return False

    def doc(self):
        with self.lock:
            self._look()
            return dict(json.loads(self.row[2]), **json.loads(json.dumps(self.mine)))

    def change(self, fields):
        """Fields of the meta; a `status` goes to the job's state, with an event."""
        with self.lock:
            fields = store_spool.clean(dict(fields))
            self.mine.update(fields)
            state = fields.pop("status", None)
            if state:
                return self._save({"state": state, "doc": fields}, f"job {state}: {self._title()}")
            if self._again() and not self._waits():
                try:
                    self.writer.fields(fields)
                    self.away = None
                    return True
                except store.StoreError as e:           # saved or not: the same fields once more do no harm
                    self._down(e)
            return self._save({"doc": fields}, "job record")

    def _title(self):
        return json.loads(self.row[2]).get("title") or self.job.id

    def _waits(self):
        try:
            return bool(self.owed) or self.job.id in store_spool.jobs_waiting()
        except OSError:
            return False

    def _save(self, change, text):
        """One record: file, row, file goes. -> True: the disk or the row has it. Else it is owed, and tried again before the next one."""
        self.owed.append(self.spool.record(change, [{"kind": "state", "from_role": "ccbridge", "text": text}]))
        return self._pay()

    def _pay(self):
        """The same record each time, with its number: when only the answer was lost, the row's event says so and nothing is saved twice."""
        while self.owed:
            try:
                if not self._again():
                    self.spool.write(self.owed[0])
                elif not self.spool.store(self.owed[0], self.writer):
                    self._down("it waits in the spool")
            except OSError as e:
                self._down(f"and there is no file of it either: {e}")
                return False
            except ValueError as e:                     # too large: `end` keeps its change below the limit
                _log(self.job, f"a record of this job can never be saved: {e}")
            self.owed.pop(0)
        return True

    def end(self, status, res, fields):
        """The end. When neither the disk nor the row takes it, it is tried again for `END_WAIT` seconds."""
        with self.lock:
            res = store_spool.clean(res)
            for k in [k for k, v in res.items() if len(json.dumps(v)) > MOST]:
                res[k] = f"left out: more than {MOST} characters"
            self.mine.update(store_spool.clean(dict(fields, status=status)))
            asked = {"stop_requested": fields.get("ended")} if self.job.p(jobbrake.ASKED).exists() else {}      # by a brake without the store
            change = {"state": status, "ended": store_spool._now().isoformat(), "result": res, "doc": store_spool.clean(dict(fields, **asked))}
            _fit(change)
            self.result = res
            until, safe = time.monotonic() + END_WAIT, self._save(change, f"job ended: {status}: {self._title()}")
            while not safe and time.monotonic() < until:
                time.sleep(1.0)
                self.away = self.away and time.monotonic() - RETRY - 1
                safe = self._pay()
            if not safe:
                _log(self.job, f"the end of this job ({status}) could not be recorded anywhere")
