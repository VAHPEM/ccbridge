# -*- coding: utf-8 -*-
"""Tests and agents do not fill the shared /tmp: the run folder of a pytest process and its sweep (`tmp_owner`), the tests
and tools that made folders of their own, the warning (`ccbridge/tmpspace.py`) and the rule texts. Other jobs write to /tmp meanwhile:
the runs here get a temp folder of their own, and where a test must use /tmp it counts only names it made."""
import ast
import collections
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

import leftovers
import plugin_checkouts
import tmp_owner
from ccbridge import cli_admin, config, contract, orch_board, orch_quiet, rulepack, tmpspace

ROOT = Path(__file__).resolve().parents[1]
PYTEST_DIR = str(Path(pytest.__file__).resolve().parents[1])     # may be the user's own site, which another HOME hides
LIMIT = 120
PROC = pytest.mark.skipif(not os.path.exists("/proc/self/stat"), reason="no /proc here (macOS): no owner can be told dead, so a "
                          "sweep keeps every folder")
SAMPLE = '''
import os, time
def test_passes(tmp_path):
    (tmp_path / "f").write_text("x")
def test_other(tmp_path, tmp_path_factory):
    (tmp_path / "f").write_text("x")
    assert os.environ.get("SAMPLE") != "fail"
def test_waits(tmp_path):
    if os.environ.get("SAMPLE") == "wait":
        (tmp_path / "ready").write_text("x")
        time.sleep(600)
'''


@pytest.fixture
def temp(tmp_path):
    """The temp folder of the runs that a test starts."""
    d = tmp_path / "T"
    d.mkdir()
    return d


def pytest_cmd(temp, *args, **env):
    """(argv, environment) of a pytest with this suite's conftest, as `python3 -m pytest tests/x.py` loads it."""
    base = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "CCBRIDGE_"))}
    env = dict(base, TMPDIR=str(temp), PYTHONPATH=os.pathsep.join((str(ROOT / "tests"), str(ROOT), PYTEST_DIR)), **env)
    return [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *map(str, args)], env


def sample(temp, *more, **env):
    f = temp.parent / "test_sample.py"
    f.write_text(SAMPLE)
    return pytest_cmd(temp, "-p", "conftest", "-c", ROOT / "pyproject.toml", "--rootdir", temp.parent, f, *more, **env)


def finish(cmd, code=0):
    p = subprocess.run(cmd[0], env=cmd[1], cwd=str(ROOT), capture_output=True, text=True, timeout=LIMIT)
    assert p.returncode == code, p.stdout[-3000:] + p.stderr[-2000:]


def until(what, p=None):
    end = time.monotonic() + LIMIT
    while not what():
        assert time.monotonic() < end and (p is None or p.poll() is None), "it did not come"
        time.sleep(0.01)


# --- a direct pytest ---------------------------------------------------------------------------------------------------
def test_green_run_leaves_nothing(temp):
    finish(sample(temp))
    assert os.listdir(temp) == []


def test_only_a_failed_tests_folder_stays(temp):
    finish(sample(temp, SAMPLE="fail"), code=1)
    run, = temp.iterdir()
    assert sorted(os.listdir(run)) == [tmp_owner.OWNER, "p"]
    assert [d.name for d in (run / "p").iterdir() if d.is_dir() and not d.is_symlink()] == ["test_other0"]
    assert (run / "p" / "test_other0" / "f").read_text() == "x"
    finish(sample(temp))                                         # a later run's sweep leaves it
    assert [d.name for d in temp.iterdir()] == [run.name] and (run / "p" / "test_other0" / "f").exists()


ERRORS = '''
import pytest
@pytest.fixture
def bad_setup(tmp_path):
    (tmp_path / "f").write_text("x")
    raise RuntimeError("setup")
@pytest.fixture
def bad_teardown(tmp_path):
    yield
    pytest.fail("teardown")
@pytest.fixture
def skips(tmp_path):
    pytest.skip("setup")
def test_setup(bad_setup):
    pass
def test_teardown(bad_teardown, tmp_path):
    (tmp_path / "f").write_text("x")
def test_asks_late(request):
    (request.getfixturevalue("tmp_path") / "f").write_text("x")
    assert 0
def test_passes(tmp_path):
    (tmp_path / "f").write_text("x")
def test_passes_late(request):
    request.getfixturevalue("tmp_path")
def test_skipped_in_setup(skips):
    pass
def test_skipped(tmp_path):
    pytest.skip("body")
@pytest.mark.xfail
def test_xfail(tmp_path):
    assert 0
'''


