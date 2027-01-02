# -*- coding: utf-8 -*-
"""A change of a risk file merges only after the administrator's click for exactly its commit (docs/core/spec/merge.md, "Approval of risk files")."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import folder, ready, rev, suite, told  # noqa: E402
from byrule import RULE, proven, reviewed  # noqa: E402
from clicks import CLICKS, approve, content, entry, head, parked  # noqa: E402
from marks import checks  # noqa: E402
from merges import landed  # noqa: E402
from world import until  # noqa: E402


def lands(w, title):
    until(lambda: w.tick() and landed(w, title), f"{title} lands after the click")


@checks("MERGE-44")
@pytest.mark.parametrize("name, paths", [("risky/a.txt", ["risky/**"]), ("risky/read.md", ["risky/**"]), ("deploy/a.txt", [])])
def test_a_risk_file_waits_for_the_click_and_a_later_commit_waits_again(name, paths):
    """On a risk path, a text on one, and a file of the guard list that no setting names."""
    with world.World(config=dict(CLICKS, review_risk_paths={"repo": paths})) as w:
        suite(w)
        before = rev(w)
        t = ready(w, "Alpha", **{name: "mine\n"})
        w.cc("merge", "enqueue", t)
        a = parked(w, t)
        assert a["what"] == f"merge:{t}" and a["files"] == [name], a
        w.tick()
        assert rev(w) == before and w.tasks()[t]["status"] != "done", "main moved without the click"
        assert w.cc("approval", "check", a["what"], a["version"], code=1)
        w.sh("echo later > later.txt; git add later.txt; git commit -qm later", cwd=folder(w, t))
        approve(w, t, a["version"])                         # a yes to what it was
        until(lambda: w.tick() and entry(w, t).get("approval", {}).get("version") not in (None, a["version"]), "the new commit waits")
        assert rev(w) == before, "a commit that nobody approved is on main"
        approve(w, t)
        w.cc("approval", "check", f"merge:{t}", parked(w, t)["version"])
        lands(w, "Alpha")
        assert content(w, name) == "mine\n" and content(w, "later.txt") == "later\n"


@checks("MERGE-44")
def test_work_that_a_rule_queued_waits_for_the_click_too():
    with world.World(config=dict(RULE, approvals={"repo": True})) as w:
        suite(w)
        t = proven(w, "Alpha", files={"deploy/big.txt": "x\n" * 150})
        reviewed(w, t)
        until(lambda: w.tick() and entry(w, t).get("approval"), "the rule queued it and it waits")
        w.tick()
        assert not landed(w, "Alpha")
        approve(w, t)
        lands(w, "Alpha")


@checks("MERGE-47")
def test_an_entry_that_waits_for_the_click_holds_up_no_other():
    with world.World(config=CLICKS) as w:
        suite(w)
        t, other = ready(w, "Alpha", **{"risky/a.txt": "mine\n"}), ready(w, "Good")
        w.cc("merge", "enqueue", t)
        parked(w, t)
        w.cc("merge", "enqueue", other)
        until(lambda: landed(w, "Good"), "the harmless one lands")
        parked(w, t, "it waits still")
        assert not landed(w, "Alpha")


@checks("MERGE-48")
@pytest.mark.parametrize("move", ["git mv plain.txt risky/plain.txt", "git mv plain risky/plain"])
def test_an_edit_is_not_carried_to_a_file_that_main_moved_onto_a_risk_path(move):
    """A file, and a folder into which the task puts a new file. The repository asks git to follow moved folders: by itself git would stop there."""
    with world.World(config=CLICKS) as w:
        suite(w, **{"plain.txt": "one\n" * 20, "plain/a.txt": "two\n" * 20, "risky/there.txt": "x\n"})
        mine = {"plain/new.txt": "mine\n"} if "plain.txt" not in move else {"plain.txt": "one\n" * 20 + "mine\n"}
        t = ready(w, "Alpha", **mine)
        w.sh(f"git config merge.directoryRenames true; {move}; git commit -qm moved", cwd=world.REPO)
        r = w.cc("merge", "enqueue", t, code=None)
        if r.code == 0:
            until(lambda: told(w, t) or entry(w, t).get("approval"), "the entry has a result")
        for name in ("risky/plain.txt", "risky/plain/new.txt"):
            assert "mine" not in (content(w, name) or ""), "the edit followed the file onto the risk path"
        assert "conflict" in " ".join([r.out, r.err, *told(w, t)]) or "does not merge" in r.err, r


@checks("MERGE-49")
def test_a_finish_without_the_queue_refuses_what_waits_for_a_click():
    with world.World(config=dict(CLICKS, merge_queue={})) as w:
        suite(w)
        before = rev(w)
        t = ready(w, "Alpha", **{"risky/a.txt": "mine\n"})
        r = w.cc("task", "finish", t, code=1)
        assert "ccbridge merge enqueue" in r.out + r.err, r
        assert rev(w) == before and w.tasks()[t]["status"] != "done"
        looked_at = head(w, t)
        approve(w, t, looked_at)
        w.cc("task", "finish", t)
        assert content(w, "risky/a.txt") == "mine\n"
        assert w.sh(f"git merge-base --is-ancestor {looked_at} main && echo yes", cwd=world.REPO) == "yes\n"
