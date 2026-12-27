# -*- coding: utf-8 -*-
"""`ccbridge find` for a worker: the runner gives its job the model's address, in the real box too; untrusted and lab work gets none and is
refused; a reviewer looks in the tree under review; only a loopback address is ever used."""
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from box_world import git, real_box, world  # noqa: E402,F401  (world: a fixture)
from find_world import NAME, ROOT, Model, address, ask, command, place, put, repo  # noqa: E402
from test_box_starts import OK, mark, started  # noqa: E402

from ccbridge import box, cli, cli_find, config, eureka_role, find, find_tree, logs, runner  # noqa: E402

Q = "Where is the brake pulled?"
LABS = ({"allow_labhand": True},)
UNTRUSTED = ({"mast": True}, {"untrusted": True}, {"mast_auto": {"reasons": ["x"]}})
SEATS = "mkdir -p seat0 seat1 seat2 seat3\n"
CMD = SEATS + "%s '%s' > got.txt 2> err.txt; echo $? >> got.txt" % (shlex.join(command(["seat%d" % i for i in range(4)])), Q)


class Job:
    def __init__(self, **meta):
        self.meta = meta


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cli_find, "_age", lambda: 0.0)
    return dict(config.DEFAULTS, support_model_url="http://127.0.0.1:9", support_model_name=NAME)


def test_find_the_runner_gives_the_address(cfg):
    env = find.for_job(Job(cwd="/w"), {"cfg": cfg}, {find.VAR: "the caller's", "A": "1"})
    assert env.pop("A") == "1" and json.loads(env.pop(find.VAR)) == {
        "url": "http://127.0.0.1:9", "name": NAME, "tree": "/w", "own": "/w", "links": cfg["worktree_links"]} and not env


@pytest.mark.parametrize("meta", LABS + UNTRUSTED)
def test_find_lab_and_untrusted_jobs_get_no_address(cfg, monkeypatch, meta):
    env = {find.VAR: "the caller's"}
    assert find.for_job(Job(cwd="/w", **meta), {"cfg": cfg}, dict(env)) == {}
    monkeypatch.setattr(box, "task", lambda t: meta if t == "t-1" else {})            # by its task alone
    assert find.for_job(Job(cwd="/w", task="t-1"), {"cfg": cfg}, dict(env)) == {}
    monkeypatch.setattr(box, "task", lambda t: {"t-r": {"review_of": "t-1"}, "t-1": dict(meta, workdir="/i")}.get(t, {}))
    assert find.for_job(Job(cwd="/w", task="t-r"), {"cfg": cfg}, dict(env)) == {}


def test_find_callers_variable_is_dropped(cfg):
    """Of whoever starts the job: replaced by the runner's, or gone where the job gets none."""
    stale = {find.VAR: address(None, "/", url="http://10.0.0.5:8000")}
    assert json.loads(find.for_job(Job(cwd="/w"), {"cfg": cfg}, dict(stale))[find.VAR])["url"] == "http://127.0.0.1:9"
    for state, meta in (({"cfg": dict(cfg, support_model_url="")}, {}), ({}, {}), ({"cfg": cfg}, {"untrusted": True})):
        assert find.for_job(Job(cwd="/w", **meta), state, dict(stale)) == {}


def test_find_other_address_is_refused(cfg, tmp_path, monkeypatch, capsys):
    """Only a loopback address: no job gets another one, and one in the variable is not asked."""
    monkeypatch.chdir(repo(tmp_path / "r"))
    monkeypatch.setattr(find.localmodel, "_ask", lambda *a, **k: pytest.fail("asked"))
    for url in ("", "http://10.0.0.5:8000", "http://example.invalid", "http://a@127.0.0.1:1", "ftp://127.0.0.1"):
        assert find.for_job(Job(cwd="/w"), {"cfg": dict(cfg, support_model_url=url)}, {find.VAR: "x"}) == {}, url
        monkeypatch.setenv(find.VAR, address(None, tmp_path / "r", url=url or "x"))
        assert cli.main(["find", Q]) == 1 and capsys.readouterr().out.startswith("not found: "), url


def test_find_worker_may_run_it(tmp_path):
    """A process with a job's kill tag: `find` answers, the gate of the orchestrator's commands refuses it."""
    r = repo(tmp_path / "r")
    with Model([place()]) as m:
        code, out, err, _ = ask(tmp_path, m, r, Q, CCBRIDGE_KILL_TAG="ccb-test")
        assert (code, out) == (0, "cart.py:4: def pull_brake(wheel):\n"), err
    env = dict(os.environ, CCBRIDGE_HOME=str(tmp_path / "home"), CCBRIDGE_KILL_TAG="ccb-test")
    p = subprocess.run([sys.executable, "-c", "from ccbridge import orch_base; orch_base.refuse_inside_worker()"], cwd=str(ROOT), env=env,
                       capture_output=True, text=True, timeout=60)
    assert p.returncode and "refused: " in p.stderr, p.stderr           # the same process is a worker for the gate


