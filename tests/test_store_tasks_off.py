# -*- coding: utf-8 -*-
"""Config `store` off, the default (docs/design/STORE.md 5, step 5a): tasks and plans are the files they were, nothing of the store is asked and
its client is not imported. And on: a round of `board` / `tick` that finds nothing new asks a few questions, however many tasks there are."""
import contextlib
import io
import json
import os
import subprocess
import sys
import time

import pytest

import store_cluster
from ccbridge import cli, config, repoid, store, store_plans, store_tasks, tasks, watch_round
from test_store_tasks_core import on  # noqa: F401  (`on` is a fixture)

FLOW = """
import sys
from ccbridge import cli, orch_base, orch_decisions, orch_plans, store, store_plans, store_tasks, tasks
for m in [m for n, m in sys.modules.items() if n.startswith("ccbridge") and hasattr(m, "refuse_inside_worker")]:
    m.refuse_inside_worker = lambda *a: None                # this test may run below a job's runner
def never(*a, **k):
    raise AssertionError("the store was asked")
for mod, names in ((store, ("Writer", "open_connection", "client", "place")), (store_tasks, ("transaction", "together", "rows", "data"))):
    for n in names:
        setattr(mod, n, never)
p = tasks.new_task("the plan", mode="plan", task_id="p1")
p.write("checklist.md", "# The plan\\n- [ ] P1 a step\\n")
t = tasks.new_task("one", task_id="t1", repo=sys.argv[1], mode="beacon")
t.write("spec.md", "the spec\\n")
t.append("spec.md", "more")
t.update(status="active")
t.note("half way")
t.log_decision("hold", "t1", "holds: x", "it needs it")
t.ask_ve("Push it?")
with tasks.together([p, t]):
    p.update(title="another")
orch_plans.link_plan("p1", "P1", "t1")
assert cli.main(["board"]) == 0
print("CLIENT", sorted(m for m in sys.modules if m.startswith("psycopg")))
"""


@pytest.mark.parametrize("said", [None, "off"])
def test_store_tasks_off_is_the_files_and_no_client(tmp_path, said):
    home = tmp_path / "h"
    home.mkdir(mode=0o700)
    if said:
        (home / "config.json").write_text(json.dumps({"store": said}), encoding="utf-8")
    env = dict(os.environ, CCBRIDGE_HOME=str(home), PYTHONPATH=os.pathsep.join([store_cluster.ROOT, store_cluster.client()]))
    env.pop("CCBRIDGE_TEST_STORE", None)
    r = subprocess.run([sys.executable, "-c", FLOW, str(tmp_path)], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "CLIENT []" in r.stdout            # it could have been imported: it is on the path
    root = home / "tasks"
    assert {d.name: sorted(f.name for f in d.iterdir()) for d in root.iterdir()} == {
        "p1": ["checklist.md", "decisions.md", "progress.md", "task.json", "task.lock"],
        "t1": ["decisions.md", "progress.md", "spec.md", "task.json", "task.lock"]}
    p = json.loads((root / "p1" / "task.json").read_text(encoding="utf-8"))
    assert (p["title"], p["links"]) == ("another", {"P1": "t1"})
    d = json.loads((root / "t1" / "task.json").read_text(encoding="utf-8"))
    assert (d["status"], d["plan"], d["needs_ve"]["question"]) == ("active", "p1", "Push it?")
    assert (root / "t1" / "spec.md").read_text(encoding="utf-8") == "the spec\nmore\n"
    assert (root / "t1" / "decisions.md").read_text(encoding="utf-8").startswith("# decisions — one (t1)\n\n## ")
    assert {x.name for x in (home / "store").glob("*")} <= {"freeze.lock"}


def test_store_tasks_off_the_setting_is_read_once_in_a_round(tmp_path, monkeypatch):
    """Every read of a task asks whether the store is on: not one `stat` of config.json more for each."""
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path))
    t = tasks.new_task("one")
    asked, real = [], config.path
    monkeypatch.setattr(config, "path", lambda: asked.append(1) or real())
    with watch_round.one():
        assert [t.data["title"] for _ in range(50)] == ["one"] * 50
    assert len(asked) == 1
    (tmp_path / "config.json").write_text('{"store": "on"}', encoding="utf-8")         # and the next round sees a change
    with watch_round.one():
        assert tasks.on()


