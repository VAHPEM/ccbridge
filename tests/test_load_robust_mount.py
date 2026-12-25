# -*- coding: utf-8 -*-
"""bwrap takes over every mount of the machine; one that goes meanwhile (Docker makes and drops a /tmp/containerd-mount<n> for each
container) ends it before the program has begun. Such a start is made again, by a REQ background run's sandbox
(`reqbg_bwrap.popen`) and by the box (`box.popen`); nothing that has begun is ever started twice. The moment is forced: a
bwrap that ends as the real one did (its words and exit code from the merge queue's output of 25 Dec 2026), then the real one."""
import os
import select
import signal
import subprocess
import sys

import pytest

from box_world import real_box
from ccbridge import box, reqbg_bwrap
from run_sandbox import linux_sandbox
from test_reqbg_bwrap import env, inside, user  # noqa: F401  (env, user: fixtures)

GONE = ("bwrap: Can't bind mount /oldroot/ on /newroot/: Unable to apply mount flags: remount "
        '"/newroot/tmp/containerd-mount460874093": Invalid argument')
REAL = "/usr/bin/bwrap"
PIPES = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


@pytest.fixture
def bad(tmp_path, monkeypatch):
    """bad(n, end): the first `n` starts end with `end`, before anything ran. -> how many starts there were."""
    count, fake = tmp_path / "starts", tmp_path / "bwrap"

    def make(n, end=f"echo '{GONE.replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}' >&2; exit 1"):
        count.write_text("")
        # `--help` (`box._overlay` asks it once per process) is no start
        fake.write_text(f'#!/bin/sh\n[ "$1" = --help ] && exec {REAL} --help\n'
                        f'echo >> "{count}"\nif [ "$(wc -l < "{count}")" -le {n} ]; then {end}; fi\nexec {REAL} "$@"\n')
        fake.chmod(0o755)
        for mod in (reqbg_bwrap, box):
            monkeypatch.setattr(mod, "BWRAP", str(fake))
        return lambda: len(count.read_text().splitlines())
    return make


def in_box(argv):
    p = box.popen(box.Box({}, tool_paths=[]), argv, "/", **PIPES)
    out, err = p.communicate(timeout=60)
    return p.returncode, out, err


@linux_sandbox
def test_load_robust_mount_a_run_starts_though_a_mount_went(user, bad):  # noqa: F811
    starts = bad(2)
    assert inside(["/bin/echo", "ran"]) == (0, "ran\n", "") and starts() == 3
    starts = bad(1)
    assert reqbg_bwrap.probe() is None and starts() == 2            # its trial: `req bg start` was refused by it


@real_box
def test_load_robust_mount_a_box_stands_though_a_mount_went(bad):
    starts = bad(2)
    assert in_box(["/bin/echo", "ran"]) == (0, "ran\n", "") and starts() == 3


@linux_sandbox
def test_load_robust_mount_a_sandbox_that_never_stands_says_why(user, bad):  # noqa: F811
    starts = bad(99)
    rc, out, err = inside(["/bin/echo", "ran"])
    assert (rc, out, err.strip()) == (1, "", GONE) and starts() == reqbg_bwrap.STARTS
    assert "Invalid argument" in reqbg_bwrap.probe()


@real_box
def test_load_robust_mount_a_box_that_never_stands_is_refused(bad):
    starts = bad(99)
    with pytest.raises(box.BoxError, match="exit 1"):
        in_box(["/bin/echo", "ran"])
    assert starts() == reqbg_bwrap.STARTS


@linux_sandbox
def test_load_robust_mount_a_run_that_began_is_never_started_again(user, bad, tmp_path):  # noqa: F811
    starts, did = bad(0), tmp_path / "did"
    assert inside(["/bin/sh", "-c", f"echo x >> {did}; exit 1"])[0] == 1
    assert did.read_text() == "x\n" and starts() == 1
    rc, _, err = inside(["/nonexistent/program"])
    assert rc == 1 and "/nonexistent/program" in err and starts() == 2      # one start more, for this second run


