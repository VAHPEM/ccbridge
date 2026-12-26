# -*- coding: utf-8 -*-
"""Jobs in the store (docs/design/STORE.md 1.2, 2, 3; step 6a): what `jobs.Job` does when config `store` is "on". Only `jobs.py`, `runner.py` and
`recover.py` call this; everybody else goes on using `Job.meta`, `update`, `change`, `result`, `end`, `ask_stop`, `child_pid`.

- A job is one row of `jobs`: `doc` = its meta and, never given out with it, `child_pid` and `stop_requested`; `state` is the truth about its status.
- **Everybody but the runner** writes in `store_tasks.transaction` (tasks are locked before jobs) with the row locked: never a whole meta that was read
  earlier. An end that is recorded stays; only `lost` gives way.
- **The runner** (`store_jobrun.Own`) knows its row by heart and lives on without a server. Its start and its end go through the spool: the signed
  file, the row, the file goes. Its other fields go to the row, and to the spool when that fails.
- **Who runs is asked in one question**, the rows without an end (`live`). No answer raises `store.Down`: never "no job runs".
- Reads: in a round (`watch_round`) one look at all versions holds for `LOOK` seconds, and the documents a round needs come in one answer. A job from a
  list that had ended is answered from that list (`Job.at`); 500 documents at a time.
- **`lost` is written** only when another job starts in the same working tree (`create`): the table allows one live row for each."""
import contextlib
import json
import os
import threading
import time

from . import jobfind, jobs, orch_base, repoid, store, store_people, store_spool, store_tasks, watch_round

HIDDEN = ("child_pid", "stop_requested", "repo_id")  # keys of `doc` that are not in the meta
OVER = ("status", "ended", "ended_ts", "exit_code")  # what an end sets: not taken from a second one
DOC = "j.id, j.version, j.ended IS NOT NULL AS over, (j.doc || jsonb_build_object('status', j.state))::text AS doc, j.result::text AS result"
LOCKED = "SELECT id, task_id, kind, state, cwd, wants, doc, result, ended, version FROM jobs WHERE id = %(id)s FOR UPDATE"    # never the key
LOOK, MANY = 0.25, 500
_docs = {}                                          # (server, database, job) -> (version, over, the meta's text, the result's text)
_looks = threading.local()
_own = {}                                           # job id -> `store_jobrun.Own`, in its runner's process


# --- reading -----------------------------------------------------------------------------------------------------------
def _rows(sql, args=None):
    for own in list(_own.values()):
        own.refuse()
    got = store_tasks.rows(sql, args)
    if getattr(_looks, "n", None) != store_tasks._now.looks:        # a new connection: a restored database counts versions anew
        _looks.n = store_tasks._now.looks
        _docs.clear()
    return got


def _base():
    at = store.place()
    return at["run"], at["db"]


def _keep(got):
    """The answer's rows as `_docs` holds them, {id: ...}. Never kept from inside a transaction: rolled back, a version is used again."""
    out = {r["id"]: (r["version"], r["over"], r["doc"], r["result"]) for r in got}
    if store_tasks._now.tx is None:
        base = _base()
        _docs.update({(*base, i): v for i, v in out.items()})
    return out


def _ask(ids):
    return _keep(_rows(f"SELECT {DOC} FROM jobs j WHERE j.id = ANY(%(ids)s)", {"ids": list(ids)})) if ids else {}


def _shown():
    """The jobs on the lists of %(person)s, and each that runs, whoever's: it takes its slot and its holds."""
    return f"(j.ended IS NULL OR t.id IS NULL OR t.hidden_at IS NULL AND {store_people.sees_sql('t.repo')})"


def _list():
    """[{id, version, over, near}] of all jobs, by id; `near`: a round will ask for it."""
    kept = watch_round.kept()
    if kept is None:
        person = store_people.me(store_tasks._Rows())
    else:
        person = kept["me"] = kept.get("me") or store_people.me(store_tasks._Rows())
    return _rows("SELECT j.id, j.version, j.ended IS NOT NULL AS over, (j.ended IS NULL OR t.id IS NOT NULL AND t.ended IS NULL OR "
                 "j.ended > now() - interval '2 days') AS near FROM jobs j LEFT JOIN tasks t ON t.id = j.task_id "
                 f"WHERE {_shown()} ORDER BY j.id COLLATE \"C\"", {"person": person})


