# -*- coding: utf-8 -*-
"""What a page of the run board reads from the tables (docs/design/STORE.md 2.2, 3.1; step 4). Only `boardrows.py` calls it.

- **Inside a page** (`watch_round.page`) the looks at tasks, jobs, queues and Eureka's rows hold until it is built, and what changed since the
  last page comes in one answer: the number of questions does not grow with the rows.
- **The same object** is given out while a row's text is the same (`webcache.Parts` compares by identity): read only.
- **Who sees what**: `store_tasks.SHOWN`. A job of a task that is on nobody's list here is on none either (`job_ids`); only `slots` counts
  it while it runs: it takes one of the machine's places."""
import json
import threading

from . import jobs as jobs_, store_eureka, store_holds, store_jobs, store_merge, store_people, store_spool, store_tasks, watch_round

_books_read = {}            # (server, database, task) -> ((its last note's id, how many, when), the book)
_looks = threading.local()
_made = {}                  # (server, database, what, id) -> (the text, what was made of it)
NOTES = 200                 # of a REQ's observations: the page shows five and whether there are more
MOST = 60_000               # entries: then all are made anew


def _of(what, ident, text, make=json.loads, base=None):
    key = (*(base or _base()), what, ident)
    hit = _made.get(key)
    if hit is None or hit[0] is not text and hit[0] != text:
        if len(_made) > MOST:
            _made.clear()
        hit = _made[key] = (text, make(text))
    return hit[1]


def _kept(name, make):
    """`make()`, once in a page."""
    kept = watch_round.kept()
    if kept is None:
        return make()
    if name not in kept:
        kept[name] = make()
    return kept[name]


def _base():
    """`store_jobs._base`, worked out once in a page: every row asks for it."""
    return _kept("board.base", store_jobs._base)


# --- tasks and plans ---------------------------------------------------------------------------------------------------
def _tasks():
    base = _base()
    ids, out = store_tasks.ids(), {}
    for i in ids:
        have = store_tasks._docs.get((*base, i))
        if have is not None:
            out[i] = _of("task", i, have[1], base=base)
    left = [i for i in ids if i not in out]             # no round; or another thread's new connection emptied `_docs` just now
    for r in store_tasks.rows("SELECT id, (doc - 'review_need')::text AS doc FROM tasks WHERE id = ANY(%(ids)s)", {"ids": left}) if left else ():
        out[r["id"]] = _of("task", r["id"], r["doc"])
    return {i: out[i] for i in ids if i in out}


def tasks():
    """{id: document} of every task, plan and review on this person's lists, by id."""
    return _kept("board.tasks", _tasks)


def away(run):
    """The run `run` (its folder's name, a task's id but for few) belongs to a task, and to none on this person's lists."""
    got = {r["id"] for r in store_tasks.rows("SELECT id FROM tasks WHERE id = %(run)s OR right(beacon_run, length(%(run)s) + 1) = '/' || %(run)s",
                                             {"run": run})}
    return bool(got) and not got & set(tasks())


def _books():
    """{task: (its last note's id, how many, when)} of the decisions books."""
    return _kept("board.books", lambda: {r["owner"]: (r["last"], r["n"], r["at"]) for r in store_tasks.rows(
        "SELECT owner, max(id) AS last, count(*) AS n, extract(epoch FROM max(at))::float8 AS at FROM notes WHERE book = 'decisions' GROUP BY owner")})


def logged_at(tid):
    """`store_plans.logged_at` for every plan of a page in one question."""
    return (_books().get(tid) or (0, 0, 0.0))[2]


def marks(tid):
    """`store_plans.marks`, the same way."""
    def make():
        out = {}
        for r in store_tasks.rows("SELECT DISTINCT ON (task_id, step) task_id, step, doc FROM decisions ORDER BY task_id, step, rev DESC"):
            out.setdefault(r["task_id"], {})[r["step"]] = r["doc"]
        return out
    return _kept("board.marks", make).get(tid) or {}


def need(tid):
    """`store_plans.need`, the same way."""
    return _kept("board.needs", lambda: {r["id"]: r["need"] for r in store_tasks.rows(
        "SELECT id, doc -> 'review_need' AS need FROM tasks WHERE doc ? 'review_need'")}).get(tid) or {}


