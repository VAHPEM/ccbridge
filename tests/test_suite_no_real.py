# -*- coding: utf-8 -*-
"""The suite never starts the user's Claude Code and leaves no process behind: the guards themselves, seen refusing
(`no_real_terminal.py`: the shim on PATH; `leftovers.py`: the check at the end of a run). Nor does it start a run board
that no test asked for (`childshim/usercustomize.py`, `board_http.allow_board`)."""
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from unittest import mock

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import board_http  # noqa: E402
import leftovers  # noqa: E402
import no_real_terminal  # noqa: E402

from ccbridge import boardserver, boardsock, cli_base, config  # noqa: E402

AGENT = "claude"
linux = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc: a process's environment by its pid")


def inner(tmp_path, body, **env):
    """A pytest run of its own over one file with `body`, with both guards."""
    (tmp_path / "test_inner.py").write_text(textwrap.dedent(body))
    (tmp_path / "conftest.py").write_text("import leftovers\nleftovers.GRACE = 1.0\n")
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no_real_terminal", "-p",
                        "leftovers", "test_inner.py"], capture_output=True, text=True, cwd=str(tmp_path), timeout=120,
                       env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(TESTS), str(TESTS.parent)]), **env))
    return p.returncode, p.stdout + p.stderr


def gone(pid):
    end = time.time() + 10
    while time.time() < end:
        try:
            if Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] == "Z":
                return True
        except OSError:
            return True
        time.sleep(0.05)
    return False


def test_suite_no_real_claude_found_only_the_shim():
    shim = os.path.join(no_real_terminal.BIN, AGENT)
    with mock.patch.dict(os.environ):
        os.environ.pop("CCBRIDGE_CLAUDE", None)
        assert shutil.which(AGENT) == cli_base.find_claude(dict(config.DEFAULTS)) == shim


def test_suite_no_real_claude_a_test_that_starts_it_fails(tmp_path):
    rc, out = inner(tmp_path, f"""
        import subprocess
        def test_starts_it():
            assert subprocess.run([{AGENT!r}, "--version"], capture_output=True).returncode == 1
        def test_quiet():
            pass
    """)
    assert rc == 1 and "2 passed, 1 error" in out, out
    assert "ERROR test_inner.py::test_starts_it" in out and f"{AGENT} --version" in out, out


@linux
def test_suite_no_real_claude_a_process_left_running_fails_the_run(tmp_path):
    rc, out = inner(tmp_path, """
        import subprocess, sys
        CODE = ("import subprocess; print(subprocess.Popen(['/bin/sleep', '600'], start_new_session=True, stdin=-3,"
                " stdout=-3, stderr=-3).pid)")
        def test_leaves_one():                      # detached: its parent is gone, its session its own
            pid = subprocess.run([sys.executable, "-c", CODE], capture_output=True, text=True, check=True).stdout
            open("pid", "w").write(pid)
        def test_quiet():
            pass
    """)
    pid = int((tmp_path / "pid").read_text())
    assert rc == 1 and "2 passed" in out, out
    assert f"ERROR test_inner.py::test_leaves_one - a process left running, now killed: pid {pid}: /bin/sleep 600" in out
    assert gone(pid)


@linux
def test_suite_no_real_claude_the_real_one_is_named(tmp_path):
    prog = tmp_path / AGENT / "versions" / "9.9.9"          # as the real one is installed; here it is `sleep`
    prog.parent.mkdir(parents=True)
    shutil.copy(os.path.realpath(shutil.which("python3")), prog)
    rc, out = inner(tmp_path, f"""
        import subprocess
        def test_pane():
            subprocess.Popen([{str(prog)!r}, "-S", "-c", "import time; time.sleep(600)"], start_new_session=True)
    """, PYTHONHOME=sys.base_prefix)
    assert rc == 1 and f"ERROR test_inner.py::test_pane - the REAL {AGENT} left running" in out, out


@linux
def test_suite_no_real_claude_one_that_ends_by_itself_is_fine(tmp_path):
    rc, out = inner(tmp_path, """
        import subprocess
        def test_ends_soon():
            subprocess.Popen(["/bin/sleep", "0.4"], start_new_session=True)
    """)
    assert rc == 0 and "ERROR" not in out, out


@linux
def test_suite_no_real_claude_this_run_is_checked():
    """conftest wires the check: this pytest has the hook, and its children carry the run's value."""
    conftest = sys.modules.get("conftest") or sys.modules["ccbridge_tests_conftest"]
    assert conftest.pytest_sessionfinish is leftovers.pytest_sessionfinish
    p = subprocess.Popen(["/bin/sleep", "600"])
    try:
        end = time.time() + 10
        while p.pid not in leftovers.running() and time.time() < end:
            time.sleep(0.02)
        assert p.pid in leftovers.running()
    finally:
        p.kill()
        p.wait()
    assert p.pid not in leftovers.running()


@linux
def test_suite_no_board_unless_a_test_asks_for_it(monkeypatch):
    """In this process and in a child; the test that asks gets one that is gone after its clean-up."""
    home, ends = Path(tempfile.mkdtemp(prefix="ccbn")), []

    def serve(env):
        return subprocess.run([sys.executable, "-S", str(TESTS / "detach.py"), str(TESTS.parent / "bin" / "ccbridge"), "serve"],
                              capture_output=True, text=True, env=env, timeout=60)
    try:
        monkeypatch.setenv("CCBRIDGE_HOME", str(home))
        monkeypatch.setattr(boardserver, "SPAWN_WAIT", 60.0)
        env = dict(os.environ)
        assert "allow_board" in boardserver.ensure_server(config.load())
        p = serve(env)
        assert p.returncode == 1 and "allow_board" in p.stdout + p.stderr, p
        assert boardsock.state() is None and board_http.board_pid(home) is None

        board_http.allow_board(ends.append, home, env)
        assert boardserver.ensure_server(config.load()).startswith("started")
        first = boardsock.state()["pid"]
        assert "already running" in serve(env).stdout
        ends[0]()
        assert gone(first) and board_http.ALLOW not in os.environ
        assert "started" in serve(env).stdout                      # a child whose `env` still asks
    finally:
        for end in ends:
            end()
        shutil.rmtree(home, ignore_errors=True)