def test_find_a_job_starts_whatever_goes_wrong(cfg, monkeypatch):
    def down(_tid):
        raise box.BoxError("the store does not answer")
    monkeypatch.setattr(box, "task", down)
    assert find.for_job(Job(cwd="/w", task="t"), {"cfg": cfg}, {find.VAR: "x", "A": "1"}) == {"A": "1"}
    assert find.for_job(Job(cwd="/w"), {}, {}) == {}


def test_find_is_wired_into_the_runner():
    import inspect
    text = inspect.getsource(runner.spawn_child)
    assert text.index("localmodel.child_env") < text.index("find.for_job(job, state, env)") < text.index("Popen")
    assert find.VAR not in config._ENV


def test_find_in_a_pane_takes_the_config(cfg, tmp_path, monkeypatch, capsys):
    r = repo(tmp_path / "r")
    monkeypatch.chdir(r)
    monkeypatch.delenv(find.VAR, raising=False)
    monkeypatch.setattr(logs, "identity", lambda: ("pane 1", None))
    with Model([place()]) as m:
        put(tmp_path / "home" / "config.json", json.dumps({"support_model_url": m.url, "support_model_name": NAME}))
        assert cli.main(["find", Q]) == 0 and capsys.readouterr().out.startswith("cart.py:4: ")
        monkeypatch.setattr(logs, "identity", lambda: ("worker", None))             # a worker without an address never falls back to it
        assert cli.main(["find", Q]) == 2 and len(m.seen) == 1
    got = capsys.readouterr()
    assert "given no address" in got.err and "aiku" not in got.err + got.out
    put(tmp_path / "home" / "config.json", "{}")
    monkeypatch.setattr(logs, "identity", lambda: ("pane 1", None))
    assert cli.main(["find", Q]) == 1 and "not set up" in capsys.readouterr().out


def refused(tmp_path, monkeypatch, capsys, meta):
    """Whatever address it has: the worktree's name says which task it is."""
    monkeypatch.chdir(tmp_path / "t-1")
    monkeypatch.setattr(box, "task", lambda t: meta if t == "t-1" else {})
    with Model([place()]) as m:
        monkeypatch.setenv(find.VAR, address(m, tmp_path / "t-1"))
        assert cli.main(["find", Q]) == 2 and m.seen == [], meta
    got = capsys.readouterr()
    assert "not for untrusted work: use rg" in got.err and "aiku" not in got.err + got.out, meta


def test_find_untrusted_task_is_refused(cfg, tmp_path, monkeypatch, capsys):
    repo(tmp_path / "t-1")
    for meta in UNTRUSTED:
        refused(tmp_path, monkeypatch, capsys, meta)


def nested(tmp_path, monkeypatch, capsys, expect, **task):
    """From a repository inside the folder of a task, with the dossier in ccbridge's home."""
    inner = tmp_path / "w" / "sample"
    if not inner.exists():
        repo(inner)
    put(tmp_path / "home" / "tasks" / "t-7" / "task.json", json.dumps(dict({"id": "t-7", "workdir": str(tmp_path / "w")}, **task)))
    monkeypatch.chdir(inner)
    with Model([place()]) as m:
        monkeypatch.setenv(find.VAR, address(m, inner))
        assert cli.main(["find", Q]) == expect and len(m.seen) == (expect == 0), task
    got = capsys.readouterr()
    assert ("not for untrusted work: use rg" in got.err) == (expect == 2) and "aiku" not in got.err + got.out


def test_find_untrusted_nested_repository_is_refused(cfg, tmp_path, monkeypatch, capsys):
    """Found by the task's `workdir` (its name says nothing here) and by the name of a folder above."""
    for meta in LABS + UNTRUSTED:
        nested(tmp_path, monkeypatch, capsys, 2, worktree=True, status="done", **meta)
        nested(tmp_path, monkeypatch, capsys, 2, worktree=False, status="running", **meta)
    nested(tmp_path, monkeypatch, capsys, 0, worktree=False, status="done", untrusted=True)       # a main checkout is free again
    nested(tmp_path, monkeypatch, capsys, 0, worktree=True)
    inner = repo(tmp_path / "t-1" / "sample")
    monkeypatch.chdir(inner)
    monkeypatch.setattr(box, "task", lambda t: {"untrusted": True} if t == "t-1" else {})
    with Model([place()]) as m:
        monkeypatch.setenv(find.VAR, address(m, inner))
        assert cli.main(["find", Q]) == 2 and m.seen == []


