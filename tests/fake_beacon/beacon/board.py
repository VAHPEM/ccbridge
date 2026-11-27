"""Fake beacon.board: writes <run>/graph.json (Contract A's shape: problem nodes and open questions)."""
import json
import os


def write_board(L):
    path = os.path.join(L.run, "graph.json")
    if os.environ.get("FAKE_BEACON_GRAPH_LS"):      # which files the graph command saw in its run dir
        with open(os.environ["FAKE_BEACON_GRAPH_LS"], "a") as fh:
            fh.write(json.dumps(sorted(os.listdir(L.run))) + "\n")
    doc = {"schema": "beacon.graph/1", "dir": L.run,     # like beacon's board: `dir` is the run it read
           "nodes": [{"id": p["id"], "kind": "problem", "status": p["status"], "title": p["title"]}
                     for p in L.problems()],
           "questions": [{"id": q.get("id"), "node": q.get("node"), "question": q.get("question")}
                         for q in L.questions("open")]}
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(doc, fh)
    os.replace(tmp, path)
    return path