def _logs():
    seen, base = _books(), _base()
    if getattr(_looks, "n", None) != store_tasks._now.looks:        # a new connection: a restored database counts its notes anew
        _looks.n = store_tasks._now.looks
        _books_read.clear()
    seen = {i: seen[i] for i in tasks() if i in seen}
    out = {i: have for i, v in seen.items() if (have := _books_read.get((*base, i))) and have[0] == v}    # held here: another thread may empty `_books_read` now
    old = [i for i in seen if i not in out]
    for r in store_tasks.rows("SELECT owner, string_agg(body, '' ORDER BY id) AS body FROM notes WHERE book = 'decisions' AND owner = ANY(%(ids)s) "
                              "GROUP BY owner", {"ids": old}) if old else ():
        out[r["owner"]] = _books_read[(*base, r["owner"])] = (seen[r["owner"]], r["body"])
    return out


def log(tid):
    """(what changes with it, the text) of a task's decisions book; None without one."""
    return _kept("board.logs", _logs).get(tid)


def texts(ids):
    """{task: {"spec": its newest one, "progress": the whole book}} as `Task.read` gives them, of the tasks `ids` that have any; two questions."""
    out, ids = {}, list(ids)
    for name, sql in (("spec", "SELECT DISTINCT ON (owner) owner, body FROM texts WHERE name = 'spec' AND owner = ANY(%(ids)s) ORDER BY owner, rev DESC"),
                      ("progress", "SELECT owner, string_agg(body, '' ORDER BY id) AS body FROM notes WHERE book = 'progress' AND owner = ANY(%(ids)s) "
                                   "GROUP BY owner")):
        for r in store_tasks.rows(sql, {"ids": ids}) if ids else ():
            out.setdefault(r["owner"], {})[name] = r["body"]
    return out


def revisions():
    """{task: a value that changes with its document, its texts, its books and its jobs}, in a fixed number of questions (`store_live`)."""
    seen = store_tasks._seen()[1] or {}
    said = {r["owner"]: (r["texts"], r["notes"]) for r in store_tasks.rows(
        "SELECT owner, max(n) FILTER (WHERE t) AS texts, max(n) FILTER (WHERE NOT t) AS notes FROM (SELECT owner, sum(rev) AS n, true AS t FROM texts "
        "GROUP BY owner UNION ALL SELECT owner, max(id), false FROM notes GROUP BY owner) x GROUP BY owner")}
    jobs = store_jobs._seen() or {}
    return {i: (seen.get(i), said.get(i), tuple(jobs.get(j) for j in d.get("jobs") or () if isinstance(j, str))) for i, d in tasks().items()}


# --- jobs --------------------------------------------------------------------------------------------------------------
def ready(ids=None):
    """The jobs `ids` (None: all) are asked for in one question, as far as they changed."""
    seen, base = store_jobs._seen() or {}, _base()
    have = store_jobs._docs
    store_jobs._ask([i for i in (seen if ids is None else ids) if i in seen and (have.get((*base, i)) or (0,))[0] != seen[i]])


def _job(jid):
    seen = store_jobs._seen()
    if seen is not None and jid not in seen:
        return None                                     # none, or not for this person
    have = store_jobs._docs.get((*_base(), jid))
    if have is None or seen is not None and have[0] != seen[jid]:
        have = store_jobs._ask([jid]).get(jid)
    return have


def _meta(text):
    return {k: v for k, v in json.loads(text).items() if k not in store_jobs.HIDDEN}


def meta(jid):
    have = _job(jid)
    return None if have is None else _of("meta", jid, have[2], _meta)


def meta_reader(ids):
    """`meta` for a page's loop over the jobs `ids`: they are asked for together, and the page's look is taken once, not for each."""
    ready(ids)
    seen, base = store_jobs._seen() or {}, _base()

    def read(jid):
        have = store_jobs._docs.get((*base, jid))
        if have is None or have[0] != seen.get(jid):
            return meta(jid)                            # not on the lists; or another thread's new connection emptied `_docs` just now
        return _of("meta", jid, have[2], _meta, base)
    return read