def _seen():
    """A round's look: {id: version} of every job on the lists; None outside a round and inside a transaction."""
    kept = watch_round.kept()
    if kept is None or store_tasks._now.tx is not None:
        return None
    if "jobs" not in kept or not watch_round.holds(kept["jobs"][0], LOOK):
        now, got = time.monotonic(), _list()
        base = _base()
        _ask([r["id"] for r in got if r["near"] and _docs.get((*base, r["id"]), (0,))[0] != r["version"]])
        kept["jobs"] = (now, got, {r["id"]: r["version"] for r in got})
    return kept["jobs"][2]


def _forget_look():
    (watch_round.kept() or {}).pop("jobs", None)


def _get(job):
    """What `_docs` holds of this job, as it is now; None without a row."""
    at = getattr(job, "at", None)
    if at is not None and store_tasks._now.tx is None:              # ended when it was listed
        version, ids, i = at
        for again in (True, False):
            have = _docs.get((*_base(), job.id))
            if have is not None and have[0] >= version:
                return have
            if again:
                first, base = i // MANY * MANY, _base()
                _ask([x for x in ids[first:first + MANY] if (*base, x) not in _docs or x == job.id])
    seen = _seen()
    if seen and job.id in seen:
        have = _docs.get((*_base(), job.id))
        if have is not None and have[0] == seen[job.id]:
            return have
    if (page := _page()) and (far := page.far(job.id)):
        return far[0]
    return _ask([job.id]).get(job.id)


def _page():
    """`store_board` while a page of the board is made: what it asks singly comes there in one answer for all. Else None."""
    if watch_round.paged() and store_tasks._now.tx is None and not _own:
        from . import store_board
        return store_board


def _doc(job):
    own = _own.get(job.id)
    if own is not None:
        return own.doc()
    got = _get(job)
    return json.loads(got[2]) if got else {}


def meta(job):
    """`Job.meta`: an object of the caller's own; {} without a row."""
    return {k: v for k, v in _doc(job).items() if k not in HIDDEN}


def hidden(job, key):
    return _doc(job).get(key)


def result(job):
    own = _own.get(job.id)
    if own is not None and own.result is not None:
        return json.loads(json.dumps(own.result))
    got = _get(job)
    return json.loads(got[3]) if got and got[3] else None


def known(ids):
    """Those of `ids` that have a row, in their order."""
    ids = [i for i in ids if isinstance(i, str)]
    if not ids:
        return []
    have, page = _seen(), _page()
    if page and all(i in have or page.far(i) for i in ids):
        return [i for i in ids if i in have or page.far(i)[0]]
    if have is None or not all(i in have for i in ids):
        have = {r["id"] for r in _rows("SELECT id FROM jobs WHERE id = ANY(%(ids)s)", {"ids": ids})}
    return [i for i in ids if i in have]


def every(make):
    """`jobs.all_jobs`."""
    got = (watch_round.kept() or {})["jobs"][1] if _seen() is not None else _list()
    ids, out = [r["id"] for r in got], []
    for i, r in enumerate(got):
        out.append(make(r["id"]))
        if r["over"]:
            out[-1].at = (r["version"], ids, i)
    return out


def live(make):
    """[(job, its meta)] of the rows without an end, whoever's they are, asked now. Raises when there is no answer."""
    got = _keep(_rows(f"SELECT {DOC} FROM jobs j WHERE j.ended IS NULL AND j.state <> 'queued' ORDER BY j.id COLLATE \"C\""))
    return [(make(i), {k: v for k, v in json.loads(x[2]).items() if k not in HIDDEN}) for i, x in got.items()]


def where(make, key, value):
    """`jobs.where`, in one question."""
    return [make(i) for i, _ in metas(key, value)]


def metas(key, value):
    """[(id, meta)] of the jobs whose meta says `key`: `value`, by id; one question, in a page one for all (`store_board.kin`)."""
    if (page := _page()) and (kin := page.kin(key, value)) is not None:
        return kin
    got = _keep(_rows(f"SELECT {DOC} FROM jobs j WHERE {'j.state' if key == 'status' else 'j.doc->>%(k)s'} = %(v)s ORDER BY j.id COLLATE \"C\"", {"k": key, "v": value}))
    return [(i, {k: v for k, v in json.loads(x[2]).items() if k not in HIDDEN}) for i, x in got.items()]


