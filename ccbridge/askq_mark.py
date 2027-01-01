# -*- coding: utf-8 -*-
"""What follows from the queue of questions (`askq`), and `task ask-ve`, which is an entry of it (docs/ARCHITECTURE.md "Questions during a run").

- **The mark** `needs_ve` of a task: {"question", "since": of the oldest that Ve has not answered, "asks": [{"id", "question", "since"}] all of
  these, "ids": every question naming the task that is open or whose answer is not taken, "person": whose queue, "answered": true when only
  answers not taken are left}. While it is there the task's automatic steps stand still. A question without a task marks none.
- **It is derived**, never edited: `renew(task)` after each change of the queue, `settle` in each round of `tick` and `watch` (for the hook, which
  imports nothing of ccbridge, and for a store that was away). A mark from before the queue becomes an entry first.
- **A plan that came from another person** brings its questions along, with their options, what is parked and an answer not taken: `_bring`
  from the copies in the store (all that name the plan), `_adopt` from the task's mark (what has no copy yet). A question is known again by
  when it was asked and its text (`_twin`), and a copy only moves it on (`RANK`): nothing is asked twice, also when the plan comes back.
- **Store on**: the files stay the source. `_mirror` copies each entry to the table `kv` (`<person>/askq/Q12`), and each open question that names a
  task has one row `needs-ve` in `events` (`store_plans.ask`, whose ref begins with a digest of `<person>/Q12/<task>`): once, however often it is copied.
Lock order: `mark.lock`, then `queue.lock`; then the task's own."""
import contextlib
import os
import sys

from . import askq, askq_file, config, orch_ident, orch_owner, orch_person, store, store_freeze, tasks, watch_round
from .askq_file import ANSWERED, OPEN
from .orch_base import OrchestratorError

WAITS = (OPEN, ANSWERED)
CLEARED = "cleared with `ccbridge task ask-ve --clear`"
DONE = "closed with `ccbridge log --done`"
RANK = {OPEN: 0, ANSWERED: 1, askq_file.TAKEN: 2, askq_file.WITHDRAWN: 2}
FATE = ("state", "choice", "words", "answered_at", "answered_by", "channel", "taken_at", "why")      # what an answer or its end writes
_copied = {}                           # {home: (name, mtime, size) of the entries when they were last compared with the table; "said": the last trouble}


def _line(text):
    return " ".join(str(text or "").split())


def mark(found):
    """`needs_ve` of a task whose waiting questions are `found` (the oldest first), None without one."""
    if not found:
        return None
    asks = [{"id": e["id"], "question": _line(e["text"]), "since": e["asked_at"]} for e in found if e["state"] == OPEN]
    top = asks[0] if asks else {"question": _line(found[0]["text"]), "since": found[0]["asked_at"]}
    return {"question": top["question"], "since": top["since"], "asks": asks, "ids": [e["id"] for e in found],
            "person": orch_ident.person(), **({} if asks else {"answered": True})}


def _naming(tid):
    return [e for e in askq.every() if e.get("task") == tid and e["state"] in WAITS]


def _foreign(ve):
    """Is this mark not from this person's queue?"""
    return isinstance(ve, dict) and bool(_line(ve.get("question"))) and not (isinstance(ve.get("ids"), list) and ve.get("person") == orch_ident.person())


@contextlib.contextmanager
def _alone():
    home = askq._home()
    with store_freeze.write(askq_file.root(home)), askq_file.locked(home, name="mark.lock"), watch_round.fresh():
        yield home


def _store(home, t, text, **more):
    """An entry for task or plan `t` without a look at who asks. `more`: its `options` and further fields. -> (entry, is it new).
    ValueError for a question that cannot be kept."""
    d, me = t.data, orch_ident.identity()
    asker = me if orch_ident.is_pane(me) or orch_ident.is_app(me) else orch_owner.effective_owner(t) or me
    plan = t.id if d.get("mode") == "plan" else orch_owner.plan_id_of(d) or ""
    options = more.pop("options", None)
    q = dict(askq_file.clean({"question": text, "options": options}), **more)
    with askq_file.locked(home):
        got, made = askq_file.store(home, [q], repo=d.get("repo") or d.get("workdir") or "", pane=int(asker[-1]) if orch_ident.is_pane(asker) else None,
                                    plan=plan, task=t.id, asked_by=asker, parks="")
        return askq.name_task(home, got[0], t.id), bool(made)


def _twin(e, c):
    """Are the entry `e` and the copy `c` one question, whatever their ids?"""
    return (e.get("asked_at") == c.get("asked_at") and _line(e.get("text")) == _line(c.get("text"))
            and (not e.get("task") or not c.get("task") or e["task"] == c["task"]))


