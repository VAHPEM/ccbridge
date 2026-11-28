# -*- coding: utf-8 -*-
"""Writes the run board fixtures (Contract B v2 runs.json + beacon.graph/1 graph.json files) deterministically.
Run from anywhere: python3 tests/fixtures/webboard/make_fixtures.py. The page's screenshots are taken from these."""
import json
import os
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
NOW = datetime(2026, 11, 27, 12, 0, 0, tzinfo=timezone.utc)
GEN = NOW.timestamp()


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def ago(**kw):
    return NOW - timedelta(**kw)


PLAN = "t1127-085000-plan-run-board"
API = "t1127-090504-ccbridge-run-board-api"
PAGE = "t1127-090533-ccbridge-run-board-page"
BEACON = "t1127-090510-beacon-graph-json"           # no graph.json (404)
REVIEW = "t1127-101500-review-run-board-api"
INFER = "t1127-093000-ccbridge-board-css-polish"     # inferred_plan = PLAN, linked to no step
MPLAN = "t1127-084800-plan-publish-mast"
MREADME = "t1127-084810-mast-readme-for-github"
MAUDIT = "t1127-084820-mast-prepub-audit"


def tok(total, sessions=1, hit=0.95):
    """A tokens object (runs.json Contract B v2, Round 4): total split as input 1%, output 2%, cache read `hit` of
    the rest's input side, cache write the remainder; usd at a flat rate."""
    i, o = total // 100, total // 50
    r = int((total - i - o) * hit)
    w = total - i - o - r
    return {"input": i, "cache_write": w, "cache_read": r, "output": o, "total": total,
            "usd": round(total / 1e6 * 0.6, 2), "sessions": sessions}


def tsum(ts):
    out = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0, "total": 0, "usd": 0.0, "sessions": 0}
    for t in ts:
        for k in out:
            out[k] = round(out[k] + t[k], 2) if k == "usd" else out[k] + t[k]
    return out


def run(id, kind, title, status, project, created, *, finished=None, plan=None, inferred=None, links=None, done=None,
        total=None, q=None, v=None, p=None, job=None, ctx=None, labels=("worktree",), queued_reason=None, updated=None):
    open_ = status not in ("done", "abandoned")
    end = finished or NOW
    return {
        "id": id, "kind": kind, "title": title, "status": status, "open": open_, "project": project,
        "repo": "/Users/ve/" + project if project != "other" else "", "worktree": "worktree" in labels,
        "labels": list(labels), "plan": plan, "inferred_plan": inferred if plan is None else None,
        "links": links or {}, "done": done, "total": total, "q": q, "v": v, "p": p, "job": job, "ctx": ctx,
        "queued_reason": queued_reason, "created": iso(created), "updated": iso(updated or finished or ago(minutes=1)),
        "finished": iso(finished) if not open_ else None, "duration_s": int((end - created).total_seconds()),
        "graph": "/%s/graph.html" % id, "data": "/api/run/%s.json" % id,
        "tokens": tok(int((end - created).total_seconds()) * 9000, sessions=1 if kind == "plan" else 2),
    }


