# -*- coding: utf-8 -*-
"""What the Map page shows: who handed what to whom in a time range, how long it took and what it cost.

`map_counts(since, until, root=None, plan=None)` reads today's files only and returns the shape a database fills later
(`docs/design/STORE.md`, "Events: who talks to whom"):

    {"since", "until", "plan",
     "links":  [{"id", "from", "to", "kind", "measure" ("wait": somebody stood still, "work": somebody worked, None),
                 "count", "seconds" (sum), "median", "longest", "tokens", "usd", "usd_each", "open", "partial"}],
     "roles":  {role: the same fields where they apply, and its own (`ROLES`)},
     "models": {family: {"count", "seconds", "tokens", "usd", "partial"}},   the workers' runs by their main model
     "builder": the same per model, the builder's runs alone,
     "total":  {"count", "running", "tokens", "usd", "partial"},             every run, also those outside the map
     "slowest": the id of the link of measure "wait" with the largest median (then longest), or None}

Every row but `total` also has `used`: somebody worked there in the range (True / False; None: cannot be known). `count` alone
does not say it: a run that began before the range works in it, a merge queue with only red results was used. The roles
`postgresql` and `langfuse` count nothing: their `used` is the setting as it is now (`store` on, `traces_otlp_url` set), in any
range. The address itself never leaves this module.
Times are unix seconds. **None = cannot be known from the files; 0 = looked, and there was none.** `partial`: at least one
part of a sum is unknown (a stopped run without a price, an unreadable ledger), so tokens / usd / count are "at least".
Roles add up; links do not: the value of a hand-over is the value of the work behind it (`finding`: of the reviews).

Sources: jobs/*/meta.json + result.json (a run: started and ended in the range count apart: a hand-over at its start,
time and tokens at its end); tasks/*/task.json (a review has `review_of`, Eureka's test tasks `req`); a run's graph.json
(results, checks); its sessions/*.jsonl (when a question was asked, which model, lab calls) with the task's decisions.md
(when it was answered); reviews/<id>/findings.json; mergeq/*/events.log and state.json; eureka/reqs; logs (needs-ve).
A local model's tokens stay out of the roles' sums (they are not the plan's): `models["local"]`.
`body(query)` is GET /api/map.json: web/map.json (the map itself) and the counts in one document. Standard library only."""
import json
import os
import re
import statistics
import threading
import time
import urllib.parse
from pathlib import Path

from . import boardrows, config, mergeq, tasks, webcache
from .mapread import dicts, entries, family, kept, num, obj, session, stamp, string, sums, text

DAY = 86400.0
FIELDS = ("count", "seconds", "median", "longest", "tokens", "usd", "usd_each", "open")
LINKS = (                                        # id, from, to, kind (STORE.md's words), measure
    ("message", "ve", "orchestrator", "question", None), ("notice", "orchestrator", "ve", "needs-ve", None),
    ("ask", "orchestrator", "eureka", "question", None), ("reply", "eureka", "orchestrator", "answer", "work"),
    ("route", "orchestrator", "decider", "handover", None), ("choice", "decider", "builder", "handover", None),
    ("task", "orchestrator", "builder", "handover", "work"), ("question", "builder", "orchestrator", "question", "wait"),
    ("result", "builder", "gate", "proposal", "wait"), ("back", "gate", "builder", "rejected", None),
    ("review", "orchestrator", "reviewer", "handover", "work"), ("finding", "reviewer", "orchestrator", "finding", None),
    ("judged", "reviewer", "gate", "proposal", "wait"), ("ready", "reviewer", "merge_queue", "handover", "wait"),
    ("merge", "merge_queue", "github", "merge", "work"), ("red", "merge_queue", "builder", "rejected", None),
    ("labcall", "builder", "mast", "handover", None), ("labrun", "mast", "lab", "handover", None))
ROLES = {                                        # role -> its own fields beside FIELDS
    "ve": (), "orchestrator": ("handovers",), "eureka": (), "decider": (), "builder": ("tasks",),
    "reviewer": ("findings",), "gate": ("passed", "failed"), "merge_queue": ("red",), "github": ("queued", "direct"),
    "mast": (), "lab": (), "ccbridge": (), "postgresql": (), "langfuse": ()}