@pytest.mark.parametrize("given", [False, True])
def test_the_folder_of_a_test_that_errors_in_setup_or_teardown_stays(temp, tmp_path, given):
    f = tmp_path / "test_errors.py"
    f.write_text(ERRORS)
    more = ["--basetemp", tmp_path / "mine"] if given else []
    finish(pytest_cmd(temp, "-p", "conftest", "-c", ROOT / "pyproject.toml", "--rootdir", tmp_path, f, *more), code=1)
    p = tmp_path / "mine" if given else next(temp.iterdir()) / "p"
    left = {d.name for d in p.iterdir() if d.is_dir() and not d.is_symlink()}
    assert left == {"test_setup0", "test_teardown0", "test_asks_late0"}
    assert all((p / d / "f").read_text() == "x" for d in left)


def test_a_basetemp_of_the_caller_is_used(temp, tmp_path):
    finish(sample(temp, "--basetemp", tmp_path / "mine", SAMPLE="fail"), code=1)
    assert (tmp_path / "mine" / "test_other0" / "f").exists() and os.listdir(temp) == []


@PROC
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGKILL])
def test_a_killed_runs_folder_goes_with_the_next_run_and_a_live_ones_stays(temp, sig):
    cmd = sample(temp, SAMPLE="wait")
    p = subprocess.Popen(cmd[0], env=cmd[1], cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        until(lambda: list(temp.glob("ccbt-*/p/test_waits0/ready")), p)
        run, = temp.iterdir()
        finish(sample(temp))                                     # another run beside it
        assert [d.name for d in temp.iterdir()] == [run.name] and (run / "p" / "test_waits0" / "ready").exists()
        p.send_signal(sig)
        p.wait(timeout=LIMIT)
        assert run.exists()                                      # what the signal skipped
        finish(sample(temp))
        assert os.listdir(temp) == []
    finally:
        p.kill()
        p.wait()


def test_the_paths_stay_short():
    """A socket's path has about 107 bytes: pytest's folder is no longer than its own `pytest-of-<user>/pytest-<n>`."""
    assert len(os.path.join("ccbt-12345678", "p")) <= len("pytest-of-me/pytest-1")
    assert len(os.path.basename(tmp_owner.RUN)) == len("ccbt-12345678")


# --- whose folder is it ------------------------------------------------------------------------------------------------
def owned(base, name="ccbt-", record=None, **change):
    d = base / (name + os.urandom(8).hex())              # random like the real ones: `in_use` looks for the name in all processes
    (d / "p" / "deep").mkdir(parents=True)
    (d / "p" / "deep" / "f").write_text("x")
    if record is None:
        record = json.dumps(dict(tmp_owner.me(), **change))
    if record:
        (d / tmp_owner.OWNER).write_text(record)
    return d


def dead():
    """The record of a process of this namespace that is gone."""
    p = subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE)
    r = {"pid": p.pid, "start": tmp_owner.start_of(p.pid), "ns": tmp_owner.namespace()}
    p.stdin.close()
    p.wait()
    return r


@PROC
def test_sweep_takes_a_dead_owners_folder(temp):
    d = owned(temp, **dead())
    tmp_owner.sweep([str(temp)])
    assert not d.exists()


@PROC
def test_sweep_takes_a_folder_whose_pid_now_belongs_to_another_process(temp):
    d = owned(temp, start="1")                                   # our pid, but not since then: the owner is gone
    tmp_owner.sweep([str(temp)])
    assert not d.exists()


@pytest.mark.parametrize("change", [{}, {"ns": "pid:[1]"}, {"ns": None}, {"start": None}, {"start": ""}, {"pid": None},
                                    {"pid": "1"}, {"pid": True}])
def test_sweep_keeps_a_live_or_unknown_owners_folder(temp, change):
    record = dict(dead(), **change) if change else {}
    d = owned(temp, **record)
    tmp_owner.sweep([str(temp)])
    assert (d / "p" / "deep" / "f").exists()


@pytest.mark.parametrize("record", ["", "{", "[]", "null", "7"])
def test_sweep_keeps_a_folder_without_a_readable_record(temp, record):
    d = owned(temp, record=record) if record else owned(temp, record=False)
    tmp_owner.sweep([str(temp)])
    assert (d / "p" / "deep" / "f").exists()


def test_sweep_keeps_another_users_folder_a_link_and_other_names(temp, tmp_path, monkeypatch):
    r = dead()
    other, elsewhere = owned(temp, "somebody-x", **r), owned(tmp_path, "target", **r)
    (temp / "ccbt-link").symlink_to(elsewhere)
    tmp_owner.sweep([str(temp)])
    assert other.exists() and (temp / "ccbt-link").is_symlink() and (elsewhere / "p").exists()
    mine = owned(temp, **r)
    with monkeypatch.context() as m:
        m.setattr(tmp_owner.os, "getuid", lambda uid=os.getuid(): uid + 1)
        tmp_owner.sweep([str(temp)])
    assert mine.exists()