def since(make, at):
    """[(job, its meta)] of the jobs without an end, and of those that ended at `at` (seconds) or later; one question."""
    got = _keep(_rows(f"SELECT {DOC} FROM jobs j WHERE j.ended IS NULL OR j.ended >= to_timestamp(%(at)s) ORDER BY j.id COLLATE \"C\"", {"at": at}))
    return [(make(i), {k: v for k, v in json.loads(x[2]).items() if k not in HIDDEN}) for i, x in got.items()]


def bare(at):
    """(ids of other people's private repositories, [(person, when it ended, folder, beacon run, stored usage, `repo_id`, on this machine)]) of the
    jobs without a task that ended at `at` (seconds) or later; one question. None whose `repo_id` is one of those; the caller judges by the folder too."""
    me = (watch_round.kept() or {}).get("me") or store_people.me(store_tasks._Rows())
    got = [(r["ids"], json.loads(r["row"])) for r in _rows(store_people.bare_sql(), {"at": at, "person": me, "host": store.host()})]
    return {i for ids, row in got if ids for i in row}, [tuple(row) for ids, row in got if not ids]


def last_starts(ids):
    """{task: when its latest job was started, in seconds} of the tasks `ids`; one question."""
    return {r["task_id"]: r["at"] for r in _rows("SELECT task_id, extract(epoch FROM max(claimed))::float8 AS at FROM jobs WHERE task_id = "
                                                 "ANY(%(ids)s) AND claimed IS NOT NULL GROUP BY 1", {"ids": list(ids)})}


def touched(job):
    """When the job's record last said something new, in seconds; None without a row."""
    got = _rows("SELECT extract(epoch FROM greatest(created, claimed, now_at, ended))::float8 AS at FROM jobs WHERE id = %(id)s", {"id": job.id})
    return got[0]["at"] if got else None


def elsewhere(m):
    """The job of this meta runs on another machine: its pids say nothing here."""
    return m.get("host") not in (None, store.host())


def settle(job):
    """The job's runner is gone without an end in its row: take in what it may have left in the spool, or its starter when it gave up
    (`jobfind.give_up`). -> True: the row was asked to change."""
    return job.id in store_spool.jobs_waiting() and _take_in() or _given_up(job)


def _given_up(job):
    p = job.p(jobs.GIVEN_UP)
    if store_tasks._now.tx is not None or job.runner_pid or not p.exists():
        return False
    got = jobs.read_json(p)
    got = got if isinstance(got, dict) else {}
    res = got.get("result") if isinstance(got.get("result"), dict) else {"status": "failed", "error": "start interrupted"}
    with contextlib.suppress(orch_base.OrchestratorError):          # a worker writes nothing; no answer: later
        end(job, "failed", res, {k: got[k] for k in ("ended", "ended_ts") if k in got})
        with contextlib.suppress(OSError):
            p.unlink()
        return True
    return False


def again(job):
    """The meta for `Job.status`, whose runner was just found gone: an end that it recorded before it went is in it, also when a round's look is
    older. First the spool, whose file goes only after the row has the end. A round asks once for all the rows that run and that nobody can end
    any more (`store_board.gone`), and does not ask about them again; about this one it asks each time until it is one of them."""
    settle(job)
    kept = watch_round.kept()
    if kept is not None and store_tasks._now.tx is None and job.id not in _own:
        from . import store_board
        sure = kept.setdefault("jobs_gone", set())
        if (job.id, job.runner_pid) not in sure:
            seen, gone = _seen(), store_board.gone(job)
            if any(v[0] != seen.get(i) for i, v in _ask({job.id, *(i for i, _ in gone)}).items()):
                _forget_look()
            sure |= gone
    return meta(job)


def _take_in():
    if store_tasks._now.tx is None:
        with contextlib.suppress(orch_base.OrchestratorError, orch_base.OperationFailed):          # a worker takes nothing in
            taken = store_spool.take()["taken"]
            _forget_look()
            return bool(taken)
    return False


