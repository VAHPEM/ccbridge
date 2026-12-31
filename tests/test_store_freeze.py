# -*- coding: utf-8 -*-
"""The freeze (`store_freeze`, docs/design/STORE.md 4): while the marker is there every write of the state is refused with one sentence, a runner's waits,
`term/` goes on; the import waits for a write under way."""
import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
import types

import pytest

from model_args import GIVEN, KIND  # noqa: E402
import store_both
import ownclock
import store_home
from ccbridge import (apiday, apikey, billing, cli, config, eureka_store, jobs, launchlog, localmodel, logs, merge_marks, mergeq, mergeq_outside, mergeq_run, names_store, orch_adopt,
                      orch_base, orch_comm, orch_finish, orch_ident, orch_plans, orch_problems, orchestrator, proctree, reqbg_proc, resources, runner, small_path, stopall_bg,
                      store, store_freeze, store_kv, tasks)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WHY = "ccbridge store import"


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "ccb"
    h.mkdir(mode=0o700)
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    monkeypatch.setattr(store_freeze, "_patient", {})
    orch_ident.forget()
    yield h
    orch_ident.forget()


def tree(h):
    return {str(p.relative_to(h)): p.read_bytes() if p.is_file() else None for p in h.rglob("*") if p.relative_to(h).parts[0] != "store"}


def files(h):
    return {k for k, v in tree(h).items() if v is not None and not k.endswith(".lock")}


def freeze(h, **more):
    (h / "store").mkdir(exist_ok=True)
    (h / "store" / "freeze").write_text(json.dumps(dict({"why": WHY, "since": "2026-12-26T10:00:00+07:00", "pid": 1}, **more)))


def thaw(h):
    (h / "store" / "freeze").unlink()


def one_sentence(e):
    text = str(e)
    assert text.startswith("refused, nothing was written: `ccbridge store import` has frozen") and "--abort" in text and "\n" not in text
    return True


def writes(h):
    t = tasks.new_task("one")
    job = h / "jobs" / "j1"
    job.mkdir(parents=True)
    jobs.write_json(job / "meta.json", {"id": "j1", "status": "ok"})
    (h / "orch").mkdir(exist_ok=True)
    (h / "mergeq" / "r").mkdir(parents=True)
    goal = eureka_store.new_goal("a goal", repo=str(h)) if hasattr(eureka_store, "new_goal") else None
    assert goal is None or goal
    return {
        "write_json": lambda: jobs.write_json(h / "names.json", {}),
        "locked": lambda: jobs.locked(h / "names.lock").__enter__(),
        "task update": lambda: t.update(status="done"),
        "task append": lambda: t.append("progress.md", "x"),
        "task write": lambda: t.write("spec.md", "x"),
        "task new": lambda: tasks.new_task("two"),
        "job update": lambda: jobs.Job(job).update(status="failed"),
        "job stop": lambda: jobs.Job(job).ask_stop(),
        "job child": lambda: setattr(jobs.Job(job), "child_pid", 5) if isinstance(getattr(jobs.Job, "child_pid", None), property)
        and jobs.Job.child_pid.fset else jobs.Job(job).p("x") and store_freeze.put_text(job / "child.pid", "5\n"),
        "job start": lambda: resources.lock().__enter__(),
        "message": lambda: orch_comm.append("ve:r/p1", "all", "hello"),
        "log": lambda: logs._append(h / "logs" / "r" / "2026-12-26.jsonl", b"{}\n"),
        "merge log": lambda: mergeq.log_event("r", "x"),
        "merge state": lambda: jobs.write_json(h / "mergeq" / "r" / "state.json", {}),
        "eureka text": lambda: eureka_store.write_file(h / "eureka" / "goals" / "G1" / "brief.md", "x"),
        "eureka book": lambda: eureka_store._append(h / "observations.jsonl", "x\n"),
        "billing": lambda: billing.eureka_set(str(h), 7, "api"),
        "stop all": lambda: stopall_bg.write_private(h / "stopall.json", {}),
        "not by record": lambda: launchlog.save_notrec(h, []),
        "a handoff's record": lambda: orch_adopt._unlink(h / "orch" / "moving.json"),
    }


