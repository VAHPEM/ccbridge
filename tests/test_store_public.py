# -*- coding: utf-8 -*-
"""`task list` / `task show` in the box print `public/*.json` with its age (docs/design/STORE.md 3.1; step 5b): the same words as outside, without
the client or the server, and nothing of a hidden task or another person's private repository. And `box.py` finds a task's tree in the tables."""
import json
import os
import pwd
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

import store_both
import store_cluster
from box_world import real_box, run, world  # noqa: F401  (world: a fixture)
from ccbridge import (box, cli, cli_tasks, config, jobs, orch_base, store, store_plans, store_public, store_tasks, tasks)

ROOT = Path(__file__).resolve().parent.parent
SECRET = "between orchestrators only"


@pytest.fixture(params=store_both.BOTH)
def both(request, world, monkeypatch):  # noqa: F811
    if request.param != "files":
        store_cluster.client()
        shutil.rmtree(world.H / "store")                # the scratch machine's made-up password: the database brings its own
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda *a, **k: None)
    store_tasks._passed.clear()
    with store_both.setting(request.param, str(world.H)) as db:
        world.db = db
        yield world
    store_tasks._passed.clear()


@pytest.fixture
def on(world, monkeypatch):  # noqa: F811
    store_cluster.client()
    shutil.rmtree(world.H / "store")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda *a, **k: None)
    store_tasks._passed.clear()
    with store_both.setting("store", str(world.H)) as db:
        world.db = db
        yield world
    store_tasks._passed.clear()


def new(w, tid, **fields):
    t = tasks.new_task(f"Title of {tid}", task_id=tid, **dict({"repo": str(w.repo), "mode": "beacon", "workdir": str(w.wt), "worktree": True,
                                                              "beacon_run": str(w.H / "runs" / tid)}, **fields))
    t.write("spec.md", "\n".join(f"spec line {i}" for i in range(60)))
    t.append("progress.md", "\n".join(f"progress {i}" for i in range(40)))
    return t


def said(capsys, *argv):
    """What the command says outside a box. The merge suite itself may run in one: then only `in_box` could tell, so it is told."""
    capsys.readouterr()
    with mock.patch.object(store_public, "in_box", return_value=False):
        code = cli.main(list(argv))
    return code, capsys.readouterr().out


def test_store_public_in_box_is_what_a_process_in_a_box_finds(tmp_path, monkeypatch):
    """The one thing `said` replaces: the seal's file is there, or not."""
    monkeypatch.setattr(box, "SEAL_IN", str(tmp_path / "seal.py"))
    assert store_public.in_box() is False
    (tmp_path / "seal.py").write_text("")
    assert store_public.in_box() is True


def boxed(w, *argv, tid="t-own"):
    """The command in a worker's own box, with a word on whether the client was loaded."""
    d = w.H / "jobs" / "j1"
    d.mkdir(parents=True, exist_ok=True)
    (w.H / "runs" / tid).mkdir(parents=True, exist_ok=True)
    b = box.worker(jobs.Job(d), {"cwd": str(w.wt), "beacon_run": str(w.H / "runs" / tid), "task": tid}, config.load())
    code = (f"import sys\nsys.path.insert(0, {str(ROOT)!r})\nfrom ccbridge import cli\ncode = cli.main(sys.argv[1:])\n"
            "print('client:', 'psycopg2' in sys.modules)\nraise SystemExit(code)")
    return run(b, [box.PYTHON, "-c", code, *argv], w.wt)


# --- the same words --------------------------------------------------------------------------------------------------------
@real_box
def test_store_public_the_box_says_what_the_command_says_outside(on, capsys):
    t = new(on, "t-own", holds=["vm"], needs_ve={"question": "which name?", "since": "today"})
    new(on, "t-ended").update(status="done")
    for argv in (("task", "list"), ("task", "list", "--all"), ("task", "show", t.id), ("task", "show", "t-ow", "--tail", "3", "--spec-lines", "2"),
                 ("task", "show", "t-ended"), ("task", "show")):
        store_public.write()
        code, out = said(capsys, *argv)
        got, text, err = boxed(on, *argv)
        first, _, rest = text.partition("\n")
        assert (got, err) == (code, ""), argv
        assert first.startswith("(a copy the board server wrote ") and " s ago, 20" in first
        assert rest == out + "client: False\n", argv


@real_box
def test_store_public_nothing_written_yet_and_a_name_nobody_has(on):
    new(on, "t-own")
    got, out, err = boxed(on, "task", "list")
    assert (got, out) == (0, "no tasks (in the box: the board server has written no public/tasks.json yet)\nclient: False\n"), err
    store_public.write()
    got, out, err = boxed(on, "task", "show", "t-nobody")
    assert got != 0 and "no task matches 't-nobody'" in out + err and "Traceback" not in err


