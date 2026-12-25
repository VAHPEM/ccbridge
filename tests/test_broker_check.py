# -*- coding: utf-8 -*-
"""`ccbridge test` in a verify that ccbridge itself runs, and in a merge suite: a broker beside each, box on and off; nothing of it
for any other repository. A fake docker (testenv_world.py), a stand-in for beacon's ledger."""
import json
import os
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import store_both  # noqa: E402
from box_world import real_box  # noqa: E402
from broker_world import CLIENT, only_linux, w, wait_for, write  # noqa: E402,F401
from testenv_world import git  # noqa: E402

from ccbridge import config, ledgerio, mergeq_patch, orch_problems, orch_vlint, tasks, testenv_broker  # noqa: E402

pytestmark = only_linux
both = pytest.mark.parametrize("box", ["off", pytest.param("on", marks=real_box)])

LEDGER = """import subprocess
class LedgerError(Exception): pass
class Ledger:
    @classmethod
    def open(cls, run): return cls()
    def close(self): pass
    def propose_done(self, *a, **k):
        p = subprocess.run(["/bin/sh", "-c", %r], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        return [p.returncode, p.stdout]
"""


def ready(w, box="off", names=None):  # noqa: F811
    """A task's worktree in ccbridge's home, as the box wants it -> its path."""
    user = w.tmp / "u"
    for k, v in (("HOME", user), ("CLAUDE_CONFIG_DIR", user / ".claude")):
        w.monkeypatch.setenv(k, str(v))
    user.mkdir()
    write(w.home / "config.json", json.dumps({"test_env": [w.name] if names is None else names, "box": box}))
    wt = w.home / "worktrees" / "t"
    git(w.repo, "worktree", "add", "-q", str(wt))
    return wt


def beacon(w, verify):  # noqa: F811
    """A beacon whose `propose` runs this verify -> what `ledgerio.call` starts with."""
    lib, run = w.tmp / "u" / "venvs" / "lib", w.tmp / "u" / "runs" / "r1"
    write(lib / "beacon" / "__init__.py", "")
    write(lib / "beacon" / "ledger.py", LEDGER % verify)
    write(run / "ledger.db", "")
    return sys.executable, str(lib), str(run)


@both
def test_broker_check_a_verify_command(w, box):  # noqa: F811
    wt = ready(w, box)
    w.flag("rc", "4")
    r = ledgerio.run_check(f"{CLIENT} -- tests/x.py", str(wt), 60)
    assert (r["exit"], r["tail"], r["timed_out"]) == (4, "tests say hello", False), r
    assert w.calls("run")[0][-1] == "tests/x.py" and w.nothing_left()


def test_broker_check_a_timeout_ends_the_container(w):  # noqa: F811
    wt = ready(w)
    w.flag("hang")
    r = ledgerio.run_check(CLIENT, str(wt), 4)
    assert r["timed_out"] and len(w.calls("run")) == 1 and w.nothing_left()


def test_broker_check_the_build_does_not_eat_the_time(w):  # noqa: F811
    """The build is over before the verify's clock starts; one that fails is the verify's own result."""
    wt = ready(w)
    w.flag("build-slow")
    r = ledgerio.run_check(f"ls {w.fake}/images; {CLIENT}", str(wt), 60)
    assert r["exit"] == 0 and r["tail"].startswith("ccb-test-") and len(w.calls("build")) == 1, r
    (w.fake / "build-slow").unlink()
    w.flag("build-fails")
    write(w.repo / "tests/container/Dockerfile", "FROM scratch\n# another\n")
    w.commit()
    r = ledgerio.run_check(CLIENT, str(wt), 60)
    assert r["exit"] == 125 and "step 3 broke" in r["tail"], r


