#!/usr/bin/env python3
"""What went between the nodes, from the files that are open to a worker: decisions.md, reviews, jobs, orchestrators' messages.

  record.py count        the table: kind, how often, how long it waited; reads every record home there is (common.homes)
  record.py export [ROOT ...]    copies what the test needs out of every ROOT/<run>/ledger.db (default ~/beacon-runs), opened read only,
                         to export/{events,questions,nodes}.jsonl (private); a run that stands in two roots: the first one's
  record.py ledgers      the same from that export of all ledgers: kind, runs, how often, how long until it was dealt with
  record.py questions    every answered question of decisions.md -> questions.jsonl (private)"""
import collections
import datetime
import hashlib
import json
import pathlib
import re
import sqlite3
import sys

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parent), str(pathlib.Path(__file__).resolve().parents[1])]
import common  # noqa: E402
import dossier  # noqa: E402

KEPT = ("id", "node_id", "problem_id", "kind", "status", "why", "result", "reason", "title", "ok", "accepted")     # of an event's payload
HEAD = re.compile(r"^## (\S+) · (.*)$", re.M)


def when(ts):
    try:
        return datetime.datetime.fromisoformat(re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", ts)).timestamp()
    except ValueError:
        return None


def entries(text):
    """decisions.md -> [(ts, heading, body)] in order."""
    heads = list(HEAD.finditer(text))
    return [(when(h[1]), h[2].strip(), text[h.end():n].strip())
            for h, n in zip(heads, [x.start() for x in heads[1:]] + [len(text)]) if when(h[1])]


def kind(heading):
    m = re.match(r"(answer|verify|reopen|accept problem|reject problem|reject|problem add|review new|review apply|review skip|"
                 r"set verify|merge enqueue|task new|task finish|task abandon|continue|ask-ve|plan \w+|\w+)", heading)
    return m[1] if m else "other"


def answered(task, repo, text):
    out = []
    for ts, head, body in entries(text):
        m = re.match(r"answer #(\d+)\s*(\S*)", head)
        q = re.search(r"^Q \((\w+)\): (.*?)^A: (.*?)(?:^Why: (.*))?\Z", body, re.M | re.S)
        if m and q:
            out.append({"id": hashlib.sha256(f"{task}#{m[1]}".encode()).hexdigest()[:10], "task": task, "repo": repo, "qid": int(m[1]),
                        "answered": ts, "node": m[2], "kind": q[1], "question": q[2].strip(), "answer": q[3].strip(),
                        "why": (q[4] or "").strip()})
    return out


def folders(name):
    """The folders in <home>/<name> of every home; one that stands in two homes (records that were moved) counts once."""
    seen = {}
    for h in common.homes():
        for d in sorted((h / name).iterdir()) if (h / name).is_dir() else ():
            seen.setdefault(d.name, d)
    return [seen[k] for k in sorted(seen)]


def tasks():
    for d in folders("tasks"):
        if said := dossier.text(d, "decisions.md"):
            t = dossier.data(d)
            yield d.name, pathlib.Path(str(t.get("repo") or t.get("repo_path") or "?")).name, said, t


def messages():
    """Every home's orch/messages.jsonl, a line that stands in two of them once."""
    lines = {}
    for h in common.homes():
        f = h / "orch/messages.jsonl"
        if f.exists():
            here = collections.Counter(x for x in f.read_text().splitlines() if x.strip())
            for x, k in here.items():
                lines[x] = max(lines.get(x, 0), k)
    return [json.loads(x) for x, k in lines.items() for _ in range(k)]


def dist(v):
    v = sorted(v)
    return f"median {v[len(v) // 2] / 60:.1f} min, p90 {v[int(len(v) * .9)] / 60:.1f} min, longest {v[-1] / 60:.0f} min (n={len(v)})" if v else "-"


def count():
    n, wait, days = collections.Counter(), collections.defaultdict(list), collections.Counter()
    found = 0
    for _, _, text, _ in tasks():
        found += 1
        for ts, head, body in entries(text):
            n[kind(head)] += 1
            days[datetime.date.fromtimestamp(ts).isoformat()] += 1
            t = re.search(r"trigger=([a-z ]+).*job_end_s=(\d+)", body)
            if t:
                wait["ended job, until continued after " + t[1].strip()].append(int(t[2]))
    ends = collections.Counter()
    for p in folders("jobs"):
        try:
            m = json.loads((p / "meta.json").read_text())
        except (OSError, ValueError):
            continue
        if (p / "result.json").exists():
            ends["job ended: " + str(m.get("status"))] += 1
    msgs = collections.Counter("orchestrator message: " + str(m.get("kind")) for m in messages())
    print(f"{len(common.homes())} record homes: {found} tasks with a decisions.md, {sum(ends.values())} ended jobs, "
          f"{sum(msgs.values())} orchestrator messages")
    print("days:", dict(sorted(days.items())))
    for c in (n, ends, msgs):
        for k, v in c.most_common():
            print(f"{v:5}  {k}")
    for k, v in sorted(wait.items()):
        print(f"{k}: {dist(v)}")


def read_ledger(db):
    """One run's (nodes, events, questions). immutable: no lock, no -wal or -shm file beside it, nothing written; what a live run has
    only in its -wal is therefore not seen."""
    run = db.parent.name
    c = sqlite3.connect(db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        c.row_factory = sqlite3.Row
        nodes = {r["id"]: dict(r, run=run) for r in c.execute("SELECT id, kind, parent, title, rationale, status, source, reason FROM nodes")}
        events, asked, answers = [], {}, {}
        for r in c.execute("SELECT seq, ts, actor, type, payload FROM events ORDER BY seq"):
            p = json.loads(r["payload"] or "{}")
            q = p.get("id") or p.get("question_id") or p.get("qid")
            if r["type"] == "ask":
                asked[q] = r["ts"]
            elif r["type"] == "answer":
                answers[q] = (r["ts"], r["actor"])
            events.append({"run": run, "seq": r["seq"], "ts": r["ts"], "actor": r["actor"], "type": r["type"],
                           **{k: v[:300] if isinstance(v, str) else v for k, v in p.items() if k in KEPT}})
        asks = []
        for r in c.execute("SELECT id, node_id, kind, question, options, status, answer FROM questions"):
            ts, who = answers.get(r["id"], (None, None))
            asks.append(dict(r, run=run, asked_ts=asked.get(r["id"]), answered_ts=ts, answered_by=who,
                             node_title=nodes.get(r["node_id"], {}).get("title")))
        return list(nodes.values()), events, asks
    finally:
        c.close()


def export(*roots):
    dbs, bad, got = {}, [], ([], [], [])
    for root in roots or ("~/beacon-runs",):
        for db in sorted(pathlib.Path(root).expanduser().glob("*/ledger.db")):
            dbs.setdefault(db.parent.name, db)
    if not dbs:
        raise SystemExit("no ledger found; an earlier export stays as it is")
    for run, db in dbs.items():
        try:
            for have, new in zip(got, read_ledger(db)):
                have.extend(new)
        except (sqlite3.Error, ValueError) as e:
            bad.append(f"{run} ({type(e).__name__}: {e})")
    for name, rows in zip(("nodes", "events", "questions"), got):
        common.write_jsonl(f"export/{name}.jsonl", rows)
    print(f"{len(dbs) - len(bad)} runs, {len(got[2])} questions, {len(got[1])} events, {len(got[0])} nodes")
    if bad:
        raise SystemExit(f"{len(bad)} ledgers could not be read and are missing: " + "; ".join(bad))


def waits(events):
    """One run's events in order -> [(kind, seconds until it was dealt with or None)]."""
    out, candidate, problem, asked, ended = [], {}, {}, [], None
    for e in events:
        t, who, n, ts = e["type"], e["actor"], e.get("id"), e["ts"]
        if ended and who in ("orchestrator", "human") or ended and t == "session_start":
            out.append((ended[0], ts - ended[1]))
            ended = None
        if t == "propose_done" and who == "worker":
            candidate[n] = [ts, False]
        elif t == "verify" and who == "verifier":
            out.append(("candidate, checked by a command: " + ("passed" if e.get("accepted") else "failed"), ts - candidate.get(n, [ts])[0]))
            candidate.pop(n, None)
        elif t in ("verify", "reopen") and n in candidate:
            out.append(("candidate, checked by hand: " + ("accepted" if t == "verify" and e.get("accepted") else "sent back"),
                        ts - candidate.pop(n)[0]))
        elif t == "propose_problem" and who == "worker":
            problem[n] = ts
        elif t in ("accept_problem", "reject_problem") and n in problem:
            out.append(("problem proposed by a worker: " + t.split("_")[0] + "ed", ts - problem.pop(n)))
        elif t == "watch_end":
            ended = ("job stopped: " + str(e.get("why")), ts)
    out += [("candidate, checked by hand: never decided", None)] * len(candidate)
    out += [("problem proposed by a worker: never decided", None)] * len(problem)
    return out + ([(ended[0], None)] if ended else [])


def ledgers():
    runs, got = collections.defaultdict(list), collections.defaultdict(list)
    for e in common.read_jsonl("export/events.jsonl"):
        runs[e["run"]].append(e)
    for r in runs.values():
        for k, s in waits(sorted(r, key=lambda e: e["seq"])):
            got[k].append(s)
    for q in common.read_jsonl("export/questions.jsonl"):
        got[f"question {q['kind']}: {q['status']}"].append(q["answered_ts"] - q["asked_ts"] if q["answered_ts"] else None)
    print(len(runs), "runs")
    for k, v in sorted(got.items(), key=lambda x: -len(x[1])):
        print(f"{len(v):5}  {k}: {dist([s for s in v if s is not None])}")


def questions():
    rows = [q for name, repo, text, _ in tasks() for q in answered(name, repo, text)]
    common.write_jsonl("questions-decisions.jsonl", rows)
    print(len(rows), collections.Counter(r["kind"] for r in rows), collections.Counter(r["repo"] for r in rows))


if __name__ == "__main__":
    {"count": count, "export": export, "ledgers": ledgers, "questions": questions}[sys.argv[1]](*sys.argv[2:])
