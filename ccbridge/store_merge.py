# -*- coding: utf-8 -*-
"""The merge queue in the store (docs/design/STORE.md 1.5, 2.2, 3.1; step 6b): what `mergeq.read`, `update`, `names` and `log_event` do when
config `store` is "on". Only `mergeq`, `mergeq_run`, `mergeq_patch` and `cli_merge` call this; everybody else goes on using `mergeq`'s functions.

- **Where the state is**: `kv` `mergeq/<repository id>` is the queue's head (its folder's name, `repo`, `seq`, `flakes`, `runner`, `restore_wait`, and
  `kept`: the batches that hold the newest results); `merge_queue` has a row per task that waits (`batch_id` NULL) or is in the open batch; a
  batch is a row of `merge_batches` (`doc`: the entries, base, output, fast-forward, and the `results` its tasks got).
- **A look** is one statement for all queues, so nobody sees an entry on its way from the queue into a batch twice or not at all; in a round
  (`watch_round`) it holds for `store_tasks.LOOK` seconds or until this thread writes.
- **A change** (`update`) locks the head, runs the caller's function on the state read under that lock and writes what differs, with its events,
  in one transaction. Order of locks: tasks, then the head. The function may run again: it touches nothing but the state.
- **The runner** (`claim`): each change of its asks under the lock whether the head still names it; `Replaced` when not, and nothing is written.
- **A server that is away**: inside `runner()` a connection waits for as long as it takes, and `steady` does a step again whose transaction was
  undone. Everybody else gets `store.Down` after 5 s."""
import contextlib
import json
import sys
import threading
import time
import uuid

from . import mergeq, orch_ident, repoid, store, store_door_client, store_door_rights, store_kv, store_people, store_tasks, watch_round
from .mergeq_store import Replaced
from .store_spool import clean

HEAD = "mergeq/"
OWN = ("name", "kept")                  # keys of the head that are not in the state
PARTS = ("queue", "running", "results")
_run = threading.local()                # claims: {name: the runner this thread is}, None outside `runner()`; said: when it last said that it waits
_LOOK = f"""SELECT k.key, k.doc::text AS doc,
  coalesce((SELECT json_agg(json_build_object('task', q.task_id, 'batch', q.batch_id, 'rank', q.priority, 'doc', q.doc)
                            ORDER BY q.priority DESC, q.enqueued, q.task_id)
              FROM merge_queue q WHERE q.repo = substr(k.key, {len(HEAD) + 1})), '[]')::text AS queue,
  coalesce((SELECT json_agg(json_build_object('id', b.id, 'open', b.ended IS NULL, 'doc', b.doc))
              FROM merge_batches b WHERE b.repo = substr(k.key, {len(HEAD) + 1})
               AND (b.ended IS NULL OR b.id IN (SELECT jsonb_array_elements_text(k.doc -> 'kept')))), '[]')::text AS batches,
  {store_people.owners_sql(f'substr(k.key, {len(HEAD) + 1})', "k.doc ->> 'repo'")} AS whose
  FROM kv k WHERE starts_with(k.key, '{HEAD}') AND jsonb_typeof(k.doc) = 'object'"""


# --- a server that is away ---------------------------------------------------------------------------------------------
def _away():
    """`store.open_connection` asks it when its time is over: wait on."""
    if time.monotonic() - getattr(_run, "said", float("-inf")) > 600:
        _run.said = time.monotonic()
        print("merge queue: the store does not answer: waiting for it, nothing is dropped", file=sys.stderr, flush=True)
    time.sleep(0.5)
    return True


@contextlib.contextmanager
def runner():
    """Around the runner's whole life in this thread. One that was replaced ends here, quietly."""
    store._local.patience, _run.claims = _away, {}
    try:
        yield
    except Replaced as e:
        print(f"merge queue: {e}", file=sys.stderr, flush=True)
    finally:
        store._local.patience, _run.claims = bool, None


def steady(fn):
    """`fn()`; in the runner again when the connection broke on the way, or somebody held a row too long: its transaction was undone. Not when
    nobody can say whether it was (`unsure`)."""
    while True:
        try:
            return fn()
        except (store.Down, store.Held) as e:
            if getattr(e, "unsure", False) or store._local.patience is bool or store_tasks._now.tx is not None:
                raise
            time.sleep(0.5)