def test_store_freeze_refuses_every_write_and_leaves_no_trace(home):
    (home / "logs" / "r").mkdir(parents=True)
    all_of_them = writes(home)
    freeze(home)
    before = tree(home)
    for name, write in all_of_them.items():
        with pytest.raises(store.StoreError) as e:
            write()
        assert one_sentence(e.value), name
        after = {k for k in tree(home) if k not in ("eureka", "eureka/goals", "eureka/goals/G1", "resources.lock")}
        assert after <= set(before), name
    assert {k: v for k, v in tree(home).items() if k in before} == before
    thaw(home)
    for name, write in all_of_them.items():
        if name not in ("locked", "job start"):
            write()


def test_store_freeze_the_store_s_own_writes_too(home):
    with store_both.setting("on", home):
        t = tasks.new_task("one")
        store_kv.change("ab.x", lambda d: 1)
        freeze(home)
        for write in (lambda: store_kv.change("ab.x", lambda d: 2), lambda: t.update(status="done"), lambda: tasks.new_task("two"),
                      lambda: orch_comm.append("ve:r/p1", "all", "hello")):
            with pytest.raises(store.StoreError) as e:
                write()
            assert one_sentence(e.value)
        assert store_kv.read("ab.x") == 1                  # reading goes on
        thaw(home)
        store_kv.change("ab.x", lambda d: 2)
        assert store_kv.read("ab.x") == 2


def test_store_freeze_what_goes_on(home, tmp_path):
    freeze(home)
    (home / "term" / "p1").mkdir(parents=True)
    jobs.write_json(home / "term" / "p1" / "state.json", {"a": 1})
    jobs.write_json(home / "boot.json", {})
    (tmp_path / "outside").mkdir()
    jobs.write_json(tmp_path / "outside" / "graph.json", {})
    link = tmp_path / "link"
    link.symlink_to(home)
    for p in (link / "names.json", home / "term" / ".." / "names.json", home / "termite.json"):
        with pytest.raises(store.StoreError):
            jobs.write_json(p, {})


def test_store_freeze_a_marker_that_cannot_be_read_is_one(home):
    freeze(home)
    (home / "store" / "freeze").write_text("{half")
    with pytest.raises(store.StoreError):
        jobs.write_json(home / "names.json", {})


@pytest.mark.parametrize("who", ["runner", "mergeq_run", "mergeq_outside", "reqbg_proc"])
def test_store_freeze_a_runner_says_it_is_one(who):
    with open(os.path.join(ROOT, "ccbridge", who + ".py"), encoding="utf-8") as fh:
        text = fh.read()
    assert "\n@store_freeze.runner " in text and "\n\n" not in text[text.index("\n@store_freeze.runner "):text.index("\ndef main(")]


class _Ends(Exception):
    pass


def _main(monkeypatch, who, home, end):
    """The real `main` of a runner, in this process, up to its first step, which says whether the process is patient, then returns or raises."""
    seen = []

    def step(*_a, **_k):
        seen.append(store_freeze._patient.get("pid") == os.getpid())
        if end == "raises" or who == "reqbg_proc":
            raise _Ends()
        return None if who == "mergeq_outside" else False
    mod = {"runner": runner, "mergeq_run": mergeq_run, "mergeq_outside": mergeq_outside, "reqbg_proc": reqbg_proc}[who]
    monkeypatch.setattr(*{"runner": (jobs.Job, "own"), "mergeq_run": (mergeq_run, "_main"), "mergeq_outside": (mergeq, "hold_runner_lock"),
                          "reqbg_proc": (reqbg_proc, "_own_start")}[who], step)
    monkeypatch.setattr(signal, "signal", lambda *a: None)
    (home / "jobs" / "j1").mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(_Ends):
        mod.main({"runner": str(home / "jobs" / "j1"), "mergeq_run": "r", "mergeq_outside": "r", "reqbg_proc": ["REQ-1", "n", "tok", str(home), "--", "true"]}[who])
    return seen


@pytest.mark.parametrize("end", ["returns", "raises"])
@pytest.mark.parametrize("who", ["runner", "mergeq_run", "mergeq_outside", "reqbg_proc"])
def test_store_freeze_patience_ends_with_the_runner(home, monkeypatch, who, end):
    """A process that goes on after a runner's `main` (this one) is refused by a marker again; it waited for ever, and so did the whole suite."""
    assert _main(monkeypatch, who, home, end) == [True]
    assert store_freeze._patient == {}                      # first: else the next write does not end
    freeze(home)
    with pytest.raises(store.StoreError) as e:
        jobs.write_json(home / "names.json", {})
    assert one_sentence(e.value)
    thaw(home)
    store_freeze.patient()                                  # one that was patient before stays so
    assert _main(monkeypatch, who, home, end) == [True] and store_freeze._patient == {"pid": os.getpid()}


