# -*- coding: utf-8 -*-
"""What the trusted side takes into the store (docs/design/STORE.md 3 "Intake", 3.1), and what `ccbridge log` writes there. Loaded only
with config `store` = "on".

`take()`: the spool first (`store_spool.take`), then each worker's one line, `H/logs/inbox/<job>/now.json` = {"msg"} (`logs.set_now`
writes it). `orch_board.tick_items` calls it, so `tick` and `watch` do; `ccbridge log` of the trusted side does; the board server will each second.

A worker's file is not trusted. Its FOLDER names the job; its time is the kernel's change time, which no program can set (the modification
time can be set to anything), and never later than now; everything in it but `msg` is ignored. Only a plain file with one name and
at most `MAX_NOW` bytes is read, control and format characters go, `logs.MSG_CHARS` characters stay. A live job's line lands in `jobs.now_text` and `now_at`
and nowhere else: no event, no state, and no code reads it as an instruction. A file that is none of this is left alone and stops nothing."""
import contextlib
import datetime
import itertools
import json
import os
import secrets
import unicodedata

from . import config, jobs, jobsays, logs, store, store_door_client, store_people, store_repos, store_spool

MAX_NOW = 1024
ENTRIES = 100                   # files and folders removed from an ended job's inbox per round
DROP = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")


def plain_text(msg):
    """One line without control, format (bidi, zero width) or half characters, at most `logs.MSG_CHARS` long."""
    s = " ".join("".join(" " if c in "\t\r\n" else c for c in msg if c in "\t\r\n" or unicodedata.category(c) not in DROP).split())
    return s[:logs.MSG_CHARS].rstrip()