# --- reading -----------------------------------------------------------------------------------------------------------
class _Look:
    """One queue as its rows say."""

    def __init__(self, row=None):
        self.head = json.loads(row["doc"]) if row else {}
        rows, batches = (json.loads(row["queue"]), json.loads(row["batches"])) if row else ([], [])
        self.rows = {r["task"]: r for r in rows}
        self.docs = {b["id"]: b["doc"] for b in batches}
        self.open = next((b["id"] for b in batches if b["open"]), None)
        self.where = {r["seq"]: b for b, doc in self.docs.items() for r in doc.get("results") or ()}      # a result's batch
        self.waiting = [r["doc"] for r in rows if r["batch"] is None]

    def state(self):
        """What `state.json` holds with files."""
        results = sorted((r for d in self.docs.values() for r in d.get("results") or ()), key=lambda r: r["seq"])
        running = {k: v for k, v in self.docs[self.open].items() if k != "results"} if self.open else None
        st = dict(mergeq._empty(), **{k: v for k, v in self.head.items() if k not in OWN})
        return json.loads(json.dumps(dict(st, queue=self.waiting, running=running, results=results[-mergeq.RESULTS_KEEP:])))


def _all():
    """{name: its row} of every queue."""
    kept = None if store_tasks._now.tx is not None else watch_round.kept()
    if kept and "merge" in kept and watch_round.holds(kept["merge"][0], store_tasks.LOOK):
        return kept["merge"][1]
    now = time.monotonic()
    got = {json.loads(r["doc"])["name"]: r for r in queues()}
    if kept is not None:
        kept["merge"] = (now, got)
    return got


def names():
    return sorted(_all())


def read(name):
    return _Look(_all().get(name)).state()


def _shown(row):
    """The queue is on the lists of the person who reads (default: whose process this is): of no private repository of somebody else."""
    whose = set(json.loads(row["whose"]))
    return not whose or whose == {store_tasks._now.who or orch_ident.person()}


def shown(name):
    row = _all().get(name)
    return row is None or _shown(row)


def states(everyones=False):
    return [(n, _Look(r).state()) for n, r in sorted(_all().items()) if everyones or _shown(r)]


def queues():
    """The rows of `_LOOK`."""
    return store_tasks.rows(_LOOK)


def key_of(name):
    got = store_tasks.rows(f"SELECT key FROM kv WHERE starts_with(key, '{HEAD}') AND doc ->> 'name' = %(n)s", {"n": name})
    return got[0]["key"] if got else None


def taken(rid, name):
    """The row of this id is the queue of another name than `name`."""
    got = store_tasks.rows("SELECT doc ->> 'name' AS name FROM kv WHERE key = %(k)s", {"k": HEAD + rid})
    return bool(got) and got[0]["name"] not in (None, name)


def _id(name):
    """The id of the repository whose queue has the folder `name`: what the rows call it."""
    got = key_of(name)
    if got:
        return got[len(HEAD):]
    ids = [rid for rid, r in repoid.table().rows.items() if r.get("queue") == name] or [repoid.key(p) for p in repoid.named(name)]
    if len(ids) == 1 and not taken(ids[0], name):       # ours too when another writer made its row since the first question
        return ids[0]
    return name                             # no repository of ours has it, or two do, or its row is another queue's: the folder's name alone


# --- changing ----------------------------------------------------------------------------------------------------------
def _who(r):
    """The text of `merge_batches.runner` for the runner `r` of a state."""
    return f"{store.host()}:{r.get('pid')}:{' '.join(str(r.get('start')).split())}" if r else "-"


def _claims():
    return getattr(_run, "claims", None) or {}


def claim(name, me):
    """This thread is the runner `me` of the queue from now on (it holds `runner.lock`)."""
    _claims().pop(name, None)
    update(name, lambda st: st.update(runner=me))
    if getattr(_run, "claims", None) is not None:
        _run.claims[name] = me


def _replaced(name, me):
    return Replaced(f"another runner has the queue {name} now: this one (pid {me.get('pid')}) changed nothing and ends")


def still_ours(name):
    me = _claims().get(name)
    if me and _Look(_all().get(name)).head.get("runner") != me:
        raise _replaced(name, me)


def release(name):
    update(name, lambda st: st.update(runner=None))
    _claims().pop(name, None)


def update(name, fn):
    """`fn(state)` under the queue's lock. -> what it returned."""
    rid, me = _id(name), _claims().get(name)
    with store_tasks.transaction() as tx:
        (watch_round.kept() or {}).pop("merge", None)
        with store_door_rights.core(tx):
            _row, made = store_kv._locked(tx, "INSERT INTO kv (key, doc, version, updated) VALUES (%(k)s, 'null', 0, now()) ON CONFLICT DO NOTHING",
                                          store_kv._DOC, HEAD + rid)
        was = _Look(tx.one(f"{_LOOK} AND k.key = %(k)s", {"k": HEAD + rid}))
        if me and was.head.get("runner") != me:
            raise _replaced(name, me)
        st = was.state()
        out = fn(st)
        store_door_rights.queue(tx, name, rid, was.state(), st)
        actor, tx._actor = tx._actor, "merge queue" if me else tx._actor
        try:
            with store_door_rights.core(tx):
                _save(tx, rid, name, was, clean(st), made)
        finally:
            tx._actor = actor
        return out


