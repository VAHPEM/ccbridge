# -*- coding: utf-8 -*-
"""The administrator's approvals: for the scenarios of the part `merge` (docs/core/spec/merge.md, "Approvals"). A click in the window leaves one row;
here the database's administrator writes that row."""
from batches import CONFIG, folder
from world import REPO, until

CLICKS = dict(CONFIG, approvals={"repo": True}, review_risk_paths={"repo": ["risky/**"]})


def entry(w, t):
    """The task's entry in the queue, {} when it has none."""
    return next((r["doc"] for r in w.sql("SELECT task_id, doc FROM merge_queue") if r["task_id"] == t), {})


def parked(w, t, what="it waits for the administrator"):
    """Waits until the task's entry waits for an approval -> its field `approval`, for the commit its branch is on."""
    def waits():
        a = entry(w, t).get("approval")
        return a if a and a["version"] == head(w, t) else None
    return until(waits, f"{t}: {what}")


def head(w, t):
    return w.sh("git rev-parse HEAD", cwd=folder(w, t)).strip()


def approve(w, t, version=None):
    w.sql(f"INSERT INTO approvals (what, version, person) VALUES ('merge:{t}', '{version or parked(w, t)['version']}', 've')")


def content(w, name):
    """A file's text on main, None when it is not there."""
    there = w.sh(f"git ls-tree -r --name-only main -- '{name}'", cwd=REPO).strip()
    return w.sh(f"git show 'main:{name}'", cwd=REPO) if there else None
