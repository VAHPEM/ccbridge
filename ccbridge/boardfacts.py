# -*- coding: utf-8 -*-
"""What the board's pages say about the work, as four functions the pages read, and Home's one document
(`GET /api/home.json`, `webapi.home_body`). Pure reads of today's files; a database may fill them later: the return
shapes below are the contract. Every time is a unix time in seconds or None; every text is raw (the page sets textContent).

`plans()`          [PLAN], running first: {id, short ("P3"), title, repo (folder name), owner (its identity), owner_name (as the Terminal
                   names that pane: `Facts.who`), state ("running" / "needs_you" / "waiting" / "paused"), now (one line), since, eta (None: no honest estimate), done,
                   total, link, asks (its open questions, `webask`), tasks: [TASK]}: "needs_you" only when nothing else of it can go on
  TASK             {id (None: a step nobody started), ref ("T2" / "S5"), title, state (`STATES`), why, link, started,
                   finished, bars: [[start, end or None (runs), "work" / "review"]] of the last 7 days}, in the plan's order
`needs_you()`      [{id, kind ("decision" / "pane": also one of `termsilent.needs` / `termrefused.needs`), title, why, since, link, action, command (to copy) or None, plan, a "decision" also term_key (`webask.term_key`),
                   ask: a question of the queue, answered in place (`webask`): {id, header, options, multi, parks, broken}, else None}]
                   A call that Claude Code refused in a pane (`termrefused`) also has `refused` (the call) and `dismiss` (the POST's body)
                   With a second Claude account also (`accountlimit.items`), each with `account` (its name) and `repositories`:
                   kind "account_limit": [{name, path, panes, jobs}] that wait on it, `until` (None: `resets` says "reset time not
                   known"), `accounts`: the others [{name, at_limit: True, False, None ("not known")}]; kind "account_broken": [path]
`just_finished()`  [{id, kind ("plan" / "task"), short, title, repo, at, result (one line), link}], newest first, 24 h
`map_counts(since, until)`  how often one role handed work to another, how long it took and what it cost: `mapfacts.map_counts`
                   (the shape: its docstring).
`home()`           these, plus working, merges, repos, slots, tokens and the host's name.

Estimate (`_eta`): only for a running plan, from the median time (created to finished) of the finished tasks of each
task's repository, and only when that repository has at least `ETA_MIN` of them: running tasks end a median after their
start, the others follow in rounds as wide as what runs now. Nothing when a median is missing or a task is overdue.
Everything is derived from the same runs.json body the board polls (`webapi.runs_body`: built once for both).
Standard library only."""
import json
import os
import re
import socket
import statistics
import threading
import time

from . import (accountlimit, approvals, boardrows, brake_people, config, mergeq, names, plan_links, webask, webparts, webpeople, webread,
               webruns)
from .webparts import ts_of

DAY = 86400.0
BARS_FOR = 7 * DAY
ETA_MIN = 3                      # finished tasks of a repository below which nothing is estimated
STATES = ("done", "merging", "merge", "review", "working", "needs_you", "hold", "waiting")
COMMAND = re.compile(r"`([^`\n]{3,400})`")
STEP = re.compile(r"^[PS]\d+(?:\.\d+)?:\s*(?:wave \d+:\s*)?(?=\S)")
_lock = threading.Lock()
_docs = {}                       # (runs root, person) -> (webcache.Encoded, its document): parsed once per body


def _s(v):
    return v if isinstance(v, str) else ""


def board_root(root=None):
    return os.path.normpath(config.expand(str(root or config.load().get("beacon_runs") or config.DEFAULTS["beacon_runs"])))


def _doc(root, person):
    """runs.json as a dict (read-only: shared while its body is the same)."""
    from . import webapi                  # late: it imports this module
    body = webapi.runs_body(root, person)
    with _lock:
        hit = _docs.get((root, person))
        if hit is None or hit[0] is not body:
            hit = _docs[root, person] = (body, body.document())
        return hit[1]


