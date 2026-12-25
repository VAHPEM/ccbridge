#!/usr/bin/env python3
"""Draws the questions to label from the read-only export (record.py export): every k-th of all answered need_info questions, by repository and time.

  sample.py [--n 210]    -> questions-sample.jsonl, sample-old.jsonl keeps an earlier draw"""
import argparse
import hashlib
import json
import pathlib
import sys

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parent), str(pathlib.Path(__file__).resolve().parents[1])]
import common  # noqa: E402
import dossier  # noqa: E402


def folder(task):
    return next((h / "tasks" / task for h in common.homes() if dossier.data(h / "tasks" / task)), None)


def every(rows, n):
    """n of rows, evenly; rows come sorted by (repo, time), so each repo and each stretch of time gets its share."""
    n = min(n, len(rows))
    return [rows[int((i + .5) * len(rows) / n)] for i in range(n)]


def load():
    out = []
    for q in common.read_jsonl("export/questions.jsonl"):
        if q["kind"] != "need_info" or q["status"] != "answered" or not q["answer"]:
            continue
        f = folder(q["run"])
        t = dossier.data(f) if f else {}
        out.append({"id": hashlib.sha256(f"{q['run']}#{q['id']}".encode()).hexdigest()[:10], "task": q["run"], "qid": q["id"],
                    "repo": pathlib.Path(str(t.get("repo") or "unknown")).name, "asked": q["asked_ts"], "answered": q["answered_ts"],
                    "node": f"{q['node_id'] or ''} {q['node_title'] or ''}".strip(), "kind": q["kind"], "question": q["question"],
                    "options": q["options"], "answer": q["answer"], "why": "", "plan": t.get("plan"), "folder": str(f or "")})
    return sorted(out, key=lambda q: (q["repo"], q["asked"]))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--n", type=int, default=210)
    a = p.parse_args()
    rows = load()
    got = every(rows, a.n)
    common.write_jsonl("questions-all.jsonl", rows)
    common.write_jsonl("questions-sample.jsonl", got)
    repos = {}
    for q in rows:
        repos.setdefault(q["repo"], [0, 0])[0] += 1
    for q in got:
        repos[q["repo"]][1] += 1
    print(len(rows), "answered;", len(got), "drawn;", repos)