def test_broker_check_verify_lint(w):  # noqa: F811
    """In a scratch worktree of the repository; a verify that passes there is refused as ever."""
    ready(w)
    w.monkeypatch.setattr(orch_vlint, "refuse_inside_worker", lambda *a: None)
    w.monkeypatch.setattr(orch_problems, "check_env", lambda cfg, t: dict(os.environ))
    text = f"# Goal\n- [ ] P1: it works\n  verify: {CLIENT} -- tests/x.py\n"
    cfg = orch_vlint.config.load()
    w.flag("rc", "1")
    assert "all fail, as they should" in orch_vlint.lint(cfg, str(w.repo), text)[0]
    w.flag("rc", "0")
    with pytest.raises(orch_vlint.OrchestratorError, match="already pass"):
        orch_vlint.lint(cfg, str(w.repo), text)
    assert [c[-1] for c in w.calls("run")] == ["tests/x.py"] * 2 and w.nothing_left()


def test_broker_check_problem_add(w):  # noqa: F811
    wt = ready(w)
    w.monkeypatch.setattr(orch_problems, "_check_where", lambda cfg, t: (str(wt), 60))
    w.monkeypatch.setattr(orch_problems, "check_env", lambda cfg, t: dict(os.environ))
    t = types.SimpleNamespace(id="t", data={"beacon_run": "/r"})
    w.flag("rc", "1")
    lines, r = orch_problems.check_verify_fails({}, t, CLIENT)
    assert r["exit"] == 1 and "tests say hello" in lines[0]
    w.flag("rc", "0")
    with pytest.raises(orch_problems.OrchestratorError, match="already passes"):
        orch_problems.check_verify_fails({}, t, CLIENT)


@both
def test_broker_check_propose(w, box):  # noqa: F811
    wt = ready(w, box)
    a = beacon(w, f"cd {wt} && {CLIENT} -- tests/x.py")
    w.task("t", workdir=str(wt), beacon_run=a[2])
    w.flag("rc", "5")
    assert ledgerio.call(*a, "propose", timeout=60, problem="P1", candidate="c") == [5, "tests say hello\n"]
    assert w.nothing_left()


@both
def test_broker_check_a_merge_suite(w, box):  # noqa: F811
    wt, out = ready(w, box), w.tmp / "suite.log"
    assert mergeq_patch.run_suite(f"{CLIENT} -- tests/x.py", str(wt), out, 60) == (True, []), out.read_text()
    assert out.read_text() == "tests say hello\n"
    w.flag("rc", "1")
    assert mergeq_patch.run_suite(CLIENT, str(wt), out, 60)[0] is False
    assert w.nothing_left() and not mergeq_patch.suite_record(wt).exists()


def test_broker_check_stop_all_ends_the_build_before_a_suite(w):  # noqa: F811
    wt, out, got = ready(w), w.tmp / "suite.log", []
    w.flag("build-hangs")
    t = threading.Thread(target=lambda: got.append(mergeq_patch.run_suite(f"touch {w.tmp}/ran", str(wt), out, 60)))
    t.start()
    wait_for(mergeq_patch.suite_record(wt).exists)
    assert mergeq_patch.kill_suite(wt)
    t.join(30)
    assert got == [(False, [])] and "stopped while the image" in out.read_text() and not (w.tmp / "ran").exists()
    assert not mergeq_patch.suite_record(wt).exists() and w.nothing_left()


@pytest.mark.parametrize("data", [{"mast": True}, {"allow_labhand": True}, {"untrusted": True}])
def test_broker_check_not_for_lab_work(w, data):  # noqa: F811
    wt = ready(w)
    w.task("t", workdir=str(wt), beacon_run="/r", **data)
    r = ledgerio.run_check(f"echo sock=$CCBRIDGE_TEST_SOCK; {CLIENT}", str(wt), 60)
    assert r["exit"] != 0 and r["tail"].startswith("sock=\n") and w.calls() == []


@pytest.mark.parametrize("where", store_both.BOTH)
def test_broker_check_the_task_is_found_where_the_store_has_it(w, where):  # noqa: F811
    """With config `store` on there is no task.json: a lab task looked for in the files only would get a broker."""
    wt = ready(w)
    with store_both.setting(where, str(w.home)):
        data = {"workdir": str(wt), "repo": str(w.repo), "beacon_run": str(w.tmp / "r9")}
        t = tasks.new_task("t", task_id="t-1", **data)
        assert testenv_broker._task_of(data["beacon_run"], "/none")["id"] == testenv_broker._task_of(None, str(wt))["id"] == "t-1"
        assert testenv_broker._task_of(None, str(w.repo)) == {}
        with testenv_broker.beside(config.load(), str(wt)) as broker:
            assert broker
        t.update(mast=True)
        with testenv_broker.beside(config.load(), str(wt)) as broker:
            assert broker is None