def test_store_freeze_a_runner_waits_without_the_lock(home):
    freeze(home)
    code = "import sys\nfrom ccbridge import jobs, store_freeze\nstore_freeze.patient()\nprint('up', flush=True)\njobs.write_json(sys.argv[1], {'end': 1})\n"
    p = subprocess.Popen([sys.executable, "-c", code, str(home / "names.json")], stdout=subprocess.PIPE, cwd=ROOT, env=dict(os.environ, PYTHONPATH=ROOT))
    try:
        assert p.stdout.readline() == b"up\n"
        with pytest.raises(subprocess.TimeoutExpired):
            p.wait(1.0)
        assert not (home / "names.json").exists()
        with store_freeze.hold(WHY, wait=5) as h:           # the waiting one holds nothing
            h.lift()
        assert p.wait(20) == 0 and json.loads((home / "names.json").read_text()) == {"end": 1}
    finally:
        p.kill()
        p.wait()
        p.stdout.close()


def test_store_freeze_waits_for_a_write_under_way(home):
    began, go, got = threading.Event(), threading.Event(), []

    def slow():
        with store_freeze.write(home / "names.json"):
            began.set()
            go.wait(20)
            jobs.write_json(home / "names.json", {"whole": 1})
    th = threading.Thread(target=slow)
    th.start()
    began.wait(20)

    def freezer():
        with store_freeze.hold(WHY) as h:
            got.append(json.loads((home / "names.json").read_text()))
            h.lift()
    f = threading.Thread(target=freezer)
    f.start()
    for _ in range(200):
        if (home / "store" / "freeze").exists():
            break
        time.sleep(0.02)
    assert not got
    with pytest.raises(store.StoreError):                       # a new one is refused already
        jobs.write_json(home / "pause.json", {})
    go.set()
    th.join(20), f.join(20)
    assert got == [{"whole": 1}] and not (home / "store" / "freeze").exists()


def test_store_freeze_a_write_that_does_not_end_changes_nothing(home):
    code = "import sys, time\nfrom ccbridge import store_freeze\nwith store_freeze.write():\n    print('in', flush=True)\n    time.sleep(60)\n"
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, cwd=ROOT, env=dict(os.environ, PYTHONPATH=ROOT))
    try:
        assert p.stdout.readline() == b"in\n"
        with pytest.raises(store.StoreError, match="nothing was changed"):
            with store_freeze.hold(WHY, wait=0.3):
                pass
        assert store_freeze.marker() is None
    finally:
        p.kill()
        p.wait()
        p.stdout.close()


def test_store_freeze_only_one_import_and_a_dead_one_is_taken_over(home):
    with pytest.raises(ValueError):
        with store_freeze.hold(WHY) as h:
            h.stage("copy")
            code = f"from ccbridge import store_freeze\nwith store_freeze.hold({WHY!r}):\n    pass\n"
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, env=dict(os.environ, PYTHONPATH=ROOT))
            assert r.returncode and "is at work (pid" in r.stderr
            raise ValueError("it dies")
    assert store_freeze.marker()["stage"] == "copy"             # nobody writes until it is ended
    with pytest.raises(store.StoreError):
        jobs.write_json(home / "names.json", {})
    with store_freeze.hold(WHY) as h:
        assert h.marker["stage"] == "copy"
        h.lift()
    jobs.write_json(home / "names.json", {})


@pytest.mark.parametrize("args, code", [
    (["task", "new", *KIND, *GIVEN, "--repo", "{repo}", "--spec", "{repo}/spec.md", "--checklist", "{repo}/list.md", "--title", "x"], 1), (["--as", "app:x", "orch", "status", "busy"], 1),
    (["pause", "on"], 1), (["log", "--kind", "milestone", "The import is under way."], 1), (["task", "list"], 0), (["board"], 0), (["config"], 0)])