@real_box
def test_load_robust_mount_a_program_that_began_in_a_box_is_never_started_again(bad):
    starts = bad(0)
    assert in_box(["/bin/sh", "-c", "exit 1"])[0] == 1 and starts() == 1


@linux_sandbox
@real_box
def test_load_robust_mount_a_stopped_start_is_not_made_again(user, bad):  # noqa: F811
    starts = bad(99, "kill -TERM $$")
    p = reqbg_bwrap.popen(["/bin/echo", "ran"], cwd="/", **PIPES)
    p.communicate(timeout=60)
    assert p.returncode == -signal.SIGTERM and starts() == 1
    with pytest.raises(box.BoxError):
        in_box(["/bin/echo", "ran"])
    assert starts() == 2


@linux_sandbox
def test_load_robust_mount_the_run_gets_nothing_of_the_start(user):  # noqa: F811
    """No open file more, the caller's environment as it was, and SIGPIPE as a program expects it."""
    p = reqbg_bwrap.popen(["/bin/sh", "-c", "ls /proc/$$/fd | tr '\\n' ' '; tr '\\0' ' ' < /proc/$$/environ; "
                           "grep SigIgn /proc/$$/status"], cwd="/", env={"PATH": "/usr/bin:/bin"}, **PIPES)
    out, err = p.communicate(timeout=60)
    fds, _, rest = out.partition("PATH=")
    ignored = int(rest.split("SigIgn:")[1], 16)
    assert set(fds.split()) <= {"0", "1", "2", "10", "255"} and "LC_CTYPE" not in rest, (out, err)
    assert not ignored & (1 << (signal.SIGPIPE - 1)), out
    p = reqbg_bwrap.popen([sys.executable, "-c", "import os; print(os.environ['LC_CTYPE'])"], cwd="/",
                          env={"PATH": os.environ["PATH"], "LC_CTYPE": "C.UTF-8"}, **PIPES)
    assert p.communicate(timeout=60)[0] == "C.UTF-8\n"


# --- found by the review of the first form ---------------------------------------------------------------------------
@linux_sandbox
def test_load_robust_mount_a_slow_start_still_runs(user, bad, monkeypatch):  # noqa: F811
    """Later than `START_S` the caller goes on without the sign: the run begins all the same."""
    starts = bad(1, "sleep 2; exec " + REAL + ' "$@"')
    monkeypatch.setattr(reqbg_bwrap, "START_S", 0.2)
    assert inside(["/bin/echo", "ran"]) == (0, "ran\n", "") and starts() == 1


@linux_sandbox
@pytest.mark.parametrize("stands", [True, False])
def test_load_robust_mount_an_interrupted_start_runs_nothing(user, tmp_path, monkeypatch, stands):  # noqa: F811
    """Stopped before or after the sandbox stood: `popen` gives no process back, so nothing may run on alone."""
    did, real, look, seen = tmp_path / "did", subprocess.Popen, select.select, []

    def stop(r, w, x, t=None):
        if stands:
            assert look(r, w, x, 60)[0]
        raise KeyboardInterrupt

    def kept(*a, **k):
        seen.append(os.pipe())                  # what bwrap leaves behind holds it: its end says that all of it is gone
        return real(*a, **dict(k, pass_fds=(*k["pass_fds"], seen[0][1])))
    with monkeypatch.context() as m:
        m.setattr(reqbg_bwrap.select, "select", stop)
        m.setattr(reqbg_bwrap.subprocess, "Popen", kept)
        with pytest.raises(KeyboardInterrupt):
            reqbg_bwrap.popen(["/bin/sh", "-c", f"echo x > {did}"], cwd="/", **PIPES)
    r, w = seen[0]
    os.close(w)
    assert look([r], [], [], 60)[0] and os.read(r, 1) == b""
    os.close(r)
    assert not did.exists()