def runs_doc():
    rs = [
        run(REVIEW, "review", "Independent review — run board API: Host check, ETag and the 405 path", "running",
            "ccbridge", ago(minutes=45), plan=PLAN, done=1, total=3, job={"id": "j-rev", "state": "running", "elapsed_s": 2700},
            ctx=61000, labels=("checkout",)),
        run(INFER, "task", "ccbridge — board.css polish for the run board (spacing, focus ring)", "queued", "ccbridge",
            ago(hours=2, minutes=30), inferred=PLAN, done=0, total=2, queued_reason="max_parallel 8 reached"),
        run(PAGE, "task", "ccbridge — the run board page (one tab for a whole run: plan + all its tasks)", "running",
            "ccbridge", ago(hours=2, minutes=57), plan=PLAN, done=1, total=3, q=1, v=1, p=1,
            job={"id": "j-page", "state": "running", "elapsed_s": 2460}, ctx=138000),
        run(BEACON, "task", "beacon — write graph.json next to graph.html", "done", "labhand", ago(hours=2, minutes=50),
            plan=PLAN, finished=ago(hours=1, minutes=40), done=None, total=None, labels=("worktree", "labhand")),
        run(API, "task", "ccbridge — the run board API (read-only JSON for the page)", "running", "ccbridge",
            ago(hours=2, minutes=56), plan=PLAN, done=2, total=4, job={"id": "j-api", "state": "running", "elapsed_s": 2520},
            ctx=92000),
        run(PLAN, "plan", "P0: Run board: one page for a whole run", "plan", "ccbridge", ago(hours=3), done=2, total=7,
            links={"P1": API, "P2": PAGE, "P3": BEACON, "P4": REVIEW}, labels=()),
        run(MAUDIT, "task", "Pre-publication audit of the Mast repository (read-only)", "done", "mast",
            ago(hours=3, minutes=12), plan=MPLAN, finished=ago(hours=2, minutes=49), done=2, total=2, labels=("checkout",)),
        run(MREADME, "task", "Mast — a README for GitHub with images and a demo GIF", "running", "mast",
            ago(hours=3, minutes=12), plan=MPLAN, done=1, total=2, job={"id": "j-mr", "state": "running", "elapsed_s": 3660},
            ctx=120000, labels=("worktree", "mast")),
        run(MPLAN, "plan", "Publish Mast on GitHub", "plan", "mast", ago(hours=3, minutes=13), done=2, total=7,
            links={"P1": MREADME, "P2": MAUDIT}, labels=()),
    ]
    names = {"ccbridge": ["board rate-limit header", "stray process ack", "refresh-frozen lock", "doctor rows",
                          "mast sandbox denies", "race settle", "finish checkout refusal", "cleanup old jobs"],
             "labhand": ["beacon watch second signal", "ledger integrity", "decider budget", "lighthouse calls",
                         "graph legend", "vm baseline"],
             "mast": ["x86_64 portability", "lab run dirs", "CHANGELOG catch-up", "handshake warm-up"],
             "trafficforge": ["router collection hand-off", "pcap rotation", "dns sinkhole"]}
    i = 0
    statuses = ["done"] * 8 + ["abandoned", "failed"]
    for day in range(1, 14):
        for proj, k in (("ccbridge", 3 + (day * 5) % 4), ("labhand", (day * 2) % 3), ("mast", 1 + day % 2),
                        ("trafficforge", 0 if day < 4 else (day * 7) % 3)):
            for _ in range(k):
                i += 1
                topic = names[proj][i % len(names[proj])]
                created = ago(days=day, hours=(i * 5) % 9, minutes=(i * 17) % 60)
                fin = created + timedelta(minutes=20 + (i * 37) % 240)
                st = statuses[i % len(statuses)]
                kind = "review" if i % 7 == 0 else "task"
                title = ("Independent review — %s" if kind == "review" else "%s — %s") % ((topic,) if kind == "review" else (proj, topic))
                tot = 1 + i % 4
                rs.append(run("t%s-%02d%02d00-%s-%d" % ((NOW - timedelta(days=day)).strftime("%m%d"), i % 24, i % 60, proj, i),
                              kind, title, st, proj, created, finished=fin, done=tot if st == "done" else tot - 1, total=tot,
                              labels=("checkout",) if kind == "review" else ("worktree",)))
    rs.append(run("t1101-120000-old-unknown-repo", "task", "a task whose repo is unknown", "done", "other",
                  ago(days=26), finished=ago(days=26) + timedelta(minutes=30), done=1, total=1, labels=()))
    # small idle repos (scratch / probe): the home page groups them under "Other repositories"
    rs.append(run("t1118-140000-scratch-probe-1", "task", "scratch-probe — check the fake claude stream", "done", "scratch-probe",
                  ago(days=9), finished=ago(days=9) + timedelta(minutes=12), done=1, total=1))
    rs.append(run("t1118-150000-scratch-probe-2", "task", "scratch-probe — second probe", "failed", "scratch-probe",
                  ago(days=9, hours=-1), finished=ago(days=9, hours=-1) + timedelta(minutes=4), done=0, total=1))
    rs.append(run("t1122-100000-wb-tmp", "task", "wb-tmp — throwaway check", "done", "wb-tmp",
                  ago(days=5), finished=ago(days=5) + timedelta(minutes=8), done=1, total=1))
    rs.append(run("t1124-080000-trafficforge-hostile", "task", "<img src=x onerror=alert(1)> pcap <script>x</script>",
                  "done", "trafficforge", ago(days=3, hours=4), finished=ago(days=3, hours=3), done=1, total=1))
    rs.sort(key=lambda r: r["created"], reverse=True)
    repos = []
    for proj in ("ccbridge", "mast", "labhand", "trafficforge", "other", "scratch-probe", "wb-tmp"):
        mine = [r for r in rs if r["project"] == proj]
        plans = [r for r in mine if r["kind"] == "plan" and r["open"]]
        act = [0] * 14
        for r in mine:
            d = (NOW.date() - datetime.fromisoformat(r["created"].replace("Z", "+00:00")).date()).days
            if 0 <= d < 14:
                act[13 - d] += 1
        last = mine[0]
        repos.append({"project": proj, "repo": mine[0]["repo"], "runs": len(mine),
                      "running": sum(1 for r in mine if r["job"] and r["job"]["state"] == "running"),
                      "needs": 2 if proj == "ccbridge" else 0,
                      "waiting_on_orchestrator": 4 if proj == "ccbridge" else 0, "updated": max(r["updated"] for r in mine),
                      "active_plans": [{"id": r["id"], "title": r["title"], "done": r["done"], "total": r["total"]} for r in plans],
                      "last_run": {"id": last["id"], "title": last["title"], "status": last["status"]}, "activity": act})
        age = lambda r: NOW - datetime.fromisoformat(r["created"].replace("Z", "+00:00"))    # noqa: E731
        repos[-1].update(tokens=tsum(r["tokens"] for r in mine),
                         tokens_7d=tsum(r["tokens"] for r in mine if age(r) < timedelta(days=7)),
                         tokens_24h=tsum(r["tokens"] for r in mine if age(r) < timedelta(days=1)), alerts=[])
    by = {r["project"]: r for r in repos}
    by["mast"]["tokens"] = dict(by["mast"]["tokens"], **tok(1_400_000_000, sessions=40))
    by["ccbridge"]["alerts"] = [{"kind": "burn", "level": "warn", "value": 84_000_000,
                                 "text": "84M tokens in 24 h, 4.1x its usual day"}]
    by["labhand"]["alerts"] = [{"kind": "cache", "level": "warn", "value": 0.82,
                                "text": "cache hit 82% (7 d), below 90%"}]
    repos.sort(key=lambda r: r["updated"], reverse=True)
    needs = [
        {"run": PAGE, "project": "ccbridge", "kind": "question", "node": "P1.S1", "text": "fake DOM or jsdom for the node tests?"},
        {"run": PAGE, "project": "ccbridge", "kind": "verify", "node": "P2", "text": "P2 waits for verification: security checks"},
        {"run": PAGE, "project": "ccbridge", "kind": "proposal", "node": "P4", "text": "Proposed problem: flaky timing tests under load"},
        {"run": REVIEW, "project": "ccbridge", "kind": "job_ended", "node": None, "text": "the review job ended and needs you"},
    ]
    for n in needs:
        n["who"] = "orchestrator"
    needs = [{"run": PAGE, "project": "ccbridge", "kind": "decision", "node": None, "who": "ve",
              "text": "Publish the board page on GitHub Pages?"},
             {"run": REVIEW, "project": "ccbridge", "kind": "decision", "node": None, "who": "ve",
              "text": "Delete the old review data outside the repo?"}] + needs
    # hostile rows the page must drop: bad ids, a need pointing nowhere valid
    rs.append(dict(rs[-1], id="../etc/passwd"))
    rs.append(dict(rs[-1], id="javascript:alert(1)"))
    needs.append({"run": "../x", "project": "ccbridge", "kind": "question", "node": None, "who": "ve", "text": "dropped"})
    usage = {"total_7d": tsum(r["tokens_7d"] for r in repos),
             "by_repo": [{"project": r["project"], "total_7d": r["tokens_7d"]["total"]} for r in repos]}
    return {"schema": "ccbridge.runs/2", "generated": GEN, "slots": {"running": 4, "max": 8}, "repos": repos,
            "runs": rs, "needs": needs, "usage": usage}