def all_in(wait):
    """The whole spool is in the rows, and the server answers. -> None, or why not (`recover` then judges no job)."""
    try:
        with store.reader(wait) as r:
            r.one("SELECT 1 AS up")
        later = store_spool.take()["later"]
    except store.StoreError as e:
        return str(e)
    _forget_look()
    return later


# --- writing, for everybody but the runner -----------------------------------------------------------------------------
@contextlib.contextmanager
def _row(job_id):
    """(transaction, the job's row locked). StoreError when there is none."""
    try:
        with store_tasks.transaction() as tx:
            row = tx.one(LOCKED, {"id": job_id})
            if row is None:
                raise store.StoreError(f"no job {job_id} in the store: nothing was changed")
            yield tx, row
    finally:
        _forget_look()


def _event(tx, row, text, from_role=None, kind="state", **more):
    task = tx.one("SELECT repo, plan_id FROM tasks WHERE id = %(id)s", {"id": row["task_id"]}) or {} if row["task_id"] else {}
    role = from_role or ("ve" if tx._actor == store_tasks._now.who else "orchestrator")
    tx.event(kind, role, store_tasks.line(text), job_id=row["id"], task_id=row["task_id"], person=store_tasks._now.who, **task, **more)


def _title(row):
    return row["doc"].get("title") or row["id"]


def _cwd(d):
    return os.path.realpath(d["cwd"]) if isinstance(d.get("cwd"), str) and d["cwd"] else None


def _wants(d):
    return sorted({h for h in d.get("holds") or [] if isinstance(h, str)})


def _write(tx, row, fields, res=None):
    """Set `fields` in the locked row. A `status` that is an end ends the job, once: what is recorded already stays, except `lost`."""
    d, new, over = store_spool.clean(dict(fields)), {}, row["ended"] is not None
    state = d.pop("status", None) or row["state"]
    if over and row["state"] != "lost":
        d, state = {k: v for k, v in d.items() if k not in OVER}, row["state"]
        res = res if row["result"] is None else None
    doc = {k: v for k, v in dict(row["doc"], **d).items() if k != "status"}
    if doc != row["doc"]:
        new["doc"] = doc
    if res is not None:
        new["result"] = store_spool.clean(res)
    if state != row["state"]:
        new["state"] = state
    if state not in (*jobs.ACTIVE, "queued") and not over:
        new["ended"] = tx.one("SELECT now() AS at")["at"]
    for k, v in (("wants", _wants(doc)), ("cwd", _cwd(doc))):
        if v != row[k]:
            new[k] = v
    if new:
        tx.run(f"UPDATE jobs SET {', '.join(f'{k} = %({k})s' for k in new)}, version = version + 1 WHERE id = %(id)s", dict(new, id=row["id"]))
    if "state" in new and state not in jobs.ACTIVE:
        _event(tx, row, f"job ended: {state}: {_title(row)}")
    return {k: v for k, v in dict(doc, status=state).items() if k not in HIDDEN}


def update(job, fields):
    """`Job.update` -> the meta."""
    job.at, own = None, _own.get(job.id)
    if own is not None:
        own.change(fields)
        return meta(job)
    with _row(job.id) as (tx, row):
        return _write(tx, row, fields)


def change(job, fn):
    """`Job.change`: `fn(meta)` changes it in place, under the row's lock; False: nothing is written. -> the meta."""
    job.at = None
    with _row(job.id) as (tx, row):
        old = {k: v for k, v in dict(row["doc"], status=row["state"]).items() if k not in HIDDEN}
        new = json.loads(json.dumps(old))
        if fn(new) is False:
            return old
        return _write(tx, row, {k: v for k, v in new.items() if k not in old or old[k] != v})


def end(job, status, res, fields):
    """`Job.end`: the job is over, with its result."""
    own = _own.get(job.id)
    if own is not None:
        own.end(status, res, fields)
        return
    job.at = None
    with _row(job.id) as (tx, row):
        _write(tx, row, dict(fields, status=status), res)


def ask_stop(job, at):
    """The stop request. After this the runner starts no child; `child_pid` read after it is the child there is."""
    job.at = None
    _take_in()                                          # a child's pid, or an end, that waits there
    with _row(job.id) as (tx, row):
        if row["ended"] is None and not row["doc"].get("stop_requested"):
            _event(tx, row, f"stop asked for: {_title(row)}")
        _write(tx, row, {"stop_requested": at})