def test_store_tasks_off_a_bad_config_does_not_end_a_running_process(tmp_path, monkeypatch):
    """A key of a newer ccbridge or a typo in config.json: whoever runs goes on with the answer it has (never "off" after "on")."""
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path))
    p, bad = config.path(), ('{"a_newer_key": 1}', '{"max_parallel": "x"}', '{"store": "on", ', "[]")
    t = tasks.new_task("x", repo=str(tmp_path), n=0)
    for i, text in enumerate(bad, 1):
        p.write_text(text)
        assert t.update(n=i)["n"] == t.data["n"] == i and [x.id for x in tasks.all_tasks()] == [t.id]
    p.write_text('{"store": "on"}')
    assert tasks.on()                                       # mended: asked again
    for text in (*bad, '{"store": "off", "a_newer_key": 1}'):
        p.write_text(text)
        assert tasks.on()
    p.write_text("{}")
    assert not tasks.on()
    # it loaded its settings at the start and reads its first task later: the merge runner
    p.write_text('{"store": "on"}')
    config.load()
    p.write_text("{")
    assert tasks.on()
    # it has no answer at all: what the file says itself, and an end only when it says nothing
    for text, want in (('{"a_newer_key": 1}', False), ('{"a_newer_key": 1, "store": "on"}', True), ('{"a_newer_key": 1, "store": true}', True),
                       ("{", None), ('{"store": "maybe"}', None), ("[]", None)):
        config.GOOD.clear()
        p.write_text(text)
        tasks._switch.update(sig=None)
        if want is None:
            with pytest.raises(SystemExit):
                tasks.on()
        else:
            assert tasks.on() is want


def test_store_tasks_off_a_switch_to_on_is_seen_in_a_config_that_cannot_be_loaded(tmp_path, monkeypatch):
    """The store is switched on under a process that began with it off, in a config.json with a key it does not know: no more files."""
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path))
    p = config.path()
    p.write_text('{"store": "off"}')
    config.load()
    t = tasks.new_task("x", repo=str(tmp_path), n=0)
    p.write_text('{"store": "off", "a_newer_key": 1}')
    assert not tasks.on()
    p.write_text('{"store": "on", "a_newer_key": 1}')
    with pytest.raises(store.StoreError):                   # this home has no server
        t.update(n=1)
    assert json.loads((t.dir / "task.json").read_text())["n"] == 0
    for text in ("{", '{"store": "off", "a_newer_key": 1}'):     # and it stays seen
        p.write_text(text)
        assert tasks.on()
    p.write_text('{"store": "off"}')
    assert not tasks.on()


# --- on: what a poll costs ---------------------------------------------------------------------------------------------
@pytest.fixture
def asked(on, monkeypatch):  # noqa: F811
    """The questions put to the server for tasks, as they are put."""
    out, real = [], store_tasks.rows
    monkeypatch.setattr(store_tasks, "rows", lambda sql, args=None: out.append(sql) or real(sql, args))
    return out


def poll(asked, *cmd):
    asked.clear()
    with contextlib.redirect_stdout(io.StringIO()) as out:
        assert cli.main(list(cmd)) == 0
    return len(asked), out.getvalue()