def test_sweep_unknown_when_proc_cannot_tell(temp, monkeypatch):
    d = owned(temp, **dead())
    with monkeypatch.context() as m:
        m.setattr(tmp_owner.os, "readlink", lambda p: "1" if p == "/proc/self" else "pid:[7]")   # /proc of another namespace
        assert tmp_owner.namespace() is None
        tmp_owner.sweep([str(temp)])
    with monkeypatch.context() as m:
        m.setattr(tmp_owner, "start_of", lambda pid: None)
        tmp_owner.sweep([str(temp)])
    assert d.exists()


@PROC
def test_sweep_between_two_real_pid_namespaces(temp):
    """A REQ background run shares /tmp but not the pids: neither side takes the other's folder."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        pytest.skip("no bwrap here")
    ours = owned(temp, "ccbt-ours")
    code = ("import sys, tmp_owner, time, pathlib\n"
            "t = sys.argv[1]\n"
            "tmp_owner.sweep([t])\n"
            "d = tmp_owner.folder('ccbt-in', dir=t)\n"
            "pathlib.Path(t, 'ready').write_text(d)\n"
            "sys.stdin.read()\n")
    argv = [bwrap, "--dev-bind", "/", "/", "--unshare-pid", "--proc", "/proc", "--die-with-parent", sys.executable, "-c", code, str(temp)]
    p = subprocess.Popen(argv, env=dict(os.environ, PYTHONPATH=str(ROOT / "tests")), stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        end = time.monotonic() + LIMIT
        while not ((temp / "ready").exists() and (temp / "ready").read_text()):
            if p.poll() is not None:
                err = p.stderr.read().decode()
                if "bwrap: " in err and "Traceback" not in err:
                    pytest.skip("bwrap cannot start here: " + err[:200])
                pytest.fail(err)
            assert time.monotonic() < end
            time.sleep(0.01)
        theirs = Path((temp / "ready").read_text())
        assert ours.exists()                                     # its sweep did not see our process
        tmp_owner.sweep([str(temp)])
        assert theirs.exists() and tmp_owner.record_of(str(theirs))["ns"] != tmp_owner.namespace()
    finally:
        p.kill()
        p.wait()
        p.stdin.close()
        p.stderr.close()


def test_sweep_keeps_the_newest_folders_of_failed_tests(temp):
    made = []
    for i in range(tmp_owner.KEPT + 3):
        made.append(owned(temp, kept=1000.0 + i, ns="pid:[1]"))          # over, whichever namespace it ran in
    tmp_owner.sweep([str(temp)])
    assert set(temp.iterdir()) == set(made[3:])


def test_remove_opens_closed_folders_and_follows_no_link(temp, tmp_path):
    keep = tmp_path / "keep"
    keep.mkdir()
    (keep / "f").write_text("x")
    keep.chmod(0o500)
    d = owned(temp)
    (d / "p" / "link").symlink_to(keep)
    (d / "p" / "deep").chmod(0)
    tmp_owner.remove(str(d))
    assert not d.exists() and (keep / "f").exists() and keep.stat().st_mode & 0o777 == 0o500
    keep.chmod(0o700)


@PROC
def test_remove_leaves_the_record_while_something_is_left(temp, monkeypatch):
    d = owned(temp, **dead())
    with monkeypatch.context() as m:
        m.setattr(tmp_owner, "_clear", lambda path: None)
        tmp_owner.sweep([str(temp)])
    assert tmp_owner.record_of(str(d))
    rmdir = os.rmdir

    def written_into(path, **kw):                                # a process that outlived its run
        if path == str(d):
            (d / "late").write_text("x")
        return rmdir(path, **kw)
    with monkeypatch.context() as m:
        m.setattr(tmp_owner.os, "rmdir", written_into)
        tmp_owner.sweep([str(temp)])
    assert (d / "late").exists() and tmp_owner.record_of(str(d))
    tmp_owner.sweep([str(temp)])
    assert not d.exists()


def test_a_forked_child_does_not_remove_its_parents_folder(temp):
    code = ("import os, sys, tmp_owner\n"
            "d = tmp_owner.folder('ccbt-', dir=sys.argv[1])\n"
            "pid = os.fork()\n"
            "if not pid: sys.exit(0)\n"                          # with its exit handlers
            "os.waitpid(pid, 0)\n"
            "print(os.path.isdir(d))\n")
    out = subprocess.run([sys.executable, "-c", code, str(temp)], env=dict(os.environ, PYTHONPATH=str(ROOT / "tests")),
                         capture_output=True, text=True, timeout=LIMIT)
    assert (out.stdout, out.stderr) == ("True\n", "") and os.listdir(temp) == []


# --- those that made folders of their own ------------------------------------------------------------------------------
def test_graph_host_leaves_nothing(temp):
    finish(pytest_cmd(temp, "tests/test_graph_host.py", "-k", "foreign_host or old_server_replaced or head_checked"))
    assert os.listdir(temp) == []


@pytest.mark.parametrize("sig", [None, pytest.param(signal.SIGKILL, marks=PROC)])
def test_termrepos_leaves_nothing(temp, sig):
    """Its folders are in /tmp itself (sockets need the short path); only those of this run are looked at."""
    before = set(os.listdir("/tmp"))
    cmd = pytest_cmd(temp, "tests/test_termrepos.py", "-k", "TestTermreposCreate")
    p = subprocess.Popen(cmd[0], env=cmd[1], cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    seen = set()

    def look():
        for n in set(os.listdir("/tmp")) - before:
            if n.startswith("trp") and (tmp_owner.record_of("/tmp/" + n) or {}).get("pid") == p.pid:
                seen.add("/tmp/" + n)
        return seen
    try:
        until(look, p)
        if sig:
            p.send_signal(sig)
        while p.poll() is None:
            look()
            time.sleep(0.005)
        assert p.returncode == (-sig if sig else 0)
        if sig:
            finish(sample(temp))                                 # any later run
        assert [d for d in seen if os.path.exists(d)] == [] and os.listdir(temp) == []
    finally:
        p.kill()
        p.wait()


SHARED = """
import os, sys, time, unittest
from pathlib import Path
import chrome_page, tmp_owner
import mast_task_bases, term_helpers, test_ccbridge, test_merge_queue, test_names, test_names_backfill, test_overview_wake
import test_overview_watch, test_stray_noise, test_termlaunch, test_watch_cursor, test_webapi, test_worker_mcp
import deskapp_fakes, test_remote_access, test_suite_guard_owner, test_term_pane_names, test_webusage
from test_handoff_mine_pane import short
from test_pane_restore import env
sys.path.insert(0, os.path.join(os.path.dirname(tmp_owner.__file__), "tools", "model_bakeoff"))
sys.path.insert(0, os.path.join(os.path.dirname(tmp_owner.__file__), "macos"))
import relay, test_windows
ALL = [mast_task_bases.Rev3Unit, term_helpers.TermBase, test_ccbridge.Base, test_merge_queue.MQBase, test_names.NamesBase,
       test_names_backfill.BackfillBase, test_overview_wake.Base, test_overview_watch.Base, test_stray_noise.StrayBase,
       test_termlaunch.TermBase, test_watch_cursor.Base, test_webapi.WebBase, test_windows.WinBase, test_worker_mcp.Base,
       deskapp_fakes.Case, test_remote_access.RemoteBase, test_suite_guard_owner.Case, test_term_pane_names.Base, test_webusage.UsageBase]