@real_box
def test_load_robust_mount_a_box_program_that_ended_between_two_looks_is_not_started_again(bad, tmp_path, monkeypatch):
    """The caller stands still after a look that saw nothing, until the program is through with exit 1."""
    starts, did, looks, mine, real = bad(0), tmp_path / "did", [], [], subprocess.Popen

    class Kept(real):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            mine.append(self)

    def late(r, w, x, t=None):
        if looks:
            return select.select(r, w, x, t)
        looks.append(1)
        os.waitid(os.P_PID, mine[-1].pid, os.WEXITED | os.WNOWAIT)          # through, not reaped: `poll` sees it next
        return [], [], []
    monkeypatch.setattr(box, "select", type("Late", (), {"select": staticmethod(late)}))
    monkeypatch.setattr(box.subprocess, "Popen", Kept)
    p = box.popen(box.Box({}, write=[str(tmp_path)], tool_paths=[]), ["/bin/sh", "-c", f"echo x >> {did}; exit 1"], "/", **PIPES)
    p.communicate(timeout=60)
    assert (p.returncode, did.read_text(), starts()) == (1, "x\n", 1)


@linux_sandbox
def test_load_robust_mount_a_script_without_a_shebang_runs(user, tmp_path):  # noqa: F811
    """By its path and by PATH, with its arguments, as bwrap's own execvp starts it."""
    f = tmp_path / "job"
    f.write_text('echo "ran $1 $0"\n')
    f.chmod(0o755)
    assert inside([f, "a b"]) == (0, f"ran a b {f}\n", "")
    p = reqbg_bwrap.popen(["job", "x"], cwd="/", env={"PATH": f"/nonexistent:{tmp_path}:/usr/bin:/bin"}, **PIPES)
    assert p.communicate(timeout=60) == (f"ran x {f}\n", "") and p.returncode == 0
    f.chmod(0o644)
    rc, _, err = inside([f])
    assert rc == 1 and "Permission denied" in err


@linux_sandbox
def test_load_robust_mount_the_run_keeps_the_callers_lc_ctype(user):  # noqa: F811
    for given in ({}, {"LC_CTYPE": "C"}, {"LC_CTYPE": "POSIX"}, {"LC_CTYPE": ""}, {"LC_CTYPE": "C.UTF-8"}):
        p = reqbg_bwrap.popen(["/usr/bin/env"], cwd="/", env={"PATH": "/usr/bin:/bin", **given}, **PIPES)
        out = p.communicate(timeout=60)[0].splitlines()
        assert [x for x in out if x.startswith("LC_")] == [f"{k}={v}" for k, v in given.items()], given


@linux_sandbox
@real_box
def test_load_robust_mount_a_log_says_that_it_was_started_again(user, bad, tmp_path):  # noqa: F811
    """The failed start's words are in the caller's file already: a line after them says that they did not count."""
    def go(what, **how):
        with open(tmp_path / "log", "wb") as fh:
            p = what(["/bin/echo", "ran"], stdin=subprocess.DEVNULL, **{k: fh if v == "log" else v for k, v in how.items()})
            assert p.wait(60) == 0
        return (tmp_path / "log").read_text()

    def boxed(argv, **kw):
        return box.popen(box.Box({}, tool_paths=[]), argv, "/", **kw)

    def req(argv, **kw):
        return reqbg_bwrap.popen(argv, cwd="/", **kw)
    for what in (boxed, req):
        bad(1)
        assert go(what, stdout="log", stderr=subprocess.STDOUT) == GONE + "\n" + reqbg_bwrap.AGAIN + "ran\n"
        bad(1)
        assert go(what, stdout=subprocess.DEVNULL, stderr="log") == GONE + "\n" + reqbg_bwrap.AGAIN
        bad(0)
        assert go(what, stdout="log", stderr=subprocess.STDOUT) == "ran\n"