def test_broker_check_other_repositories_see_no_change(w):  # noqa: F811
    """No socket, thread, Docker call or state folder, and a stale address does not reach a verify."""
    wt = ready(w, names=["another"])
    w.monkeypatch.setenv("CCBRIDGE_TEST_SOCK", "/stale")
    w.monkeypatch.setattr(testenv_broker.Broker, "start", lambda *a, **k: pytest.fail("a broker"))
    a = beacon(w, "echo sock=$CCBRIDGE_TEST_SOCK")
    w.task("t", workdir=str(wt), beacon_run=a[2])
    before = threading.active_count()
    for names in (["another"], []):
        write(w.home / "config.json", json.dumps({"test_env": names}))
        assert ledgerio.run_check("echo sock=$CCBRIDGE_TEST_SOCK", str(wt), 60)["tail"] == "sock="
        assert ledgerio.call(*a, "propose", timeout=60, problem="P1", candidate="c") == [0, "sock=\n"]
        assert mergeq_patch.run_suite("true", str(wt), w.tmp / "out", 60) == (True, [])
    assert threading.active_count() == before and w.calls() == [] and w.sockets() == []
    assert not (w.home / "testenv").exists()


def test_broker_check_other_repositories_without_a_main_checkout(w, capfd):  # noqa: F811
    """A worktree of a bare clone, a `.git` that git cannot read, a task's worktree that names another repository: silent when
    its repository is not in test_env, one line when it is."""
    wt = ready(w, names=["another"])
    bare, broken = w.tmp / "wt", w.tmp / "broken"
    git(w.tmp, "clone", "-q", "--bare", str(w.repo), str(w.tmp / "plain.git"))
    git(w.tmp / "plain.git", "worktree", "add", "-q", str(bare), "main")
    write(broken / ".git", "gitdir: /nowhere\n")
    w.task("t", workdir=str(wt))
    (wt / ".git").write_text((bare / ".git").read_text())
    capfd.readouterr()
    for tree in (bare, broken, wt):
        assert ledgerio.run_check("exit 3", str(tree), 60)["exit"] == 3
        assert mergeq_patch.run_suite("true", str(tree), w.tmp / "out", 60) == (True, [])
        assert capfd.readouterr().err == "", tree
    write(w.home / "config.json", json.dumps({"test_env": [w.name]}))
    assert ledgerio.run_check("exit 3", str(bare), 60)["exit"] == 3 and capfd.readouterr().err == ""
    assert ledgerio.run_check("exit 3", str(wt), 60)["exit"] == 3
    assert "ccbridge test: no broker for this check" in capfd.readouterr().err and w.calls() == []


def test_broker_check_a_folder_that_is_no_repository(w):  # noqa: F811
    ready(w)
    (w.tmp / "plain").mkdir()
    assert ledgerio.run_check("exit 3", str(w.tmp / "plain"), 60)["exit"] == 3 and w.calls() == []


def test_broker_check_only_processes_of_the_check(w):  # noqa: F811
    """The broker serves what is below the ccbridge that checks (here this test), not a process that left it."""
    wt = ready(w)
    with testenv_broker.beside(testenv_broker.config.load(), str(wt)) as b:
        assert w.asked(b)[0] == 0
        cmd = f"CCBRIDGE_TEST_SOCK={b.sock} setsid -f sh -c '{CLIENT} > {w.tmp}/away 2>&1; echo code $? >> {w.tmp}/away'"
        subprocess.run(cmd, shell=True, check=True, cwd=str(wt))
        wait_for(lambda: (w.tmp / "away").exists() and "code" in (w.tmp / "away").read_text())
    assert (w.tmp / "away").read_text().splitlines()[-1] == "code 125" and len(w.calls("run")) == 1