def result(jid):
    have = _job(jid)
    return None if have is None or have[3] is None else _of("result", jid, have[3])


def _kin():
    """{(key, value): [(id, a job as `_docs` has it)]} of each beacon run and Claude session a page asks about: those of the open tasks
    (`runner.chrome_fields`) and of the jobs whose meta has no end (`jobtokens._next`; a lost one's too)."""
    keys = "beacon_run", "session_id"
    runs = {d.get(keys[0]) for d in tasks().values() if d.get("status") not in store_tasks.FINAL and isinstance(d.get(keys[0]), str)}
    without_end = "j.doc->>'{0}' IN (SELECT o.doc->>'{0}' FROM jobs o WHERE o.doc->>'ended_ts' IS NULL)".format
    got = store_jobs._keep(store_jobs._rows(
        f"SELECT {store_jobs.DOC} FROM jobs j WHERE j.doc->>'beacon_run' = ANY(%(runs)s) OR {' OR '.join(map(without_end, keys))} "
        "ORDER BY j.id COLLATE \"C\"", {"runs": sorted(runs)}))
    metas = {i: json.loads(v[2]) for i, v in got.items()}
    out = {(keys[0], r): [] for r in runs}
    out.update({(k, m[k]): [] for m in metas.values() if m.get("ended_ts") is None for k in keys if isinstance(m.get(k), str)})
    for i, m in metas.items():
        for k in keys:
            if isinstance(m.get(k), str) and (k, m[k]) in out:         # another value: this answer may have only some of its jobs
                out[(k, m[k])].append((i, got[i]))
    return out


def kin(key, value):
    """`store_jobs.metas(key, value)` from the page's one answer; None: that value is not in it."""
    if key not in ("beacon_run", "session_id"):
        return None
    got = _kept("board.kin", _kin).get((key, value))
    return None if got is None else [(i, {k: v for k, v in json.loads(x[2]).items() if k not in store_jobs.HIDDEN}) for i, x in got]


def _far(open_plans):
    """{id: the job as `_docs` has it, None: there is none} of the jobs that the documents name of the tasks which open plans link, or of all;
    hidden tasks too (`Task.data` gives them). What the look has in this version is not asked for again."""
    base, docs, seen = _base(), {}, store_jobs._seen() or {}
    tasks()                                             # their documents
    for i in store_tasks._seen()[1] or ():
        if (have := store_tasks._docs.get((*base, i))) is not None:
            docs[i] = _of("task", i, have[1])
    if open_plans:
        links = [d["links"] for d in docs.values() if d.get("mode") == "plan" and d.get("status") not in store_tasks.FINAL and isinstance(d.get("links"), dict)]
        docs = {i: docs[i] for x in links for i in x.values() if isinstance(i, str) and i in docs}
    ids = {j for d in docs.values() for j in d.get("jobs") or () if isinstance(j, str)}
    out = {j: have for j in ids if j in seen and (have := store_jobs._docs.get((*base, j))) is not None and have[0] == seen[j]}
    out.update(store_jobs._ask(ids - set(out)))
    return {j: out.get(j) for j in ids}


def far(jid):
    """(a job as `_docs` has it or None,) for one that is not in the page's look, or older than it asks for; None: no task's document names it.
    The tokens of the open plans first: the board's one use of old jobs; for any other all are asked for."""
    for name, open_plans in (("board.linked", True), ("board.named", False)):
        got = _kept(name, lambda: _far(open_plans))
        if jid in got:
            return (got[jid],)
    return None