@contextlib.contextmanager
def _folder(job=None):
    """A descriptor of the inbox folder, or of one job's in it; never through a link."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(logs.inbox(), flags)
    try:
        if job is not None:
            up, fd = fd, None
            try:
                fd = os.open(job, flags, dir_fd=up)
            finally:
                os.close(up)
        yield fd
    finally:
        if fd is not None:
            os.close(fd)


def read_now(job):
    """(text, time) of a job's inbox, None when it is empty; `store_spool.Bad` for anything but a small plain file with a line."""
    try:
        with _folder(job) as fd:
            data, st = store_spool.plain("now.json", MAX_NOW, dir_fd=fd)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise store_spool.Bad(f"no folder of a job ({e.strerror})")
    try:
        text = plain_text(json.loads(data)["msg"])
    except (ValueError, KeyError, TypeError, RecursionError) as e:
        raise store_spool.Bad(f"damaged ({type(e).__name__})")
    if not text:
        raise store_spool.Bad("an empty line")
    utc = datetime.timezone.utc
    at = datetime.datetime.fromtimestamp(st.st_ctime_ns // 1000 // 10**6, utc).replace(microsecond=st.st_ctime_ns // 1000 % 10**6)
    return text, min(at, datetime.datetime.now(utc))


def _clear(job):
    """An ended job's inbox goes, with all a worker may have made in it; at most `ENTRIES` things per round. No recursion (a worker can nest
    folders thousands deep): what is in a folder's folder moves up into the inbox, so each round has less."""
    left = ENTRIES
    with contextlib.suppress(OSError), _folder() as up:
        with _opened(job, up) as fd:
            while left > 0:
                found = _entries(fd, left)
                if not found:
                    break
                left -= len(found)
                for x, is_dir in found:
                    with contextlib.suppress(OSError):
                        if not is_dir:
                            os.unlink(x, dir_fd=fd)
                            continue
                        with _opened(x, fd) as sub:
                            inner = _entries(sub, max(left, 1))
                            left -= len(inner)
                            for y, deep in inner:
                                with contextlib.suppress(OSError):
                                    if deep:
                                        with _opened(y, sub):       # a folder moves only when we may write in it
                                            os.rename(y, secrets.token_hex(16), src_dir_fd=sub, dst_dir_fd=fd)
                                    else:
                                        os.unlink(y, dir_fd=sub)
                        os.rmdir(x, dir_fd=fd)
        os.rmdir(job, dir_fd=up)


def _save(w, jid, wait):
    """A lost job's ideas from its inbox into its meta, with those saved before (`jobsays.left` reads them there)."""
    job, got = jobs.Job(config.jobs_dir() / jid), {}
    if any(jobsays.ideas(jid)):
        jobsays.take(job, job.meta, got)
    if got:
        with w.transaction(wait) as tx:
            row = tx.one("SELECT doc -> %(key)s AS saved FROM jobs WHERE id = %(id)s AND state = 'lost' FOR UPDATE", {"id": jid, "key": jobsays.SAVED})
            old = row["saved"] if row and isinstance(row["saved"], dict) else {}
            new = jobsays.merged(old, got)
            if row and new != old:
                tx.run("UPDATE jobs SET doc = doc || %(d)s::jsonb, version = version + 1 WHERE id = %(id)s",
                       {"id": jid, "d": json.dumps({jobsays.SAVED: new})})


def _entries(fd, most):
    """[(name, is it a folder)] of at most `most` things in an open folder."""
    with os.scandir(fd) as it:
        return [(e.name, e.is_dir(follow_symlinks=False)) for e in itertools.islice(it, most)]


@contextlib.contextmanager
def _opened(name, up):
    """A descriptor of the folder `name` in the open folder `up`, never through a link; also of one whose rights were taken away."""
    flags = os.O_DIRECTORY | os.O_NOFOLLOW
    if hasattr(os, "O_PATH"):                   # Linux: hold it first, so that the rights are set on this folder and nothing else
        ref = os.open(name, os.O_PATH | flags, dir_fd=up)
        try:
            os.chmod(f"/proc/self/fd/{ref}", 0o700)
            fd = os.open(f"/proc/self/fd/{ref}", os.O_RDONLY | os.O_DIRECTORY)
        finally:
            os.close(ref)
    else:
        fd = os.open(name, os.O_RDONLY | flags, dir_fd=up)
    try:
        yield fd
    finally:
        os.close(fd)


def take_now(w=None, wait=0.0):
    """Take in the workers' lines; -> {"now": lines that changed, "refused": [(job, why)]}. A repeat changes nothing. Raises `store.Down`."""
    out = {"now": 0, "refused": []}
    try:
        with _folder() as fd:
            names = sorted(x for x in os.listdir(fd) if store_spool.JOB_RE.fullmatch(x))
    except OSError:
        return out
    if not names:
        return out
    w = w or store.writer("ccbridge")
    with w.transaction(wait) as tx:
        rows = tx.all("SELECT id, state, now_text, now_at, ended FROM jobs WHERE id = ANY(%(ids)s) ORDER BY id", {"ids": names})
    for r in rows:
        if r["ended"] is not None:
            if r["state"] == "lost":        # its runner took nothing out of it: the ideas are kept first
                try:
                    _save(w, r["id"], wait)
                except store.Down:
                    raise
                except store.StoreError as e:       # the next round
                    out["refused"].append((r["id"], str(e)))
                    continue
            _clear(r["id"])
            continue
        try:
            got = read_now(r["id"])
            if got is None or r["state"] == "queued" or got == (r["now_text"], r["now_at"]):
                continue
            with w.transaction(wait) as tx:     # `version` stays: this line is nobody's compare-and-set
                out["now"] += tx.run("UPDATE jobs SET now_text = %(text)s, now_at = %(at)s WHERE id = %(id)s AND ended IS NULL AND state <> 'queued'",
                                     {"id": r["id"], "text": got[0], "at": got[1]})
        except store_spool.Bad as e:
            out["refused"].append((r["id"], str(e)))
        except store.Down:
            raise
        except store.StoreError as e:           # a row that is held: the next round
            out["refused"].append((r["id"], str(e)))
    return out


def take(w=None, wait=0.0):
    """One round: the spool, then the inboxes. -> {"taken", "now", "refused", "later"}; a server that is away is `later`, not an error."""
    out = dict(store_spool.take(w, wait), now=0)
    if out["later"] is None:
        try:
            got = take_now(w, wait)
            out["now"], out["refused"] = got["now"], out["refused"] + got["refused"]
        except store.Down as e:
            out["later"] = str(e)
    return out


def report(out):
    """The lines `tick` shows of a round: only what somebody must know."""
    lines = [f"  the store: {why}" for why in [out["later"]] if why]
    return lines + [f"  not taken in: {name}: {why}" for name, why in out["refused"][:5]]


def tick_lines():
    """`take` for `tick` and `watch`: its lines; an error is a line too, never the end of the round."""
    try:
        from . import termalias
        termalias.follow()                      # the row of a repository whose rename was killed halfway
        return report(take())
    except Exception as e:  # noqa: BLE001 - a round starts queued work, whatever the store says
        return [f"  the store: {e}"]


# --- `ccbridge log` ----------------------------------------------------------------------------------------------------
def line(text, kind, level, repo, by, own=None, wait=store.WAIT, about=None):
    """A line of the trusted side is an event; -> its id. `own`: the part of ccbridge that speaks (then `kind` may be None: `system`).
    `about`: the id of the plan or task it names. A needs-ve line about one belongs to whoever owns that (`store_plans.check_done`)."""
    w = store.writer(by)
    ref = "log:" + secrets.token_hex(16)
    role = ("merge_queue" if own == "mergeq" else "ccbridge") if own else "eureka" if by == "pane 7" else "orchestrator"
    look = "SELECT id FROM events WHERE ref = %(ref)s"
    for tries in (2, 1, 0):
        try:
            with w.transaction(wait) as tx:     # the id is read in here: once the line is saved nothing can fail any more
                row = tx.one(look, {"ref": ref}) if tries < 2 else None
                if row:                         # the first try was saved, only its answer was lost
                    return row["id"]
                key = store_repos.meet_in(tx, repo)
                person = store_people.me(tx)
                names = _about(tx, about, person) if about else {}
                tx.event(kind or "system", role, text, to_role="ve" if kind == "needs-ve" else None,
                         trust="ccbridge" if own else "orchestrator", level=level, repo=key, ref=ref,
                         person=None if names and kind == "needs-ve" else person, **names)
                row = tx.one(look, {"ref": ref})
            return row["id"]
        except store.Duplicate:                 # the first try was still being saved when this one looked
            if not tries:
                raise
        except store.Down as e:
            if not (tries and e.begun):
                raise


def _about(tx, tid, person):
    """The columns that name a plan or task, as an event of its own names it. LogError when it is on no list of `person`."""
    t = tx.one(f"SELECT id, kind, plan_id FROM tasks WHERE id = %(id)s AND hidden_at IS NULL AND {store_people.sees_sql('tasks.repo')}",
               {"id": tid, "person": person})
    if t is None:
        raise logs.LogError(f"no plan or task {tid} on your lists")
    return {"task_id": t["id"], "plan_id": t["id"] if t["kind"] == "plan" else t["plan_id"]}


def close(ident, by, asks=True):
    """`done`'s one transaction, where the store is. -> (its text, whether it was open, `store_plans.check_done`'s answer). `asks` False: an
    open question of the queue is only looked at, with the same check of whose it is, and stays open."""
    w = store.writer(by)
    from . import store_plans
    with w.transaction() as tx:
        asked = store_plans.check_done(tx, ident) if 0 < ident < 2**63 else None
        row = tx.one("SELECT kind, text, closed_at FROM events WHERE id = %(id)s FOR UPDATE", {"id": ident}) if 0 < ident < 2**63 else None
        if row is None or row["kind"] != "needs-ve":
            raise logs.LogError(f"no needs-ve line has the id {ident}" + ("" if row is None else f" (it is a {row['kind']})"))
        if row["closed_at"] is None and (asks or not asked):
            tx.run("UPDATE events SET closed_at = now(), closed_by = %(by)s WHERE id = %(id)s", {"id": ident, "by": by})
        return row["text"], row["closed_at"] is None, asked


def done(ident, by):
    """Ve did what a `needs-ve` line asked for: it is closed. -> (its text, True) or (text, False) when it was closed before."""
    text, now, asked = close(ident, by, asks=False)
    if asked:                                       # a question of the queue, whose files are the caller's: withdrawn, never answered
        from . import askq_mark
        askq_mark.line_done(*asked, text)           # first: when it fails the line is still open, and the same command does the rest
        close(ident, by)                            # `line_done` closed it with the question, unless the queue has no such question
    return text, now


store_door_client.wrap(globals())
