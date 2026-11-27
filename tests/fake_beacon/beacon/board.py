"""Fake beacon.board: writes <run>/graph.json (Contract A's shape: problem nodes and open questions)."""
import json
import os


def write_board(L):
    path = os.path.join(L.run, "graph.json")
    doc = {"schema": "beacon.graph/1",
           "nodes": [{"id": p["id"], "kind": "problem", "status": p["status"], "title": p["title"]}
                     for p in L.problems()],
           "questions": [{"id": q.get("id"), "node": q.get("node"), "question": q.get("question")}
                         for q in L.questions("open")]}
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(doc, fh)
    os.replace(tmp, path)
    return path
