"""Fake beacon.board: writes <run>/graph.html listing the problems and their statuses."""
import os


def write_board(L):
    path = os.path.join(L.run, "graph.html")
    rows = "".join(f"<li>{p['id']} [{p['status']}] {p['title']}</li>" for p in L.problems())
    with open(path, "w") as fh:
        fh.write(f"<html><body><ul>{rows}</ul></body></html>")
    return path