MODELS = ("local", "haiku", "sonnet", "opus", "fable", "other")
TOTAL = ("count", "running", "tokens", "usd")
NAMES = frozenset([f"link.{x[0]}.{f}" for x in LINKS for f in FIELDS]
                  + [f"role.{r}.{f}" for r, own in ROLES.items() for f in FIELDS + own]
                  + [f"{a}.{m}.{f}" for a in ("model", "builder") for m in MODELS for f in FIELDS] + [f"total.{f}" for f in TOTAL])
RESULTS_KEEP = 40                                # mergeq keeps this many results per repository
SESSION = re.compile(r"(\d{8}-\d{6})-")
ANSWER = re.compile(r"^## (\S+) · answer #(\d+)", re.M)
BATCH = re.compile(r"^(\S+) (b\d+): (.*)$")
MADE, SETTLED, AGAIN = 20000, 600.0, 60.0      # s after its end a job's session files are looked at once in AGAIN s: nobody writes them any more
_lock, _made = threading.Lock(), {}              # `_made`: (jobs folder, job) -> what `_run` worked out, from what


# --- sums that know what they do not know -----------------------------------------------------------------------------
def _times(xs):
    xs = [x for x in xs if x is not None]
    return {"seconds": sum(xs), "median": statistics.median(xs), "longest": max(xs)} if xs else {}


def _row(count, times=(), runs=None, **more):
    """One link's or role's fields. `runs`: the ended runs behind it (tokens and usd: at least, when one has none; None when
    somebody worked and no run has ended, a run tells its price at its end)."""
    out = dict.fromkeys(FIELDS)
    out.update(count=count, partial=False, **_times(times))
    if runs is not None:
        toks, usds = ([r[k] for r in runs if r[k] is not None] for k in ("tokens", "usd"))
        idle = not (runs or count or more.get("used"))
        out.update(tokens=sum(toks) if toks or idle else None, usd=sum(usds) if usds or idle else None,
                   usd_each=sum(usds) / len(usds) if usds else None,
                   partial=len(usds) < len(runs) or len(toks) < len(runs))
    out["partial"] = bool(more.pop("partial", False) or out["partial"])
    used = more.pop("used", False)               # what the numbers do not show; None: it cannot be known
    out.update(more)
    seen = bool(used or times or runs or any(out[k] for k in out if k not in ("partial", "open")))
    out["used"] = True if seen else None if used is None or count is None else False
    return out