def test_find_untrusted_is_refused_before_git(cfg, tmp_path, monkeypatch, capsys):
    """Its own git config could make git wait until the time is up, and that answer names Haiku. So for the caller's folder and the tree it is given."""
    own, tree = repo(tmp_path / "own"), repo(tmp_path / "t-1")
    monkeypatch.setattr(box, "task", lambda t: {"untrusted": True} if t == "t-1" else {})
    asked, real = [], find_tree.git
    monkeypatch.setattr(find_tree, "git", lambda folder, *a: asked.append(str(folder)) or real(folder, *a))
    for folder in (tree, own):
        monkeypatch.chdir(folder)
        with Model([place()]) as m:
            monkeypatch.setenv(find.VAR, address(m, tree))
            assert cli.main(["find", Q]) == 2 and m.seen == []
        got = capsys.readouterr()
        assert "not for untrusted work: use rg" in got.err and "aiku" not in got.err + got.out
    assert str(tree) not in asked and str(own) in asked


def test_find_lab_task_is_refused(cfg, tmp_path, monkeypatch, capsys):
    repo(tmp_path / "t-1")
    for meta in LABS:
        refused(tmp_path, monkeypatch, capsys, meta)


def test_find_the_two_roots_are_the_only_ones(cfg, tmp_path, monkeypatch, capsys):
    """A reviewer's own worktree is the old code: from there the tree under review is meant."""
    own, tree, else_ = repo(tmp_path / "own", sub__a_py="x = 1\n"), repo(tmp_path / "tree", sub__a_py="def new_brake():\n"), repo(tmp_path / "else")
    with Model([place("sub/a_py", 1, "def new_brake():")]) as m:
        monkeypatch.setenv(find.VAR, address(m, tree, own))
        for cwd, args in ((own, []), (tree, []), (own / "sub", ["a_py"]), (own, [str(tree / "sub")])):
            monkeypatch.chdir(cwd)
            assert cli.main(["find", Q, *args]) == 0 and capsys.readouterr().out == "sub/a_py:1: def new_brake():\n"
        n = len(m.seen)
        monkeypatch.chdir(own)
        assert cli.main(["find", Q, str(own / "cart.py")]) == 2          # the old code by its full path
        monkeypatch.chdir(else_)
        assert cli.main(["find", Q]) == 2 and len(m.seen) == n and "not the tree of this job" in capsys.readouterr().err


def test_find_eureka_pane_may_run_it():
    assert "find" in eureka_role.READS and "find" in eureka_role.OVERVIEW_OK


@real_box
def test_find_works_in_the_real_box(world):  # noqa: F811
    """The worker sees no config.json, finds its place, and nothing of ccbridge's home or the tree changed but its own output."""
    with Model([place("a.py", 1, "x = 1")]) as m:
        world.set(box="on", support_model_url=m.url, support_model_name=NAME)
        job = started(world, mark(world) + " > where.txt\n" + CMD.replace(Q, "where is x = 1") + OK)
        assert job.status() == "done", job.p("stderr.log").read_text()
        assert (world.wt / "where.txt").read_text() == "inside\n"
        assert (world.wt / "got.txt").read_text() == "a.py:1: x = 1\n0\n", (world.wt / "err.txt").read_text()
        assert len(m.seen) == 1


@real_box
def test_find_reviewer_searches_the_reviewed_tree(world):  # noqa: F811
    put(world.other / "a.py", "x = 2\n")
    world.task("t-impl", workdir=str(world.other))
    world.task("t-rev", review_of="t-impl")
    with Model([place("a.py", 1, "x = 2")]) as m:
        world.set(box="on", support_model_url=m.url, support_model_name=NAME)
        started(world, CMD.replace(Q, "where is x = 2") + OK, task="t-rev")
        assert (world.wt / "got.txt").read_text() == "a.py:1: x = 2\n0\n", (world.wt / "err.txt").read_text()


@real_box
@pytest.mark.parametrize("own", [True, False])
def test_find_untrusted_work_in_the_real_box_is_refused(world, own):  # noqa: F811
    """`own`: it even sets the variable itself; its own dossier says what it is."""
    world.task("t-lab", untrusted=True, workdir=str(world.wt))
    with Model([place("a.py", 1, "x = 1")]) as m:
        world.set(box="on", support_model_url=m.url, support_model_name=NAME)
        var = "echo var=$CCBRIDGE_FIND > var.txt\n" + ("export CCBRIDGE_FIND=%s\n" % shlex.quote(address(m, world.wt)) if own else "")
        started(world, var + CMD + OK, task="t-lab")
        assert m.seen == []
    got, err = (world.wt / "got.txt").read_text(), (world.wt / "err.txt").read_text()
    assert (world.wt / "var.txt").read_text() == "var=\n" and got == "2\n" and "not for untrusted work: use rg" in err and "aiku" not in err
