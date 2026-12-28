# -*- coding: utf-8 -*-
"""What the Plans page shows beyond runs.json and graph.json: three read-only documents (`webapi.route` -> `route`).

GET /api/plans.json       {plans: [{id, task, counts, tasks, worked, tokens, reviews, goes_on (`webask.goes_on`)}]}: every plan's tasks by state
GET /api/plan/<id>.json   {id, task, counts, tasks: [ROW], worked, tokens, reviews, events, decisions}
GET /api/task/<id>.json   {id, plan: {id, task} or None, row: ROW, jobs, from: {P4: "review 1"}, talk, changes, events, decisions}

`id` is a run id. A plan's `task` is its task id, the name its tasks know it by: another one after `plan new --run`.

ROW       {id (a run id; None: a step no task is linked to), steps: [ledger ids], ref ("T2" / "S5"), title, repo, state
          (`STATES`), why, done, total, worked (seconds), tokens, live (`Facts.used`), quiet (`helper_quiet.mark` or None), reviews: [REVIEW]}
REVIEW    {id, n (1 = the first), state ("running" / "done" / "stopped"), findings, fixed, items: [{id, title, severity,
          where, criterion, result ("fixed" / "open" / "not taken")}], worked, tokens, live, at, end}
events    [{at, ref, run, text}] newest first; decisions [{at, ref, run, kind, text, more, why}]: what an orchestrator
          decided for Ve, newest first (what Ve decided himself is left out). Both from the dossiers' decisions.md.
changes   {files: [{path, add, del, new}], add, del, commit, branch, base} or {note}: `webplans_git`.

The states are Home's (`STATES`, plus "dropped" for an abandoned task). Every text is raw: the page sets textContent.
Pure reads. Standard library only."""
import json
import os
import re
import stat
import threading
import time

from . import boardrows, config, mergeq, orch_ident, plan_links, webask, webparts, webpeople, webplans_git, webread, webruns
from .webparts import parse_ts, ts_of

PATH = re.compile(r"/api/(?:plans|(?:plan|task)/[A-Za-z0-9][A-Za-z0-9._-]{0,127})\.json")
STATES = ("working", "review", "merging", "merge", "done", "needs_you", "hold", "waiting", "dropped")
ENTRY = re.compile(r"^## (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4}) · (.+)$")
# "P2: REQ-4 (its reason) (was build)": both brackets may be missing; what it was before is no reason
MARK = re.compile(r"^(P[\d.]+): (no[-_]req|build|REQ-\d+)(?: \((?!was [\w-]+\)$)(.*?)\))?(?: \(was [\w-]+\))?$")
STEP = re.compile(r"^[PS]\d+(?:\.\d+)?:\s*(?:wave \d+:\s*)?(?=\S)", re.I)
WAVE = re.compile(r"^\s*P[0-9]+\s*:\s*wave\s+([0-9]{1,9})\s*:", re.I)     # as the page reads it: board_base.js parseWave
FINDING = re.compile(r"^F\d+ \((\w+)\): (.+)$", re.S)     # a criterion made from a review finding
BY_VE = re.compile(r"\bVe (?:decided|approved|asked|chose|wants)\b|^Ve[,:]")
TEXT_MAX, LIST_MAX, FILE_MAX = 1500, 200, 1024 * 1024
_lock = threading.Lock()
_docs, _logs, _found = {}, {}, {}


def _s(v):
    return v if isinstance(v, str) else ""


def short(run):
    """"T2" inside its plan; a task that names no plan keeps its whole name ("P0.T1"), so it is never taken for the plan's T1."""
    ref = _s(run.get("ref"))
    return ref.rpartition(".")[2] if run["plan"] else ref


def _cut(v, n=TEXT_MAX):
    v = _s(v).strip()
    return v if len(v) <= n else v[:n - 1] + "…"


def _keep(cache, key, value, most):
    with _lock:
        cache.pop(key, None)
        cache[key] = value
        while len(cache) > most:
            cache.pop(next(iter(cache)))
    return value


def _doc(root, person, body=None):
    """runs.json (`body`: this one) as a dict (read-only: shared while its body is the same)."""
    from . import webapi                  # late: it imports this module
    body = webapi.runs_body(root, person) if body is None else body
    hit = _docs.get((root, person))
    if hit is None or hit[0] is not body:
        hit = _keep(_docs, (root, person), (body, body.document()), 4)
    return hit[1]