# --- a new job ---------------------------------------------------------------------------------------------------------
def _dead_in(make, cwd):
    """The live rows of this machine in the working tree `cwd` whose job is gone, as they are now; looked at (`ps`) before the transaction."""
    out = []
    for r in _rows("SELECT id, version FROM jobs WHERE host = %(h)s AND cwd = %(c)s AND ended IS NULL AND state <> 'queued'",
                   {"h": store.host(), "c": cwd}) if cwd else ():
        j = make(r["id"])
        if j.status() == "lost" and not jobs._runner_in_ps(j):
            out.append(r)
    return out


def create(job, m):
    """The row of a new job (under `resources.lock`). `Duplicate`: the id is taken (`rule` jobs_pkey), or a live job is in that tree."""
    doc = store_spool.clean({k: v for k, v in m.items() if k != "status"})
    doc["host"], cwd = store.host(), _cwd(doc)
    doc["repo_id"] = repoid.table().find_in(cwd) if cwd and not doc.get("task") else None       # for `bare`: also for who cannot open the folder
    if doc.get("resume"):
        doc["resumed"] = jobfind.chain(job, doc)      # its end needs them, and may have no server to ask
    dead = _dead_in(lambda i: jobs.Job(job.dir.parent / i), cwd)
    try:
        with store_tasks.transaction() as tx:
            for r in dead:
                old = tx.one(LOCKED, {"id": r["id"]})
                if old["version"] == r["version"]:      # else its runner spoke meanwhile, and the table refuses this one
                    tx.run("UPDATE jobs SET state = 'lost', ended = now(), version = version + 1 WHERE id = %(id)s", r)
                    _event(tx, old, f"job lost, its runner is gone: {_title(old)}", "ccbridge")
            doc["person"] = store_tasks._now.who
            row = {"id": job.id, "task": doc.get("task"), "kind": doc["kind"], "state": m["status"], "wants": _wants(doc), "host": doc["host"],
                   "cwd": cwd, "key": store_spool.new_key(), "doc": doc, "person": doc["person"]}
            tx.run("INSERT INTO jobs (id, task_id, kind, state, wants, host, cwd, spool_key, doc, person, created, claimed) VALUES (%(id)s, "
                   "(SELECT id FROM tasks WHERE id = %(task)s), %(kind)s, %(state)s, %(wants)s, %(host)s, %(cwd)s, %(key)s, %(doc)s, %(person)s, "
                   "now(), now())", row)
            task = tx.one("SELECT task_id FROM jobs WHERE id = %(id)s", row)["task_id"]
            _event(tx, {"id": job.id, "task_id": task, "doc": doc}, f"job starting: {doc.get('title') or job.id}")
    except store.Duplicate as e:
        if e.rule == "jobs_one_per_tree":
            raise store.StoreError(f"another job runs in {cwd}: no job was started") from None
        raise
    finally:
        _forget_look()


def begin_row(job, m):
    """`create` for `jobs.new_job`, whose folder claimed the id. -> False: a row has it already (its folder went away). A start that fails takes
    the folder along. When nobody can say whether the row was saved, the folder stays and says that the start was given up: a row that is there
    ends by it (`settle`), its starter may live on for hours."""
    try:
        create(job, m)
        return True
    except BaseException as e:
        if getattr(e, "unsure", False):
            jobfind.give_up(job, {"status": "failed", "error": f"start interrupted: {type(e).__name__}: {e}"})
        else:
            with contextlib.suppress(OSError):
                os.rmdir(job.dir)
        if isinstance(e, store.Duplicate) and e.rule == "jobs_pkey":
            return False
        raise


def name_runner(job):
    """The row says who the job's runner is; until then the runner waits, and starts nothing if this never comes."""
    pid = job.runner_pid
    start = jobs.proc_start(pid)
    with _row(job.id) as (tx, row):
        if row["ended"] is None:
            tx.run("UPDATE jobs SET runner_pid = %(pid)s, runner_start = %(start)s, version = version + 1 WHERE id = %(id)s",
                   {"pid": pid, "start": start, "id": job.id})