class _Facts:
    def __init__(self, since, until, root=None, plan=None):
        self.since, self.until, self.plan = float(since), float(until), plan
        self.root = Path(config.expand(str(root or config.load().get("beacon_runs"))))
        self.tasks = {}
        for tid in boardrows.task_ids():
            if (d := boardrows.task(tid)) is not None:
                self.tasks[tid] = d
        self.ours = {t for t, d in self.tasks.items() if not plan or d.get("plan") == plan}
        ids, self.jobs = boardrows.job_ids(), str(config.jobs_dir())
        self.meta, self.result = boardrows.meta_reader(ids, self.jobs), boardrows.result_reader(ids, self.jobs)
        self.runs = [r for r in map(self._run, ids) if r]
        self.mine = [r for r in self.runs if r["task"] in self.ours or not plan]
        self.of = {}                             # task id -> its runs; (task id,) -> those of its reviews
        for r in self.runs:
            self.of.setdefault(r["task"], []).append(r)
            if of := string((self.tasks.get(r["task"]) or {}).get("review_of")):
                self.of.setdefault((of,), []).append(r)
        self.decided = self.tested = False       # the orchestrator gave an answer or a verdict; a merge run began
        self.merges, self.batches, self.red = self._queue()

    def within(self, t):
        return t is not None and self.since <= t < self.until

    def role(self, tid):
        d = self.tasks.get(tid)
        return "ccbridge" if d is None else "reviewer" if d.get("review_of") else "eureka" if d.get("req") else "builder"

    # --- jobs
    def _run(self, jid):
        """One job, worked out again only when its record, its result, its role or one of its session files changed: those are looked at each time,
        for a job that ended long ago once in `AGAIN` s."""
        m, res, was, at = self.meta(jid), self.result(jid), _made.get((self.jobs, jid)), time.monotonic()
        if was and was[0] is m and was[1] is res and at - was[5] < AGAIN and was[4]["end"] and time.time() - was[4]["end"] > SETTLED and was[2] == self.role(was[4]["task"]):
            return was[4]
        if m is None or num(m.get("started_ts")) is None:
            return None
        r = {"id": jid, "task": string(m.get("task")) or None, "start": num(m["started_ts"]), "end": num(m.get("ended_ts")),
             "alive": m.get("status") in ("starting", "running"), "tokens": None, "usd": None, "models": {}}
        r["role"] = self.role(r["task"])
        r["seen"] = [s for s in map(session, self._files(r, m, f"{self.jobs}/{jid}")) if s]
        key = [(id(s), s["key"]) for s in r["seen"]]
        same = was and was[0] is m and was[1] is res and was[2] == r["role"] and was[3] == key
        if len(_made) > MADE:
            _made.clear()
        r = was[4] if same else sums(r, m, res or {})
        _made[self.jobs, jid] = m, res, r["role"], key, r, at
        return r

    def _files(self, r, m, d):
        if m.get("kind") != "beacon":
            return [d + "/stream.jsonl"]
        folder = f"{self.root}/{os.path.basename(string(m.get('beacon_run')) or '-')}/sessions"
        out, until = [], (r["end"] or time.time()) + 5
        for n in webcache.listing(folder):
            hit = SESSION.match(n)
            try:
                at = time.mktime(time.strptime(hit.group(1), "%Y%m%d-%H%M%S")) if hit else None
            except (ValueError, OverflowError):
                at = None
            if at is not None and r["start"] - 5 <= at <= until:
                out.append(f"{folder}/{n}")
        return out

    def started(self, role):
        return [r for r in self.mine if r["role"] == role and self.within(r["start"])]

    def ended(self, role=None):
        return [r for r in self.mine if (role is None or r["role"] == role) and self.within(r["end"])]

    def busy(self, r):
        """The run worked in the range, whenever it began or ends."""
        end = r["end"] if r["end"] is not None else self.until if r["alive"] else r["start"]
        return r["start"] < self.until and end >= self.since

    def work(self, role, used=False, **more):
        rs = self.ended(role)
        return _row(len(self.started(role)), [r["end"] - r["start"] for r in rs], rs,
                    used=used or any(r["role"] == role and self.busy(r) for r in self.mine), **more)

    # --- ledgers
    def checks(self):
        """-> {role: {"n", "waits", "passed", "failed", "partial"}}: results offered, how long their check took.
        A verdict often comes after the task's last run: every ledger written since the range began is read."""
        out = {r: {"n": 0, "waits": [], "passed": 0, "failed": 0, "partial": False} for r in ("builder", "reviewer", "eureka")}
        for tid in self.ours:
            d, open_ = self.tasks[tid], {}
            run = os.path.basename(string(d.get("beacon_run")) or "")
            if not run:
                continue
            path = self.root / run / "graph.json"
            try:
                fresh = path.stat().st_mtime >= self.since - 5
            except OSError:                                # gone: unknown only for a task that ran in the range
                fresh = False
            if not fresh and not any(map(self.busy, self.of.get(tid, ()))):
                continue
            o, g = out[self.role(tid)], kept(path, lambda raw: dicts(obj(raw).get("events")))
            if g is None:
                o["partial"] = True
                continue
            for e in g:
                at, op, node = num(e.get("ts")), e.get("op"), e.get("node")
                if at is None:
                    continue
                if op == "propose_done":
                    open_[node] = at
                    o["n"] += self.within(at)
                elif op == "verify":
                    said = open_.pop(node, None)
                    if self.within(at) and e.get("verdict") in ("accepted", "rejected"):
                        o["passed" if e["verdict"] == "accepted" else "failed"] += 1
                        o["waits"].append(None if said is None else at - said)
                        self.decided = self.decided or e.get("actor") == "orchestrator"
        return out

    def questions(self):
        """-> {role: [(asked, seconds to its answer or None: still open)]}: the first answer counts."""
        out = {}
        for tid in self.ours:
            asks = {}
            for r in self.of.get(tid, ()):
                for s in r["seen"]:
                    asks.update(s["asks"])
            if not asks:
                continue
            said = {}
            for at, n in ANSWER.findall(self._book(tid)):
                if stamp(at) is not None:
                    said.setdefault(int(n), stamp(at))
            self.decided = self.decided or any(self.within(at) for at in said.values())
            out.setdefault(self.role(tid), []).extend(
                (at, max(0.0, said[n] - at) if n in said else None) for n, at in asks.items() if self.within(at))
        return out

    # --- reviews, the merge queue, Eureka, Ve
    def findings(self):
        n, partial = 0, False
        for tid in {r["task"] for r in self.ended("reviewer")}:
            p = config.tasks_dir() / os.path.basename(string(self.tasks[tid]["review_of"])) / "reviews" / tid / "findings.json"
            got = kept(p, lambda raw: len(dicts(json.loads(raw.decode("utf-8")))))
            n, partial = n + (got or 0), partial or got is None
        return n, partial

    @staticmethod
    def _book(tid):
        if not tasks.on():
            return kept(config.tasks_dir() / tid / "decisions.md", text, "")
        got = boardrows.log(tid)
        return got[1]() if got else ""

    @staticmethod
    def _logs():
        """[(queue, its log, its state)]."""
        if tasks.on():
            from . import store_board
            logs = store_board.queue_events()
            return [(n, logs.get(n, ""), st) for n, st in mergeq.states()]
        base = config.home() / "mergeq"
        return [(n, kept(base / n / "events.log", text, ""), kept(base / n / "state.json", obj) or {}) for n in entries(base)]

    def _queue(self):
        """-> ({task: (merged at, the start of the run that tested it or None: merged without the queue)},
        [(end, seconds)] of the runs that merged, red results or None: the queue forgot some)."""
        merges, batches, red = {}, [], 0
        for name, log, state in self._logs():
            start = {}
            for line in log.splitlines():
                hit = BATCH.match(line)
                at = stamp(hit.group(1)) if hit else None
                if at is None:
                    continue
                bid, what = hit.group(2), hit.group(3)
                if what.startswith("started: "):
                    start[bid] = at
                    self.tested = self.tested or self.within(at) and any(
                        t.strip() in self.ours for t in what[len("started: "):].split(","))
                elif what.endswith("back to the queue's front"):
                    start.pop(bid, None)
                elif " finished: merge queue: merged" in what:
                    tid = what.split(" ", 1)[0]
                    merges[tid] = (at, start.get(bid, at))
                    if tid in self.ours and (at, bid) not in [b[:2] for b in batches]:
                        batches.append((at, bid, at - start[bid] if bid in start else None))
            last = dicts(state.get("results"))
            if red is not None:
                red += sum(1 for r in last if r.get("state") in ("failed", "conflict") and r.get("task") in self.ours
                           and self.within(num(r.get("ts"))))
                if len(last) >= RESULTS_KEEP and (num(last[0].get("ts")) or self.until) > self.since:
                    red = None
        for tid, d in self.tasks.items():
            landed = d.get("merged") or (d.get("commit") and not d.get("worktree"))      # no worktree: committed on the branch
            if tid not in merges and landed and d.get("status") == "done" and stamp(d.get("finished")):
                merges[tid] = (stamp(d["finished"]), None)
        keep = {t: v for t, v in merges.items() if t in self.ours and self.role(t) != "reviewer" and self.within(v[0])}
        return keep, [b for b in batches if self.within(b[0])], red

    def ready_waits(self):
        """How long finished work stood: from the end of its last run (its own or a review's) to its merge run."""
        out = []
        for tid, (at, start) in self.merges.items():
            go = at if start is None else start
            ends = [r["end"] for k in (tid, (tid,)) for r in self.of.get(k, ()) if r["end"] and r["end"] <= go + 5]
            out.append(max(0.0, go - max(ends)) if ends else None)
        return out

    def reqs(self):
        """-> (questions given to Eureka, [seconds to each answer])."""
        n, waits = 0, []
        for _name, d in boardrows.eureka("reqs"):
            if self.plan and d.get("plan") != self.plan:
                continue
            made = stamp(d.get("created"))
            n += self.within(made)
            for h in dicts(d.get("history")):
                if h.get("to") == "completed" and self.within(stamp(h.get("at"))):
                    waits.append(None if made is None else stamp(h["at"]) - made)
        return n, waits

    def notices(self):
        """Lines of kind needs-ve in the logs of the range's days; a log ccbridge already pruned: None."""
        base, keep = config.home() / "logs", num(config.load().get("log_keep_days"))
        if keep and self.since < time.time() - keep * DAY:
            return None
        files = [] if tasks.on() else [base / r / n for r in entries(base) for n in entries(base / r) if n.endswith(".jsonl")]
        said = [(e["at"], e["actor"]) for e in boardrows.said(self.since)] if tasks.on() else [x[:2] for p in files for x in kept(p, _needs, ())]
        return sum(1 for at, by in said if self.within(at) and (not self.plan or by.split("/")[0] in self.ours))

    # --- the document
    def doc(self):
        c, q, (found, lost), (reqs, answers) = self.checks(), self.questions(), self.findings(), self.reqs()
        b, r, every = c["builder"], c["reviewer"], [x for v in q.values() for x in v]
        mine, waits, ready = q.get("builder", []), [x[1] for x in every], self.ready_waits()
        build, review = self.work("builder"), self.work("reviewer")
        cfg = config.load()
        lab = sum(s["lab"] for x in self.mine if self.within(x["start"]) for s in x["seen"])
        took, red = [x[2] for x in self.batches], self.red
        queued = sum(1 for v in self.merges.values() if v[1] is not None)
        began, offered = build["count"] + review["count"], any(x["n"] for x in c.values())
        checked = [w for x in c.values() for w in x["waits"]]
        unread, unknown, n = any(x["partial"] for x in c.values()), _row(None), len(self.merges)
        links = {
            "message": unknown, "route": unknown, "choice": unknown, "notice": _row(self.notices()),
            "ask": _row(reqs), "reply": _row(len(answers), answers), "task": build, "review": review,
            "question": _row(len(mine), [x[1] for x in mine], open=sum(x[1] is None for x in mine)),
            "result": _row(b["n"], b["waits"], partial=b["partial"]), "back": _row(b["failed"], partial=b["partial"]),
            "judged": _row(r["n"], r["waits"], partial=r["partial"]),
            "finding": _row(found, partial=lost or review["partial"], tokens=review["tokens"], usd=review["usd"],
                            usd_each=review["usd"] / found if found and review["usd"] is not None else None),
            "ready": _row(n, ready), "merge": _row(queued, took), "red": _row(red),
            "labcall": _row(lab), "labrun": _row(None if lab else 0)}
        eureka = self.work("eureka", used=bool(reqs or answers), partial=bool(reqs or answers))    # Eureka's own pane is not counted
        eureka.update(count=reqs)
        roles = {
            "ve": unknown, "decider": unknown, "eureka": eureka,
            "postgresql": dict(unknown, used=cfg["store"] == "on"), "langfuse": dict(unknown, used=bool(cfg["traces_otlp_url"])),
            "mast": _row(lab, used=any(s["lab"] for x in self.mine if self.busy(x) for s in x["seen"])),
            "lab": _row(None if lab else 0),
            "orchestrator": _row(len(every) - waits.count(None), waits, open=waits.count(None),
                                 handovers=began, used=self.decided or bool(reqs or n)),
            "builder": dict(build, tasks=len({x["task"] for x in self.started("builder")})),
            "reviewer": dict(review, findings=found),
            "gate": _row(sum(x["passed"] + x["failed"] for x in c.values()), checked, partial=unread,
                         used=offered or (None if unread else False),
                         passed=sum(x["passed"] for x in c.values()), failed=sum(x["failed"] for x in c.values())),
            "merge_queue": _row(len(took), took, red=red, used=self.tested or (None if red is None else False)),
            "github": _row(n, queued=queued, direct=n - queued),
            "ccbridge": self.work("ccbridge")}
        out, slow = [], None
        for lid, a, z, kind, measure in LINKS:
            x = dict({"id": lid, "from": a, "to": z, "kind": kind, "measure": measure}, **links[lid])
            out.append(x)
            if measure == "wait" and x["median"] and (
                    slow is None or (x["median"], x["longest"]) > (slow["median"], slow["longest"])):
                slow = x
        ended = _row(0, (), self.ended(), used=any(map(self.busy, self.mine)))
        return {"since": self.since, "until": self.until, "plan": self.plan, "links": out, "roles": roles,
                "models": self.models(), "builder": self.models("builder"), "slowest": slow and slow["id"],
                "total": {"count": sum(self.within(x["start"]) for x in self.mine), "running": sum(x["alive"] for x in self.mine),
                          "tokens": ended["tokens"], "usd": ended["usd"], "partial": ended["partial"]}}

    def models(self, role=None):
        out, ended = {}, self.ended(role)
        for f in MODELS:
            rs = [x for x in ended if x["model"] == f]
            parts = [x["models"][f] for x in ended if f in x["models"]]
            busy = any(x["model"] == f and role in (None, x["role"]) and self.busy(x) for x in self.mine)
            out[f] = _row(sum(1 for x in self.mine if x["model"] == f and self.within(x["start"])
                              and role in (None, x["role"])),
                          [x["end"] - x["start"] for x in rs], parts, used=busy)
        return out