def test_store_freeze_a_command_says_one_sentence(home, tmp_path, monkeypatch, capfd, args, code):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "spec.md").write_text("do it\n")
    (repo / "list.md").write_text("- it works\n")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda *a, **k: None)
    monkeypatch.delenv("CCBRIDGE_JOB_ID", raising=False)
    monkeypatch.chdir(repo)
    freeze(home)
    before = files(home)
    got = cli.main([a.format(repo=repo) for a in args])
    out = "".join(capfd.readouterr())
    assert got == code, out[-800:]
    assert out.count("refused, nothing was written") == code, out[-800:]
    assert files(home) - before <= {"boot.json"}


@pytest.mark.parametrize("op", ("set", "remove"))
def test_store_freeze_the_api_key_stays_as_it_is(home, monkeypatch, capfd, op):
    """Refused before anybody is asked for a key, and again at the write. A made-up key and no systemd-creds."""
    made_up, asked, cred = "sk-ant-api00-" + "x" * 20, [], home / os.path.basename(apikey.path())
    monkeypatch.setattr(orchestrator, "refuse_inside_worker", lambda *a, **k: None)
    monkeypatch.setattr(billing, "keychain", lambda: False)
    monkeypatch.setattr(apikey, "trouble", lambda: "")
    monkeypatch.setattr(apikey, "_creds", lambda op, src, text=None, timeout=30: "blob" if op == "encrypt" else made_up)
    monkeypatch.setattr(apikey, "_ask", lambda: asked.append(1) or made_up)
    cred.write_text("old")
    freeze(home)
    assert cli.main(["apikey", op]) == 1 and "refused, nothing was written" in "".join(capfd.readouterr())
    with pytest.raises(store.StoreError):
        apikey.store(made_up)
    assert cred.read_text() == "old" and not asked and not list(home.glob("*.tmp"))
    thaw(home)
    assert cli.main(["apikey", op]) == 0 and (cred.read_text() == "blob" if op == "set" else not cred.exists())


def test_store_freeze_costs_little(home):
    t = ownclock.now()                  # its own work and waits, not the machine's load
    for _ in range(2000):
        with store_freeze.write():
            pass
    assert (ownclock.now() - t) / 2000 < 0.002


def test_store_freeze_names_are_free(home):
    assert store_freeze.free(home / "term" / "x") and not store_freeze.free(home / "tasks" / "x") and not store_freeze.free(names_store.lock_path())
    assert config.home() == home


# --- what acts outside this home first ---------------------------------------------------------------------------------
def git(d, *a):
    return subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@example.org", *a], cwd=d, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def finished(home, tmp_path):
    """A task in review with a worktree whose commit is not in main yet. -> (task, repository, worktree)"""
    r, wt = tmp_path / "r", tmp_path / "wt"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "a").write_text("1")
    git(r, "add", "."), git(r, "commit", "-qm", "one")
    git(r, "worktree", "add", "-q", "-b", "ccbridge/t", str(wt))
    (wt / "b").write_text("2")
    store_home.put(home, "config.json", {"git_name": "Nobody", "git_email": "nobody@example.org"})
    store_home.task(home, store_home.T, "Alpha", str(r), "review", worktree=True, workdir=str(wt), branch="ccbridge/t", base_branch="main", mode="solo")
    return tasks.resolve(store_home.T), r, wt


def test_a_finish_during_a_freeze_changes_nothing(home, finished):
    t, r, wt = finished
    was, before = git(r, "rev-parse", "main", "ccbridge/t"), tree(home)
    freeze(home)
    with pytest.raises(orch_base.OrchestratorError) as e:
        orch_finish.finish_task(t, config.load())
    assert one_sentence(e.value)
    assert git(r, "rev-parse", "main", "ccbridge/t") == was and (wt / "b").read_text() == "2"
    assert tree(home) == before
    thaw(home)
    orch_finish.finish_task(t, config.load())
    assert t.status() == "done" and not wt.exists() and (r / "b").read_text() == "2"


def test_an_import_waits_for_a_finish_under_way(home, finished, monkeypatch):
    t, r, wt = finished
    real, tried = orch_finish.worktree.merge_into, []

    def merge(*a):
        with pytest.raises(store.StoreError, match="a write of ccbridge's state is under way"), store_freeze.hold(WHY, wait=0.3):
            pass
        tried.append(1)
        return real(*a)
    monkeypatch.setattr(orch_finish.worktree, "merge_into", merge)
    orch_finish.finish_task(t, config.load())
    assert tried and t.status() == "done" and store_freeze.marker() is None