@pytest.mark.parametrize("cmd", [("board",), ("tick", "--wait", "0", "--no-window")])
def test_store_tasks_off_on_a_poll_costs_the_same_with_more_tasks(asked, tmp_path, monkeypatch, cmd):
    monkeypatch.setattr("ccbridge.cli_board.orchestrator.refuse_inside_worker", lambda: None)
    # counted, not timed: what is asked again after some seconds (the list of repositories, the pause) is no question per task, and on a slow
    # machine it came between two polls. So no time passes here.
    for clock in ("time", "monotonic"):
        monkeypatch.setattr(time, clock, lambda now=getattr(time, clock)(): now)
    p = tasks.new_task("the plan", mode="plan")
    for i in range(3):
        tasks.new_task(f"task {i}", mode="beacon", repo=str(tmp_path), plan=p.id)
    poll(asked, *cmd)
    n, _ = poll(asked, *cmd)
    for i in range(20):
        tasks.new_task(f"more {i}", mode="beacon", repo=str(tmp_path), plan=p.id)
    first, _ = poll(asked, *cmd)
    again, text = poll(asked, *cmd)
    assert again == n and first <= n + 2, "a question per task"      # +2: the new documents and (board) the new books, each all in one answer
    assert not any("doc" in q and "ANY" in q for q in asked)
    if cmd == ("board",):
        assert "24 open task(s)" in text


@pytest.mark.parametrize("cmd, more", [(("board",), []), (("tick", "--wait", "0", "--no-window"), ["SELECT key, path, doc FROM repos ORDER BY key"])])
def test_store_tasks_off_on_the_clock_costs_a_poll_the_list_of_repositories(asked, tmp_path, monkeypatch, cmd, more):
    """Why the test above stops the clock: at each step of `repoid.FRESH` the repositories are read again, one question more in whichever `tick` it
    falls. A page of the board reads them once by itself, whatever the clock says."""
    monkeypatch.setattr("ccbridge.cli_board.orchestrator.refuse_inside_worker", lambda: None)
    now, wall = time.monotonic(), time.time()
    monkeypatch.setattr(time, "monotonic", lambda: now)
    monkeypatch.setattr(time, "time", lambda: wall)
    tasks.new_task("one", mode="beacon", repo=str(tmp_path))
    poll(asked, *cmd)
    n, _ = poll(asked, *cmd)
    before = list(asked)
    now = (now // repoid.FRESH + 1) * repoid.FRESH
    assert poll(asked, *cmd)[0] == n + len(more)
    assert [q for q in asked if q not in before] == more
    assert poll(asked, *cmd)[0] == n


def test_store_tasks_off_on_a_round_sees_what_changes(on, asked, monkeypatch):  # noqa: F811
    """A write of this thread at once; another's when the look is old, or at once in `fresh` and under a lock."""
    a, b = tasks.new_task("a", n=0), tasks.new_task("b", n=0)
    other = "UPDATE tasks SET doc = doc || '{\"n\": 7}', version = version + 1 WHERE id = %s"
    with watch_round.one():
        monkeypatch.setattr(store_tasks, "LOOK", 60)
        assert [t.data["n"] for t in tasks.all_tasks()] == [0, 0]
        a.update(n=1)
        assert (a.data["n"], b.data["n"]) == (1, 0)
        got = b.data
        got["n"] = 99                                       # the caller's own object
        assert b.data["n"] == 0
        on.admin(other, (b.id,))
        with watch_round.fresh():
            assert b.data["n"] == 7
        assert b.update(lambda d: d.update(n=d["n"] + 1))["n"] == 8
        on.admin(other, (b.id,))
        monkeypatch.setattr(store_tasks, "LOOK", 0)
        assert b.data["n"] == 7
        monkeypatch.setattr(store_tasks, "LOOK", 60)
        c = tasks.new_task("c")
        store_plans.hide(a, "forgotten")
        assert {t.id for t in tasks.all_tasks()} == {b.id, c.id}
        assert a.data["n"] == 1                             # off the lists, not gone


def test_store_tasks_off_on_a_change_that_failed_leaves_the_round_right(asked):
    t = tasks.new_task("a", n=0)
    with watch_round.one():
        assert t.data["n"] == 0
        with pytest.raises(ValueError), tasks.together([t]):
            t.update(n=5)
            assert t.data["n"] == 5
            raise ValueError
        assert t.data["n"] == 0
