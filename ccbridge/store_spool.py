# -*- coding: utf-8 -*-
"""The spool (docs/design/STORE.md 3.1): what a job's runner has to say is a signed file before it is a row, so it survives a server that
is away and a kill at any point.

    s = store_spool.Spool(job_id, key)                       # the runner; `key` = new_key(), in jobs.spool_key since the start
    s.save({"state": "done", "ended": iso, "result": {...}}, [{"kind": "usage", "from_role": "builder", "text": "...", ...}])
    store_spool.take()                                       # the trusted side: everything that waits, in order

`H/spool/<job>-<n>.json` = {"job", "n", "sig", "body"}: `sig` is the HMAC-SHA256 of the text `body` with the job's key, `body` the record
{"job", "n", "at", "set", "events"}. `n` is the time in nanoseconds, always above the one before: sorting by it is the order in which the
records were written, and no name comes twice (so no intake can delete a file it has not read). A file has its name only once it is whole
and on the disk.

Taking in: one transaction per file with the unique event `ref` "spool:<job>:<n>", then the file is deleted. A kill in between repeats the
file, and the `ref` says it is in already; the runner and any number of intakes may work at once. A file with a wrong signature, damaged or
of an unknown job is refused, stays, and is shown once as a `problem` event; it holds nothing up. A server that is away, or a row that
is held too long, only means "later": the job's younger files wait with it.

What a record may do is `apply`: the columns `store.JOB_MAY` of its own job, and events with that job's ids."""
import contextlib
import datetime
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import stat
import time

from . import config, store, store_door_client, store_door_wire

MAX = 16 << 20                  # bytes of one file that is read; `Spool.write` makes none that the door could not carry (`at_door`)
ROOM = 4096                     # bytes of a message of the door beside its text: the call, a job's id, a number, a signature, the caller's name
JOB_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")
NAME_RE = re.compile(rf"({JOB_RE.pattern})-([1-9][0-9]{{0,18}})\.json")
EVENT_MAY = ("kind", "from_role", "text", "to_role", "trust", "level", "repo", "plan_id", "req_id", "reply_to", "model", "tokens_in",
             "tokens_cached", "tokens_out", "cost_usd", "work_ms", "wait_ms")
SHOWN = 20                      # refused files newly shown per intake
STALE = 86400                   # seconds after which the half file of a killed writer goes
NEVER = ("22", "23", "42")      # SQLSTATE classes no later try can mend: the data itself


class Bad(Exception):
    """A file that is not a record of its job; the text says why."""


class Large(Bad):
    """A file that is too large to be delivered, now and later."""


def folder():
    return config.home() / "spool"


def new_key():
    return secrets.token_bytes(32)


def sign(key, body):
    return hmac.new(key, body.encode("utf-8"), hashlib.sha256).hexdigest()


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def clean(v):
    """`v` as the database can hold it: no NUL, no half surrogate, no NaN. A worker's output must not make its job's end unwritable."""
    if isinstance(v, str):
        return v.replace("\0", "").encode("utf-8", "replace").decode("utf-8")
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        return {clean(str(k)): clean(x) for k, x in v.items()}
    return [clean(x) for x in v] if isinstance(v, (list, tuple)) else v


def at_door(text):
    """The most bytes that a message of the door has when it carries `text`, which stands in it as JSON once more."""
    return len(json.dumps(text)) + ROOM


# --- the runner's side -------------------------------------------------------------------------------------------------
def _sync(d):
    fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _put(name, data):
    d = folder()
    if not d.is_dir():
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        _sync(d.parent)
    tmp = d / f".{name}.{secrets.token_hex(4)}"
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.rename(tmp, d / name)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    with contextlib.suppress(OSError):          # it has its name and will be taken in: "not written" would make the caller write it twice
        _sync(d)