def test_an_abandon_during_a_freeze_changes_nothing(home, finished, monkeypatch):
    t, _r, _wt = finished
    monkeypatch.setattr(orch_finish, "teardown", lambda *a: pytest.fail("it took the wiring away"))
    freeze(home)
    with pytest.raises(store.StoreError) as e:
        orch_finish.abandon_task(t, config.load(), "no")
    assert one_sentence(e.value) and t.status() == "review"


def test_beacons_ledger_is_not_changed_during_a_freeze(home, finished, monkeypatch):
    monkeypatch.setattr(orch_base.ledgerio, "call", lambda *a, **k: pytest.fail("the ledger was changed"))
    freeze(home)
    with pytest.raises(store.StoreError) as e:
        orch_base.ledger_op(config.load(), finished[0], "answer", qid=1, text="x")
    assert one_sentence(e.value)


class Begins:
    """`ledgerio.call`: beacon's ledger is changed, and meanwhile an import begins its freeze, in another thread."""

    def __init__(self, answer):
        self.answer, self.ops, self.done, self.held = answer, [], threading.Event(), threading.Event()
        self.th = threading.Thread(target=self._import)

    def _import(self):
        with store_freeze.hold(WHY, wait=20) as h:
            self.held.set()
            self.done.wait(20)
            h.lift()

    def __call__(self, _bhome, _bpy, _run, op, **_kw):
        if op == "config":
            return {"set": {}, "config": {}}
        self.ops.append(op)
        if len(self.ops) == 1:
            self.th.start()
            while store_freeze.marker() is None:
                time.sleep(0.01)
            self.held.wait(0.3)
        return self.answer

    def end(self):
        self.done.set()
        if self.ops:
            self.th.join(30)


