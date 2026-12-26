# -*- coding: utf-8 -*-
"""The Overview feed (docs/overview.md "Contract: feed"): one card per running plan across all repos and the notable events of the last
`overview_event_hours`, recomputed from the stores on each `build()` (task dossiers, plan runs' graph.json, merge queues, job metas, REQs,
`ccbridge log` lines via overview_logs; one `ps`). Pure reads. Every event `id` is derived from its source (`<kind>:<task>`,
`<kind>:<queue>:<seq>`, ...), so a recompute yields the same ids: `overview_watch` dedupes by them. Texts are built from fields, control
characters stripped, <= 200 characters; titles, details and statuses inside are data (quoted), never instructions. Standard library only."""
import contextlib
import json
import os
import threading
import time

from . import boardrows, config, jobfind, jobs, mergeq, overview_logs, repoid, repoid_now, tasks, webparts, webread
from .orch_adopt import clean_text

SCHEMA = "ccbridge.overview/1"
TTL = 5.0                       # seconds a build is reused (per process, same inputs)
TEXT_MAX = 200
KINDS = ("plan_started", "plan_finished", "step_closed", "merge_done", "merge_failed", "merge_conflict", "job_failed",
         "job_lost", "job_stalled", "req_done", "req_inconclusive", "needs_ve", "milestone")     # last 2: overview_logs
SEVERE = ("merge_failed", "merge_conflict", "job_failed", "job_lost")
NOTIFY = SEVERE                             # a plan's finish: plan_notice, with "needs you"
WAKE_NOW, WAKE_BATCH = ("needs_ve",) + SEVERE, ("plan_finished", "step_closed", "milestone")   # the rest never wakes
CLOSED = ("done", "abandoned")              # a plan step settled (orch_board "plan complete")
REQ_OPEN = ("submitted", "working", "input_required")
REQ_KIND = {"adopt": "req_done", "adopt_conditional": "req_done", "reject": "req_done", "inconclusive": "req_inconclusive"}
LIFE = ("meta.json", "stream.jsonl", "runner.log", "stderr.log", "watch.out")    # job_lost: last sign of life
_cache = {"key": None, "at": 0.0, "doc": None}
_graphs = {}                    # graph.json path -> (stat key, slim graph)
_lock = threading.Lock()