class Spool:
    """One job's records, written by its runner."""

    def __init__(self, job_id, key):
        if not JOB_RE.fullmatch(job_id) or not isinstance(key, bytes) or len(key) < 16:
            raise ValueError("a spool needs a job's id and its key")
        self.job, self.key, self._last = job_id, key, 0

    def put(self, change=None, events=()):
        """Write one record to the disk; -> its file's name. When this returns the record is safe.
        change: {column of `store.JOB_MAY`: value}; `doc` = the keys to set in it, `ended` = a time with its zone, as text.
        events: dicts with keys of `EVENT_MAY`; without any, one event `state` says what happened."""
        return self.write(self.record(change, events))

    def record(self, change=None, events=()):
        """(n, the text to sign) of a new record: for `write`, or for `store` as often as it takes."""
        change, events = clean(dict(change or {})), [clean(dict(e)) for e in events]
        for e in events:
            e["text"] = str(e.get("text") or "")[:500]
        if change.get("now_text"):
            change["now_text"] = change["now_text"][:200]
        body = {"job": self.job, "at": _now().isoformat(), "set": change, "events": events}
        check(body)
        last = self._last
        with contextlib.suppress(OSError):          # a folder that cannot be read: `_put` or the row decides, not this look
            last = max([n for j, n, _ in _listed()[0] if j == self.job] + [last])
        self._last = body["n"] = max(time.time_ns(), last + 1)
        return body["n"], json.dumps(body)

    def write(self, rec):
        n, text = rec
        data = json.dumps({"job": self.job, "n": n, "sig": sign(self.key, text), "body": text})
        size, most = at_door(data), store_door_wire.ASK         # the whole file as `store_spoolhand` sends it: larger than the runner's own message
        if size > most:
            raise ValueError(f"this change is too large to be delivered: {size} bytes as a message for the store's door, the limit is {most}; nothing was written")
        name = f"{self.job}-{n}.json"
        _put(name, data.encode("ascii"))
        return name

    def save(self, change=None, events=(), writer=None):
        """`put`, then the row, then the file goes. True: it is in the store; False: it waits in the spool for an intake.
        Records of this job that already wait go in first. `writer`: the runner's `store.job_writer`.
        When the file cannot be written (disk full, folder read-only) the row is still tried: True, or that OSError when the row
        fails too. Then the record is nowhere, except when the server went away in the middle of saving it: `store` the same one again."""
        return self.store(self.record(change, events), writer)

    def store(self, rec, writer=None):
        """`save` of a `record`. Again after an OSError adds nothing when the row has it: its `n` is in the event's `ref`."""
        n, text = rec
        try:
            mine = self.write(rec)
        except OSError as e:
            self._direct(n, json.loads(text), writer, e)
            return True
        try:
            j = writer or store.job_writer(self.job)
            for job, n, name in waiting():
                if job == self.job:
                    try:
                        _take_one(name, job, n, self.key, j.record)
                    except Bad:                 # an older one: the intake shows it; it does not hold up this one
                        if name == mine:
                            return False
        except (store.StoreError, OSError):
            return False
        return True

    def _direct(self, n, rec, writer, unwritten):
        """A record that has no file goes to the row, or `unwritten` is raised."""
        ref = f"spool:{self.job}:{n}"
        try:
            j = writer or store.job_writer(self.job)
            with contextlib.suppress(store.StoreError, OSError):    # older ones first, but none of them may stop this one
                for job, k, name in waiting():
                    if job == self.job:
                        with contextlib.suppress(Bad, OSError):     # OSError: it is in, but a read-only folder keeps the file
                            _take_one(name, job, k, self.key, j.record)
            j.record(rec, ref)
        except (store.StoreError, OSError, LookupError, ValueError, TypeError) as e:
            raise unwritten from e


# --- what waits --------------------------------------------------------------------------------------------------------
def _listed():
    """([(job, n, name)] in order, [other names]) of the folder now."""
    try:
        names = os.listdir(folder())
    except FileNotFoundError:
        return [], []
    hits = {x: NAME_RE.fullmatch(x) for x in names}
    return (sorted(((m.group(1), int(m.group(2)), x) for x, m in hits.items() if m), key=lambda r: (r[1], r[0])),
            sorted(x for x, m in hits.items() if not m))


def waiting():
    """[(job, n, name)] in the order of writing. Listed twice: a listing made while files appear may show a younger one and miss an
    older one; the second begins when all of the first exist, and nothing younger than those is taken from it."""
    top = {}
    for job, n, _ in _listed()[0]:
        top[job] = max(n, top.get(job, 0))
    return [r for r in _listed()[0] if r[1] <= top.get(r[0], 0)] if top else []


def jobs_waiting():
    """The jobs that have a file here, readable or not: `recover` starts none of them again."""
    return {job for job, _, _ in _listed()[0]}


def left_over():
    """`jobs_waiting` of the core's own folder, for a person whose home is another one (`recover_jobs.collect`)."""
    return sorted(jobs_waiting())