@real_box
def test_store_public_a_worker_sees_a_file_written_after_its_start(on):
    new(on, "t-own")
    d = on.H / "jobs" / "j1"
    d.mkdir(parents=True)
    (on.H / "runs" / "t-own").mkdir(parents=True)
    b = box.worker(jobs.Job(d), {"cwd": str(on.wt), "beacon_run": str(on.H / "runs" / "t-own"), "task": "t-own"}, config.load())
    p = box.popen(b, ["/bin/sh", "-c", f"read go; cat {on.H}/public/tasks.json"], str(on.wt), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    store_public.write()
    assert '"t-own"' in p.communicate("go\n", timeout=60)[0]


def test_store_public_outside_the_box_the_file_is_not_read(on, capsys):
    new(on, "t-own")
    store_public.write()
    new(on, "t-later")
    out = said(capsys, "task", "list")[1]
    assert "t-later" in out and "copy" not in out


# --- what is in it -----------------------------------------------------------------------------------------------------------
def everything(w):
    return {p.name: json.loads(p.read_text()) for p in sorted((w.H / "public").glob("*.json"))}


def test_store_public_field_by_field(on):
    t = new(on, "t-own", pending_note=SECRET, ledger_token=SECRET, review_need={"x": SECRET})
    store_public.write()
    got = everything(on)
    assert set(got) == {"tasks.json", "merge.json", "resources.json", "task-t-own.json"}
    assert set(got["tasks.json"]) == {"format", "written", "tasks"}
    assert got["tasks.json"]["tasks"] == [{"id": t.id, "final": False, "line": cli_tasks.list_line(t)}]
    doc = got["task-t-own.json"]
    assert set(doc) == {"format", "written", "id", "head", "spec", "decisions", "progress", "end"}
    assert (doc["head"], doc["end"]) == tuple(cli_tasks.show_parts(config.load(), t)[k] for k in ("head", "end"))
    assert doc["spec"].splitlines() == t.read("spec.md").splitlines()
    assert SECRET not in json.dumps(got)


def shown_in_box(capsys, tid):
    """What the command in a cut spec's hint (`contract.spec_text`) prints of the spec, from the file."""
    capsys.readouterr()
    with mock.patch.object(store_public, "in_box", return_value=True):
        assert cli.main(["task", "show", tid, "--spec-lines", "9999"]) == 0
    return capsys.readouterr().out.split("\nSPEC (head):\n")[1].split("\nDECISIONS (tail):\n")[0]


def test_store_public_a_long_spec_is_whole_with_its_last_round_note(on, capsys):
    t = new(on, "t-own")
    t.write("spec.md", "\n".join(f"requirement {i} " + "x" * 50 for i in range(900)))
    t.append("spec.md", "\n## Round 2\nTHE-NOTE")
    store_public.write()
    assert shown_in_box(capsys, t.id).splitlines() == t.read("spec.md").splitlines()


def test_store_public_files_cut_the_old_way_are_behind(on, monkeypatch):
    from ccbridge import store_board
    new(on, "t-own")
    revs = store_board.revisions()
    monkeypatch.setattr(store_public, "CUT", store_public.CUT - 1)
    store_public.write(revs=revs)
    assert store_public.behind(revs) == set()
    monkeypatch.undo()
    assert store_public.behind(revs) == {"t-own"}


def test_store_public_a_spec_over_the_character_limit_says_that_it_is_cut(on, capsys):
    t = new(on, "t-own")
    for size, cut in ((store_public.LONGEST, False), (store_public.LONGEST + 1, True)):
        t.write("spec.md", "x" * size)
        store_public.write()
        got = shown_in_box(capsys, t.id).splitlines()
        assert got[0] == "x" * store_public.LONGEST
        assert [x.startswith(f"… (cut at {store_public.LONGEST} characters") for x in got[1:]] == [True] * cut


def test_store_public_hidden_tasks_and_private_repositories_of_others_are_not_in_it(on):
    seen, gone, theirs = (new(on, x, repo=str(on.user / r)) for x, r in (("t-seen", "a"), ("t-gone", "b"), ("t-theirs", "c")))
    store_public.write()
    assert {"task-t-gone.json", "task-t-theirs.json"} <= set(everything(on))
    store_plans.hide(gone, "forgotten")
    on.db.admin("INSERT INTO people (id, name, account, slots) VALUES ('p2', 'Second', 'x-second', 1)")
    on.db.admin("UPDATE people SET account = %s WHERE id = 've'", (pwd.getpwuid(os.getuid()).pw_name,))
    on.db.admin("UPDATE tasks SET person = 'p2' WHERE id = 't-theirs'")
    on.db.admin("UPDATE repos SET person = 'p2' WHERE key = (SELECT repo FROM tasks WHERE id = 't-theirs')")
    store_public.write(changed=[])                      # their files go, whatever changed
    assert set(everything(on)) == {"tasks.json", "merge.json", "resources.json", "task-t-seen.json"}
    assert not {"t-gone", "t-theirs"} & {r["id"] for r in everything(on)["tasks.json"]["tasks"]} and "t-theirs" not in json.dumps(everything(on))


def test_store_public_only_what_changed_is_written_again(on):
    a, b = new(on, "a"), new(on, "b")
    b.update(status="done")
    store_public.write()
    old = everything(on)
    a.append("progress.md", "more")
    b.append("progress.md", "more")
    store_public.write()                                # the open one; the ended one has its file
    now = everything(on)
    assert "more" in now["task-a.json"]["progress"] and now["task-b.json"] == old["task-b.json"]
    store_public.write(changed=["b"])
    assert "more" in everything(on)["task-b.json"]["progress"] and everything(on)["task-a.json"] == now["task-a.json"]


def test_store_public_a_worker_writes_none(on, monkeypatch):
    new(on, "t-own")

    def refuse():
        raise orch_base.OrchestratorError("inside a worker")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", refuse)
    with pytest.raises(orch_base.OrchestratorError, match="inside a worker"):
        store_public.write()
    assert not (on.H / "public").exists()


def test_store_public_store_off_writes_nothing(world):  # noqa: F811
    new(world, "t-own")
    store_public.write()
    assert not (world.H / "public").exists()


@real_box
def test_store_public_store_off_again_the_box_reads_the_files(on, capsys):
    new(on, "t-before")
    store_public.write()
    p = on.H / "config.json"
    p.write_text(json.dumps(dict(json.loads(p.read_text()), store="off", door="off")))
    assert not tasks.on()
    code, out, err = boxed(on, "task", "list", tid="t-none")
    assert (code, out) == (0, "no tasks\nclient: False\n"), err
    new(on, "t-own")
    for argv in (("task", "list"), ("task", "show", "t-own")):
        want = said(capsys, *argv)
        got, out, err = boxed(on, *argv)
        assert (got, out) == (want[0], want[1] + "client: False\n"), err


@pytest.mark.parametrize("ago, words", [(5, "5 s ago"), (-50, "0 s ago"), (600, "10 min ago"), (90000, "25 h ago")])
def test_store_public_age(ago, words):
    assert words in store_public.age({"written": time.time() - ago - (0.1 if ago > 0 else 0)})


@pytest.mark.parametrize("text", ["{", "[]", '{"format": 2, "written": 1, "tasks": []}', '{"format": 1, "tasks": []}'])
def test_store_public_a_file_it_cannot_read(world, text, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(store_public, "in_box", lambda: True)
    world.file(world.H / "public" / "tasks.json", text)
    assert cli.main(["task", "list"]) != 0
    err = capsys.readouterr()
    assert "another version" in err.err + err.out


# --- box.py finds the tree under review ---------------------------------------------------------------------------------------
def test_store_public_box_finds_the_trees(both):
    w = both
    impl, rev = new(w, "t-impl", workdir=str(w.other)), new(w, "t-rev", review_of="t-impl")
    assert box.task("t-impl")["workdir"] == str(w.other) and box.task("t-none") == box.task("../x") == box.task(None) == {}
    assert box.task_paths(rev.id) == ([str(rev.dir), str(impl.dir / "reviews"), str(impl.dir / "spec.md"), str(w.other)], [str(w.other)])
    assert box.task_at(str(w.other)) == "t-impl" and box.task_at(str(w.wt)) == "t-rev" and box.task_at(str(w.repo)) == ""
    assert box.run_tree(impl.data["beacon_run"]) == str(w.other) and box.run_tree(str(w.H / "runs" / "none")) == ""


@real_box
def test_store_public_a_reviewer_reads_the_tree_under_review(both):
    new(both, "t-impl", workdir=str(both.other))
    new(both, "t-own", review_of="t-impl")
    d = both.H / "jobs" / "j1"
    d.mkdir(parents=True)
    (both.H / "runs" / "t-own").mkdir(parents=True)
    b = box.worker(jobs.Job(d), {"cwd": str(both.wt), "beacon_run": str(both.H / "runs" / "t-own"), "task": "t-own"}, config.load())
    assert run(b, ["cat", both.other / "a.py"])[:2] == (0, "x = 1\n")


def test_store_public_store_down_is_no_box(on):
    new(on, "t-impl")
    with mock.patch.object(store_tasks, "rows", side_effect=store.Down("the store is down")):
        for look in (lambda: box.task("t-impl"), lambda: box.task_at(str(on.wt)), lambda: box.run_tree("/x")):
            with pytest.raises(box.BoxError, match="the store is down"):
                look()


def test_store_public_start_of_config_loads_no_task_code():
    p = subprocess.run([sys.executable, "-c", "import sys, ccbridge.config\nprint([m for m in sys.modules if m.startswith('ccbridge.')])"],
                       capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=str(ROOT)))
    assert "ccbridge.tasks" not in p.stdout and "ccbridge.store" not in p.stdout, p.stdout + p.stderr


def test_store_public_measuring_tools_read_through_the_task(both, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tests" / "tools"))
    import dossier
    t = new(both, "t-own")
    assert dossier.data(t.dir) == t.data and dossier.text(t.dir, "spec.md") == t.read("spec.md")
    old = both.tmp / "old-home" / "tasks" / "t-own"                 # the same id in a home of another machine: its files
    both.file(old / "task.json", '{"title": "of old"}')
    both.file(old / "spec.md", "old")
    assert (dossier.data(old), dossier.text(old, "spec.md"), dossier.text(old, "none.md"), dossier.data(old.parent)) == ({"title": "of old"}, "old", "", {})