def _save(tx, rid, name, was, st, made):
    old, run = was.state(), st.get("running") or None
    bid = run and run["id"]
    docs = {b: dict(d) for b, d in was.docs.items()}
    if run:
        docs[bid] = dict(run, results=docs.get(bid, {}).get("results") or [])
    before, new = {r["seq"]: r for r in old["results"]}, []
    for r in st["results"]:
        if before.get(r["seq"]) == r:
            continue
        b = was.where.get(r["seq"]) or bid or was.open or (was.head.get("kept") or [None])[-1] or f"r{r['seq']}"
        mine = docs.setdefault(b, {}).get("results") or []
        docs[b]["results"] = sorted([x for x in mine if x["seq"] != r["seq"]] + [r], key=lambda x: x["seq"])
        was.where[r["seq"]] = b
        if r["seq"] not in before:
            new.append(r)
    if was.open and was.open != bid:                        # first: only one batch of a repository is open
        _batch(tx, rid, name, was, st, was.open, docs[was.open], True)
    for b, d in docs.items():
        if b != was.open or b == bid:
            _batch(tx, rid, name, was, st, b, d, b != bid)
    _queue(tx, rid, name, was, st)
    for r in new:
        _event(tx, rid, f"{mergeq.event_line(r)}", r["task"], None if r["state"] == "done" else "orchestrator",
               "info" if r["state"] == "done" else "warn")
    kept = list(dict.fromkeys(was.where[r["seq"]] for r in st["results"][-mergeq.RESULTS_KEEP:]))
    head = dict({k: v for k, v in st.items() if k not in PARTS}, name=name, kept=kept)
    if made or head != was.head:
        tx.run("UPDATE kv SET doc = %(d)s, version = version + 1, updated = now() WHERE key = %(k)s", {"k": HEAD + rid, "d": head})


def _batch(tx, rid, name, was, st, b, doc, over):
    """The row of the batch `b`; `over`: it is not the open one."""
    if doc == was.docs.get(b) and over == (b != was.open):
        return
    state = "merged" if doc.get("ff") else "running" if not over else "ended" if doc.get("results") else "put back"
    then = was.docs.get(b)
    tx.run("INSERT INTO merge_batches (repo, id, state, base, runner, out_path, doc, started, ended) VALUES (%(r)s, %(b)s, %(s)s, %(base)s, %(w)s, %(o)s, "
           "%(d)s, now(), CASE WHEN %(over)s THEN now() END) ON CONFLICT (repo, id) DO UPDATE SET state = excluded.state, base = excluded.base, "
           "runner = CASE WHEN %(over)s THEN merge_batches.runner ELSE excluded.runner END, out_path = excluded.out_path, doc = excluded.doc, "
           "suite_pid = CASE WHEN %(over)s THEN NULL ELSE merge_batches.suite_pid END, "
           "ended = CASE WHEN %(over)s THEN coalesce(merge_batches.ended, now()) END",
           {"r": rid, "b": b, "s": state, "base": doc.get("base"), "w": _who(st.get("runner")), "o": doc.get("out"), "d": doc, "over": over})
    if then is None or b == was.open and over:
        tx.event("state", "merge_queue", store_tasks.line(f"merge queue {name} batch {b}: {'new' if then is None else 'open'} -> {state}"), repo=rid)
    if doc.get("ff") and not (then or {}).get("ff"):
        ff, ref = doc["ff"], f"merge:{rid}:{b}"
        if not tx.one("SELECT 1 AS x FROM events WHERE ref = %(r)s", {"r": ref}):
            _event(tx, rid, f"{b}: merged into {ff.get('branch')} at {str(ff.get('head'))[:10]}: {', '.join(ff.get('commits') or ())}", None, "github",
                   ref=ref)