def plain(path, most, dir_fd=None):
    """(bytes, stat) of a plain file of ours with one name and at most `most` bytes, else Bad: no link (it could lead to a password), no
    pipe (it would hold the reader up)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except FileNotFoundError:
        raise
    except OSError as e:
        raise Bad(f"cannot be opened ({e.strerror})")
    try:
        st, data = os.fstat(fd), b""
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink > 1:
            raise Bad("not a plain file of ours")
        while len(data) <= most and st.st_size <= most:
            part = os.read(fd, most + 1 - len(data))
            if not part:
                return data, st
            data += part
        raise Large("too big")
    finally:
        os.close(fd)


def _time(text):
    """The moment `text` names, never later than now."""
    t = datetime.datetime.fromisoformat(text)
    if t.tzinfo is None:
        raise ValueError("a time without its zone")
    return min(t, _now())


def check(body):
    change, events = body["set"], body["events"]
    if not isinstance(change, dict) or set(change) - set(store.JOB_MAY):
        raise ValueError(f"a record sets only {', '.join(store.JOB_MAY)}")
    if not isinstance(change.get("doc", {}), dict):
        raise ValueError("`doc` holds the keys to set")
    if "ended" in change and not change.get("state"):
        raise ValueError("an end has a state")
    for t in [body["at"]] + [change[k] for k in ("ended", "now_at") if k in change]:
        _time(t)
    for e in events:
        if set(e) - set(EVENT_MAY) or not {"kind", "from_role", "text"} <= set(e):
            raise ValueError(f"an event has a kind, a from_role, a text, and only {', '.join(EVENT_MAY)}")
        if e.get("trust") == "orchestrator":
            raise ValueError("a runner does not speak for an orchestrator")


def record(name, job, n, key):
    """The record in a file, checked against its name and its job's key."""
    return parsed(plain(folder() / name, MAX)[0], job, n, key)


def parsed(data, job, n, key):
    """The record in what a file holds."""
    try:
        doc = json.loads(data)
        body, sig = doc["body"], doc["sig"]
        if not key or not isinstance(body, str) or not isinstance(sig, str) \
                or not hmac.compare_digest(sign(key, body).encode(), sig.encode("utf-8", "replace")):
            raise Bad("no such job" if key is None else "wrong signature")
        rec = json.loads(body)
        if (rec["job"], rec["n"]) != (job, n):
            raise Bad("it was signed under another name")
        check(rec)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        raise Bad(f"damaged ({type(e).__name__})")
    return rec


# --- taking in ---------------------------------------------------------------------------------------------------------
def apply(tx, row, rec, ref):
    """The columns of the job's row this record changes; writes its events, the first with `ref`. A signed end replaces `lost`, also late;
    an end that somebody else recorded stays (only a missing result is filled in)."""
    from . import store_door_rights, store_holds, store_usage
    new, ended, note = dict(rec["set"]), row["ended"] is not None, ""
    end, lost = "ended" in new, ended and row["state"] == "lost"
    if ended and not lost:
        note = f" (the job had ended as {row['state']} before)" if end else ""
        new = {"result": new["result"]} if end and row["result"] is None and new.get("result") is not None else {}
    elif lost and not end:
        new.pop("state", None)
    if "doc" in new:
        new["doc"] = dict(row["doc"], **new["doc"])
    if "result" in new and not isinstance(new["result"], (dict, type(None))):
        raise ValueError("a result is an object")
    for k in ("ended", "now_at"):
        if k in new:
            new[k] = _time(new[k])
    task = tx.one("SELECT repo, plan_id FROM tasks WHERE id = %(id)s", {"id": row["task_id"]}) or {}
    ids = dict(task, job_id=row["id"], task_id=row["task_id"])
    state = rec["set"].get("state")
    say = rec["events"] or [{"kind": "state", "from_role": "ccbridge", "text": f"job {state}" if state else "job record"}]
    with store_door_rights.core(tx):            # at the door: what ccbridge says of a job is the core's own word
        for i, e in enumerate(say):
            text = e["text"][:500 - len(note)] + note if not i else e["text"]
            given = {k: v for k, v in e.items() if v is not None}
            if e["kind"] == "state":
                given["person"] = row["person"]         # who did it; without one an event is its task owner's, and a bare job has no task
            tx.event(**{**ids, **given, "text": text, "at": _time(rec["at"]), "ref": ref if not i else f"{ref}:{i}"})
        if isinstance(new.get("result"), dict):
            store_usage.write(tx, row, new["result"].get("usage"), new.get("ended") or row["ended"])
    if end and not ended:
        store_holds.release(tx, row["id"])
    if lost and end and row["task_id"]:
        other = tx.one("SELECT id FROM jobs WHERE task_id = %(task)s AND id <> %(id)s AND created > %(at)s ORDER BY created LIMIT 1",
                       {"task": row["task_id"], "id": row["id"], "at": row["created"]})
        if other:
            with store_door_rights.core(tx):
                tx.event("problem", "ccbridge", f"job {row['id']} was taken for lost, but it ended as {state}; job {other['id']} of the same "
                         "task was started meanwhile and goes on: look at both"[:500], to_role="orchestrator", level="warn", ref=f"{ref}:both", **ids)
    return new