SEEN = []
def check(self):
    tmp = next(getattr(self, a) for a in ("root", "base", "tmp") if hasattr(self, a))
    look(getattr(tmp, "name") if hasattr(tmp, "cleanup") else tmp, type(self))
def look(d, who):
    d = str(d)
    assert (tmp_owner.record_of(d) or {}).get("pid") == os.getpid(), (who, d)
    SEEN.append(d)
if os.environ.get("READY"):                        # all the folders are there when the signal comes
    def test_waits(env, short):
        look(env.home, "env")
        look(short, "short")
        out = relay.Relay("http://127.0.0.1:9")
        look(out.dir, "relay")
        kept = []                                  # a TemporaryDirectory goes with its last reference
        for base in ALL:
            t = type("Shared", (base,), {"runTest": check})()
            t.setUp()
            t.runTest()
            kept.append(t)
        with chrome_page._folder(), tmp_owner.TemporaryDirectory():
            Path(os.environ["READY"]).write_text("x")
            time.sleep(600)
else:
    for n, base in enumerate(ALL):
        globals()[f"TestShared{n}"] = type(f"TestShared{n}", (base,), {"test_it": check})
    del base
    def test_fixtures(env, short):
        look(env.home, "env")
        look(short, "short")
        out = relay.Relay("http://127.0.0.1:9")
        look(out.dir, "relay")
        out.close()
        assert not os.path.exists(out.dir)
    def test_all_ran():
        assert len(SEEN) == len(ALL) + 3