def span(seconds):
    """"51 min", "2 h 10 min", "3 d 4 h"."""
    m = max(0, int(seconds // 60))
    if m < 60:
        return f"{m} min"
    if m < 24 * 60:
        return f"{m // 60} h {m % 60} min" if m % 60 else f"{m // 60} h"
    return f"{m // 1440} d {m % 1440 // 60} h"


def merged_with(d):
    """"merged with <short title>" for a task whose content is in another commit (`task finish --no-commit --in`),
    else None. A queue merge's own "Merge ccbridge task <id>: " says nothing here."""
    m = d.get("merged_in")
    if not isinstance(m, dict) or not m.get("commit"):
        return None
    title = re.sub(r"^Merge ccbridge task \S+: ", "", _s(m.get("title")) or "").strip() or _s(m.get("commit"))[:10]
    return "merged with " + (title if len(title) <= 60 else title[:59].rstrip() + "…")


def short(run):
    """"P1 · T6 review" of a run's ref "P1.T6.R1"; its id while it has no number."""
    return re.sub(r" · R\d+$", " review", _s(run.get("ref")).replace(".", " · ")) or run["id"]


def count(n, one, many=None):
    return f"{n} {one if n == 1 else many or one + 's'}"


def queues(st):
    """Of one merge queue `st`: ({task id of its batch: since}, {waiting task id: its place})."""
    batch, queue = {}, {}
    run = st.get("running") if isinstance(st.get("running"), dict) else {}
    for tid in run.get("tasks") or [e.get("task") for e in run.get("entries") or () if isinstance(e, dict)]:
        if isinstance(tid, str):
            batch[tid] = ts_of(run.get("since_ts"))
    for i, tid in enumerate([e["task"] for e in st.get("queue") or () if isinstance(e, dict) and _s(e.get("task"))]):
        queue.setdefault(tid, i + 1)
    return batch, queue


class Facts:
    """One look at the files for `person` (default: whose process this is): runs.json, the dossiers behind it, the merge queues. `now`: tests."""

    def __init__(self, root=None, now=None, person=None):
        from . import orch_ident
        self.person = orch_ident.person() if person is None else person
        self.root, self.now = board_root(root), time.time() if now is None else now
        self.doc = _doc(self.root, self.person)
        self.runs = {r["id"]: r for r in self.doc["runs"]}
        self.data, self.of_task = {}, {}                          # run id -> task.json; task id -> run
        for r in webparts.records(self.root, webparts.Reals()):
            run = self.runs.get(r["run"]["id"]) if r["run"] else None
            if run is not None:
                self.data[run["id"]] = r["d"]
                self.of_task[r["id"]] = run
        self.reviews = {}                                         # task id -> its review runs
        for rid, d in self.data.items():
            if _s(d.get("review_of")):
                self.reviews.setdefault(d["review_of"], []).append(self.runs[rid])
        boardrows.ready([j for d in self.data.values() for j in d.get("jobs") or () if isinstance(j, str)])
        self.held = brake_people.view(self.person)[0]
        self.batch, self.queue, self.unapproved = {}, {}, set()   # task id -> since / place in its queue; stopped for an approval
        self._queues()
        self._median, self._who = {}, {}
        self.tid = {run["id"]: tid for tid, run in self.of_task.items()}
        self.asks = webask.Asks(self.person)

    def _queues(self):
        for _name, st in mergeq.states():
            batch, queue = queues(st)
            self.batch.update(batch)
            self.unapproved.update(e.get("task") for e in st.get("queue") or () if isinstance(e, dict) and "approval" in e)
            for tid, place in queue.items():
                self.queue.setdefault(tid, place)

    def who(self, owner):
        """An orchestrator's name as the Terminal shows it: the plan(s) it works on, an Eureka by its REQ; its repository
        and pane only while it has none. "" for nobody."""
        if owner not in self._who:
            from . import eureka_names
            try:
                self._who[owner] = (eureka_names.identity_name(owner, self.person) or names.owner_label(owner, me=self.person)) if owner else ""
            except Exception:  # noqa: BLE001 - a broken names store: the identity, never a failed page
                self._who[owner] = owner
        return self._who[owner]

    def by(self, run):
        """Whom a task works for: its plan ("P3: <title>"), without one its orchestrator's name."""
        plan = self.of_task.get(run["plan"])
        return f"{short(plan)}: {plan['title']}" if plan else self.who(_s(self.data.get(run["id"], {}).get("owner")))

    # ---- one task
    def ve_question(self, run):
        return self.asks.asked(run, self.tid.get(run["id"]), self.data.get(run["id"]))

    def state(self, tid, run):
        """(one of STATES, why in a few words)."""
        st, d = run["status"], self.data.get(run["id"], {})
        if st == "done":
            return "done", "merged" if d.get("merged") else "finished"
        if self.ve_question(run) and not webask.moves(run, tid, self):
            who = webpeople.other(run, self.person)
            return ("waiting", f"waits for {who}'s answer") if who else ("needs_you", "waits for your answer")
        if tid in self.batch:
            return "merging", "merging now"
        if any(x["status"] == "running" for x in self.reviews.get(tid, ())):
            return "review", "in review"
        if tid in self.queue:
            return "merge", "waits to merge"
        if st == "running":
            return "working", "working"
        if st == "held":
            return "hold", "on hold"
        if st == "review" or any(n["run"] == run["id"] and n["kind"] == "finish" for n in self.doc["needs"]):
            return "merge", "waits to merge"
        return "waiting", {"failed_to_start": "failed to start", "lost": "its job was lost", "needs_orchestrator":
                           "waits for its orchestrator"}.get(st) or _s(run.get("queued_reason")) or "waiting"

    def bars(self, tid, run):
        """The jobs of a task and of its reviews as [start, end, kind], oldest first."""
        out = []
        for kind, runs in (("work", [run]), ("review", self.reviews.get(tid, ()))):
            for r in runs:
                jobs = [j for j in self.data.get(r["id"], {}).get("jobs") or () if isinstance(j, str)]
                for j in jobs:
                    folder = str(config.jobs_dir() / j)
                    m = boardrows.meta(j)
                    start = ts_of(m.get("started_ts")) or ts_of(m.get("created_ts")) if isinstance(m, dict) else None
                    if start is None:
                        continue
                    end = ts_of(m.get("ended_ts"))
                    if end is None and not (r["status"] == "running" and j == jobs[-1]):      # it died without an end
                        end = webruns._last_activity(folder, f"{self.root}/{r['id']}") or start
                    if end is None or end >= self.now - BARS_FOR:
                        out.append([round(start), None if end is None else round(max(start, end)), kind])
        return sorted(out, key=lambda b: b[0])

    def task(self, tid, run):
        state, why = self.state(tid, run)
        return {"id": run["id"], "ref": _s(run.get("ref")).rpartition(".")[2], "title": run["title"], "state": state, "why": why,
                "link": run["graph"], "started": webparts.parse_ts(run["created"]), "finished": webparts.parse_ts(run["finished"]),
                "bars": self.bars(tid, run)}

    # ---- one plan
    def tasks(self, run):
        """A plan's steps in its own order (the linked task speaks for its step), then its tasks without a step."""
        g, links, out, seen = webread.read_graph(f"{self.root}/{run['id']}/graph.json"), run["links"], [], set()
        for n in webread.problems(g):
            nid, st = _s(n.get("id")), n.get("status")
            tied = [tid for tid in plan_links.of(links, nid) if (self.of_task.get(tid) or {"status": "abandoned"})["status"] != "abandoned"]
            for tid in tied:
                if tid not in seen:                    # one task may close several steps
                    seen.add(tid)
                    out.append(self.task(tid, self.of_task[tid]))
            if not tied and st != "abandoned":
                out.append({"id": None, "ref": run["steps"].get(nid) or nid, "title": STEP.sub("", _s(n.get("title"))),
                            "state": "done" if st == "done" else "waiting", "why": "finished" if st == "done" else "not started",
                            "link": run["graph"], "started": None, "finished": None, "bars": []})
        rest = [(t["created"] or "", tid, t) for tid, t in self.of_task.items() if tid not in seen and t["kind"] != "plan"
                and t["plan"] == run["id"] and t["status"] != "abandoned" and not self.data[t["id"]].get("review_of")]
        return out + [self.task(tid, t) for _c, tid, t in sorted(rest, key=lambda x: x[:2])]

    def median(self, project):
        """The median seconds from start to finish of a repository's finished tasks; None below ETA_MIN of them."""
        if project not in self._median:
            took = []
            for r in self.doc["runs"]:
                if r["project"] == project and r["kind"] != "plan" and r["status"] == "done" \
                        and not self.data.get(r["id"], {}).get("review_of"):
                    a, b = webparts.parse_ts(r["created"]), webparts.parse_ts(r["finished"])
                    if a and b and b > a:
                        took.append(b - a)
            self._median[project] = statistics.median(took) if len(took) >= ETA_MIN else None
        return self._median[project]

    def _eta(self, run, tasks):
        ends, later = [], []
        for t in tasks:
            if t["state"] == "done":
                continue
            m = self.median(self.runs[t["id"]]["project"] if t["id"] else run["project"])
            if m is None:
                return None
            if t["started"]:
                if t["started"] + m <= self.now:
                    return None                        # overdue: the median says nothing about it any more
                ends.append(t["started"] + m)
            else:
                later.append(m)
        if not ends:
            return None
        rounds = -(-len(later) // len(ends))
        return round(max(ends) + rounds * (max(later) if later else 0))

    def questions(self, run):
        """[(question, since)] of a plan and its tasks, the oldest first."""
        mine = [run] + [t for t in self.doc["runs"] if t["kind"] != "plan" and t["plan"] == run["id"]]
        ids = {self.tid.get(r["id"]) for r in mine}
        out = [(" ".join(q["text"].split()), q["since"]) for q in self.asks.of_plan(self.tid.get(run["id"]), ids)]
        out += [q for r in mine if self.tid.get(r["id"]) not in self.asks.named for q in [self.ve_question(r)] if q]
        return sorted(out, key=lambda q: q[1] or 0)

    def plan(self, run):
        tasks = self.tasks(run)
        asks, by = self.questions(run), {s: [t for t in tasks if t["state"] == s] for s in STATES}
        busy = by["working"] + by["review"] + by["merging"]
        left = [t for t in tasks if t["state"] != "done"]
        since, now = webparts.parse_ts(run["updated"]), ""
        goes_on = any(webask.goes_on(t["state"], self.runs[t["id"]]["status"] if t["id"] else None) for t in left)
        if asks and not goes_on:
            who = webpeople.other(run, self.person)
            state, now = ("waiting", f"waits for {who}'s answer: {asks[0][0]}") if who else ("needs_you", asks[0][0])
            since = min((a[1] for a in asks if a[1]), default=since)
        elif self.held or (left and len(by["hold"]) == len(left)):
            state, now = "paused", "All work is paused" if self.held else "Every open task is on hold"
        elif busy:
            state = "running"
            parts = [f"{t['title']}: {t['why']}" for t in busy[:1]]
            if len(busy) > 1:
                parts = [count(len(by[s]), *w) for s, w in (("working", ("task at work", "tasks at work")), ("review", ("in review", "in review")),
                                                            ("merging", ("merging", "merging"))) if by[s]]
            now = ", ".join(parts)
            since = min((b[0] for t in busy for b in t["bars"] if b[1] is None), default=since)
        else:
            state = "waiting"
            nxt = _s(run.get("next"))
            now = ("Its orchestrator is gone: another one can take it over" if run.get("orphan") else
                   "Every task is done: its orchestrator closes it" if tasks and not left else
                   f"Next: {nxt}" if nxt else
                   count(len(by["merge"]), "task waits to merge", "tasks wait to merge") if by["merge"] else "Nothing runs")
            state = "running" if asks else state               # with a mark: the rest goes on while a question waits
        return {"id": run["id"], "short": short(run), "title": run["title"], "repo": run["project"],
                "owner": _s(run.get("owner")), "owner_name": self.who(_s(run.get("owner"))), "state": state, "now": now, "since": since and round(since),
                "eta": self._eta(run, tasks) if state == "running" else None, "done": len(tasks) - len(left),
                "total": len(tasks), "link": run["graph"], "asks": len(asks), "tasks": tasks}

    def plans(self):
        rank = {"needs_you": 0, "running": 0, "waiting": 1, "paused": 1}
        out = [self.plan(r) for r in self.doc["runs"] if r["kind"] == "plan" and r["open"]]
        return sorted(out, key=lambda p: rank[p["state"]])         # stable: newest first inside each

    # ---- what waits for Ve, what ended
    def governs(self, run):
        """Who governs a run: its plan's owner, else its own."""
        plan = self.of_task.get(run["plan"]) or {}
        return _s(self.data.get(plan.get("id"), {}).get("owner")) or _s(self.data.get(run["id"], {}).get("owner"))

    def _answer_at(self, run):
        """Where Ve answers a run's question: its orchestrator's pane, else the run's page."""
        from . import overview_feed
        plan = self.of_task.get(run["plan"]) or {}
        own = _s(self.data.get(run["id"], {}).get("owner")) or _s(plan.get("owner"))
        key = next((x.get("term_key") for x in self.doc["repos"] if x["repo"] == run["repo"]), None) or ""
        pane = (overview_feed.owner_pane(own, run["project"], key, self.person) or {}).get("pane")
        return ("Answer", f"#/terminal/{key}/{pane}") if pane in (1, 2, 3) else ("Open", run["graph"])

    def needs_you(self, person=None):
        """What waits for `person` (default: whom these facts are for): a question of another person's plan or task is that person's."""
        from . import orch_ident
        out, person = [], self.person if person is None else person
        for q in (self.asks if person == self.person else webask.Asks(person)).rows:
            run = self.asks.about(q, self.of_task)
            plan = self.of_task.get(q["plan"]) or run and self.of_task.get(run["plan"])
            out.append({"id": q["id"], "kind": "decision", "title": q["text"], "why": " · ".join(x for x in (
                        f"{short(plan)}: {plan['title']}" if plan else "", self.asks.project(q, run)) if x), "since": q["since"] and round(q["since"]),
                        "link": None, "action": None, "command": None, "plan": plan and plan["id"], "term_key": webask.term_key(self.asks.repo(q, run), self.doc["repos"]),
                        "ask": {k: q[k] for k in ("id", "header", "options", "multi", "parks", "broken")}})
        for run in self.doc["runs"]:
            q = None if self.tid.get(run["id"]) in self.asks.named else self.ve_question(run)
            if not q or orch_ident.person_of(self.governs(run)) != person:
                continue
            cmd = COMMAND.search(q[0])
            action, link = self._answer_at(run)
            plan = run if run["kind"] == "plan" else self.of_task.get(run["plan"])
            out.append({"id": f"{run['id']}:{round(q[1] or 0)}", "kind": "decision", "title": q[0], "why":
                        f"{run['label_repo'] or run['title']} waits for you", "since": q[1] and round(q[1]), "link": link,
                        "action": action, "command": cmd.group(1).strip() if cmd else None, "plan": plan and plan["id"], "term_key": webask.term_key(run["repo"], self.doc["repos"]), "ask": None})
        out.sort(key=lambda x: x["since"] or 0)                    # the oldest question first; then the panes' dialogs
        if self.doc.get("terminal_waiting"):
            from . import boardpeople, termpoll
            paths = {x.get("term_key"): x["repo"] for x in self.doc["repos"]}
            for key, panes in boardpeople.waiting(person, names=True).items():
                for w in panes:
                    n, own = w["pane"], type(w["pane"]) is int and 0 <= w["pane"] <= 3
                    repo = w.get("name") or key
                    title = termpoll.pane_name(paths.get(key) or repo, n, person).get("name") or f"{repo} · " + (
                        "shell" if n == 0 else f"pane {n}" if type(n) is int and n < 7 else "Eureka")
                    out.append({"id": f"{key}/{n}:{w['at']}", "kind": "pane", "title": f"{title} waits for you", "why": f"{repo}: "
                                + ("it asks for a permission" if w["kind"] == "permission" else "it asked a question"),
                                "since": ts_of(w["at"]), "link": f"#/terminal/{key}/{n}" if own else f"#/eureka/{key}",
                                "action": "Answer", "command": None, "plan": None, "ask": None})
        from . import termrefused, termsilent
        return out + termsilent.needs(person) + termrefused.needs(person) + accountlimit.items(self, person)

    def just_finished(self):
        out = []
        for r in self.doc["runs"]:
            at, d = webparts.parse_ts(r["finished"]), self.data.get(r["id"], {})
            if r["status"] != "done" or not at or at < self.now - DAY or d.get("review_of"):
                continue
            made = webparts.parse_ts(r["created"])
            if r["kind"] == "plan":
                ts = self.tasks(r)
                parts = [count(sum(t["state"] == "done" for t in ts), "task") + " done"] if ts else []
            else:
                parts = ["merged" if d.get("merged") else "committed" if d.get("commit") else merged_with(d) or "closed without a change"]
                if r.get("total"):
                    parts.append(f"{r.get('done') or 0} of {count(r['total'], 'check')} passed")
            out.append({"id": r["id"], "kind": "plan" if r["kind"] == "plan" else "task", "short": short(r), "title": r["title"],
                        "repo": r["project"], "at": round(at), "result": ", ".join(parts + ([span(at - made)] if made else [])),
                        "link": r["graph"]})
        return sorted(out, key=lambda x: -x["at"])

    # ---- Home's own parts
    def working(self):
        """What runs now, then what waits for a slot (`state` "queued", `why`), the longest wait first."""
        out = []
        for r in self.doc["runs"]:
            if r["status"] in ("running", "queued") and r["kind"] != "plan":
                m = boardrows.meta(r["job"]["id"]) if r.get("job") else None
                m = m if isinstance(m, dict) else {}
                d, queued = self.data.get(r["id"], {}), r["status"] == "queued"
                of = self.of_task.get(d.get("review_of"))
                out.append({"id": r["id"], "short": short(r), "title": f"Review: {of['title']}" if of else r["title"], "repo": r["project"], "link": r["graph"],
                            "by": self.by(of or r), "since": round(ts_of(d.get("queued_ts") if queued else m.get("started_ts")) or webparts.parse_ts(r["created"]) or self.now),
                            "state": r["status"], "why": _s(r.get("queued_reason")) if queued else None,
                            "done": r.get("done") or 0, "total": r.get("total") or 0, "check": r.get("v") or 0})
        return sorted(out, key=lambda x: (x["state"] == "queued", x["since"] if x["state"] == "queued" else 0))

    def merges(self):
        """The running batch, then the queue, then what is checked and waits for its orchestrator."""
        rows = []
        for tid, run in self.of_task.items():
            if not run["open"] or run["kind"] == "plan" or self.data[run["id"]].get("review_of"):
                continue
            if tid in self.batch:
                k = (0, 0, "merging now")
            elif tid in self.queue:
                k = (1, self.queue[tid], "waits for approval" if tid in self.unapproved else "next batch")
            elif self.state(tid, run)[0] == "merge":
                k = (2, 0, "waits for its orchestrator")
            else:
                continue
            rows.append((k[:2] + (tid,), {"id": run["id"], "short": short(run), "title": run["title"], "repo": run["project"],
                                          "why": k[2], "since": self.batch.get(tid), "link": run["graph"]}))
        return [r for _k, r in sorted(rows, key=lambda x: x[0])]

    def home(self):
        d, u = self.doc, self.doc.get("usage") or {}

        def total(x):
            return (x or {}).get("total") or 0
        repos = [{"name": r["project"], "tokens": total(r.get("tokens_7d")), "runs": r["running"], "link": f"#/r/{r['project']}"}
                 for r in d["repos"]]
        return {"host": socket.gethostname().split(".")[0], "plans": self.plans(), "needs_you": self.needs_you(),
                "just_finished": self.just_finished(), "working": self.working(), "merges": self.merges(),
                "repos": sorted(repos, key=lambda r: -r["tokens"]), "slots": d["slots"],
                "open_tasks": sum(r["open"] and r["kind"] != "plan" for r in d["runs"]),
                "tokens": {"hour": total(u.get("total_1h")), "day": total(u.get("total_24h")), "api": u.get("api")},
                "generated": self.now, **({"approvals": True} if approvals.used(config.load()) else {})}


def plans(root=None, now=None):
    return Facts(root, now).plans()


def needs_you(root=None, now=None):
    return Facts(root, now).needs_you()


def just_finished(root=None, now=None):
    return Facts(root, now).just_finished()


def map_counts(since, until, root=None):
    from . import mapfacts                       # late: only the Map needs it
    return mapfacts.map_counts(since, until, root)


def home(root=None, now=None, person=None):
    return Facts(root, now, person).home()
