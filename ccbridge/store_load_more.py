# -*- coding: utf-8 -*-
"""The loaders of `store_load` for everything but repositories, tasks and jobs: logs, messages, readers' places, names, Eureka, the merge queue, the
emergency brake, single documents (docs/design/STORE.md 1.3-1.5, 4). Each `fn(l, path)` adds rows and returns how many of them are the file's.

- **Nothing opens**: a `needs-ve` line or a question of the old logs arrives closed. Open are only the question an unfinished task or REQ waits with now.
- A JSONL line that is not of the known form is kept as it is, in the book `unreadable`; a `progress` line is counted and makes no row.
- A reader's place in the messages is (`IMPORT`, the id of the event of the last message it has read), known once the events have their ids."""
import contextlib
import json
import os
import re

from . import eureka_ids, mergeq, orch_ident, store, store_eureka, store_kv, store_merge, store_messages, store_plans, store_tasks
from .store_load import ACTOR, MESSAGES_AT, ODD_FORM, WHO, Bad, lines, number, parse, role_of, when

IMPORT = "import"               # `cursors.last_tx` until the rows are written: the import's own transaction
EVENTS = {"handover", "question", "answer", "proposal", "accepted", "rejected", "finding", "merge", "created", "state", "decision", "problem", "milestone",
          "needs-ve", "system"}
OPENS = ("needs-ve", "question", "proposal")
NOTREC = "stopall-notrec.json"
SUITE, NOT_OURS = "mergeq/*/suite.json: the suite is over", "pause and Stop all of another machine left out"


# --- logs --------------------------------------------------------------------------------------------------------------
def log(l, p):
    key, n = p.split("/")[1], 0
    for i, ln in lines(l.text(p)):
        d = _line(ln)
        at = d and when(d.get("at"))
        kind = d and (d.get("kind") or "system")
        if kind == "progress" and at:
            l.progress[p] = l.progress.get(p, 0) + 1
            continue
        if not at or not isinstance(kind, str) or kind not in EVENTS or not isinstance(d.get("msg"), str) or d.get("level", "info") not in ("info", "warn", "error"):
            n += l.note(p, i, ln)
            continue
        by = d["by"] if isinstance(d.get("by"), str) and d["by"] else "unknown"
        shut = {"closed_at": at, "closed_by": ACTOR} if kind in OPENS else {}
        role, trust = _speaker(d.get("source"), by)
        n += l.event(l.ref(p, i), kind, role, d["msg"][:500], at, actor=by, trust=trust, level=d.get("level", "info"), repo=key,
                     to_role="ve" if kind == "needs-ve" else None, person=None if kind == "needs-ve" and d.get("about") else WHO,
                     **shut, **l.about(d.get("about")))
    l.allow("progress lines", l.progress.get(p, 0))
    return n


def _line(ln):
    """The object in a line, None when it is none that a row can hold."""
    try:
        d = parse(ln)
    except (ValueError, RecursionError):
        return None
    return d if isinstance(d, dict) else None


def _speaker(source, by):
    if source == "mergeq":
        return "merge_queue", "ccbridge"
    if by == "ccbridge" or source == "ccbridge":
        return "ccbridge", "ccbridge"
    if by.startswith("job ") or by == "worker" or "/" in by and by.startswith("t"):
        return "builder", "worker"
    return "eureka" if by == "pane 7" or role_of(by) == "eureka" else "orchestrator", "orchestrator"