def gone(job):
    """{(id, runner's pid)} of the look's jobs that run on, by their rows, but that nobody can end any more: the runner is gone, or there is none
    and the starter is gone or gave up. The processes first, then the files: who is gone by then has left its end in a file or in its row, and
    one with such a file is left out (whoever takes it in changes the row)."""
    out, base = set(), store_jobs._base()
    for r in watch_round.kept()["jobs"][1]:
        have = store_jobs._docs.get((*base, r["id"]))
        if r["over"] or not have:
            continue
        j, m = jobs_.Job(job.dir.parent / r["id"]), json.loads(have[2])
        pid = j.runner_pid
        runner = pid or m.get("runner_pid")
        if not store_jobs.elsewhere(m) and not (jobs_.pid_alive(runner, expect=j.id) if runner else jobs_.starter_alive(m)):
            out.add((j.id, pid))
    waits = store_spool.jobs_waiting()
    return {(i, pid) for i, pid in out if i not in waits and not (job.dir.parent / i / jobs_.GIVEN_UP).exists()}


def job_ids():
    """The jobs on this person's lists, by id: none of a task that is hidden or in somebody else's private repository, also while it
    runs, nor one of no task in such a repository."""
    with watch_round.one():                             # both looks need a round: without one a hidden task would not be known
        ready()
        hidden, away = {i for i, (_, x) in store_tasks._seen()[1].items() if x}, store_holds.away()
        return [i for i in store_jobs._seen() if i not in away and (not isinstance(t := (meta(i) or {}).get("task"), str) or t not in hidden)]


def live_ids():
    """The jobs without an end, everybody's: each takes a place of the machine."""
    store_jobs._seen()
    return [r["id"] for r in (watch_round.kept() or {"jobs": (0, store_jobs._list())})["jobs"][1] if not r["over"]]


def away_jobs():
    return store_holds.away()


# --- the merge queue, Eureka ---------------------------------------------------------------------------------------------
def queue_events():
    """{queue: its log as `events.log` had it} of the queues on this person's lists, in one question."""
    names = {i: n for n, r in store_merge._all().items() if store_merge._shown(r) for i in [r["key"][len(store_merge.HEAD):]]}
    out = {n: [] for n in names.values()}
    for r in store_tasks.rows("SELECT repo, at, text FROM events WHERE kind = 'merge' AND from_role = 'merge_queue' AND repo = ANY(%(r)s) ORDER BY id",
                              {"r": list(names)}) if names else ():
        out[names[r["repo"]]].append(f"{r['at'].astimezone().strftime('%Y-%m-%dT%H:%M:%S%z')} {r['text']}")
    return {n: "\n".join(ls) for n, ls in out.items()}


def said(since, kinds):
    """The `ccbridge log` lines of `kinds` (a task's own question, `ask-ve`, is in its document), oldest first; a line's time is whole seconds."""
    return store_tasks.rows(
        "SELECT e.id, e.kind, floor(extract(epoch FROM e.at))::float8 AS at, e.actor, e.text, e.closed_at IS NULL AS open, coalesce(e.task_id, e.plan_id) "
        "AS about, coalesce(r.path, e.repo) AS path FROM events e LEFT JOIN repos r ON r.key = e.repo WHERE e.kind = ANY(%(kinds)s) "
        "AND e.at >= to_timestamp(%(since)s) AND NOT starts_with(coalesce(e.ref, ''), 'ask:') "
        f"AND {store_people.sees_sql('e.repo')} AND (e.repo IS NOT NULL OR coalesce(e.person, %(person)s) = %(person)s) "
        "AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.id IN (e.task_id, e.plan_id) AND NOT "
        f"(t.hidden_at IS NULL AND {store_people.sees_sql('t.repo')})) ORDER BY e.id",
        {"kinds": list(kinds), "since": since, "person": store_people.viewer()})


def eureka(kind):
    """The documents of a list of Eureka's, by number; `kind` as `store_eureka.TABLES` has it."""
    return [_of(kind, i, text) for i, (text, hidden) in sorted(store_eureka._look(kind).items(), key=lambda x: int(x[0].rpartition("-")[2]))
            if not hidden]


def req_files():
    """{(REQ, name): text} of all their texts, and of `observations.jsonl` its last `NOTES` lines, in two questions."""
    def make():
        ids = [d["id"] for d in eureka("req")]
        out = store_eureka.texts(ids)
        for i, lines in store_eureka.notes(ids, NOTES).items():
            out[(i, "observations.jsonl")] = "".join(ln.rstrip("\n") + "\n" for ln in lines)
        return out
    return _kept("board.reqs", make)