def log_of(tid, read=None):
    """A dossier's decisions.md as [{at, op, target, body}], oldest first; parsed again only when the file changed."""
    p, got = str(config.tasks_dir() / tid / "decisions.md"), (read or boardrows.log)(tid)
    if got is None:
        return []
    key, hit = got[0], _logs.get(p)
    if hit and hit[0] == key:
        return hit[1]
    try:
        lines = got[1]().splitlines()
    except OSError:
        return []
    out, blank = [], True
    for ln in lines:
        m = ENTRY.match(ln) if blank else None       # an entry starts after an empty line
        if m:
            op, target = m.group(2), ""
            for known in ("answer", "accept problem", "reject problem", "problem add (partial)", "problem add", "plan decide",
                          "plan link", "review new", "review apply", "review skip", "set verify", "task finish", "task abandon",
                          "task new", "merge enqueue", "merge dequeue"):
                if op.startswith(known):
                    op, target = known, op[len(known):].strip()
                    break
            else:
                op, _, target = op.partition(" ")
            out.append({"at": parse_ts(m.group(1)), "op": op, "target": target, "body": []})
        elif out and not ln.startswith("pane="):
            out[-1]["body"].append(ln)
        blank = not ln.strip()
    for e in out:
        body = "\n".join(e["body"]).strip()
        head, sep, why = ("\n" + body).rpartition("\nWhy: ")
        e["body"], e["why"] = (head.strip(), why.strip()) if sep else (body, "")
    return _keep(_logs, p, (key, out), 1024)[1]


def findings_of(p):
    """A review's findings.json as its list, None without one; read again only when it changed (`read_json` takes objects only)."""
    try:
        st = os.stat(p)
        key = (st.st_mtime_ns, st.st_size, st.st_ino)
        hit = _found.get(p)
        if hit and hit[0] == key:
            return hit[1]
        if not stat.S_ISREG(st.st_mode) or st.st_size > FILE_MAX:
            return None
        with open(p, "rb") as fh:
            v = json.loads(fh.read(FILE_MAX + 1).decode("utf-8"))
    except (OSError, ValueError, RecursionError):        # half written: not kept, the next request reads it again
        return None
    return _keep(_found, p, (key, v), 1024)[1] if isinstance(v, list) else None