"""


def shared(temp, **env):
    f = temp.parent / "test_shared_sample.py"
    f.write_text(SHARED)
    env["CCBRIDGE_MAST_SRC"] = plugin_checkouts.PATHS["mast"]
    return pytest_cmd(temp, "-p", "conftest", "-c", ROOT / "pyproject.toml", "--rootdir", temp.parent, f, **env)


def owned_by(pid, temp):
    """The folders in `temp` and /tmp whose record names `pid` (some are in /tmp itself: a socket needs the short path)."""
    return {d for b in {str(temp), "/tmp"} for d in (os.path.join(b, n) for n in os.listdir(b))
            if (tmp_owner.record_of(d) or {}).get("pid") == pid}


def test_shared_bases_leave_nothing_after_a_green_run(temp):
    cmd = shared(temp)
    p = subprocess.Popen(cmd[0], env=cmd[1], cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    out = p.communicate(timeout=LIMIT)[0]
    assert p.returncode == 0, out[-3000:]
    assert os.listdir(temp) == [] and not owned_by(p.pid, temp)


@PROC
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGKILL])
def test_a_killed_run_with_a_shared_base_leaves_nothing_after_the_next(temp, sig):
    ready = temp.parent / "ready"
    cmd = shared(temp, READY=str(ready))
    p = subprocess.Popen(cmd[0], env=cmd[1], cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        until(ready.exists, p)
        left = owned_by(p.pid, temp)
        inside = {d for d in left if d.startswith(str(temp))}
        assert (len(inside), len(left)) == (21, 25), left
        p.send_signal(sig)
        p.wait(timeout=LIMIT)
        assert all(map(os.path.isdir, inside))                   # what the signal skipped; those in /tmp any other run may sweep
        finish(sample(temp))
        assert os.listdir(temp) == [] and not [d for d in left if os.path.exists(d)]
    finally:
        p.kill()
        p.wait()


def test_shared_base_folders_have_an_owner_and_a_name_the_sweep_knows(temp, monkeypatch):
    monkeypatch.setattr(tmp_owner.tempfile, "tempdir", str(temp))
    with tmp_owner.TemporaryDirectory() as d:
        assert tmp_owner.record_of(d) == dict(tmp_owner.me(), run=leftovers.RUN) and len(os.path.basename(d)) == len("tmp12345678")
    d = tmp_owner.folder("ccbridge-test-")
    assert os.path.dirname(d) == str(temp) and len(os.path.basename(d)) == len("ccbridge-test-12345678")     # no longer than before
    tmp_owner.remove(d)
    for make in (tmp_owner.folder, tmp_owner.TemporaryDirectory):
        with pytest.raises(ValueError):
            make("unknown-")
    assert os.listdir(temp) == []


# Modules whose temporary folders have a sweep of their own, or lie in the home folder on purpose (box_trial).
OWN_SWEEP = {"box_trial", "claude_plan", "run_parallel", "store_bench", "store_cluster"}


def unowned_shared(folder):
    """["module.name:line"]: a call that makes a temporary folder or file without an owner, in code of `folder` that another
    file there imports: the imported name itself, or what that uses in its own module (a base class, a fixture, a function)."""
    trees = {}
    for f in sorted(folder.rglob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        trees.setdefault(f.stem, ast.Module([], [])).body.extend(tree.body)        # two files of one name (conftest): both count
    used = collections.defaultdict(set)                         # module -> the names other files take from it
    for me_, tree in trees.items():
        alias = {}
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                alias.update({a.asname or a.name.split(".")[0]: a.name.split(".")[-1] for a in n.names})
            elif isinstance(n, ast.ImportFrom):
                used[(n.module or "").split(".")[-1]] |= {a.name for a in n.names}
                alias.update({a.asname or a.name: a.name for a in n.names if a.name in trees})
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and alias.get(n.value.id, me_) != me_:
                used[alias[n.value.id]].add(n.attr)
    bad = []
    for module in sorted(set(trees) & set(used) - OWN_SWEEP - {"tmp_owner"}):
        tops, makers = collections.defaultdict(list), set()
        for n in trees[module].body:
            if isinstance(n, ast.If) and "__name__" in ast.unparse(n.test):              # an import does not run it
                continue
            names = [n.name] if hasattr(n, "name") else [x.id for x in ast.walk(n) if isinstance(x, ast.Name)
                                                         and isinstance(x.ctx, ast.Store)]
            for name in names or [""]:                          # "": runs at the import
                tops[name].append(n)
            if isinstance(n, ast.ImportFrom) and n.module == "tempfile":
                makers |= {a.asname or a.name for a in n.names}
        todo, seen = ["", *(tops if "*" in used[module] else used[module])], set()
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            for top in tops.get(name, ()):
                for n in ast.walk(top):
                    if isinstance(n, ast.Name) or isinstance(n, ast.arg):
                        todo.append(n.id if isinstance(n, ast.Name) else n.arg)         # an argument may be a fixture
                    if not isinstance(n, ast.Call):
                        continue
                    f, inside = n.func, any(k.arg == "dir" and "tmp_owner." in ast.unparse(k.value) for k in n.keywords)
                    if inside or not (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "tempfile"
                                      or isinstance(f, ast.Name) and f.id in makers):
                        continue
                    if getattr(f, "attr", getattr(f, "id", "")) not in ("gettempdir", "TemporaryFile"):      # no name to leave
                        bad.append(f"{module}.{name}:{n.lineno}")
    return sorted(set(bad))


def test_shared_base_folders_of_all_shared_helpers_have_an_owner(tmp_path):
    (tmp_path / "helpers.py").write_text(
        "import tempfile, tmp_owner\nfrom tempfile import mkdtemp as made\n"
        "class Root:\n    def setUp(self): self.tmp = tempfile.mkdtemp()\n"
        "class Base(Root): pass\n"
        "def fix(): return made()\n"
        "def test_x(fix): pass\n"
        "def fine(): return tmp_owner.folder('ccbt-'), tempfile.mkstemp(dir=tmp_owner.run_folder()), tempfile.gettempdir()\n"
        "def its_own(): return tempfile.mkdtemp()\n")
    (tmp_path / "test_a.py").write_text("import helpers as h\nfrom helpers import fine, test_x\nclass T(h.Base): pass\n")
    assert unowned_shared(tmp_path) == ["helpers.Root:4", "helpers.fix:6"]       # the search itself finds them
    assert unowned_shared(ROOT / "tests") == []


@PROC
@pytest.mark.parametrize("by", ["argument", "environment", "cwd"])
def test_shared_base_folder_that_a_command_of_the_killed_test_still_uses(temp, by):
    """The command makes its folder again when it is gone (as every ccbridge command does with its home)."""
    d = owned(temp, "ccbridge-test-", record=json.dumps(dead()))
    (d / "home").mkdir()
    code = ("import os, sys\nd = sys.argv[1:] and sys.argv[1] or os.environ.get('D') or os.getcwd()\n"
            "print('up', flush=True)\nsys.stdin.readline()\nos.makedirs(d + '/home/tasks')\nprint('made', flush=True)\nsys.stdin.readline()")
    p = subprocess.Popen([sys.executable, "-c", code, *([str(d)] if by == "argument" else [])], text=True,
                         env=dict(os.environ, **({"D": str(d)} if by == "environment" else {})), cwd=str(d if by == "cwd" else ROOT),
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert p.stdout.readline() == "up\n"
        tmp_owner.sweep([str(temp)])
        assert os.listdir(d) == [tmp_owner.OWNER]                # emptied, and still known
        print("go", file=p.stdin, flush=True)
        assert p.stdout.readline() == "made\n"
        p.communicate("end\n", timeout=LIMIT)
        tmp_owner.sweep([str(temp)])
        assert os.listdir(temp) == []
    finally:
        p.kill()
        p.wait()


@pytest.fixture
def server():
    """Starts a process in a folder, like a test's board server: `server(folder, marker)`; None: without a marker."""
    started = []

    def start(d, mark):
        env = {k: v for k, v in os.environ.items() if k != tmp_owner.MARK_ENV}
        started.append(subprocess.Popen(["sleep", "600"], env=dict(env, D=str(d), **({tmp_owner.MARK_ENV: mark} if mark else {}))))
        until(lambda: b"sleep" in Path(f"/proc/{started[-1].pid}/cmdline").read_bytes())       # its own environment, not ours
        return started[-1]
    yield start
    for p in started:
        p.kill()
        p.wait()