# --- messages ----------------------------------------------------------------------------------------------------------
def messages(l, p):
    """Oldest file first: `_sorted` gives the order of `l.messages`."""
    n = pos = 0
    raw = l.text(p)
    for i, ln in enumerate(raw.split("\n"), 1):
        pos += len(ln.encode("utf-8")) + 1
        if not ln.strip():
            continue
        n += 1
        m = _line(ln)
        at = m and when(m.get("ts"))
        ok = at and all(isinstance(m.get(k), str) for k in ("id", "from", "text")) and isinstance(m.get("to"), list) and all(
            isinstance(x, str) for x in m["to"]) and all(m.get(k) is None or isinstance(m[k], str) for k in ("re", "kind"))
        if not ok or m["id"] in {x[1] for x in l.messages}:
            l.note(p, i, ln)
            continue
        l.messages.append((p, m["id"], pos))
        l.lines_of.setdefault(p, []).append([m["id"], i])
        turn = m["ve_relay"].get("turn") if isinstance(m.get("ve_relay"), dict) else None
        if not isinstance(turn, str) or any(r["relay_turn"] == turn for r in l.rows["messages"]):
            turn = None                             # one relay per turn: the first has it
        own, person = m.get("kind") == "system", orch_ident.person_of(m["from"])
        l.add("messages", id=m["id"], at=at, sender=role_of(m["from"]), recipients=[role_of(x) for x in m["to"]], reply_to=m.get("re"), kind=m.get("kind"),
              urgent=m.get("urgent") is True, relay_turn=turn, doc=m, person=person)
        l.event(store_messages.REF + m["id"], "system", "ccbridge" if own else "orchestrator", store_tasks.line(f"message to {', '.join(m['to'])}: {m['text']}"),
                at, trust="ccbridge" if own else "orchestrator", reply_to=store_messages.REF + m["re"] if m.get("re") else None, person=person)
    return n


def reads(l, p):
    """{identity: {"ino", "off"}} -> the last message read. A file that is gone: that reader goes on at the start of messages.jsonl, as with files."""
    order = sorted(l.by.get("messages", ()), key=in_time)
    for me, mark in l.json(p).items():
        if not (isinstance(mark, dict) and mark.get("ino")):
            continue                                # never read anything: all are unread
        at = next((i for i, f in enumerate(order) if l.files[f].ino == mark["ino"]), None)
        off = number(mark.get("off")) or 0 if at is not None else 0
        if at is None:
            at = sum(f != "orch/messages.jsonl" for f in order)
        last = [mid for f, mid, end in l.messages if order.index(f) < at or order.index(f) == at and end <= off + 1]
        if last:
            l.cursor(store_kv.of(me, f"inbox/{me}"), {"seen": []}, l.at(p), IMPORT, store_messages.REF + last[-1])
    return l.keep(p, l.json(p))


def in_time(p):
    """messages-<day>.jsonl, then -1, -2, ... -10, then messages.jsonl: as `orch_files.files`."""
    day, _, n = p[len("orch/messages-"):-len(".jsonl")].partition("-")
    return p == "orch/messages.jsonl", day, int(n) if n.isdigit() else 0, p


# --- places and documents ----------------------------------------------------------------------------------------------
CURSORS = {"overview/notified.json": "overview-notified", "overview/watch.json": "overview-watch", "plan-notices.json": "plan-notices"}
DOCS = {"orch/status.json": "orch.status", "orch/headsup.json": "orch.headsup", "pause-models.json": "pause.models", NOTREC: "stopall.notrec",
        "stray_ack.json": "stray_ack"}


def cursor(l, p):
    name = CURSORS.get(p) or "watch/" + p[len("watch/"):-len(".json")]
    return l.cursor(f"{WHO}/{name}", l.json(p), l.at(p))


def cards(l, p):
    d = l.json(p)
    if set(d) - {"v", "conv"} or d.get("v", 1) != 1:
        raise Bad(ODD_FORM)
    for conv, e in d["conv"].items():
        l.cursor(f"{WHO}/rules/{conv}", e, when(e.get("at")) or l.at(p))
    return len(d["conv"])


def quiet_notrec(d):
    """What a launchd job runs may name arguments: a row keeps only its label (an old home of a Mac may hold this file)."""
    return dict(d, items=[dict(x, what=f"launchd job {x.get('label')}") if isinstance(x, dict) else x for x in d.get("items") or []])


def kv(l, p):
    if p.startswith("ab/"):
        return l.kv("ab." + p[len("ab/"):-len(".json")], l.json(p), l.at(p))
    if p in DOCS:
        d = l.json(p)
        if p == NOTREC and quiet_notrec(d) != d:
            d = quiet_notrec(d)
            l.allow("commands of launchd jobs left out")
        return l.kv(DOCS[p], d, l.at(p))
    d = l.json(p, None)                             # Eureka's: a row has other keys, so the file is kept beside it
    fn = {"eureka/sched.json": _waits, "eureka/sched_ended.json": _ended, "eureka/sched_closed.json": _waits, "eureka_billing.json": _billing}.get(p)
    if fn:
        l.kv({"eureka_billing.json": "billing.eureka"}.get(p, p[:-len(".json")].replace("/", ".")), fn(l, d), l.at(p))
    elif p.startswith("eureka/pane_wait/"):
        _wait(l, p, d)
    return l.keep(p, d)


