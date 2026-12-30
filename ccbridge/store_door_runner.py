# -*- coding: utf-8 -*-
"""The door for a job's runner (docs/design/STORE.md 3.2, "The runner at the door"): the core's side. The runner's side is `store_jobwriter`.

A line is a runner's when its first message says so, and then it is for that one job: the core takes the caller's pid from the kernel, its start time from
the process table, and the job's row must name both, on this machine, for the person of the caller's account. Asked at the first message and again,
with the row locked, for every change. Such a line gets the functions of `OWN` and the questions of `READS`, no other; no other line gets those of `OWN`.

- `begin`: the job's key for the spool, and whether the job is over. The key goes to this process alone.
- `fields`: fields of the job's document.
- `slot`: the note of a card whose model stopped for this job (`store_slots`), also after its end.
- `record`: one signed record of the spool, whose events are the core's words. Its number is looked for when the row is locked: sent twice, it counts once.

The job's row and its holds are written in the door's own role, so `store_schema_door` judges them. In `store_door_rights.core` stand the events (they
are ccbridge's, of this job and its task alone), and the line of `now`, whose columns are nobody's at the door."""
import hmac
import json
import threading

from . import jobs, store, store_door_rights, store_door_worker, store_spool

OWN = ("begin", "fields", "record", "slot")
READS = {"store_jobrows": ("documents", "listed", "known", "live", "by_meta", "since", "last_starts", "touched", "held", "resources", "holds_of", "up"),
         "store_taskrows": ("versions", "documents", "document", "shown_ids"), "store_tasks": ("read", "exists"),
         "store_routes": ("open_attempt",), "store_repos": ("rows",), "store_kv": ("read", "under"),
         "store_people": ("me", "whose", "several", "people", "person", "sees", "nobody_elses")}
ROW = ("SELECT id, task_id, kind, state, host, cwd, runner_pid, runner_start, doc, result, ended, created, claimed, person, version FROM jobs WHERE id = %(id)s")
_line = type("_Line", (threading.local,), {"who": None})()


class Who:
    """The process at the other end of a runner's line, as the kernel has it, and the job it runs."""

    def __init__(self, job, pid, person):
        self.job, self.pid, self.person = job, pid, person
        self.ticks = store_door_worker.started(pid)
        self.start = _words(jobs.proc_start(pid))
        self.look()

    def look(self):
        """It is still that process: a number that went to another one is not the runner."""
        if not self.start or store_door_worker.started(self.pid) != self.ticks:
            raise store.StoreError(f"refused: this process is not the runner of job {self.job}")

    def runs(self, row):
        """Refuse unless `row` names this process."""
        if row is None or (row["host"], row["runner_pid"], _words(row["runner_start"])) != (store.host(), self.pid, self.start):
            raise store.StoreError(f"refused: this process is not the runner of job {self.job}")
        if row["person"] != self.person:
            raise store.StoreError(f"refused: job {self.job} is {row['person']}'s, this caller works for {self.person}; nothing was changed")


def _words(text):
    return " ".join((text or "").split())


def greeted(m, pid, person, places):
    """Who is at a new line: `Who` for a job's runner, None for a command. Refused: a worker, and one that says it is a runner and is none.
    `places`: the connections; the look for workers holds none, for it may wait for a list of panes."""
    job = m.get("runner")
    if job is None:
        store_door_worker.check(pid, person)
        store_door_rights.calls.pid = pid                        # each line has a thread of its own
        return None
    if not isinstance(job, str) or not store_spool.JOB_RE.fullmatch(job):
        raise store.StoreError("refused: that is no job's id")
    who = Who(job, pid, person)
    with places(person), store._transaction("factory") as tx:               # the role that only reads may not see who runs a job
        tx.run("SET TRANSACTION READ ONLY")                      # a look, so no import has to wait for it
        who.runs(tx.one(ROW, {"id": job}))
    return who