def marked_folder(temp, mark, record=None):
    return owned(temp, "ccbridge-test-", record=json.dumps(dict(record or dead(), run=mark)))


@PROC
def test_shared_base_server_of_a_dead_run_ends_and_its_folder_goes(temp, server):
    mark = os.urandom(16).hex()
    d = marked_folder(temp, mark)
    p = server(d, mark)
    tmp_owner.sweep([str(temp)])
    assert p.wait(timeout=LIMIT) == -signal.SIGKILL and os.listdir(temp) == []


@PROC
def test_shared_base_servers_that_are_not_of_a_dead_run_stay(temp, server):
    mark, live = os.urandom(16).hex(), os.urandom(16).hex()
    d = marked_folder(temp, mark)
    marked_folder(temp, live, tmp_owner.me())
    marked_folder(temp, "in-another-namespace", dict(dead(), ns="pid:[1]"))
    stay = [server(d, m) for m in (live, "in-another-namespace", os.urandom(16).hex(), mark + "0", mark[:-1], None)]
    gone = server(d, mark)
    tmp_owner.sweep([str(temp)])
    assert gone.wait(timeout=LIMIT) == -signal.SIGKILL
    assert [p.poll() for p in stay] == [None] * len(stay)
    assert os.listdir(d) == [tmp_owner.OWNER] and len(os.listdir(temp)) == 3          # in use: emptied, still known


@PROC
@pytest.mark.parametrize("why", ["no marker", "empty marker", "no pidfd", "refused pidfd", "another process by then", "another namespace",
                                 "another user", "an ancestor"])