def _pane(l, path, owner, mark):
    return f"{orch_ident.person_of(owner) if owner else WHO}/{l.repos.pane(path)}{mark}"


def _waits(l, d):
    out = {}
    for k, v in d.items():
        path, _, owner = k.rpartition("#")
        out[_pane(l, path, owner, f"#{owner}")] = v
    return out


def _ended(l, d):
    return {_pane(l, x[0], None, f"#{x[1]}"): x[2] for x in d if isinstance(x, list) and len(x) == 3 and isinstance(x[0], str)}


def _billing(l, d):
    out = {}
    for k, v in d.items():
        path, _, pid = k.rpartition("|")
        out[_pane(l, path, _owner(pid), f"|{pid}")] = v
    return out


def _owner(pid):
    try:
        return eureka_ids.owner_of_pid(eureka_ids.norm(pid))
    except ValueError:
        return None


def _wait(l, p, d):
    """A pane that waits for wiring: the row's key and document as `eureka_docs.mark` makes them."""
    import hashlib
    if not (isinstance(d, dict) and isinstance(d.get("repo"), str) and isinstance(d.get("task"), str)):
        return
    pid, owner = d.get("pid", eureka_ids.SHARED), _owner(d.get("pid", eureka_ids.SHARED))
    who, rid = orch_ident.person_of(owner) if owner else WHO, l.repos.pane(d["repo"])
    key = hashlib.sha256(f"{who}/{rid}#{eureka_ids.norm(pid)}".encode("utf-8", "surrogateescape")).hexdigest()[:16]
    l.kv("eureka.pane_wait." + key, {"repo": d["repo"], "id": rid, "task": d["task"], "since": d.get("since"), "person": who, "pid": pid}, l.at(p))


# --- names -------------------------------------------------------------------------------------------------------------
def names(l, p):
    d = l.json(p)
    if set(d) - {"v", "items"} or d.get("v", 1) != 1:
        raise Bad(ODD_FORM)
    for tid, e in d["items"].items():
        last = (e.get("nums") or [{}])[-1]
        l.add("names", item_id=tid, kind=e["kind"], n=number(e.get("n", e.get("r", last.get("n")))), parent=e.get("of") or last.get("plan") or last.get("req"),
              title=e.get("title"), path=e.get("path"), doc=e, created=when(e.get("created") or 0.0))
    if not l.foreign:
        l.add("counters", name="names", next=1)
    return len(d["items"])


def ids(l, p):
    for kind, n in l.json(p).items():
        if kind not in store_eureka.TABLES or type(n) is not int:
            raise Bad(ODD_FORM)
        l.add("counters", name=kind, next=number(n + 1))
    return len(l.json(p))


# --- Eureka ------------------------------------------------------------------------------------------------------------
def document(kind):
    def fn(l, p):
        d, ident, at = l.json(p), p.split("/")[2], l.at(p)
        c, rid = store_eureka._cols(kind, d), l.repos.of(d.get("repo"))
        if store_eureka.KEY in d:
            raise Bad(f"it has a key {store_eureka.KEY}")
        changed = when(d.get("updated")) or at
        row = dict(c, id=ident, created=when(d.get("created")) or changed, updated=changed, doc=d if kind == "req" else dict(d, **{store_eureka.KEY: rid}))
        if kind == "req":
            goals = {g["id"] for g in l.rows["goals"]}
            row.update(repo=rid, owner=role_of(c["owner"]), goal_id=c["goal_id"] if c["goal_id"] in goals else None)
            asked = (d.get("input") or [{}])[-1].get("question")
            if c["state"] == "input_required" and asked and not l.foreign:
                l.event("req-ask:import:" + ident, "question", "eureka", store_tasks.line(f"{ident} {c['title']}: {asked}"), changed, to_role="orchestrator",
                        trust="worker", req_id=ident, repo=rid)
        return l.add(store_eureka.TABLES[kind], **row)
    return fn