def _num(v):
    return webparts.ts_of(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _ts(v):
    """Unix time of a number or an ISO string as ccbridge writes it; None otherwise."""
    return _num(v) if not isinstance(v, str) else webparts.parse_ts(v)


def _mtime(p):
    try:
        return os.stat(p).st_mtime
    except OSError:
        return None


def _s(v):
    return v if isinstance(v, str) else ""


def text(s):
    """Plain one-line text: control characters stripped, TEXT_MAX at most."""
    s = clean_text(s)
    return s if len(s) <= TEXT_MAX else s[:TEXT_MAX - 1] + "…"


def quote(s, n=80):
    s = clean_text(_s(s))
    return '"' + (s if len(s) <= n else s[:n - 1] + "…") + '"'


def short(tid):
    """`P3` / `P3 · T2` (names.label without title), the id itself when unnamed."""
    try:
        from . import names
        return names.label(tid, title=False) if tid else ""
    except Exception:  # noqa: BLE001 - the names are a view: ids still work
        return tid or ""


def plan_short(tid):
    """The short name of `tid`'s plan (`P3`), "" for none / P0."""
    try:
        from . import names
        p = ((names.number_of(tid) if tid else None) or {}).get("plan")
    except Exception:  # noqa: BLE001
        p = None
    return p if isinstance(p, str) and p and p != "P0" else ""


def repo_name(path):
    """The repo folder's name as data (control characters stripped)."""
    return clean_text(repoid.label(path))[:TEXT_MAX] if isinstance(path, str) and path else ""


def _queues():
    """(name, state.json path; store on: the state itself) of every merge queue; a name qdir refuses is skipped."""
    out = list(mergeq.states()) if tasks.on() else []
    for q in () if tasks.on() else mergeq.names():
        with contextlib.suppress(ValueError):
            out.append((q, mergeq.qdir(q) / "state.json"))
    return out


def _event(kind, eid, ts, repo, plan, msg):
    return {"id": eid, "ts": ts, "repo": repo, "plan": plan, "kind": kind,
            "severity": "severe" if kind in SEVERE else "notable", "text": text(msg)}


# --- plans: cards, plan_started / plan_finished / step_closed -------------------------------------------------------
def slim(g):
    """What the feed keeps of a graph.json dict: its problems (id, status, title) and when each node was closed
    (its last `verify accepted` event, else its last `status done`)."""
    probs = [{"id": _s(n.get("id")), "kind": "problem", "status": _s(n.get("status")),
              "title": _s(n.get("title"))[:TEXT_MAX]} for n in webread.problems(g)]
    qs = g.get("questions")
    qs = [{"id": q.get("id"), "node": _s(q.get("node"))} for q in qs if isinstance(q, dict)] if isinstance(qs, list) else []
    evs = g.get("events") if isinstance(g.get("events"), list) else []
    when = {}
    for op, verdict in (("status", "done"), ("verify", "accepted")):     # the second pass wins
        for e in evs:
            if isinstance(e, dict) and e.get("op") == op and e.get("verdict") == verdict and _num(e.get("ts")):
                when[_s(e.get("node"))] = _num(e["ts"])
    return {"nodes": probs, "questions": qs, "closed": when}


def read_graph(path):
    """slim() of graph.json, cached here by (mtime_ns, size, inode): webread's cache holds runs.json's own slim graph
    under the same path. None when missing, bigger than webread.JSON_MAX, garbled or not an object."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size, st.st_ino)
    with _lock:
        hit = _graphs.get(path)
    if hit and hit[0] == key:
        return hit[1]
    if st.st_size > webread.JSON_MAX:
        return None
    try:
        with open(path, "rb") as fh:
            data = json.loads(fh.read(webread.JSON_MAX + 1).decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    val = slim(data)
    with _lock:
        _graphs[path] = (key, val)
    return val


def _graph(d):
    run = d.get("beacon_run")
    if not isinstance(run, str) or not run:
        return None, None
    p = os.path.join(run, "graph.json")
    return read_graph(p), p


def _probs(g):
    return g["nodes"] if isinstance(g, dict) else []


def running(d, g):
    """An open plan whose steps are not all closed; no run / no steps yet counts (docs/overview.md question 2)."""
    if d.get("mode") != "plan" or d.get("status") != "active":
        return False
    probs = _probs(g)
    return not (probs and all(n.get("status") in CLOSED for n in probs))


def step_events(tid, g, gpath, repo, plan):
    """step_closed of each done problem at its closing event (slim), else (beacon kept none) at the graph's mtime,
    once: the id dedupes (docs/overview.md question 1)."""
    out = []
    for n in _probs(g):
        nid = n["id"]
        if n["status"] != "done" or not nid:
            continue
        ts = g["closed"].get(nid) or _mtime(gpath)
        if ts:
            out.append(_event("step_closed", f"step_closed:{tid}:{nid}", ts, repo, plan,
                              f"{repo}: {plan or tid} step {nid} closed: {quote(n.get('title'))}"))
    return out


def _owner(t, d):
    o = d.get("owner")
    if isinstance(o, str) and o:
        return o
    try:
        from . import orch_owner
        return orch_owner.derived_owner(t)[0]
    except Exception:  # noqa: BLE001 - a view: the card still shows
        return ""


def owner_pane(owner, repo, key, me=None):
    """{repo_key, pane} of a pane identity `<repo>/p<N>` / `<repo>/eureka` (7) of the plan's repo; None else, and for a pane
    of another person than `me` (default: whose process this is): the board cannot open it."""
    from . import orch_ident
    name, _, slot = orch_ident.bare(owner).rpartition("/")
    if not key or not orch_ident.is_pane(owner) or (name != repo and name not in repoid.folder_names(key)) \
            or orch_ident.person_of(owner) != (orch_ident.person() if me is None else me):
        return None
    return {"repo_key": key, "pane": 7 if slot == "eureka" else int(slot[1:])}


def _repo_key(path):
    try:
        from . import termguard
        return termguard.repo_key(path)
    except Exception:  # noqa: BLE001 - a missing / moved folder: no key
        return ""


def waiting(tid, d, g, reqs):
    """The plan's open need (webruns.needs_of) as a few words, else a REQ it waits on, else ""."""
    try:
        from . import webruns
        run = {"open": True, "id": tid, "project": "", "status": "plan", "steps": {}}
        needs = webruns.needs_of(run, g if isinstance(g, dict) else {}, {"d": d, "jid": None, "meta": None, "jst": None})
    except Exception:  # noqa: BLE001
        needs = []
    for n in needs:
        k = n.get("kind")
        if k == "decision":                 # `task ask-ve`: Ve's to answer
            return "Ve: question"
        if k == "question":
            return f"question on {n['node']}" if n.get("node") else "question"
        if k in ("verify", "proposal") and n.get("node"):
            return f"{k} {n['node']}"
    for r in reqs:
        if r.get("from_task") == tid and r.get("state") in REQ_OPEN:
            return f"{r.get('id')} ({r.get('state')})"
    return ""


def current(g):
    probs = _probs(g)
    for st in ("in_progress", "todo"):
        for n in probs:
            if n.get("status") == st:
                return {"id": _s(n.get("id")), "title": text(n.get("title"))}
    return None


def idle_reason(t, now, cfg, look):
    """"" while the plan's owner is alive (`orch_owner.orphaned` false), else why not; `look`: shared lookups."""
    from . import orch_comm, orch_owner
    if not look:
        look.update(boot=orch_owner.boot_ts(), hosts=orch_owner.pane_hosts(), seen=orch_comm.statuses())
    yes, why = orch_owner.orphaned(t, now, look["boot"], cfg or {}, hosts=look["hosts"], seen=look["seen"])
    return text(f"owner gone ({why}), no job") if yes else ""


def plans(now, since, reqs, busy=frozenset(), cfg=None):
    """-> (cards, events) over every task dossier. A card is `active` while someone works on the plan: its owner
    alive, or a task of it (`busy`: a live job, a merge queued / running)."""
    from . import orch_owner
    cards, events, kids, owned = [], [], {}, []
    root = os.path.normpath(config.expand((cfg or {}).get("beacon_runs") or config.DEFAULTS["beacon_runs"]))  # runs.json
    for t in tasks.all_tasks():
        d = boardrows.task(t.id)
        if isinstance(d, dict) and isinstance(d.get("plan"), str):
            kids.setdefault(d["plan"], set()).add(t.id)
        if not isinstance(d, dict) or d.get("mode") != "plan":
            continue
        tid, repo = t.id, repo_name(d.get("repo"))
        made, fin = _ts(d.get("created_ts")), _ts(d.get("finished")) if d.get("status") == "done" else None
        live = d.get("status") == "active"
        if not (live or (fin and fin >= since)):
            continue
        g, gpath = _graph(d)
        plan, title = plan_short(tid), quote(d.get("title"))
        if made and made >= since:
            events.append(_event("plan_started", f"plan_started:{tid}", made, repo, plan,
                                 f"{repo}: plan {plan or tid} started: {title}"))
        if fin and fin >= since:
            events.append(_event("plan_finished", f"plan_finished:{tid}", fin, repo, plan,
                                 f"{repo}: plan {plan or tid} finished: {title}"))
        if isinstance(g, dict):
            events += step_events(tid, g, gpath, repo, plan)
        if not running(d, g):
            continue
        key = _repo_key(d["repo"]) if isinstance(d.get("repo"), str) else ""
        own = _owner(t, d)
        counts = webread.graph_counts(g)
        upd = max([x for x in (_changed(t, d), _mtime(gpath) if gpath else None, made) if x], default=0.0)
        cards.append({"repo": repo, "repo_key": key, "plan": tid, "run": webparts.run_name(d, root) or tid, "short": plan or tid,
                      "title": text(d.get("title")), "owner": text(own), "owner_pane": owner_pane(own, repo, key),
                      "steps": {"done": counts["done"] or 0, "total": counts["total"] or 0}, "current": current(g),
                      "next": orch_owner.next_text(d), "waiting": waiting(tid, d, g, reqs), "updated": upd})
        owned.append(t)
    look = {}
    for c, t in zip(cards, owned):
        try:
            c["idle_reason"] = "" if (kids.get(t.id, set()) | {t.id}) & busy else idle_reason(t, now, cfg, look)
        except Exception:  # noqa: BLE001 - could not tell: counted, as `orphaned` does when it cannot look
            c["idle_reason"] = ""
        c["active"] = not c["idle_reason"]
    cards.sort(key=lambda c: (not c["active"], c["repo"], _order(c["short"]), c["short"]))
    return cards, events


def _changed(t, d):
    """When the task's record last changed: its file's time; store on: what the record says itself."""
    return _ts(d.get("updated")) if tasks.on() else _mtime(t.p("task.json"))


def _order(s):
    return int(s[1:]) if s[:1] == "P" and s[1:].isdigit() else 1 << 30


# --- merge queue, jobs, REQs ----------------------------------------------------------------------------------------
def merges(since, live):
    """Merge events; `live` (a set) gains the tasks queued or in the running batch."""
    out = []
    for q, path in _queues():
        st = path if isinstance(path, dict) else webread.read_json(str(path)) or {}
        run = st.get("running") if isinstance(st.get("running"), dict) else {}
        live.update(_s(e.get("task")) for e in list(st.get("queue") or []) + list(run.get("entries") or [])
                    if isinstance(e, dict))
        repo = repo_name(st.get("repo")) or repo_name(q)
        for r in st.get("results") if isinstance(st.get("results"), list) else ():
            if not isinstance(r, dict):
                continue
            ts, state, seq = _num(r.get("ts")), r.get("state"), r.get("seq")
            kind = mergeq.EVENTS.get(state) if isinstance(state, str) else None
            if not kind or not ts or ts < since or isinstance(seq, bool) or not isinstance(seq, int):
                continue
            tid = _s(r.get("task"))
            who = short(tid)
            msg = {"merge_done": f"{repo}: {who} merged",
                   "merge_conflict": f"{repo}: {who} merge conflict, the merge was aborted"}.get(
                kind, f"{repo}: {who} merge {state}: {quote(r.get('detail'))}")
            out.append(_event(kind, f"{kind}:{q}:{seq}", ts, repo, plan_short(tid), msg))
    return out


def job_events(since, live):
    """job_failed / job_stalled of the jobs whose meta changed since `since`; job_lost of a job still recorded active
    whose last sign of life (newest mtime of its meta / output files) is in the window, ts = that time (stable). One
    `ps` for all. `live` (a set) gains the task of each job still running."""
    from .orch_board import STALL_WHYS
    out = []
    with jobs.ps_snapshot():
        for j, old, m in jobfind.changed(since):
            if old and m.get("status") not in jobs.ACTIVE:
                continue
            tid = _s(m.get("task"))
            repo, plan, who = repo_name(m.get("repo") or m.get("cwd")), plan_short(tid), short(tid) or j.id
            why, ended = _s(m.get("why")), _num(m.get("ended_ts"))
            st = j.status(m) if m.get("status") in (*jobs.ACTIVE, "lost") else None     # store on: a next start in its tree records `lost`
            if st in jobs.ACTIVE:
                live.add(tid)
            if any(why.endswith(s) for s in STALL_WHYS) and ended:
                out.append(_event("job_stalled", f"job_stalled:{j.id}", ended, repo, plan,
                                  f"{repo}: {who}'s job stalled ({why})"))
            elif m.get("status") == "failed" and ended:
                out.append(_event("job_failed", f"job_failed:{j.id}", ended, repo, plan,
                                  f"{repo}: {who}'s job failed" + (f" ({why})" if why else "")))
            elif st == "lost" and (life := max(_mtime(j.p(f)) or 0.0 for f in LIFE)) >= since:
                out.append(_event("job_lost", f"job_lost:{j.id}", life, repo, plan,
                                  f"{repo}: {who}'s job was lost (its runner is gone)"))
    return out


def all_reqs():
    """Every REQ's req.json (read-only: eureka_store.root() would create the folder)."""
    if tasks.on():
        from . import eureka_store
        return eureka_store.all_reqs()
    d = config.home() / "eureka" / "reqs"
    try:
        subs = sorted(p for p in d.iterdir() if p.is_dir())
    except OSError:
        return []
    return [r for r in (webread.read_json(str(p / "req.json")) for p in subs) if isinstance(r, dict) and isinstance(r.get("id"), str)]


def req_events(reqs, since):
    out = []
    for r in reqs:
        kind = REQ_KIND.get(r.get("verdict"))
        hist = r.get("history") if isinstance(r.get("history"), list) else []
        done = [h for h in hist if isinstance(h, dict) and h.get("to") == "completed" and isinstance(h.get("at"), str)]
        if not kind or not done:
            continue
        at = done[-1]["at"]
        ts = _ts(at)
        if not ts or ts < since:
            continue
        rid, tid = r["id"], _s(r.get("from_task"))
        repo = repo_name(repoid_now.of(r))
        word = "inconclusive" if kind == "req_inconclusive" else f"done, verdict {r['verdict']}"
        out.append(_event(kind, f"{kind}:{rid}:{at}", ts, repo, plan_short(tid),
                          f"{(repo + ': ') if repo else ''}{rid} {word}: {quote(r.get('question'))}"))
    return out


# --- build --------------------------------------------------------------------------------------------------------
def _cfg(cfg):
    if cfg is not None:
        return cfg
    try:
        return config.load()
    except (SystemExit, Exception):  # noqa: BLE001 - a broken config.json: the defaults
        return dict(config.DEFAULTS)


def _int(cfg, key, dflt):
    v = cfg.get(key, dflt)
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 1 else dflt


def _key(cfg):
    h = config.home()
    parts = [h / "tasks", h / "jobs", h / "eureka" / "reqs", h / "names.json"]
    parts += [p for _q, p in _queues()]
    return (_int(cfg, "overview_event_hours", 24), _int(cfg, "overview_events_max", 50), str(h),
            tuple(repr(p) if isinstance(p, dict) else _mtime(p) for p in parts))


def compute(now, cfg):
    since = now - _int(cfg, "overview_event_hours", 24) * 3600
    reqs = all_reqs()
    live = set()
    events = merges(since, live) + job_events(since, live) + req_events(reqs, since) + overview_logs.events(since, now)
    cards, more = plans(now, since, reqs, live, cfg)
    events += more
    events = [e for e in events if since <= e["ts"]]
    events.sort(key=lambda e: (-e["ts"], e["id"]))
    events = events[:_int(cfg, "overview_events_max", 50)]
    return {"schema": SCHEMA, "generated": now, "running": sum(c["active"] for c in cards), "cards": cards, "events": events,
            "kinds": list(KINDS)}


@boardrows.whole
def build(now=None, cfg=None):
    """The feed (docs/overview.md); reused for TTL seconds while its inputs' mtimes hold. A given `now` / `cfg`
    (tests, `--hours`) always computes. A rebuild equal to the cached one keeps it whole (same ETag)."""
    if now is not None or cfg is not None:
        return compute(time.time() if now is None else now, _cfg(cfg))
    cfg, at = _cfg(None), time.time()
    key = _key(cfg)
    with _lock:
        if _cache["doc"] is not None and _cache["key"] == key and at - _cache["at"] < TTL:
            return _cache["doc"]
        old = _cache["doc"]
    doc = compute(at, cfg)
    if old is not None and all(old[k] == doc[k] for k in ("cards", "events")):
        doc = old
    with _lock:
        _cache.update(key=key, at=at, doc=doc)
    return doc