class Facts:
    """One look at the files for `person` (default: whose process this is): runs.json, the dossiers behind it, the merge queues."""
    meta, log, changes = staticmethod(lambda j: boardrows.meta(j)), staticmethod(lambda t: boardrows.log(t)), staticmethod(webplans_git.changes)
    shown = lambda self, owner: orch_ident.shown(owner, me=self.person)  # noqa: E731

    def __init__(self, root, now=None, person=None, body=None):
        self.person = orch_ident.person() if person is None else person
        self.root, self.now = os.path.normpath(config.expand(str(root))), time.time() if now is None else now
        self.doc = _doc(self.root, self.person, body)
        self.runs = {r["id"]: r for r in self.doc["runs"]}
        self.data, self.of_task, self.tid = {}, {}, {}       # run id -> task.json; task id -> run; run id -> task id
        for r in webparts.records(self.root, webparts.Reals()):
            run = self.runs.get(r["run"]["id"]) if r["run"] else None
            if run is not None:
                self.data[run["id"]], self.of_task[r["id"]], self.tid[run["id"]] = r["d"], run, r["id"]
        boardrows.ready([j for d in self.data.values() for j in d.get("jobs") or () if isinstance(j, str)])
        self.reviews = {}                                    # task id -> its review runs, oldest first
        for run in reversed(self.doc["runs"]):
            of = _s(self.data.get(run["id"], {}).get("review_of"))
            if of:
                self.reviews.setdefault(of, []).append(run)
        self.children = {}                                   # plan's run id -> its tasks, oldest first
        for run in reversed(self.doc["runs"]):
            of = run["plan"] or run.get("inferred_plan")         # as the board's planOf: named, else told by time
            if run["kind"] != "plan" and of:
                plan = self.of_task.get(of) or self.runs.get(of)
                if plan:
                    self.children.setdefault(plan["id"], []).append(run)
        self.asks, self.finishing = webask.Asks(self.person), {n["run"] for n in self.doc["needs"] if n["kind"] == "finish"}
        self.batch, self.queue = set(), {}
        for _name, st in mergeq.states():
            run = st.get("running") if isinstance(st.get("running"), dict) else {}
            self.batch.update(t for t in run.get("tasks") or [e.get("task") for e in run.get("entries") or () if isinstance(e, dict)] if isinstance(t, str))
            for i, e in enumerate(e for e in st.get("queue") or () if isinstance(e, dict)):
                self.queue.setdefault(e.get("task"), i + 1)

    # ---- one task
    def state(self, run):
        """(one of STATES, why in a few words)."""
        st, d, tid = run["status"], self.data.get(run["id"], {}), self.tid.get(run["id"])
        if st == "done":
            return "done", "merged" if d.get("merged") else "finished"
        if st == "abandoned":
            return "dropped", "stopped for good"
        asked = self.asks.asked(run, tid, d)
        if asked and not webask.moves(run, tid, self):
            who = webpeople.other(run, self.person)
            return ("waiting", f"{who}'s answer") if who else ("needs_you", _cut(asked[0], 300))
        if tid in self.batch:
            return "merging", "merging now"
        busy = [i for i, r in enumerate(self.reviews.get(tid, ())) if r["status"] == "running"]
        if busy:
            return "review", f"review {busy[-1] + 1}"
        if tid in self.queue:
            return "merge", f"place {self.queue[tid]} in the merge queue"
        if st == "running":
            return "working", "its worker"
        if st == "held":
            return "hold", "a start by its orchestrator"
        if st == "review" or run["id"] in self.finishing:
            return "merge", "its orchestrator"
        return "waiting", {"failed_to_start": "failed to start", "lost": "its job was lost", "needs_orchestrator":
                           "its orchestrator"}.get(st) or _s(run.get("queued_reason")) or (
                           _s(run.get("after_req")) if st == "waiting_req" else "") or "a free place"

    def jobs(self, run):
        """[{id, start, end (None: runs)}] of a run's jobs, oldest first."""
        out, folder = [], str(config.jobs_dir())
        ids = [j for j in self.data.get(run["id"], {}).get("jobs") or () if isinstance(j, str) and webruns.RUN_ID.fullmatch(j)]
        for j in ids:
            m = self.meta(j)
            start = (ts_of(m.get("started_ts")) or ts_of(m.get("created_ts"))) if isinstance(m, dict) else None
            if start is None:
                continue
            end = ts_of(m.get("ended_ts"))
            if end is None and not (run["status"] == "running" and j == ids[-1]):      # it died without an end
                end = webruns._last_activity(f"{folder}/{j}", f"{self.root}/{run['id']}") or start
            out.append({"id": j, "start": round(start), "end": None if end is None else round(max(start, end))})
        return out

    @staticmethod
    def used(run):
        """Tokens as every page says them: `live` while Claude Code's own metrics have a figure for the job at work, None while a
        job works without one (they are counted when it ends), else what its sessions used."""
        if run.get("live"):
            return {"tokens": run["live"]["total"], "live": True}
        works = run["status"] == "running" or (run.get("job") or {}).get("state") in ("running", "starting")
        return {"tokens": None if works else (run.get("tokens") or {}).get("total") or 0, "live": False}

    def worked(self, run):
        """Seconds its jobs ran; whole minutes while one runs, so an unchanged answer keeps its ETag."""
        rows = self.jobs(run)
        n = sum((self.now if j["end"] is None else j["end"]) - j["start"] for j in rows)
        return int(max(0, n) // 60 * 60 if any(j["end"] is None for j in rows) else max(0, n))

    def review_rows(self, tid):
        out, book = [], self.data.get(self.of_task[tid]["id"], {}).get("reviews") if tid in self.of_task else None
        for i, r in enumerate(self.reviews.get(tid, ())):
            rid = self.tid[r["id"]]
            took = (book or {}).get(rid) if isinstance(book, dict) else None
            took = took.get("findings") if isinstance(took, dict) and isinstance(took.get("findings"), dict) else {}
            items = self.findings(tid, rid, r, took)
            out.append({"id": r["id"], "n": i + 1, "state": "running" if r["status"] == "running" else
                        "stopped" if r["status"] == "abandoned" else "done" if r["status"] in ("done", "review") else "waiting",
                        "findings": len(items), "fixed": sum(x["result"] == "fixed" for x in items), "items": items,
                        "worked": self.worked(r), **self.used(r),
                        "at": parse_ts(r["created"]), "end": parse_ts(r["finished"])})
        return out

    def findings(self, tid, rid, run, took):
        """A review's findings with what became of each: the copy in the task's dossier, else the review's own tree."""
        found = None
        for p in (config.tasks_dir() / tid / "reviews" / rid / "findings.json",
                  os.path.join(_s(self.data[run["id"]].get("workdir")) or "/nonexistent", "review", "findings.json")):
            found = findings_of(str(p))
            if found is not None:
                break
        rows = [f for f in found or () if isinstance(f, dict) and _s(f.get("id"))]
        rows += [{"id": k} for k in took if k not in {f["id"] for f in rows}]
        nodes = {n.get("id"): n for n in webread.problems(webread.read_graph(
            f"{self.root}/{self.of_task[tid]['id']}/graph.json"))} if tid in self.of_task else {}
        out = []
        for f in rows[:100]:
            to = _s(took.get(f["id"]))
            if to in nodes and not _s(f.get("title")):       # the review's file is gone: its criterion kept the words
                m = FINDING.match(STEP.sub("", _s(nodes[to].get("title"))))
                f = dict(f, severity=m.group(1), title=m.group(2)) if m else dict(f, title=STEP.sub("", _s(nodes[to].get("title"))))
            status = nodes[to].get("status") if to in nodes else None
            out.append({"id": f["id"][:40], "title": _cut(f.get("title"), 400), "severity": _cut(f.get("severity"), 20),
                        "where": _cut(f.get("where"), 200), "criterion": to if to in nodes else None, "result":
                        "fixed" if status == "done" else "not taken" if to.startswith(("skipped", "not reproduced")) else "open"})
        return out

    def row(self, run, steps=()):
        state, why = self.state(run)
        return {"id": run["id"], "steps": list(steps), "ref": short(run), "title": run["title"],
                "repo": run["project"], "state": state, "why": why, "done": run.get("done") or 0, "total": run.get("total"),
                "worked": self.worked(run), **self.used(run), "quiet": run.get("quiet"),
                "model": run.get("model"), "model_why": run.get("model_why"),
                "reviews": self.review_rows(self.tid.get(run["id"]))}

    # ---- one plan
    def members(self, plan):
        """[(run or None, [steps], problem node or None)]: the plan's steps in its order, then its tasks without a step."""
        g, out, at = webread.read_graph(f"{self.root}/{plan['id']}/graph.json"), [], {}
        for n in webread.problems(g):
            tied = [t for tid in plan_links.of(plan["links"], n.get("id")) if (t := self.of_task.get(tid) or self.runs.get(tid))]
            if not tied and n.get("status") != "abandoned":
                out.append((None, [n["id"]], n))
            for t in tied:
                if t["id"] not in at:
                    out.append((t, at.setdefault(t["id"], []), n))
                at[t["id"]].append(n["id"])
        impl = {tid for tid in self.reviews if tid in self.of_task}
        for t in self.children.get(plan["id"], ()):
            if t["id"] not in at and _s(self.data.get(t["id"], {}).get("review_of")) not in impl:
                at[t["id"]] = []
                out.append((t, [], None))
        return out

    def waves(self, plan):
        """{step id: its wave}, from the titles of the plan's steps; the graph is the one `members` read (cached)."""
        return {n["id"]: int(m[1]) for n in webread.problems(webread.read_graph(f"{self.root}/{plan['id']}/graph.json")) for m in [WAVE.match(_s(n.get("title")))] if m and not n.get("parent")}

    def step(self, plan, n):
        st = n.get("status")
        return {"id": None, "steps": [n["id"]], "ref": plan["steps"].get(n["id"]) or n["id"], "title": STEP.sub("", _s(n.get("title"))), "repo": plan["project"], "state": "done" if st == "done" else "waiting",
                "why": "finished" if st == "done" else "" if st == "inconclusive" else "a task", "done": 0, "total": None,
                "worked": 0, "tokens": 0, "live": False, "quiet": None, "reviews": []}

    def sums(self, plan, members=None):
        """The list's row of a plan: its tasks by state (no review files read)."""
        members = self.members(plan) if members is None else members
        counts, tokens, worked, reviews, goes_on = {}, (plan.get("tokens") or {}).get("total") or 0, 0, 0, False
        for t, _steps, n in members:
            st = self.state(t)[0] if t else self.step(plan, n)["state"]
            goes_on = goes_on or webask.goes_on(st, t and t["status"])
            counts[st] = counts.get(st, 0) + 1
            for r in [t] + self.reviews.get(self.tid.get(t["id"]), []) if t else ():
                worked += self.worked(r)
                tokens += (r.get("live") or r.get("tokens") or {}).get("total") or 0
                reviews += r is not t
        return {"id": plan["id"], "task": self.tid.get(plan["id"]), "counts": counts, "tasks": len(members), "worked": worked, "tokens": tokens, "reviews": reviews, "goes_on": goes_on, **{k: v for k, v in [("waves", self.waves(plan))] if v}}

    def plans(self):
        return {"plans": [self.sums(r) for r in self.doc["runs"] if r["kind"] == "plan"]}

    def plan(self, run):
        members = self.members(run)
        rows = [self.row(t, steps) if t else self.step(run, n) for t, steps, n in members]
        events, decisions = self.told([(run, "Plan")] + [(t, "") for t, _s2, _n in members if t])
        return dict(self.sums(run, members), tasks=rows, events=events[:LIST_MAX], decisions=decisions[:LIST_MAX])

    # ---- what happened, what was decided
    def told(self, runs):
        """(events, decisions) of these [(run, its short name or "")], newest first."""
        events, decisions = [], []
        for run, ref in runs:
            ref = ref or short(run)
            tid, name = self.tid.get(run["id"]), run["steps"]

            def say(at, text, run=run, ref=ref):
                if at and text:
                    events.append({"at": round(at), "ref": ref, "run": run["id"], "text": text})
            say(parse_ts(run["created"]), "The plan starts" if run["kind"] == "plan" else "Task created")
            state, _why = self.state(run)
            if state == "done":
                say(parse_ts(run["finished"]), "The plan is finished" if run["kind"] == "plan" else
                    f"Merged into {run['project']}" if self.data.get(run["id"], {}).get("merged") else "Finished")
            for r in self.review_rows(tid) if run["kind"] != "plan" else ():
                if r["end"] and r["state"] == "done":
                    say(r["end"], f"Review {r['n']} ends: " + (f"{r['findings']} finding" + "s" * (r["findings"] != 1) if r["findings"] else "no findings"))
            if run["kind"] != "plan":
                self.checks(run, say)
            count = 0
            for e in log_of(tid, self.log) if tid else ():
                op, target, body, why = e["op"], e["target"], e["body"], e["why"]
                first = body.split("\n", 1)[0]
                if op == "review new":
                    count += 1
                    say(e["at"], f"Review {count} starts")
                elif op.startswith("problem add"):
                    say(e["at"], f"Added {name.get(target) or target}: " + _cut(STEP.sub("", first), 300))
                elif op == "continue":
                    say(e["at"], "Its worker goes on")
                elif op == "task abandon":
                    say(e["at"], "Stopped for good" + (": " + _cut(why, 300) if why else ""))
                elif op == "merge enqueue":
                    say(e["at"], "Waits in the merge queue")
                elif op == "merge dequeue":
                    say(e["at"], "Taken out of the merge queue" + (": " + _cut(why, 300) if why else ""))
                elif op in ("reopen", "reject"):
                    say(e["at"], f"{name.get(target) or target} goes back to its worker" + (": " + _cut(why, 300) if why else ""))
                elif op in ("ask-ve", "adopt", "handoff", "rename"):
                    say(e["at"], _cut(first, 300))
                for d in self.decided(e, run, first):
                    decisions.append(dict({"at": round(e["at"] or 0), "ref": ref, "run": run["id"], "more": "", "why": _cut(why)}, **d))
        events.sort(key=lambda x: -x["at"])
        decisions.sort(key=lambda x: -x["at"])
        return events, decisions

    def checks(self, run, say):
        """"All N criteria met": when the last one passed."""
        g = webread.read_graph(f"{self.root}/{run['id']}/graph.json")
        if run.get("total") and run.get("done") == run["total"]:
            last = [ts_of(e.get("ts")) for e in _full(self.root, run["id"]).get("events") or () if isinstance(e, dict)
                    and e.get("op") == "verify" and e.get("verdict") == "accepted"] if g else []
            say(max((t for t in last if t), default=None), f"All {run['total']} criteria met" if run["total"] > 1 else "Its criterion is met")

    def decided(self, e, run, first):
        """The decisions for Ve in one entry; none when its words say that Ve decided."""
        op, body, why, target = e["op"], e["body"], e["why"], e["target"]
        if op == "plan decide":
            nodes = {n.get("id"): STEP.sub("", _s(n.get("title"))) for n in webread.problems(webread.read_graph(f"{self.root}/{run['id']}/graph.json"))}
            for ln in body.splitlines():
                m = MARK.match(ln.strip())
                if m and m.group(2) != "build" and not BY_VE.search(m.group(3) or "") and not BY_VE.search(why):
                    how = "decided without research" if m.group(2)[:2] == "no" else f"decided by {m.group(2)}"
                    yield {"kind": "step", "text": f"{run['steps'].get(m.group(1)) or m.group(1)} {how}: {nodes.get(m.group(1)) or ''}".strip(": "),
                           "why": _cut(m.group(3) or why)}
        elif BY_VE.search(why):
            return
        elif op == "answer":
            q, sep, a = body.partition("\nA: ")
            if sep:
                yield {"kind": "answer", "text": _cut(a), "more": _cut(re.sub(r"^Q \([a-z_]+\): ", "", q))}
        elif op == "reject problem":
            yield {"kind": "left out", "text": "Not done: " + _cut(first, 400), "more": _cut(body[len(first):])}
        elif op in ("review skip", "mast"):
            yield {"kind": "check", "text": "No second Claude reads this change" if op == "review skip" else _cut(first, 400)}
        elif op == "pick":
            yield {"kind": "order", "text": f"{run['steps'].get(target) or target} goes next"}

    # ---- one task alone
    def task(self, run):
        tid, d = self.tid.get(run["id"]), self.data.get(run["id"], {})
        row = self.row(run)
        came = {x["criterion"]: f"review {r['n']}" for r in reversed(row["reviews"]) for x in r["items"] if x["criterion"]}
        events, decisions = self.told([(run, "")])
        talk = []
        for e in log_of(tid, self.log) if tid else ():
            if e["op"] == "answer":
                q, _sep, a = e["body"].partition("\nA: ")
                talk.append({"at": round(e["at"] or 0), "node": e["target"].partition(" ")[2], "q": _cut(re.sub(r"^Q \([a-z_]+\): ", "", q), 6000),
                             "a": _cut(a, 6000), "why": _cut(e["why"])})
        of = run["plan"] or run.get("inferred_plan")
        plan = self.of_task.get(of) or self.runs.get(of)
        return {"id": run["id"], "plan": {"id": plan["id"], "task": self.tid.get(plan["id"])} if plan else None, "row": row, "from": came, "jobs": self.jobs(run), "talk": talk, "changes": self.changes(tid, d),
                "review_of": self.of_task[d["review_of"]]["id"] if d.get("review_of") in self.of_task else None,
                "owner": self.shown(_s(d.get("owner")))[:80], "events": events[:LIST_MAX], "decisions": decisions[:LIST_MAX]}


def _full(root, rid):
    """A run's whole graph.json (`webread.read_graph` keeps only its nodes' heads)."""
    return webread.read_json(f"{root}/{rid}/graph.json", derive=lambda g: {"events": g.get("events")} if isinstance(g, dict) else None) or {}


# --- HTTP -----------------------------------------------------------------------------------------------------------------
def body(root, path, person=None, facts=None):
    """-> (status, the document) for one of the three paths; `facts`: from these."""
    kind, _, rid = path[len("/api/"):-len(".json")].partition("/")
    f = facts or Facts(root, person=person)
    if kind == "plans":
        return 200, f.plans()
    run = f.runs.get(rid)
    if run is None or (run["kind"] == "plan") != (kind == "plan"):
        return 404, {"error": f"no such {kind}"}
    return 200, f.plan(run) if kind == "plan" else f.task(run)


def answer(root, path, person=None, facts=None):
    """(status, body bytes) for `path`, None when it is not one of this module's."""
    if not PATH.fullmatch(path):
        return None
    try:
        st, doc = body(root, path, person, facts)
    except Exception as e:  # noqa: BLE001 - never a traceback page: the page shows the error
        st, doc = 500, {"error": f"{path[5:]} failed: {type(e).__name__}"}
    return st, json.dumps(doc, ensure_ascii=False).encode("utf-8")