def test_shared_base_nothing_is_killed_when_in_doubt(temp, server, monkeypatch, why):
    mark = os.urandom(16).hex()
    d = marked_folder(temp, {"no marker": None, "empty marker": ""}.get(why, mark))
    p = server(d, mark)
    o, readlink, stat_, marked, asked = tmp_owner, os.readlink, os.stat, tmp_owner._marked, []
    with monkeypatch.context() as m:
        if why == "no pidfd":
            m.delattr(o.os, "pidfd_open")
        elif why == "refused pidfd":
            m.setattr(o.os, "pidfd_open", lambda pid: (_ for _ in ()).throw(PermissionError()))
        elif why == "another process by then":              # the second look, with the pidfd held, finds another one
            m.setattr(o, "_marked", lambda pid, marks: marked(pid, marks) and pid == p.pid and asked.append(pid) is None and len(asked) % 2 == 1)
        elif why == "another namespace":
            m.setattr(o.os, "readlink", lambda f: "pid:[1]" if f == f"/proc/{p.pid}/ns/pid" else readlink(f))
        elif why == "another user":
            m.setattr(o.os, "stat", lambda f, *a, **k: types.SimpleNamespace(st_uid=os.getuid() + 1) if f == f"/proc/{p.pid}"
                      else stat_(f, *a, **k))
        elif why == "an ancestor":
            family = o._family()
            assert {os.getpid(), os.getppid()} <= family
            m.setattr(o, "_family", lambda: family | {p.pid})
        tmp_owner.sweep([str(temp)])
    assert p.poll() is None and os.listdir(d) == [tmp_owner.OWNER]


def test_shared_base_only_the_run_itself_records_its_marker(temp):
    """A child has the marker in its environment too; were it in the child's record, its death would end the live run's processes."""
    code = "import sys, tmp_owner\nprint(tmp_owner.record_of(tmp_owner.folder('ccbt-', dir=sys.argv[1])))"
    out = subprocess.run([sys.executable, "-c", code, str(temp)], env=dict(os.environ, PYTHONPATH=str(ROOT / "tests")),
                         capture_output=True, text=True, timeout=LIMIT)
    assert out.returncode == 0 and "'pid'" in out.stdout and "run" not in out.stdout, out
    assert tmp_owner.record_of(tmp_owner.RUN)["run"] == leftovers.RUN == os.environ[tmp_owner.MARK_ENV]
    pid = os.fork()
    if not pid:
        os._exit(0 if "run" not in tmp_owner._record() else 1)
    assert os.waitpid(pid, 0)[1] == 0


@PROC
def test_shared_base_folder_in_use_at_the_start_goes_at_the_end_of_that_run(temp):
    d = owned(temp, "ccbridge-test-", record=json.dumps(dead()))
    p = subprocess.Popen(["sleep", "600"], cwd=str(d))
    f = temp.parent / "test_ends_it.py"
    f.write_text(f"import os, signal\ndef test_it():\n    assert os.path.isdir({str(d)!r})\n    os.kill({p.pid}, signal.SIGKILL)\n"
                 f"    while open('/proc/{p.pid}/stat').read().split()[2] != 'Z':\n        pass\n")
    try:
        finish(pytest_cmd(temp, "-p", "conftest", "-c", ROOT / "pyproject.toml", "--rootdir", temp.parent, f))
        assert os.listdir(temp) == []
    finally:
        p.kill()
        p.wait()


@pytest.fixture
def judge(monkeypatch, temp):
    monkeypatch.syspath_prepend(str(ROOT / "tests" / "tools" / "model_bakeoff"))
    monkeypatch.setattr(tmp_owner.tempfile, "tempdir", str(temp))
    import judge
    return judge


def test_judge_leaves_nothing(judge, temp, tmp_path, monkeypatch):
    seen = []

    def run(argv, timeout, log):
        seen.extend(os.listdir(temp))
        closed = next(temp.glob("bakeoff-tree-*")) / "repo" / "closed"         # what a tested program may leave
        closed.mkdir()
        (closed / "f").write_text("x")
        closed.chmod(0o500)
        return 0, None
    monkeypatch.setattr(judge.sandbox, "run", run)
    monkeypatch.setattr(judge, "lay_tests", lambda *a: None)
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "a.py").write_text("")
    assert judge.tests_on("repo", "HEAD", ["tests/test_a.py"], tree=str(tree)) == {}
    assert {n.rsplit("-", 1)[0] for n in seen} == {"bakeoff-tree", "bakeoff-judge"} and os.listdir(temp) == []


@PROC
def test_judge_removes_what_a_killed_judge_left(judge, temp):
    code = "import judge, os, signal; judge.room('bakeoff-tree-'); os.kill(os.getpid(), signal.SIGKILL)"
    p = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT / "tests" / "tools" / "model_bakeoff"),
                       env=dict(os.environ, TMPDIR=str(temp)), capture_output=True, text=True, timeout=LIMIT)
    assert p.returncode == -signal.SIGKILL, p.stderr
    left, = os.listdir(temp)
    new = judge.room("bakeoff-tree-")
    assert os.listdir(temp) == [new.name] and new.name != left
    tmp_owner.remove(str(new))


# --- the warning -------------------------------------------------------------------------------------------------------
def fs(inodes=10, bytes_=10, files=1000):
    """A statvfs answer with these percentages in use."""
    return types.SimpleNamespace(f_files=files, f_ffree=files - files * inodes // 100, f_favail=files - files * inodes // 100,
                                 f_blocks=1000, f_bfree=1000 - 10 * bytes_, f_bavail=1000 - 10 * bytes_)