def _carry(home, c):
    """Another person's entry `c` into this queue, under a number of its own; one that is here already only moves on."""
    with askq_file.locked(home):
        e = next((x for x in askq_file.entries(home) if _twin(x, c)), None)
        if e is None:
            if c.get("state") not in WAITS:
                return
            q = askq_file.clean({"question": c["text"], "header": c.get("header"), "options": c.get("options"), "multiSelect": c.get("multi")})
            keep = {k: c[k] for k in ("asked_at", "asked_ts", "parks", "rounds", *FATE) if k in c}
            got, made = askq_file.store(home, [dict(q, **keep)], repo=c.get("repo") or "", plan=c.get("plan") or "", task=c.get("task") or "",
                                        asked_by=c.get("asked_by") or "")
            if made:
                return
            e = dict(got[0], asked_at=c["asked_at"], task=got[0].get("task") or c.get("task") or "")      # asked here too: one from now on
        new = dict(e, **{k: c[k] for k in FATE if k in c}) if RANK.get(c.get("state"), 0) > RANK.get(e["state"], 0) else e
        askq_file.write(askq_file.path_of(home, e["id"]), new)


def _bring():
    """Store on: the questions of the plans that were given to this person, from the copies of whoever had them."""
    me = orch_ident.person()
    plans = [t.id for t in tasks.all_tasks() if t.data.get("mode") == "plan" and t.data.get("given") and t.status() not in tasks.FINAL
             and orch_person.of(t) == me]
    if not plans:
        return
    from . import store_kv
    here, copies = askq.every(), store_kv.questions(plans, but=me)

    def rank(c):
        return RANK.get(c.get("state"), 0)
    for c in copies:
        if any(rank(d) > rank(c) and _twin(d, c) for d in copies):     # left behind by one who had the plan earlier: it went on elsewhere
            continue
        e = next((x for x in here if _twin(x, c)), None)
        if rank(c) > RANK[e["state"]] if e else c.get("state") in WAITS:
            with _alone() as home:
                _carry(home, c)


def _adopt(home, t, had):
    """The questions of the mark `had`, which is not from this person's queue, become entries. `OrchestratorError` while an answer is not
    here yet: the mark stays, for a question that has its answer is not asked again."""
    whose, asks = had.get("person"), had.get("asks")
    ids = had.get("ids") if isinstance(had.get("ids"), list) and isinstance(whose, str) else None
    asks = [a for a in asks if isinstance(a, dict) and _line(a.get("question"))] if ids is not None and isinstance(asks, list) else []
    if ids is None:                                                # from before the queue
        ids, asks = [None], [had]
    late, said = [], {a.get("id"): a for a in asks}
    for q in ids:
        c = _copy(home, t.id, whose, q) if q else None
        if c:
            _carry(home, c)
        elif q in said:
            since, text = said[q].get("since"), _line(said[q]["question"])[:askq_file.TEXT_MAX]
            if not any(_twin(e, {"asked_at": since, "text": text, "task": t.id}) for e in askq.every()):
                _store(home, t, text, **({"asked_at": since} if isinstance(since, str) else {}))
        else:
            late.append(str(q))
    if late:
        raise OrchestratorError(f"task {t.id} waits: Ve's answer to {', '.join(late)} of {whose} is not here yet; it comes with a "
                                f"`ccbridge tick` of {whose}")


def _copy(home, tid, whose, q):
    """The entry `q` of the person `whose` that a mark of `tid` names: the store's copy; store off, the file, if it is that one. Else None."""
    if tasks.on():
        from . import store_kv
        return store_kv.read(f"{whose}/askq/{q}")
    e = askq_file.read(askq_file.path_of(home, q))
    return e if e and e.get("task") == tid else None


def renew(tid):
    """The mark, the rows and the copies of task or plan `tid` as the queue says now. May raise."""
    t = tasks.Task(config.tasks_dir() / tid)
    with _alone() as home:
        had = t.data.get("needs_ve")
        final = t.status() in tasks.FINAL
        if _foreign(had) and not final:
            _adopt(home, t, had)
        found = _naming(tid)
        want = mark(found)
        with tasks.together():                                     # store on: the mark, its rows and the copies are one write
            if had != want and t.data and (had is not None or not final):
                t.update(lambda d: d.pop("needs_ve", None) if want is None else d.update(needs_ve=want))
            if tasks.on():
                if t.data and not final:
                    from . import store_plans
                    store_plans.ask(t, {f"{orch_ident.person()}/{a['id']}/{tid}": a["question"] for a in (want or {}).get("asks", ())})
                _mirror(home, [e["id"] for e in found])


def _mirror(home, ids):
    """Under `mark.lock`: the entries `ids`, as their files are now, into the table."""
    from . import store_kv
    for q in ids:
        e = askq_file.read(askq_file.path_of(home, q))
        if e is not None:
            store_kv.change(store_kv.mine(f"askq/{q}"), lambda _old, e=e: e)


def after(*found):
    """The queue changed: `found` are the entries before and after. The change stands; what cannot follow now does so in the next round."""
    try:
        for tid in sorted({e["task"] for e in found if e.get("task")}):
            renew(tid)
        if tasks.on():
            with _alone() as home:
                _mirror(home, sorted({e["id"] for e in found}))
    except Exception as e:  # noqa: BLE001 - the store is away, a freeze: `settle` does it
        print(f"ccbridge: the task's mark and the store follow at the next `ccbridge tick`: {type(e).__name__}: {e}", file=sys.stderr)