def ev(id, summary, kind="output", content="", truncated=False, ref="", ts=None, dup=None):
    return {"id": id, "summary": summary, "ref": ref, "dup": dup, "kind": kind, "ts": ts, "content": content,
            "truncated": truncated}


def node(id, kind, parent, title, status, **kw):
    n = {"id": id, "kind": kind, "parent": parent, "title": title, "status": status, "source": kw.pop("source", "worker"),
         "priority": 0, "rationale": "", "reason": "", "assumption": "", "candidate": "", "remaining": [], "near": 0,
         "blocked_by": None, "ev": 0, "ev_unique": 0, "evidence": []}
    n.update(kw)
    n["ev"] = n["ev_unique"] = len(n["evidence"])
    return n


def t(**kw):
    return GEN - timedelta(**kw).total_seconds()


def plan_graph():
    probs = [("P1", "P1: wave 1: run board API (read-only JSON, ETag, CSP)", "in_progress"),
             ("P2", "P2: wave 1: run board page (one tab for a whole run)", "in_progress"),
             ("P3", "P3: Wave 1: beacon writes graph.json", "done"),
             ("P4", "P4: wave 2: independent review of the API", "in_progress"),
             ("P5", "P5: wave 2: merge API + page, live check on 8765", "todo"),
             ("P6", "P6: wave 3: flaky / load-sensitive timing tests", "todo"),
             ("P7", "P7: wave 3: Ve approves the screenshots", "done")]
    nodes = [node(i, "problem", None, ti, st, source="orchestrator", rationale="step of the run board plan") for i, ti, st in probs]
    events = [{"ts": t(hours=3), "actor": "orchestrator", "op": "add_node", "node": "P1", "verdict": "lead", "why": "plan created"},
              {"ts": t(hours=1, minutes=40), "actor": "orchestrator", "op": "verify", "node": "P3", "verdict": "accepted",
               "why": "graph.json written and merged"}]
    return {"schema": "beacon.graph/1", "title": "Run board: one page for a whole run", "dir": "/x/" + PLAN,
            "generated": GEN, "integrity": {"ok": True, "why": ""}, "paused": False, "next": "P5", "nodes": nodes,
            "questions": [], "gate": {"stops": 0}, "hard": None, "stops": [], "decisions": [], "events": events}