def bg(l, p):
    rid, d = p.split("/")[2], l.json(p)
    if not any(r["id"] == rid for r in l.rows["reqs"]):
        raise Bad("its REQ has no req.json")
    for name, rec in d.items():
        l.no_env(rec)                               # a run that goes on later gets the environment of who resumes it
        pid = rec.get("pid")
        l.add("bg_runs", req_id=rid, name=name, state=str(rec.get("state")), host=store.host(), pid=number(pid) if type(pid) is int else None, doc=rec, updated=l.at(p))
    return len(d)


def observations(l, p):
    parts = [x for x in re.split(r"(?<=\n)", l.text(p)) if x]
    for i, ln in enumerate(parts, 1):
        l.note(p, i, ln, p.split("/")[2], store_eureka.BOOK, l.at(p))
    return len(parts)


# --- the merge queue ---------------------------------------------------------------------------------------------------
def _queue_id(l, p, st=None):
    """The id of the repository whose queue lies in this folder (`store_merge._id`)."""
    name = p.split("/")[1]
    had = l.__dict__.setdefault("queues", {})
    if name not in had:
        rid = l.repos.of((st or {}).get("repo")) or next((k for k, r in l.repos.rows.items() if r.get("queue") == name), None)
        if rid is None:
            t = l.repos.table()
            mine = [k for k, r in l.repos.rows.items() if t.called(r) == name and not r.get("gone")]
            rid = mine[0] if len(mine) == 1 else name
        had[name] = name if rid in had.values() else rid
    return had[name]


def queue(l, p):
    st, name, at = l.json(p), p.split("/")[1], l.at(p)
    if st.get("running"):
        raise Bad("a merge batch is open: let the queue run to its end first")
    rid, docs, where = _queue_id(l, p, st), {}, {}
    for r in sorted(st.get("results") or [], key=lambda r: r["seq"]):
        b = str(r.get("batch") or f"r{r['seq']}")
        docs.setdefault(b, {"results": []})["results"].append(r)
        where[r["seq"]] = b
    for b, d in docs.items():
        end = when(d["results"][-1].get("ts")) or at
        l.add("merge_batches", repo=rid, id=b, state="ended", base=None, runner="-", out_path=None, doc=d, started=end, ended=end)
    for i, e in enumerate(st.get("queue") or []):
        if e["task"] not in l.tasks:
            raise Bad("a task in the queue has no task.json")
        l.add("merge_queue", repo=rid, task_id=e["task"], batch_id=None, priority=-i, doc=e, enqueued=when(e.get("enqueued_ts")) or at)
    head = dict({k: v for k, v in st.items() if k not in store_merge.PARTS}, name=name,
                kept=list(dict.fromkeys(where[r["seq"]] for r in (st.get("results") or [])[-mergeq.RESULTS_KEEP:])))
    l.kv(store_merge.HEAD + rid, head, at)
    return 1 + len(docs) + len(st.get("queue") or [])


def queue_log(l, p):
    rid, n = _queue_id(l, p), 0
    for i, ln in lines(l.text(p)):
        at, _, text = ln.partition(" ")
        n += (l.event(l.ref(p, i), "merge", "merge_queue", store_tasks.line(text), when(at), repo=rid) if when(at) and text.strip() else l.note(p, i, ln))
    return n


def suite(l, p):
    """Nothing runs: the file names a process that is gone."""
    l.json(p)
    l.allow(SUITE)
    return 0


# --- the emergency brake -----------------------------------------------------------------------------------------------
def spec(p):
    from . import pause, stopall
    return {"pause.json": pause.SPEC, "stopall.json": stopall.SPEC}[p]


def brake(l, p):
    """The row has the public half; argv, folders and environments stay in a 0600 file of the home, written before the COMMIT."""
    from . import store_brake
    s = spec(p)
    whole = s[1](l.json(p))
    name = store_brake._path(s, "private", WHO).name
    l.private[name] = {"doc": whole}
    return l.kv(f"{WHO}/{s[0]}", dict(store_brake._public(s, whole), private=name, taken=[]), l.at(p))