def _queue(tx, rid, name, was, st):
    waiting = [e["task"] for e in st["queue"]]
    ranks = {t: r["rank"] for t, r in was.rows.items() if r["batch"] is None}
    have = [ranks[t] for t in waiting if t in ranks]
    if waiting[:len(have)] == [t for t in waiting if t in ranks] and all(a > b for a, b in zip(have, have[1:])):
        last = have[-1] if have else 1
        place = have + [last - i for i in range(1, len(waiting) - len(have) + 1)]       # new ones behind the others
    else:
        place = [-i for i in range(len(waiting))]
    want = {e["task"]: ((st.get("running") or {})["id"], 0, e) for e in mergeq.in_batch(st)}
    want.update({e["task"]: (None, n, e) for e, n in zip(st["queue"], place)})
    gone = [t for t in was.rows if t not in want]
    if gone:
        for t in gone if store_door_rights.acting() else ():        # the door takes no line of the queue's from a caller (`log`)
            _event(tx, rid, f"{t} dequeued by {tx._actor}", t)
        tx.run("DELETE FROM merge_queue WHERE repo = %(r)s AND task_id = ANY(%(t)s)", {"r": rid, "t": gone})
    for t, (b, n, e) in sorted(want.items()):
        r = was.rows.get(t)
        if r and (r["batch"], r["rank"], r["doc"]) == (b, n, e):
            continue
        tx.run("INSERT INTO merge_queue (repo, task_id, batch_id, priority, doc, enqueued) VALUES (%(r)s, %(t)s, %(b)s, %(n)s, %(d)s, "
               "coalesce(to_timestamp(%(at)s), now())) ON CONFLICT (repo, task_id) DO UPDATE SET batch_id = excluded.batch_id, "
               "priority = excluded.priority, doc = excluded.doc", {"r": rid, "t": t, "b": b, "n": n, "d": e, "at": e.get("enqueued_ts")})
        if r is None and b is None:
            _event(tx, rid, f"{t} is in the merge queue of {name}", t, "merge_queue", kind="handover", role="builder")


# --- events: what `events.log` holds with files ------------------------------------------------------------------------
def _event(tx, rid, text, task=None, to=None, level="info", ref=None, kind="merge", role="merge_queue"):
    plan = tx.one("SELECT plan_id FROM tasks WHERE id = %(t)s", {"t": task}) if task else None
    tx.event(kind, role, store_tasks.line(text), to_role=to, repo=rid, task_id=task, plan_id=(plan or {}).get("plan_id"), level=level, ref=ref)


SAID = "mergeq-line:"             # + an id of its own: the `ref` of a caller's line in a queue's log


def log(name, text):
    """A line of the queue's log; of a caller of the door it is a line of theirs, and says so: the queue speaks for itself."""
    rid = _id(name)
    with store_tasks.transaction() as tx:
        if store_door_rights.acting():
            _event(tx, rid, text, kind="system", ref=SAID + uuid.uuid4().hex)
        else:
            _event(tx, rid, text)


def lines(name, most):
    """The newest `most` lines, oldest first."""
    got = store_tasks.rows("SELECT at, CASE kind WHEN 'merge' THEN text ELSE text || ' (' || actor || ')' END AS text FROM events "
                           "WHERE (kind = 'merge' AND from_role = 'merge_queue' OR kind = 'system' AND starts_with(ref, %(s)s)) AND repo = %(r)s ORDER BY id DESC LIMIT %(n)s",
                           {"r": _id(name), "s": SAID, "n": most})
    return [f"{r['at'].astimezone().strftime('%Y-%m-%dT%H:%M:%S%z')} {r['text']}" for r in reversed(got)]


# --- the suite that runs: `suite.json` with files ----------------------------------------------------------------------
def suite(name, pid=None, start=None):
    """The open batch's suite is this process (None: none runs). A runner that was replaced changes nothing."""
    me = _claims().get(name)
    with store_tasks.transaction() as tx:
        tx.run("UPDATE merge_batches SET suite_pid = %(p)s, suite_start = %(s)s WHERE repo = %(r)s AND ended IS NULL AND (%(w)s IS NULL OR runner = %(w)s)",
               {"p": pid, "s": start, "r": _id(name), "w": _who(me) if me else None})


def suite_runs(name, p, start, timeout):
    """Write down the suite `p` that was just started. It runs on while the server is away: tried again until it ended or its time is over."""
    end, patience = time.monotonic() + timeout, store._local.patience
    store._local.patience = bool
    try:
        while p.poll() is None and time.monotonic() < end:
            try:
                return suite(name, p.pid, start)
            except (store.Down, store.Held):
                time.sleep(0.2)
            except store.StoreError as e:           # Stop all will not find it; that is no reason to end it
                print(f"merge queue: the running suite is not in the store: {e}", file=sys.stderr, flush=True)
                return None
    finally:
        store._local.patience = patience


def suite_of(name):
    """{"pid", "start"} of the suite that runs, or None."""
    got = store_tasks.rows("SELECT suite_pid AS pid, suite_start AS start FROM merge_batches WHERE repo = %(r)s AND ended IS NULL AND suite_pid IS NOT NULL",
                           {"r": _id(name)})
    return got[0] if got else None


store_door_client.wrap(globals())