def may(who, name):
    """Before a call of the line `who`: refuse what is not for it. What it calls then knows whose line this is."""
    mod, _, fn = name.partition(".") if isinstance(name, str) else ("", "", "")
    own = mod == "store_door_runner" and fn in OWN
    if who is None and own:
        raise store.StoreError("refused: only a job's runner calls that, for the job it runs; nothing was changed")
    if who is not None:
        if not own and fn not in READS.get(mod, ()):
            raise store.StoreError(f"refused: a job's runner has no {str(name)[:80]} at the door; nothing was changed")
        who.look()
    _line.who = who


# --- what a runner calls ------------------------------------------------------------------------------------------------
def _mine():
    """(the call's transaction, the row of the caller's job, locked)."""
    who, tx = _line.who, store._local.joined
    if who is None or tx is None:
        raise store.StoreError("refused: only a job's runner calls that, for the job it runs; nothing was changed")
    row = tx.one(ROW + " FOR UPDATE", {"id": who.job})
    who.runs(row)
    tx._actor = f"job {who.job}"
    return tx, row


def _key(tx, row):
    with store_door_rights.core(tx):
        return bytes(tx.one("SELECT spool_key FROM jobs WHERE id = %(id)s", row)["spool_key"] or b"")


def begin():
    tx, row = _mine()
    return {"key": _key(tx, row).hex(), "over": row["ended"] is not None}


def fields(new):
    """Set `new` in the job's document."""
    tx, row = _mine()
    if not isinstance(new, dict) or "status" in new:
        raise store.StoreError("refused: these are no fields of a job; nothing was changed")
    _write(tx, row, {"doc": dict(row["doc"], **store_spool.clean(new))})


def slot(card, n, new):
    """`store_slots.put` for the note that this job left."""
    from . import store_slots
    tx, row = _mine()
    if not isinstance(card, str) or type(n) is not int or not (new is None or isinstance(new, dict)):
        raise store.StoreError("refused: that is no change of a card's note; nothing was changed")
    with store_door_rights.core(tx):
        return store_slots.put(tx, card, row["id"], n, new)


def record(text, sig):
    """The signed record `text` is in the store: now, or it was before."""
    tx, row = _mine()
    key = _key(tx, row)
    if not isinstance(text, str) or not isinstance(sig, str) or not key or not hmac.compare_digest(store_spool.sign(key, text).encode(), sig.encode("utf-8", "replace")):
        raise store.StoreError("refused: that record has a wrong signature; nothing was changed")
    try:
        rec = json.loads(text)
        n = rec["n"]
        if rec["job"] != row["id"] or type(n) is not int or n <= 0:
            raise ValueError("it is another job's")
        store_spool.check(rec)
        if any(set(e) != {"kind", "from_role", "text"} or (e["kind"], e["from_role"]) != ("state", "ccbridge") or not isinstance(e["text"], str) for e in rec["events"]):
            raise ValueError("a runner's record says what its job's state is, nothing else")
        ref = f"spool:{row['id']}:{n}"
        if tx.one("SELECT 1 AS x FROM events WHERE ref = %(ref)s", {"ref": ref}):
            return
        _write(tx, row, store_spool.apply(tx, row, rec, ref))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        raise store.StoreError(f"refused: that is no record of job {row['id']} ({e}); nothing was changed") from None


def _write(tx, row, new):
    """`new` in the row: judged as everybody's at the door, but for the line of `now`."""
    if "doc" in new and new["doc"].get("task") != row["doc"].get("task"):
        raise store.StoreError("refused: a job stays with its task; nothing was changed")
    now = {k: new.pop(k) for k in ("now_text", "now_at") if k in new}
    if new:
        tx.run(f"UPDATE jobs SET {_sets(new)}, version = version + 1 WHERE id = %(id)s", dict(new, id=row["id"]))
    if now:
        with store_door_rights.core(tx):
            tx.run(f"UPDATE jobs SET {_sets(now)}, version = version + 1 WHERE id = %(id)s", dict(now, id=row["id"]))


def _sets(new):
    if set(new) - set(store.JOB_MAY):
        raise store.StoreError(f"a runner sets only {', '.join(store.JOB_MAY)}")
    return ", ".join(f"{k} = %({k})s" for k in new)