@pytest.fixture
def full(monkeypatch, tmp_path):
    """full(inodes=, bytes_=, files=): what statvfs says of the temp folder from now on. Its list `asked`: the calls."""
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    monkeypatch.delenv("CCBRIDGE_TMP_CHECK", raising=False)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    real = os.statvfs

    def say(**kw):
        say.asked = []

        def statvfs(path):
            if str(path) != str(tmp_path):
                return real(path)
            say.asked.append(path)
            return fs(**kw)
        monkeypatch.setattr(os, "statvfs", statvfs)
    return say


@pytest.mark.parametrize("state, says", [
    ({"inodes": 81}, "81% of its inodes used"), ({"bytes_": 92}, "92% of its bytes used"),
    ({"inodes": 85, "bytes_": 99}, "85% of its inodes, 99% of its bytes used"),
    ({"inodes": 80, "bytes_": 80}, ""), ({"inodes": 5, "bytes_": 5}, ""),
    ({"files": 0}, ""), ({"files": 0, "bytes_": 90}, "is nearly full: 90% of its bytes used")])
def test_warning_above_80_percent(full, tmp_path, state, says):
    full(**state)
    line = tmpspace.warning()
    assert (says in line and line.startswith(str(tmp_path)) and "remove scratch folders" in line) if says else line == ""
    assert "\n" not in line and tmpspace.doctor_row()[0] == ("WARN" if says else "OK")


def test_warning_just_above_the_limit_never_reads_80():
    u = {"dir": "/tmp", "inodes": tmpspace._share(1000, 199, 199), "bytes": None}
    assert "81% of its inodes" in tmpspace.warning(u)


def test_warning_a_folder_that_cannot_be_asked(monkeypatch, full):
    def refuse(path):
        raise OSError("no")
    monkeypatch.setattr(os, "statvfs", refuse)
    assert tmpspace.board_lines() == [] and tmpspace.doctor_row()[0] == "INFO"


def test_warning_looks_at_the_temp_folder_without_writing(monkeypatch):
    """`tempfile.gettempdir` moves on to /var/tmp when /tmp is full: just then the warning would go."""
    for v in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.delenv(v, raising=False)
    assert tmpspace.folder() == "/tmp"
    monkeypatch.setenv("TMPDIR", "/nonexistent")
    assert tmpspace.folder() == "/tmp"


@pytest.mark.parametrize("quiet", [True, False])
def test_warning_on_the_board_and_in_tick(full, monkeypatch, quiet):
    cfg = config.load()
    for ask in (orch_board.board_items, lambda c: orch_board.tick_items(c, window=False)):
        with orch_quiet.view(quiet=quiet, rows=not quiet):
            full(inodes=91)
            text, items = ask(cfg)
            lines = text.splitlines()
            at = lines.index("NEEDS YOU (the orchestrator):")
            assert [ln for ln in lines[at:] if "91% of its inodes used" in ln] and text.count("is nearly full") == 1
            assert items == [] and len(full.asked) == 1       # no item: it wakes no watch; one statvfs
            full(inodes=80)
            text, _ = ask(cfg)
            assert "is nearly full" not in text and "Nothing needs the orchestrator right now." in text


def test_warning_in_doctor(full, monkeypatch, capsys):
    monkeypatch.setattr(cli_admin, "find_claude", lambda cfg: "/nonexistent/claude")
    for state, row in (({"inodes": 91}, "WARN temp folder: "), ({}, "OK   temp folder: "), ({"files": 0}, "OK   temp folder: ")):
        full(**state)
        cli_admin.cmd_doctor(None)
        lines = [ln for ln in capsys.readouterr().out.splitlines() if "temp folder" in ln]
        assert len(lines) == 1 and lines[0].startswith(row), lines
        assert ("91% of its inodes used" in lines[0]) == (state == {"inodes": 91}) and ("inodes" in lines[0]) == ("files" not in state)


# --- the rules ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("node", ["builder", "reviewer"])
def test_rules_tell_a_worker_where_scratch_files_go(node, monkeypatch, tmp_path):
    """In the text its session starts with, not only in the source file."""
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    text = contract.beacon_prompt("t1", "the task", node=node)
    assert text.count("- Scratch: one folder from `mktemp -d`, removed before you end; never a hand-named one in `/tmp`.") == 1


@pytest.mark.parametrize("node", ["orchestrator", "app"])
def test_rules_tell_an_orchestrator_where_scratch_files_go(node):
    text, packed = rulepack.rules(node)
    assert packed and text.count("scratch files in `~/.ccbridge/scratch/`, never in `/tmp`; remove large ones at the end.") == 1


def test_rules_stay_within_the_caps():
    assert rulepack.check() == [] and rulepack.gaps() == []