def kept(l, p):
    """`LIVE` of another machine."""
    if l.files[p].kind == "brake":                  # it names commands and environments
        l.allow(NOT_OURS)
        return 0
    d = l.json(p, None)
    if p == NOTREC and quiet_notrec(d) != d:
        d = quiet_notrec(d)
        l.allow("commands of launchd jobs left out")
    return l.keep(p, d)


# --- what is open now --------------------------------------------------------------------------------------------------
def asked(l, p):
    """A question an unfinished task waits with is open: the row `askq_mark.renew` would have written."""
    tid = p.split("/")[1]
    t = l.tasks[tid]
    q = t["doc"].get("needs_ve")
    if t["ended"] is None and not l.foreign and isinstance(q, dict) and isinstance(q.get("question"), str) and q["question"].strip():
        own = isinstance(q.get("person"), str) and isinstance(q.get("asks"), list)      # a mark of the queue (`askq_mark.mark`): a row for each open question
        for ref, a in [(store_plans.ask_ref(f"{q['person']}/{a['id']}/{tid}", loaded=True), a) for a in q["asks"] if isinstance(a, dict) and {"id", "question"} <= a.keys()] if own else [("ask:import:" + tid, q)]:
            l.event(ref, "needs-ve", "orchestrator", store_tasks.line(a["question"]), when(a.get("since")) or t["updated"], to_role="ve",
                    trust="orchestrator", repo=t["repo"], person=None, **l.about(tid))
    return l.n[p]


def findings(l, impl, review, items):
    """The rows of a review's findings.json, which stays a file; what became of each is in the task's own document."""
    if impl not in l.tasks or review not in l.tasks:
        return
    said = ((l.tasks[impl]["doc"].get("reviews") or {}).get(review) or {}).get("findings") or {}
    for f in items:
        if not isinstance(f, dict) or not isinstance(f.get("id"), str) or any((r["review_id"], r["id"]) == (review, f["id"]) for r in l.rows["findings"]):
            continue
        res = said.get(f["id"]) if isinstance(said, dict) else None
        res = res if isinstance(res, str) else "open"
        state = "problem" if res.startswith("P") else res.partition(":")[0].partition(" (")[0]
        l.add("findings", review_id=review, id=f["id"], task_id=impl, severity=f["severity"] if isinstance(f.get("severity"), str) else None, state=state,
              title=store_tasks.line(f.get("title") or ""), doc=dict(f, result=res))


def load_findings(l, root, p):
    """`findings` of a file that stays one; what is wrong with it is not this import's matter."""
    with contextlib.suppress(OSError, ValueError, RecursionError, TypeError, AttributeError), open(os.path.join(root, p), "rb") as fh:
        d = parse(fh.read().decode("utf-8"))
        items = d.get("findings") if isinstance(d, dict) else d
        if isinstance(items, list):
            _t, impl, _r, review, _f = p.split("/")
            findings(l, impl, review, items)


def messages_in_time(l, p):
    """All of them at the first, in the order of their stamps."""
    if not l.messages and p == l.by["messages"][0]:
        for q in sorted(l.by["messages"], key=in_time):
            l.n[q] = 0
            try:
                l.n[q] = messages(l, q)
            except ValueError as e:
                if q == p:
                    raise
                from .store_load import why
                l.bad.append(f"{q}: {why(e)}")
        if l.lines_of:
            l.kv(l.pre + MESSAGES_AT, l.lines_of, l.at(p))
    return l.n[p]


LOADERS = (("task", asked), ("log", log), ("messages", messages_in_time), ("reads", reads), ("cursor", cursor), ("cards", cards), ("kv", kv), ("names", names),
           ("ids", ids), ("goal", document("goal")), ("req", document("req")), ("idea", document("idea")), ("bg", bg), ("observations", observations),
           ("queue", queue), ("queue_log", queue_log), ("suite", suite), ("brake", brake))
LIVE = ("reads", "cursor", "cards", "kv", "ids", "queue", "brake")          # what another machine was in the middle of: kept, never made ours