def task_graph():
    long = "\n".join("line %d of the suite output ...................." % k for k in range(1, 41))
    nodes = [
        node("P1", "problem", None, "P1: the page implements the layout <script>alert(1)</script>", "done",
             source="orchestrator", rationale="the four v3 views", reason="exit 0; its output (last lines):\n39 passed in 0.99s",
             candidate="Run board page in ccbridge/web/", evidence=[
                 ev(1, "Page implemented + tests", content=long, truncated=True, ref="tests/test_web_board.py", ts=t(hours=2)),
                 ev(2, "<img src=x onerror=alert(1)>", kind="note", content="hostile <b>text</b>", ts=t(hours=1, minutes=50))]),
        node("P1.S1", "solution", "P1", "Single-file board.js with injected env", "done", rationale="testable under node",
             evidence=[ev(3, "fake DOM harness", content="harness.js 150 lines", ts=t(hours=2, minutes=10))]),
        node("P1.S1.A1", "approach", "P1.S1", "fake DOM in harness.js", "done"),
        node("P1.S2", "solution", "P1", "jsdom", "dead_end", reason="no npm allowed", assumption="npm may be used"),
        node("P2", "problem", None, "P2: security: no HTML sinks, CSP", "pending_verification", source="orchestrator",
             candidate="all sinks gone; tests -k csp pass", evidence=[ev(4, "csp tests: 11 passed", content="11 passed")]),
        node("P3", "problem", None, "P3: wave 2: CLAUDE.md row", "in_progress", source="orchestrator"),
        node("P4", "problem", None, "P4: flaky timing tests under load", "proposed", rationale="found while verifying P3"),
        node("P9", "problem", None, "P9: weird status", "<b>odd</b>"),
    ]
    events = [
        {"ts": t(hours=2, minutes=55), "actor": "orchestrator", "op": "add_node", "node": "P1", "verdict": "lead", "why": "from spec"},
        {"ts": t(hours=1, minutes=30), "actor": "worker", "op": "propose_done", "node": "P1", "verdict": "proposed", "why": "Run board page"},
        {"ts": t(hours=1, minutes=29), "actor": "beacon", "op": "verify", "node": "P1", "verdict": "accepted", "why": "exit 0"},
        {"ts": t(hours=1, minutes=20), "actor": "worker", "op": "status", "node": "P1.S2", "verdict": "dead_end",
         "why": "no npm allowed | assumption: npm may be used"},
        {"ts": t(minutes=40), "actor": "orchestrator", "op": "answer", "node": "P3", "verdict": "answered", "why": "keep it one line"},
        {"ts": t(minutes=20), "actor": "worker", "op": "propose_problem", "node": "P4", "verdict": "proposed", "why": "flaky timing tests"},
    ]
    stops = [{"ts": t(hours=1), "said": "P1 done, starting P2", "verdict": "continue:workable nodes remain",
              "reply": "Work P2 next."}]
    return {"schema": "beacon.graph/1", "title": "ccbridge run board page", "dir": "/x/" + PAGE, "generated": GEN,
            "integrity": {"ok": True, "why": ""}, "paused": False, "next": "P2", "nodes": nodes,
            "questions": [{"id": 4, "kind": "approach_choice", "node": "P1.S1", "question": "fake DOM or jsdom? <b>x</b>"}],
            "gate": {"stops": 1}, "hard": None, "stops": stops, "decisions": [], "events": events}


def main():
    for name, doc in (("runs.json", runs_doc()), ("plan_graph.json", plan_graph()), ("task_graph.json", task_graph())):
        with open(os.path.join(HERE, name), "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
            f.write("\n")


if __name__ == "__main__":
    main()