@pytest.fixture
def ledger(home, tmp_path, monkeypatch):
    """A task with a run, beacon's ledger replaced: one proposed problem."""
    st = {"problems": [{"id": "P1", "title": "a problem here", "status": "proposed", "rationale": "r"}], "questions": []}
    for m in (orch_base, orch_problems, merge_marks):
        monkeypatch.setattr(m, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr(orch_base, "beacon_paths", lambda cfg: ("b", "p"))
    monkeypatch.setattr(orch_problems, "ledger_state", lambda c, t: st)
    monkeypatch.setattr(orch_problems, "_check_where", lambda c, t: None)
    monkeypatch.setattr(orch_problems, "check_verify_fails", lambda *a: (["fails now"], None))
    monkeypatch.setattr(small_path, "_ledger", lambda c, t: {"problems": []})
    monkeypatch.setattr(localmodel, "context_of", lambda c, d: d["model"])
    monkeypatch.setattr(localmodel, "os", types.SimpleNamespace(path=types.SimpleNamespace(join=os.path.join, exists=lambda p: True)))
    store_home.task(home, store_home.T, "Alpha", str(tmp_path), "review", beacon_run=str(tmp_path / "run"), allow_passing=[], model="opus")
    return tasks.resolve(store_home.T)


COMMANDS = {
    "accept": lambda c, t: orch_problems.review_problem(c, t, "P1", True, "a good reason"),
    "reject": lambda c, t: orch_problems.review_problem(c, t, "P1", False, "a good reason"),
    "add": lambda c, t: orch_problems.add_problem(c, t, "Another problem", "because of this", why="a good reason"),
    "add passing": lambda c, t: orch_problems.add_problem(c, t, "Another problem", "because of this", verify="true", allow_passing=True, why="a good reason"),
    "set-verify": lambda c, t: orch_problems.set_verify(c, t, "P1", "false", why="a good reason"),
    "set-verify passing": lambda c, t: orch_problems.set_verify(c, t, "P1", "true", allow_passing=True, why="a good reason"),
    "config": lambda c, t: orch_plans.run_config(c, t, ["budget_usd=2"], why="a good reason"),
    "adopt": lambda c, t: orch_plans.adopt_config("p", "b", t.data["beacon_run"], t, ["budget_usd=2"]),
    "small path": lambda c, t: small_path._settle_ledger(c, t, {"questions": [{"id": 1, "question": "q"}]}),
    "model": lambda c, t: localmodel.set_model(t, c, "sonnet"),
}
PASSING = {"add passing": ["P9"], "set-verify passing": ["P1"]}


@pytest.mark.parametrize("what", sorted(COMMANDS))
def test_a_problem_command_and_its_decision_are_one_write(home, ledger, monkeypatch, what):
    begins = Begins({"id": "P9", "status": "todo", "verify_cmd": None})
    monkeypatch.setattr(orch_base.ledgerio, "call", begins)
    try:
        COMMANDS[what](config.load(), ledger)
    finally:
        begins.end()
    assert len(begins.ops) == 1 and begins.held.is_set()    # the import had to wait, and then began
    assert len([ln for ln in ledger.read("decisions.md").splitlines() if ln.startswith("## ")]) == 1
    assert ledger.data["allow_passing"] == PASSING.get(what, [])


@pytest.mark.parametrize("what", sorted(COMMANDS))
def test_a_problem_command_during_a_freeze_changes_nothing(home, ledger, monkeypatch, what):
    monkeypatch.setattr(orch_base.ledgerio, "call", lambda b, h, r, op, **k: {"set": {}} if op == "config" else pytest.fail("the ledger was changed"))
    before = tree(home)
    freeze(home)
    with pytest.raises(store.StoreError) as e:
        COMMANDS[what](config.load(), ledger)
    assert one_sentence(e.value) and tree(home) == before


def test_a_check_that_runs_long_does_not_hold_up_the_import(home, ledger, monkeypatch):
    """The verify command of `problem add` and `set-verify` runs before the lock is taken: it may take longer than an import waits."""
    ran = []

    def check(*_a):
        with store_freeze.hold(WHY, wait=0.3) as h:
            h.lift()
        ran.append(1)
        return ["fails now"], None
    monkeypatch.setattr(orch_problems, "check_verify_fails", check)
    monkeypatch.setattr(orch_base.ledgerio, "call", lambda *a, **k: {"id": "P9", "status": "todo", "verify_cmd": None})
    orch_problems.add_problem(config.load(), ledger, "Another problem", "because of this", verify="false", why="a good reason")
    orch_problems.set_verify(config.load(), ledger, "P1", "false", why="a good reason")
    assert len(ran) == 2


def test_a_runs_config_can_be_read_during_a_freeze(home, ledger, monkeypatch):
    asked = []
    monkeypatch.setattr(orch_plans.ledgerio, "call", lambda b, h, r, op, **k: asked.append(op) or {"config": {"budget_usd": 1}})
    freeze(home)
    assert orch_plans.run_config(config.load(), ledger) == ({"budget_usd": 1}, [])
    with pytest.raises(store.StoreError) as e:
        orch_plans.run_config(config.load(), ledger, ["budget_usd=2"])
    assert one_sentence(e.value) and asked == ["config"]


# --- the import switched while somebody waited -------------------------------------------------------------------------
WAITS = """import sys
from ccbridge import orch_base
orch_base.refuse_inside_worker = lambda: None           # this test may run below a job's runner
from ccbridge import mergeq, orch_ident, store_freeze, tasks
orch_ident.worker_above = lambda host_tag=None: False
store_freeze.patient()
tasks.on()                                              # the choice it has made before
print("up", flush=True)
sys.stdin.readline()
"""


@pytest.mark.parametrize("what", ["queue", "queue log", "task", "note"])
def test_a_write_that_waited_goes_into_the_store(tmp_path, monkeypatch, what):
    import store_cluster
    from ccbridge import store_import, store_quiet
    h = tmp_path / "h"
    h.mkdir(mode=0o700)
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    store_cluster.client()
    monkeypatch.setattr(store_quiet, "_watches", store_home.readable_watches(store_quiet._watches))
    orch_ident.forget()
    db = store_cluster.Database(h)
    p = None
    try:
        store_home.whole(h, tmp_path)
        do = {"queue": "mergeq.update('alpha', lambda st: st.update(flakes=77))", "queue log": "mergeq.log_event('alpha', 'waited 77')",
              "task": f"tasks.Task({str(h / 'tasks' / store_home.T)!r}).update(waited=77)",
              "note": f"tasks.Task({str(h / 'tasks' / store_home.T)!r}).note('waited 77')"}[what]
        p = subprocess.Popen([sys.executable, "-c", WAITS + do + "\n"], env=db.env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert p.stdout.readline() == "up\n"
        before = {}

        def at(step):
            if step == "list":                          # after the look for running work
                before.update(tree(h))
                p.stdin.write("\n"), p.stdin.flush()
                time.sleep(1.0)
                assert p.poll() is None                 # it waits
        monkeypatch.setattr(store_import, "_at", at)
        assert store_import.run(say=lambda s: None) == 0
        err = p.communicate(timeout=60)[1]
        assert p.returncode == 0, err
        old = {k: v for k, v in before.items() if k.split("/")[0] in ("mergeq", "tasks") and v is not None}
        assert old and all((h / k).read_bytes() == v for k, v in old.items())
        got = {"queue": lambda: mergeq.read("alpha")["flakes"] == 77,
               "queue log": lambda: db.admin("SELECT count(*) FROM events WHERE text LIKE '%waited 77%'")[0][0] == 1,
               "task": lambda: tasks.Task(h / "tasks" / store_home.T).data.get("waited") == 77,
               "note": lambda: "waited 77" in tasks.Task(h / "tasks" / store_home.T).read("progress.md")}[what]
        assert got()
    finally:
        if p is not None:
            p.kill()
            p.communicate()
        store.close()
        db.drop()
        orch_ident.forget()


def test_a_choice_older_than_the_switch_is_refused_not_lost(home, monkeypatch):
    """Whoever chose "files" before an import switched and writes after it: an error, never a write nobody reads."""
    (home / "mergeq" / "r").mkdir(parents=True)
    with store_both.setting("on", home):
        for name in ("names.json", "mergeq/r/state.json"):
            with pytest.raises(store.StoreError, match="is in the store now"):
                jobs.write_json(home / name, {})
            with pytest.raises(store.StoreError, match="is in the store now"), store_freeze.write():
                jobs.write_json(home / name, {})        # inside another write too
            assert not (home / name).exists()
        jobs.write_json(home / "clean_stop.json", {})
        jobs.write_json(home / "app.json.tmp1", {})     # no row of the design: not this guard's business


def test_a_job_can_be_asked_to_stop_with_the_store_on(home):
    """`jobbrake` asks by a file, server or not: the check of the switch must not take that away without a word (the job then ended as "failed")."""
    from ccbridge import jobbrake
    job = jobs.Job(home / "jobs" / "j1")
    job.dir.mkdir(parents=True, exist_ok=True)
    with store_both.setting("on", home):
        assert jobbrake.stop(job) == ["nothing was running"]
        assert job.p(jobbrake.ASKED).read_text().strip()
        with pytest.raises(store.StoreError, match="is in the store now"):
            jobs.write_json(job.p("meta.json"), {})


@pytest.fixture
def orphan(home):
    """An API job whose runner died and whose child, a process of this test, still works."""
    kid = subprocess.Popen([sys.executable, "-c", "import time\ntry:\n    time.sleep(60)\nexcept KeyboardInterrupt:\n    pass"], start_new_session=True)
    job = jobs.new_job("x", "beacon", cwd=str(home), billing="api", api_day=apiday.today(), api_reserved_usd=3)
    job.p("child.pid").write_text(f"{kid.pid}\n")
    job.update(status="running", runner_pid=999999999, created_ts=1, kill_tag=proctree.new_tag(), child_start=jobs.proc_start(kid.pid))
    yield kid, job
    if kid.poll() is None:
        kid.kill()
    kid.wait()


def test_an_orphans_end_and_its_record_are_one_write(home, orphan):
    """`tick` during a freeze leaves the child alone and says so; the first look after it ends the child, says it and records it."""
    kid, job = orphan
    freeze(home)
    [said] = apiday.look()
    assert "could not be ended" in said and "refused, nothing was written" in said and kid.poll() is None
    thaw(home)
    assert not job.meta.get("api_orphan")
    said = "\n".join(apiday.look())
    assert f"ended API job {job.id}" in said and job.meta["api_orphan"] and kid.wait(5) is not None
    assert "ended" in job.p("runner.log").read_text(encoding="utf-8") and apiday.look() == []


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="the filter looks into /proc")
def test_a_watch_that_ended_does_not_count():
    """`store_home.readable_watches`: a watch that ends between the list and the look is no running one."""
    p = subprocess.Popen([sys.executable, "-c", ""])
    p.wait()                                            # reaped: its pid has no /proc entry any more
    assert store_home.readable_watches(lambda: [p.pid, os.getpid()])() == [os.getpid()]