def _copy_all():
    """Store on: every entry the table lacks or has otherwise. No question to the server while no file changed."""
    home = str(config.home())
    root = askq_file.root(home)
    sig = []
    for q in askq_file.ids(home):
        with contextlib.suppress(FileNotFoundError):
            st = os.stat(askq_file.path_of(home, q))
            sig.append((q, st.st_mtime_ns, st.st_size))
    if not sig or _copied.get(root) == sig:
        return
    from . import store_kv
    have = store_kv.under(store_kv.mine("askq/"))
    old = [e["id"] for e in askq.every() if have.get(store_kv.mine("askq/" + e["id"])) != store_kv.clean(e)]
    if old:
        with _alone() as at:
            _mirror(at, old)
    _copied[root] = sig


def settle():
    """One round's look: marks and copies that do not say what the queue says are renewed. Only a store that is away is raised."""
    try:
        late = []
        if tasks.on():
            _bring()
        by = {}
        for e in askq.every():
            if e.get("task") and e["state"] in WAITS:
                by.setdefault(e["task"], []).append(e)
        for t in tasks.all_tasks():
            had, want = t.data.get("needs_ve"), mark(by.get(t.id))
            if had != want and t.status() not in tasks.FINAL and orch_person.of(t) == orch_ident.person():
                try:
                    renew(t.id)
                except OrchestratorError as e:                     # this one waits; the others go on
                    late.append(str(e))
        if tasks.on():
            _copy_all()
        if late:
            raise OrchestratorError("; ".join(late))
    except store.Down:
        raise
    except Exception as e:  # noqa: BLE001 - the round goes on; the next one tries again
        why = f"ccbridge: the queue of questions for Ve: {type(e).__name__}: {e}"
        if _copied.get("said") != why:                             # once: a watch comes here every few seconds
            _copied["said"] = why
            print(why, file=sys.stderr)


# --- `task ask-ve`, `log --done` --------------------------------------------------------------------------------------
def ask(t, question=None, clear=False, **more):
    """`Task.ask_ve`: put a question about `t` into the queue, beside those that wait, or withdraw the open ones. Never an answer.
    `more`: the entry's `options`, `parks`, `rounds`; while a question of that many review rounds waits, it is kept instead of a
    new one, whatever the new one says. ValueError for a bad call. -> lines."""
    q = _line(question)
    if clear == bool(q):
        raise ValueError("give a question or --clear, not both" if clear else "give a question, or --clear")
    if clear:
        return _clear(t)
    if t.status() in tasks.FINAL:
        raise ValueError(f"task {t.id} is {t.status()}: nothing waits for Ve's decision")
    rounds = more.get("rounds")
    if rounds:
        renew(t.id)                                                # another person's question comes along first
    with _alone() as home:
        e, new = next((x for x in _naming(t.id) if rounds and x.get("rounds") == rounds), None), False
        if e is None:
            e, new = _store(home, t, q, **more)
    renew(t.id)
    q = _line(e["text"])
    if new:
        t.log_decision("ask-ve", t.id, f"Ve decides: {q}", f"a stop condition: only Ve decides ({e['id']})")
    others = [x["id"] for x in _naming(t.id) if x["id"] != e["id"]]
    return [f"task {t.id} waits for Ve: {q} ({e['id']}" + ("" if new else f", {e['state']}: it was in the queue already") + ")"
            + (f"; it also waits for {', '.join(others)}" if others else "")]


def _withdraw(found, why):
    """-> those of `found` that were still open and are withdrawn now."""
    out = []
    for e in found:
        with contextlib.suppress(OrchestratorError):               # answered meanwhile: an answer is never withdrawn
            out.append(askq.close(e["id"], why))
    return out


def _clear(t):
    was = t.data.get("needs_ve")
    renew(t.id)                                                    # a mark from before the queue is an entry now
    found = _naming(t.id)
    gone = [_line(e["text"]) for e in _withdraw([e for e in found if e["state"] == OPEN], CLEARED)]
    if not gone and not found and isinstance(was, dict):           # an old mark of a finished task
        gone = [_line(was.get("question"))]
    left = [e["id"] for e in _naming(t.id)]
    out = [f"{q} has an answer already, and stays until it is read: `ccbridge ask take {q}`" for q in left]
    if not gone:
        return out or [f"task {t.id}: nothing waited for Ve"]
    t.log_decision("ask-ve", t.id, f"cleared: {'; '.join(gone)}", "withdrawn by hand, no answer of Ve")
    return [f"task {t.id}: Ve's decision cleared ({'; '.join(gone)})", *out]


def line_done(ref, tid, text):
    """`log --done` of the row `ref` ("ask:...") of task or plan `tid`: its question is withdrawn, and the row closed with it.
    The row's text is a cut one."""
    renew(tid)
    found = [e for e in _naming(tid) if e["state"] == OPEN]
    from .store_plans import same_ask
    from .store_tasks import line
    _withdraw([e for e in found if same_ask(ref, f"{orch_ident.person()}/{e['id']}/{tid}")] or [e for e in found if line(_line(e["text"])) == text], DONE)
    renew(tid)