def _take_one(name, job, n, key, change):
    """One file: its transaction, then it goes. `change(rec, ref)` writes it (`apply`). False: somebody else was faster."""
    try:
        rec = record(name, job, n, key)
    except FileNotFoundError:
        return False
    ref = f"spool:{job}:{n}"
    try:
        change(rec, ref)
    except LookupError:
        raise Bad("no such job")
    except (ValueError, TypeError) as e:
        raise Bad(f"it asks for what a record may not do ({e})")
    except store.StoreError as e:
        if getattr(e, "pgcode", "")[:2] in NEVER:
            raise Bad(str(e))
        raise
    with contextlib.suppress(FileNotFoundError):
        os.unlink(folder() / name)              # after the commit: a kill before this line repeats the file, `ref` drops it
    return True


def _show(w, bad):
    """A refused file is a `problem` event, once; at most `SHOWN` new ones per intake, the next intakes show the rest."""
    if not bad:
        return
    refs = {}
    for name, why in bad:
        name = clean(name)
        refs["spool-refused:" + hashlib.sha256(f"{name}\n{why}".encode()).hexdigest()[:32]] = (name, why)
    with w.transaction() as tx:
        seen = {r["ref"] for r in tx.all("SELECT ref FROM events WHERE ref = ANY(%(refs)s)", {"refs": list(refs)})}
    for ref, (name, why) in [x for x in refs.items() if x[0] not in seen][:SHOWN]:
        with contextlib.suppress(store.Duplicate), w.transaction() as tx:       # Duplicate: another intake was faster
            tx.event("problem", "ccbridge", f"a file in the spool was refused and stays there: {name[:220]}: {why[:200]}", to_role="orchestrator",
                     level="warn", ref=ref)


def _sweep(names):
    """Half files of killed writers go after a day; -> the names that nobody here wrote."""
    odd = []
    for x in names:
        if not x.startswith("."):
            odd.append(x)
            continue
        with contextlib.suppress(OSError):
            if time.time() - os.lstat(folder() / x).st_mtime > STALE:
                os.unlink(folder() / x)
    return odd


def take(w=None, wait=0.0):
    """Take in everything that waits; -> {"taken": n, "refused": [(name, why)], "later": why or None}. `w`: a `store.Writer` (else one is
    made, which refuses a worker); `wait`: seconds for a server that is away. Costs one listing when nothing waits."""
    out, held = {"taken": 0, "refused": [], "later": None}, set()
    out["refused"] = [(x, "not a name of the spool") for x in _sweep(_listed()[1])]
    files = waiting()
    if not files and not out["refused"]:
        return out
    try:
        w = w or store.writer("ccbridge")
        with w.transaction(wait) as tx:
            keys = {r["id"]: bytes(r["spool_key"] or b"") for r in tx.all(
                "SELECT id, spool_key FROM jobs WHERE id = ANY(%(ids)s)", {"ids": sorted({f[0] for f in files})})}
        for job, n, name in files:
            if job in held:
                continue
            mine = store.Writer(f"job {job}")   # `w` was checked; the event says whose word it is
            try:
                out["taken"] += _take_one(name, job, n, keys.get(job), lambda rec, ref, job=job: mine.change("jobs", job, None, lambda tx, row: apply(tx, row, rec, ref), ref))
            except Bad as e:
                out["refused"].append((name, str(e)))
            except store.Down:
                raise
            except (store.StoreError, OSError) as e:
                held.add(job)
                out["later"] = str(e)
        _show(w, out["refused"])
    except store.Down as e:
        out["later"] = str(e)
    return out


store_door_client.wrap(globals())