def _needs(raw):
    out = []
    for line in raw.splitlines():
        try:
            d = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("kind") == "needs-ve":
            out.append((stamp(d.get("at")), string(d.get("by")), string(d.get("about"))))
    return tuple(out)


def map_counts(since, until, root=None, plan=None):
    with _lock, boardrows.page(True):            # one reader at a time: they share the caches
        return _Facts(since, until, root, plan).doc()


# --- GET /api/map.json?range=today|7d|plan&plan=ID ----------------------------------------------------------------------
def plans():
    """[{"id", "title"}], newest first: what "one plan" offers."""
    out = []
    for tid in reversed(boardrows.task_ids()):
        d = boardrows.task(tid)
        if d and d.get("mode") == "plan":
            out.append({"id": tid, "title": string(d.get("title")) or tid, "since": num(d.get("created_ts")) or 0.0})
    return out


def body(query, web=None, root=None, now=None):
    """-> (status, bytes): {"range", "plan", "plans", "map" (web/map.json), "counts"}."""
    q = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
    now, name = time.time() if now is None else now, q.get("range") or "today"
    until, plan, known = (now // 60 + 1) * 60, None, plans()
    if name == "today":
        since = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    elif name == "7d":
        since = until - 7 * DAY
    elif name == "plan":
        plan = next((p for p in known if p["id"] == q.get("plan")), known[0] if known and not q.get("plan") else None)
        if plan is None:
            return 404, b'{"error": "no such plan"}'
        since = plan["since"]
    else:
        return 400, b'{"error": "range is today, 7d or plan"}'
    path = Path(web or Path(__file__).resolve().parent / "web") / "map.json"
    doc = kept(path, obj)
    if doc is None:
        return 500, b'{"error": "web/map.json is missing or broken"}'
    out = {"range": name, "plan": plan and plan["id"], "plans": [{"id": p["id"], "title": p["title"]} for p in known],
           "map": doc, "counts": map_counts(since, until, root, plan and plan["id"])}
    return 200, json.dumps(out, ensure_ascii=False).encode("utf-8")
