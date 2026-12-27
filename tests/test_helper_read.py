# -*- coding: utf-8 -*-
"""`ccbridge read` (cli_read.py, helper_read.py, helper_judge.py): the short of a long output, the command's own exit code, no rule
passed behind the prefix, no process left after a signal. Every output here is invented."""
import contextlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

from ccbridge import cli_read, config, eureka_role, helper_judge, helper_read, helper_stop, launchlog, worker_sandbox

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
LOUD = "for i in range(100): print('line', i)\n"
WHOLE_LOUD = "".join("line %d\n" % i for i in range(100))


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A home, a user configuration, a temporary folder and a project of this test's own."""
    for n in ("home", "conf", "tmp", "proj/.claude", "user"):
        (tmp_path / n).mkdir(parents=True)
    for k in list(os.environ):
        if k.startswith(("CLAUDE", "BEACON", "CCBRIDGE")) or k in ("PYTHONPATH", "PYTHONSAFEPATH"):
            monkeypatch.delenv(k)
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "conf"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setattr("tempfile.tempdir", None)
    monkeypatch.chdir(tmp_path / "proj")
    return tmp_path


def _env():
    return dict(os.environ, CCBRIDGE_PYTHON=PY)


def ccb(*words, **kw):
    kw.setdefault("timeout", 60)
    return subprocess.run([str(ROOT / "bin" / "ccbridge"), "read", *words], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=_env(), **kw)


def start(*words):
    return subprocess.Popen([str(ROOT / "bin" / "ccbridge"), "read", *words], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=_env(),
                            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))      # a suite run as `cmd &` ignores it


def whole(out):
    return Path(re.search(r"whole: (\S+)", out).group(1))


def rules(box, where="proj/.claude/settings.json", **settings):
    (box / where).write_text(json.dumps(settings))


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    st = Path("/proc/%d/stat" % pid)
    try:
        return not st.exists() or st.read_text().rpartition(")")[2].split()[0] != "Z"
    except OSError:
        return False


def gone(pid, seconds=5):
    end = time.time() + seconds
    while alive(pid):
        if time.time() > end:
            return False
        time.sleep(0.05)
    return True


# --- the answer ---------------------------------------------------------------------------------------------------
RED = "\n".join(["collected 9 items"] + ["tests/test_a.py ....."] * 80 + [
    "=== FAILURES ===", "____________ TestStore.test_two_writers ____________", "", "E       AssertionError: 3 != 2", "", "ERROR: the store is away",
    "FAILED tests/test_a.py::TestStore::test_two_writers - AssertionError: 3 != 2", "1 failed, 8 passed in 0.20s"]) + "\n"


def test_helper_read_answers_as_the_design_says(box):
    (box / "red.txt").write_text(RED)
    r = ccb("--", "sh", "-c", "cat '%s'; exit 1" % (box / "red.txt"))
    out = r.stdout.splitlines()
    assert r.returncode == 1 and out[0] == "exit code: 1" and out[1].startswith("output: 89 lines, whole: ")
    assert out[2:7] == ["counts: 89: 1 failed, 8 passed in 0.20s", "failed tests: 1", "83: TestStore.test_two_writers",
                        "  85: E       AssertionError: 3 != 2", "other error lines:"]
    assert out[7] == "87: ERROR: the store is away" and out[8] == "last 5 lines:" and len(out) == 14
    assert whole(r.stdout).read_text() == RED


def test_helper_read_keeps_both_streams_in_their_order_in_a_file_of_its_own(box):
    r = ccb("--", PY, "-c", "import os\nfor i in range(100): os.write(1 + i % 2, b'n %d\\n' % i)")
    p = whole(r.stdout)
    assert p.read_text() == "".join("n %d\n" % i for i in range(100))
    assert stat.S_IMODE(p.stat().st_mode) == 0o600 and stat.S_IMODE(p.parent.stat().st_mode) == 0o700
    assert p.parent.parent == Path(os.path.realpath(box / "tmp"))


def test_helper_read_of_a_file(box):
    (box / "red.txt").write_text(RED)
    r = ccb(str(box / "red.txt"))
    assert r.returncode == 0 and r.stdout.startswith("exit code: not known\noutput: 89 lines, whole: %s\n" % (box / "red.txt"))
    assert "83: TestStore.test_two_writers" in r.stdout
    assert ccb(str(box / "nothing.txt")).returncode == 2 and ccb("a", "b").returncode == 2 and ccb("--").returncode == 2


@pytest.mark.parametrize("n, short", [(60, False), (61, True)])
def test_helper_read_shows_a_short_output_whole(box, n, short):
    r = ccb("--", PY, "-c", "for i in range(%d): print('line', i)" % n)
    assert ("whole:" in r.stdout) is short
    assert short or r.stdout == "exit code: 0\n" + "".join("line %d\n" % i for i in range(n))


def test_helper_read_never_says_that_all_is_well(box):
    r = ccb("--", PY, "-c", LOUD + "raise SystemExit(7)")
    assert r.returncode == 7 and helper_read.NOTHING in r.stdout and "last 30 lines:\nline 70\n" in r.stdout
    assert helper_read.NOTHING not in ccb("--", PY, "-c", LOUD).stdout


def test_helper_read_says_how_many_it_does_not_show():
    failed = "\n".join("FAILED tests/test_a.py::test_%d - boom" % i for i in range(25))
    out = helper_read.short(failed + "\n" + "\n".join("ERROR: kind " + c for c in "abcdefgh"), 1)[0]
    assert "... and 5 failed tests more" in out and "... and 5 kinds of error lines more" in out


# --- the forms the trial missed, and what they must leave alone ------------------------------------------------------
@pytest.mark.parametrize("line", [
    "Mar 03 04:05:06 host9 mixer[77]: (sink-4) running -> error (no reply)", "unit web-7: active => failed",
    "Pattern verification failed at offset 12", "backup.sh: checksum verification failed", "PreToolUse:Bash hook error: This path is not yours.",
    "Stop:check hook blocked: tests are missing", " ! [remote rejected] main -> main (pre-receive hook declined)", "error: hook refused the commit",
    "pre-commit hook exited with code 1"])
def test_helper_read_finds_the_forms_the_trial_missed(line):
    text = "\n".join(["quiet"] * 70 + [line] + ["quiet"] * 70)
    assert helper_read.facts(text)["bad"] == [(71, line)]
    out, shown = helper_read.short(text, 1)
    assert 71 in shown and helper_read.NOTHING not in out


def test_helper_read_finds_a_runners_error_head():
    f = helper_read.facts("\n".join(["=== ERROR: tests/test_b.py::TestB::test_c", "Traceback (most recent call last):", "ValueError: no",
                                     "=== FAILED: t.py::test_d ==="]))
    assert [(x["n"], x["name"]) for x in f["failed"]] == [(1, "tests/test_b.py::TestB::test_c"), (4, "t.py::test_d")]
    assert f["failed"][0]["why"] == (3, "ValueError: no")


GREEN = {
    "pytest": ["tests/test_u.py::test_running_error PASSED [ 50%]", "tests/test_u.py::test_verification_failed PASSED [100%]", "=== 2 passed in 0.10s ==="],
    "unittest": ["test_a (t.T)", "A unit goes running -> error and is reported ... ok", "Signature verification failed is told to the caller ... ok",
                 "Ran 2 tests in 0.001s", "", "OK"],
    "words": ["validation failed: 0", "0 verification failed", "running -> error handling is described below", "This hook refused a stop once; see the notes.",
              "The hook blocked that command, so the text says why.", "state: starting -> running", "a pre-commit hook is installed", "main -> main"],
    "tap": ["ok 1 - idle -> failed is seen", "\u2713 pre-push hook declined is shown"],
    "log": ["web-7: starting -> active", "web-7: verification passed", "hook ran in 3 ms", "=== RUN tests::all ==="]}


@pytest.mark.parametrize("name", sorted(GREEN))
def test_helper_read_marks_nothing_in_a_green_output(name):
    f = helper_read.facts("\n".join(GREEN[name]))
    assert f["bad"] == [] and f["failed"] == []


def test_helper_read_looks_through_colours_and_carriage_returns():
    f = helper_read.facts("\x1b[31mERROR: x\x1b[0m\r\n_____ test_a _____\r\n")
    assert f["bad"] == [(1, "ERROR: x")] and f["failed"][0]["name"] == "test_a"


def test_helper_read_is_quick_on_a_line_without_end():
    t = time.thread_time()                  # its own work: the wall clock also counts the machine's load
    helper_read.short("[" * 300_000 + "\n" + "(" * 300_000 + "\n_ " + "a[" * 100_000 + "\n_ a" + "[] (" * 100_000 + "\n" + "validation " * 50_000, 1)
    assert time.thread_time() - t < 10


# --- exit codes, input, environment -----------------------------------------------------------------------------------
@pytest.mark.parametrize("code", [0, 1, 5, 42])
def test_helper_read_gives_the_commands_own_exit_code(box, code):
    assert ccb("--", "sh", "-c", "exit %d" % code).returncode == code


def test_helper_read_gives_128_plus_n_for_a_signal_and_127_for_no_command(box):
    assert ccb("--", "sh", "-c", "kill -9 $$").returncode == 137
    r = ccb("--", "no-such-command-here")
    assert r.returncode == 127 and "no-such-command-here" in r.stderr
    r = ccb("--", "echo a && echo b")
    assert r.returncode == 127 and "no shell" in r.stderr


def test_helper_read_gives_words_input_folder_and_environment_on(box, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "/some/where")
    code = "import os,sys; print(sys.argv[1:], input(), os.getcwd(), os.environ['PYTHONPATH'], 'PYTHONSAFEPATH' in os.environ)"
    r = ccb("--", PY, "-c", code, "$HOME; ls", "--", "-h", input="typed\n")
    assert r.stdout.splitlines()[1] == "['$HOME; ls', '--', '-h'] typed %s /some/where False" % os.path.realpath(box / "proj")


def test_helper_read_a_reader_that_goes_away_does_not_change_the_exit_code(box):
    code = 'print("x\\n" * 50 + "y" * 900000); raise SystemExit(4)'
    r = subprocess.run("'%s' read -- '%s' -c '%s' | head -c 5; echo \" ${PIPESTATUS[0]}\"" % (ROOT / "bin" / "ccbridge", PY, code), shell=True,
                       executable=shutil.which("bash"), stdout=subprocess.PIPE, text=True, timeout=60, env=_env())
    assert r.stdout == "exit  4\n"


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="no /dev/full")
def test_helper_read_a_full_standard_output_keeps_the_exit_code(box):
    for code, n in ((5, 1), (0, 100)):
        with open("/dev/full", "w") as full:
            r = subprocess.run([str(ROOT / "bin" / "ccbridge"), "read", "--", PY, "-c", "print('x\\n' * %d); raise SystemExit(%d)" % (n, code)],
                               stdout=full, stderr=subprocess.PIPE, text=True, timeout=60, env=_env())
        assert r.returncode == code and r.stderr.count("\n") == 1 and "No space left" in r.stderr
    assert not list((box / "tmp").rglob("errors-*"))        # no error of the reading


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="no /dev/full")
@pytest.mark.parametrize("code", [0, 5])
def test_helper_read_both_streams_full_keep_the_exit_code(box, code):
    """`> log 2>&1` on a full disk: what Python cannot write at its end would make it 120."""
    with open("/dev/full", "w") as full:
        r = subprocess.run([str(ROOT / "bin" / "ccbridge"), "read", "--", "sh", "-c", "echo x; exit %d" % code], stdout=full, stderr=full,
                           env=_env(), timeout=60)
    assert r.returncode == code


def test_helper_read_a_closed_standard_output_keeps_the_exit_code(box):
    r = subprocess.run("'%s' read -- sh -c 'echo x; echo ran > ran; exit 5' >&-" % (ROOT / "bin" / "ccbridge"), shell=True, stderr=subprocess.PIPE,
                       text=True, timeout=60, env=_env())
    assert (r.returncode, r.stderr) == (5, "") and (box / "proj" / "ran").exists()


# --- on, off, broken ------------------------------------------------------------------------------------------------
def test_helper_read_switched_off_shows_the_output_as_without_it(box):
    assert config.DEFAULTS["helpers_read"] is True
    (box / "home" / "config.json").write_text('{"helpers_read": false}')
    r = ccb("--", PY, "-c", LOUD + "import sys; print('E', file=sys.stderr); sys.exit(3)")
    assert (r.returncode, r.stdout, r.stderr) == (3, WHOLE_LOUD, "E\n")
    assert not list((box / "tmp").rglob("*.txt"))
    (box / "home" / "config.json").write_text('{"helpers_read": "no"}')
    with pytest.raises(SystemExit):
        config.load()


def test_helper_read_an_error_shows_the_whole_and_the_third_switches_it_off(box, monkeypatch, capfd):
    monkeypatch.setattr(helper_read, "facts", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(cli_read, "_become", lambda cmd: "became")
    cmd = [PY, "-c", LOUD + "raise SystemExit(6)"]
    for n in (1, 2, 3):
        assert cli_read.enabled() and cli_read.read_command(cmd) == 6
        out, err = capfd.readouterr()
        assert out == WHOLE_LOUD and "ZeroDivisionError" in err
        assert ("off until tomorrow" in err) is (n == 3)
    assert not cli_read.enabled() and cli_read.read_command(cmd) == "became"
    monkeypatch.setattr(cli_read, "_day", lambda: "errors-2099-01-01")
    assert cli_read.enabled()


def test_helper_read_a_reading_that_breaks_while_the_command_runs_loses_nothing(box, monkeypatch, capfd):
    monkeypatch.setattr(cli_read, "run", lambda p, sink, stop: 1 / 0)
    assert cli_read.read_command([PY, "-c", LOUD + "raise SystemExit(6)"]) == 6
    assert capfd.readouterr().out == WHOLE_LOUD


def test_helper_read_a_full_disk_shows_everything(box, monkeypatch, capfd):
    real, room = os.pwrite, [250]

    def pwrite(fd, data, at):
        if room[0] <= 0:
            raise OSError(28, "No space left on device")
        done = real(fd, bytes(data)[:room[0]], at)
        room[0] -= done
        return done
    monkeypatch.setattr(helper_read.os, "pwrite", pwrite)
    assert cli_read.read_command([PY, "-c", LOUD + "raise SystemExit(6)"]) == 6
    out, err = capfd.readouterr()
    assert out == WHOLE_LOUD and "No space left" in err


# --- the files --------------------------------------------------------------------------------------------------------
def test_helper_read_writes_into_the_jobs_folder_and_elsewhere_when_that_is_shut(box):
    job = box / "home" / "jobs" / "j1"
    job.mkdir(parents=True)
    fd, path = cli_read._open({"id": "j1"})
    os.close(fd)
    assert path == str(job / "out" / "0001.txt")
    (job / "out").rename(job / "old")
    (job / "out").write_text("in the way")
    fd, path = cli_read._open({"id": "j1"})
    os.close(fd)
    assert path.startswith(os.path.realpath(box / "tmp") + os.sep)


def test_helper_read_refuses_a_folder_that_is_a_link(box):
    (box / "else").mkdir()
    (box / "link").symlink_to(box / "else")
    with pytest.raises(OSError):
        helper_read.new_file(str(box / "link"))


def test_helper_read_keeps_the_newest_fifty_and_one_in_use(box):
    d = str(box / "out")
    first, _ = helper_read.new_file(d)
    for _i in range(54):
        os.close(helper_read.new_file(d)[0])
    names = sorted(os.listdir(d))
    os.close(first)
    assert len(names) == 51 and names[0] == "0001.txt" and names[1] == "0006.txt" and names[-1] == "0055.txt"


def test_helper_read_leaves_out_the_middle_of_a_huge_output(box):
    fd, path = helper_read.new_file(str(box / "out"))
    keep, data = helper_read.Keep(fd, half=1000), b"".join(b"row %05d\n" % i for i in range(1000))
    for i in range(0, len(data), 77):
        keep.write(data[i:i + 77])
        assert os.path.getsize(path) <= 2000
    got = keep.finish()
    os.close(fd)
    assert Path(path).read_bytes() == got and len(got) <= 2000
    a, mark, b = re.split(rb"\n(\[ccbridge read: \d+ bytes left out here\])\n", got)
    assert data.startswith(a) and data.endswith(b) and b.startswith(b"row ")
    assert len(a) + len(b) + keep.left == len(data) and str(keep.left).encode() in mark


def test_helper_read_says_that_the_middle_is_missing(box, monkeypatch, capfd):
    monkeypatch.setattr(helper_read, "HALF", 1000)
    assert cli_read.read_command([PY, "-c", "for i in range(9999): print('row', i)"]) == 0
    assert "bytes between them were left out" in capfd.readouterr().out
    (box / "big.txt").write_text("".join("row %d\n" % i for i in range(9999)))
    assert cli_read.read_file(str(box / "big.txt")) == 0
    out = capfd.readouterr().out
    lines, small = (box / "big.txt").read_text().splitlines(), int(re.search(r"is (\d+) too small", out).group(1))
    kept = int(re.search(r"output: (\d+) lines", out).group(1))
    assert lines[kept + small - 1] == out.splitlines()[-1] == "row 9998"


# --- signals ------------------------------------------------------------------------------------------------------------
TREE = ("import os, signal, subprocess, sys, time\n"
        "%s\n" + LOUD +
        "p = subprocess.Popen(['sh', '-c', 'sleep 300 & echo $! > g; wait'])\n"
        "while not (os.path.exists('g') and open('g').read().strip()): time.sleep(0.01)\n"
        "open('p', 'w').write('%%d %%d %%s' %% (os.getpid(), p.pid, open('g').read()))\n"
        "print('ready', flush=True)\ntime.sleep(300)\n")


@pytest.mark.parametrize("sig, deaf", [(signal.SIGTERM, False), (signal.SIGINT, False), (signal.SIGTERM, True)])
def test_helper_read_passes_a_signal_on_and_leaves_no_process(box, sig, deaf):
    head = "signal.signal(signal.SIGTERM, signal.SIG_IGN)" if deaf else "signal.signal(signal.SIGINT, signal.SIG_DFL)"
    p = start("--", PY, "-c", TREE % head)
    f, end = box / "proj" / "p", time.time() + 30
    while not (f.exists() and len(f.read_text().split()) == 3) and time.time() < end:
        time.sleep(0.05)
    pids = [int(x) for x in f.read_text().split()]
    p.send_signal(sig)
    out, err = p.communicate(timeout=30)
    assert all(gone(pid) for pid in pids), pids
    assert p.returncode == (137 if deaf else 128 + sig), err
    assert "ccbridge read got %s" % sig.name in out and "line 1\n" in whole(out).read_text()


@pytest.mark.parametrize("own_session, wait", [(False, 0), (True, 1.5)])
def test_helper_read_a_signal_finds_a_process_whose_parent_ended(box, own_session, wait):
    """It holds CMD's output pipe, so it is CMD's in a session of its own too."""
    if own_session and not sys.platform.startswith("linux"):
        pytest.skip("no /proc: who holds the pipe is not seen, and one in a session of its own is spared (docs/ARCHITECTURE.md)")
    code = ("import os, subprocess, time\n"
            "if os.fork() == 0:\n    p = subprocess.Popen(['sleep', '300'], start_new_session=%s)\n    time.sleep(%s)\n"
            "    open('q', 'w').write(str(p.pid)); os.rename('q', 'p'); os._exit(0)\n"
            "os.wait(); open('up', 'w'); time.sleep(300)\n" % (own_session, wait))
    p = start("--", PY, "-c", code)
    end = time.time() + 30
    while not (box / "proj" / "up").exists() and time.time() < end:
        time.sleep(0.05)
    pid = int((box / "proj" / "p").read_text())
    try:
        assert alive(pid)
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=30)
        assert gone(pid)
    finally:
        if alive(pid):
            os.kill(pid, signal.SIGKILL)


def test_helper_read_a_signal_spares_the_other_commands_of_the_callers_line(box):
    line = "('%s' read -- sh -c 'echo $PPID > r; sleep 300') | sh -c 'echo $$ > c; cat > got; sleep 1; echo end >> got'" % (ROOT / "bin" / "ccbridge")
    p = subprocess.Popen(["bash", "-c", line], env=_env(), start_new_session=True)
    end = time.time() + 30
    while not ((box / "proj" / "r").exists() and (box / "proj" / "r").read_text().strip()) and time.time() < end:
        time.sleep(0.05)
    os.kill(int((box / "proj" / "r").read_text()), signal.SIGTERM)
    p.wait(timeout=30)
    got = (box / "proj" / "got").read_text()
    assert "ccbridge read got SIGTERM" in got and got.endswith("end\n")


def until(path, seconds=30):
    """The text of a file that a command under test writes."""
    end = time.time() + seconds
    while not (path.exists() and path.read_text().strip()):
        assert time.time() < end, "%s never came" % path.name
        time.sleep(0.02)
    return path.read_text()


def test_helper_read_a_signal_to_the_whole_group(box):
    """`timeout` and Ctrl-C: CMD ends in the moment in which `ccbridge read` gets the signal; its deaf child must not stay."""
    code = "sh -c 'trap \"\" TERM; echo $$ > kid; exec sleep 300' > /dev/null 2>&1 &\nseq 100\nexec sleep 300"
    ps, kids = [], []
    for n in range(4):
        (box / "proj" / str(n)).mkdir()
        ps.append(subprocess.Popen([str(ROOT / "bin" / "ccbridge"), "read", "--", "sh", "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, env=_env(), cwd=str(box / "proj" / str(n)), start_new_session=True))
    try:
        kids = [int(until(box / "proj" / str(n) / "kid")) for n in range(4)]
        time.sleep(2 * helper_stop.LOOK_S)
        for p in ps:
            os.killpg(p.pid, signal.SIGTERM)
        for p in ps:
            out, err = p.communicate(timeout=30)
            assert (p.returncode, err) == (143, "") and "ccbridge read got SIGTERM" in out and "100\n" in whole(out).read_text()
        assert all(gone(k) for k in kids)
    finally:
        for k in filter(alive, kids):
            os.kill(k, signal.SIGKILL)
    assert not list((box / "tmp").rglob("errors-*"))


HANG_S = 30     # the grace where CMD must end by itself: a loaded machine may give it no time for seconds, so this only ends a hang


@contextlib.contextmanager
def term_once_up(box, again=None):
    """TERM to this process once the command wrote `up`; one that comes too late must not end the test run. `again`: a second TERM
    so many seconds after the command wrote `got`."""
    def send():
        until(box / "proj" / "up")
        os.kill(os.getpid(), signal.SIGTERM)
        if again is not None:
            until(box / "proj" / "got")
            time.sleep(again)
            os.kill(os.getpid(), signal.SIGTERM)
    sender = threading.Thread(target=send)
    mine = signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        sender.start()
        yield
    finally:
        sender.join()
        signal.signal(signal.SIGTERM, mine)


@pytest.mark.parametrize("same_s, cleans_s, code, cleaned", [(HANG_S, 1, 7, True), (0.2, 120, 137, False)])
def test_helper_read_two_quick_signals_keep_the_grace(box, monkeypatch, same_s, cleans_s, code, cleaned):
    """`timeout` sends TERM twice at once; a second one after a while means: now. What is "a while" is set far from the pause
    between the two here, and CMD's own end far from the kill: a loaded machine cannot swap them."""
    monkeypatch.setattr(helper_stop, "AGAIN_S", same_s)
    monkeypatch.setattr(helper_stop, "GRACE_S", 2 * HANG_S)
    line = f"trap 'echo x > got; sleep {cleans_s}; echo x > clean; exit 7' TERM; echo up > up; while :; do sleep 0.05; done"
    with term_once_up(box, again=0.5):
        t = time.monotonic()
        assert cli_read.read_command(["bash", "-c", line]) == code
        assert time.monotonic() - t < 2 * HANG_S            # not by the grace
    assert (box / "proj" / "clean").exists() == cleaned


def test_helper_read_a_signal_after_a_broken_reading(box, monkeypatch, capfd):
    def broken(*_):
        raise OSError(24, "Too many open files")
    monkeypatch.setattr(cli_read, "run", broken)
    monkeypatch.setattr(helper_stop, "GRACE_S", HANG_S)
    with term_once_up(box):
        t = time.time()
        assert cli_read.read_command(["sh", "-c", "echo $$; echo up > up; exec sleep 60"]) == 143 and time.time() - t < 20
    assert gone(int(capfd.readouterr().out))


@pytest.mark.parametrize("breaks", [False, True])
def test_helper_read_a_signal_reaches_the_command_when_the_process_table_breaks_too(box, monkeypatch, breaks):
    """The plain way of `_pass_on`: TERM to CMD, KILL after the grace when it is deaf."""
    def broken(*_):
        raise OSError(24, "Too many open files")
    monkeypatch.setattr(cli_read, "run", broken)
    monkeypatch.setattr(helper_stop.Stop, "_find", broken)
    monkeypatch.setattr(helper_stop, "GRACE_S", 0.5 if breaks else HANG_S)
    trap = "trap '' TERM; " if breaks else ""
    with term_once_up(box):
        assert cli_read.read_command(["sh", "-c", trap + "echo up > up; exec sleep 60"]) == (137 if breaks else 143)


@pytest.mark.parametrize("reading", ["broken before", "breaks in the look the signal comes in", "breaks in the look for the signal"])
def test_helper_read_a_signal_during_a_look_that_fails_is_no_kill(box, monkeypatch, reading):
    """The process table breaks around the signal: CMD gets the TERM, once, and its time to clean up."""
    line = "trap 'echo x >> clean; sleep 0.3; exit 7' TERM; echo up > up; while :; do sleep 0.05; done"
    find, sent = helper_stop.Stop._find, []

    def look(self, table):
        found = find(self, table)
        if not sent and (box / "proj" / "up").exists():
            sent.append(1)
            os.kill(os.getpid(), signal.SIGTERM)
            until(box / "proj" / "up")                      # Python runs the handler at its next chance, a call of a function
            assert self.got == [signal.SIGTERM]
            if reading == "breaks in the look for the signal":
                return found
        if sent:
            raise OSError(24, "Too many open files")
        return found

    def broken(*_):
        raise OSError(24, "Too many open files")
    if reading == "broken before":
        monkeypatch.setattr(cli_read, "run", broken)
    monkeypatch.setattr(helper_stop.Stop, "_find", look)
    monkeypatch.setattr(helper_stop, "GRACE_S", HANG_S)
    mine = signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        assert cli_read.read_command(["bash", "-c", line]) == 7
    finally:
        signal.signal(signal.SIGTERM, mine)
    assert (box / "proj" / "clean").read_text() == "x\n"


def test_helper_read_another_signal_within_a_second_is_passed_on(box):
    """INT, which CMD ignores, then TERM, on which it cleans up; the TERM that `timeout` repeats is no `now`."""
    line = "trap '' INT; trap 'sleep 0.5; echo x > clean; exit 7' TERM; echo up > up; while :; do sleep 0.05; done"
    p = start("--", "bash", "-c", line)
    until(box / "proj" / "up")
    for sig, pause in ((signal.SIGINT, 0.4), (signal.SIGTERM, 0.1), (signal.SIGTERM, 0)):
        p.send_signal(sig)
        time.sleep(pause)
    p.communicate(timeout=30)
    assert (p.returncode, (box / "proj" / "clean").exists()) == (7, True)


def test_helper_read_another_signal_wins_no_time(box):
    """The grace runs from the first signal: whoever stops this process waits no longer because he asked twice."""
    p = start("--", "bash", "-c", "trap '' INT TERM; echo up > up; while :; do sleep 0.05; done")
    until(box / "proj" / "up")
    p.send_signal(signal.SIGINT)
    time.sleep(helper_stop.GRACE_S - 1)
    p.send_signal(signal.SIGTERM)
    p.communicate(timeout=30)
    assert p.returncode == 137
    now, passed, killed = [100.0], [], []                   # when it is killed: on a held clock, not on a loaded machine's
    stop, cmd = helper_stop.Stop(), mock.Mock(pid=os.getpid(), **{"poll.return_value": None})
    with mock.patch.object(helper_stop, "time", mock.Mock(monotonic=lambda: now[0])), \
            mock.patch.object(helper_stop, "_terminal_sent_it", lambda: False), \
            mock.patch.object(helper_stop.proctree, "signal_pid", lambda pid, s: passed.append(s)), \
            mock.patch.object(stop, "_find", lambda table: {cmd.pid}), mock.patch.object(stop, "kill", lambda p: killed.append(now[0])):
        for wait, sig in ((0, signal.SIGINT), (helper_stop.GRACE_S - 1, signal.SIGTERM), (0.75, None), (0.25, None)):
            now[0] += wait
            stop.got += [sig] if sig else []
            stop.step(cmd)
    assert passed == [signal.SIGINT, signal.SIGTERM] and killed == [100.0 + helper_stop.GRACE_S]


def test_helper_read_a_signal_finds_an_orphan_with_redirected_output(box):
    """`(server > log 2>&1 &)`: its parent is gone before anyone looked, and it does not hold the pipe."""
    line = "(sleep 300 > srv.log 2>&1 & echo $! > kid)\necho up > up\nexec sleep 300"
    p = start("--", "sh", "-c", line)
    kid = int(until(box / "proj" / "kid"))
    try:
        until(box / "proj" / "up")
        time.sleep(1.2)
        assert alive(kid)
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=30)
        assert p.returncode == 143 and gone(kid)
    finally:
        if alive(kid):
            os.kill(kid, signal.SIGKILL)


@pytest.mark.parametrize("wait", [0, 1.5])
def test_helper_read_a_signal_spares_and_names_a_detached_process(box, wait):
    """`ccbridge read -- ccbridge task new` starts a job's runner so: never ended, whether it was seen as a descendant before or not."""
    code = ("import os, subprocess, time\n"
            "if os.fork() == 0:\n    q = subprocess.DEVNULL\n    p = subprocess.Popen(['sleep', '300'], start_new_session=True, stdout=q, stderr=q)\n"
            "    time.sleep(%s)\n    open('kid', 'w').write('%%d\\n' %% p.pid); os._exit(0)\n"
            "os.wait(); open('up', 'w').write('x\\n'); time.sleep(300)\n" % wait)
    p = start("--", PY, "-c", code)
    kid = int(until(box / "proj" / "kid"))
    try:
        until(box / "proj" / "up")
        p.send_signal(signal.SIGTERM)
        out = p.communicate(timeout=30)[0]
        assert p.returncode == 143 and alive(kid) and re.search("left running.* process %d$" % kid, out, re.M), out
    finally:
        if alive(kid):
            os.kill(kid, signal.SIGKILL)


DETACH = ("import os, subprocess, sys, time\nq = subprocess.DEVNULL\n"
          "p = subprocess.Popen(%r, start_new_session=True, stdout=q, stderr=q)\n"
          "while not os.path.exists('up'): time.sleep(0.01)\nopen('kid', 'w').write('%%d\\n' %% p.pid)\n%s\n")


@pytest.mark.parametrize("sig, wait", [(signal.SIGINT, 0), (signal.SIGINT, 1.5), (signal.SIGTERM, 0)])
def test_helper_read_own_session_parent_lives_is_spared_and_named(box, sig, wait):
    """Ctrl-C while `ccbridge read -- ccbridge task new` starts a runner: neither the runner nor its child gets the signal."""
    kid_code = "trap 'echo x > hit' INT TERM; sleep 300 & echo $! > sub; echo up > up; while :; do wait; done"
    p = start("--", PY, "-c", DETACH % (["sh", "-c", kid_code], "time.sleep(300)"))
    kid = int(until(box / "proj" / "kid"))
    sub = int(until(box / "proj" / "sub"))
    try:
        time.sleep(wait)
        p.send_signal(sig)
        out = p.communicate(timeout=30)[0]
        assert p.returncode == 128 + sig and alive(kid) and alive(sub) and not (box / "proj" / "hit").exists(), out
        assert re.search("left running.* process %d$" % kid, out, re.M), out
    finally:
        for pid in (kid, sub):
            if alive(pid):
                os.kill(pid, signal.SIGKILL)


def test_helper_read_own_session_parent_lives_through_the_grace(box):
    """A deaf CMD is killed after the grace, and a second signal kills it at once: what it detached lives on both ways."""
    p = start("--", PY, "-c", "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" +
              DETACH % (["sh", "-c", "echo up > up; exec sleep 300"], "time.sleep(300)"))
    kid = int(until(box / "proj" / "kid"))
    try:
        p.send_signal(signal.SIGTERM)
        out = p.communicate(timeout=30)[0]
        assert p.returncode == 137 and alive(kid) and "process %d\n" % kid in out, out
    finally:
        if alive(kid):
            os.kill(kid, signal.SIGKILL)


@pytest.mark.parametrize("first", [min, max])
def test_helper_read_a_stop_tells_the_parent_before_its_child(box, monkeypatch, first):
    """A shell whose child ends first goes on (`wait` returns) and may say 0 before its own signal comes. Which of the two is found
    first depends on their numbers: here it is each once, and the next signal comes late."""
    find, tell = helper_stop.Stop._find, helper_stop.proctree.signal_pid
    monkeypatch.setattr(helper_stop.Stop, "_find", lambda self, table: sorted(find(self, table), reverse=first is max))
    monkeypatch.setattr(helper_stop.proctree, "signal_pid", lambda pid, s: (tell(pid, s), time.sleep(0.5)))
    monkeypatch.setattr(helper_stop, "GRACE_S", HANG_S)
    with term_once_up(box):
        assert cli_read.read_command(["sh", "-c", "sleep 300 > /dev/null 2>&1 & echo up > up; wait"]) == 143


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="who holds the pipe is seen by /proc")
def test_helper_read_own_session_parent_lives_but_it_holds_the_pipe(box):
    """It writes into this output, so it is CMD's, with its child whose output is elsewhere."""
    kid_code = "sleep 300 > /dev/null 2>&1 & echo $! > sub; echo up > up; wait"
    p = start("--", PY, "-c", (DETACH % (["sh", "-c", kid_code], "time.sleep(300)")).replace(", stdout=q, stderr=q", ""))
    pids = [int(until(box / "proj" / name)) for name in ("kid", "sub")]
    try:
        p.send_signal(signal.SIGTERM)
        out = p.communicate(timeout=30)[0]
        assert p.returncode == 143 and all(gone(pid) for pid in pids) and "left running" not in out, out
    finally:
        for pid in pids:
            if alive(pid):
                os.kill(pid, signal.SIGKILL)


def test_helper_read_a_command_that_makes_its_own_session_is_ended(box):
    """CMD itself is always CMD's, and so is its child in that session, whose output is elsewhere."""
    code = "import os, subprocess\nos.setsid()\nos.execvp('sh', ['sh', '-c', 'sleep 300 > /dev/null 2>&1 & echo $$ $! > pids; wait'])"
    p = start("--", PY, "-c", code)
    pids = [int(x) for x in until(box / "proj" / "pids").split()]
    try:
        p.send_signal(signal.SIGTERM)
        out = p.communicate(timeout=30)[0]
        assert p.returncode == 143 and all(gone(pid) for pid in pids) and "left running" not in out, out
    finally:
        for pid in pids:
            if alive(pid):
                os.kill(pid, signal.SIGKILL)


@pytest.mark.parametrize("job", [None, "ab" * 16])
def test_helper_read_adds_one_mark_to_the_environment(box, monkeypatch, job):
    """A job's kill tag stays as it is (the job's stop looks for it), and none comes where none was. A call within a call keeps the outer mark."""
    if job:
        monkeypatch.setenv("CCBRIDGE_KILL_TAG", job)
    monkeypatch.setenv(helper_stop.VAR, "outer")
    seen = json.loads(re.search(r"^\{.*\}$", ccb("--", PY, "-c", "import json, os; print(json.dumps(dict(os.environ)))").stdout, re.M).group())
    assert re.fullmatch("outer,[0-9a-f]{32}", seen[helper_stop.VAR]) and seen.get("CCBRIDGE_KILL_TAG") == job


@pytest.mark.parametrize("job", [None, "ab" * 16])
def test_helper_read_the_mark_makes_nobody_a_worker(box, monkeypatch, job):
    """ccbridge's own commands behind the prefix, from an orchestrator's or a person's shell; with a job's kill tag they are refused.
    The process tree is left out: this test may itself run under a job."""
    if job:
        monkeypatch.setenv("CCBRIDGE_KILL_TAG", job)
    code = ("import sys; sys.path.insert(0, %r)\nfrom ccbridge import orch_base\norch_base.job_linked = orch_base.reqbg_linked = lambda *_: False\n"
            "try:\n    orch_base.refuse_inside_worker(); print('let in')\nexcept orch_base.OrchestratorError as e: print(e)" % str(ROOT))
    out = ccb("--", PY, "-c", code).stdout
    assert ("CCBRIDGE_KILL_TAG is set" if job else "let in") in out, out


PASS_THE_PIPE = ("import array, socket, time\ns = socket.socket(socket.AF_UNIX); s.connect('s')\n"
                 "s.sendmsg([b'x'], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', [1]))]); time.sleep(60)")
OLDER = ("import array, os, signal, socket, time\nsignal.signal(signal.SIGPIPE, signal.SIG_DFL); signal.alarm(60)\n"
         "s = socket.socket(socket.AF_UNIX); s.bind('s'); s.listen(1); open('ready', 'w').write('x\\n')\nc = s.accept()[0]\n"
         "fd = array.array('i', c.recvmsg(1, socket.CMSG_SPACE(4))[1][0][2])[0]\nopen('has', 'w').write('x\\n')\n"
         "while not os.path.exists('go'): time.sleep(0.05)\nos.write(fd, b'line\\n'); open('lived', 'w').write('x\\n')\n")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="descriptors by /proc")
def test_helper_read_a_signal_spares_an_older_process_with_the_pipe(box):
    """It was handed CMD's pipe over a socket, like a tmux server: the pipe must have a reader after the signal too."""
    old = subprocess.Popen([PY, "-c", OLDER], start_new_session=True)
    try:
        until(box / "proj" / "ready")
        p = start("--", PY, "-c", PASS_THE_PIPE)
        until(box / "proj" / "has")
        p.send_signal(signal.SIGTERM)
        out = p.communicate(timeout=30)[0]
        (box / "proj" / "go").write_text("x")
        assert old.wait(timeout=20) == 0 and (box / "proj" / "lived").exists() and p.returncode == 143 and "still runs" not in out
    finally:
        if old.poll() is None:
            old.kill()
            old.wait()


def test_helper_read_a_signal_spares_the_callers_background_process(box):
    """The commands of a script share one process group: what the caller started meanwhile is not CMD's."""
    line = ("'%s' read -- sh -c 'echo up > up; exec sleep 300' > o & R=$!\nuntil [ -s up ]; do sleep 0.05; done\n"
            "(sleep 300 > /dev/null 2>&1 & echo $! > other)\nsleep 1\nkill -TERM $R; wait $R; echo $? > code\n" % (ROOT / "bin" / "ccbridge"))
    subprocess.run(["bash", "-c", line], env=_env(), start_new_session=True, timeout=60)
    other = int((box / "proj" / "other").read_text())
    try:
        assert (box / "proj" / "code").read_text() == "143\n" and alive(other)
    finally:
        if alive(other):
            os.kill(other, signal.SIGKILL)


@pytest.mark.parametrize("broken", [False, True])
def test_helper_read_a_background_process_survives_its_next_line(box, monkeypatch, capfd, broken):
    """It holds the pipe that `ccbridge read` read: closed, that would kill it. Also after an error of the reading."""
    if broken:
        monkeypatch.setattr(cli_read, "run", lambda *_: 1 / 0)
    line = ("(n=0; until [ -e go ] || [ $n -gt 600 ]; do sleep 0.1; n=$((n+1)); done; for i in 1 2 3; do echo tick $i || exit; sleep 0.2; done;"
            " head -c 300000 /dev/zero && echo end > end) & echo started; exit 3")
    assert cli_read.read_command(["sh", "-c", line]) == 3
    out = capfd.readouterr().out                            # "tick" in it: the reader waited for the background process
    (box / "proj" / "go").write_text("x")
    assert "started" in out and "tick" not in out and ("still runs" in out) is not broken
    assert until(box / "proj" / "end", 60) == "end\n"


@pytest.mark.parametrize("what", ["run", "report", "file"])
def test_helper_read_a_broken_reading_tells_of_a_background_process(box, monkeypatch, capfd, what):
    """The output is shown whole, but what comes later is not: that is said, wherever the reading broke."""
    def broken(keep, *_):
        if what == "file":
            keep.unsaved = b"early\n"
        raise OSError(24, "Too many open files")
    monkeypatch.setattr(*{"run": (cli_read, "run"), "report": (helper_read, "report"), "file": (helper_read.Keep, "write")}[what], broken)
    assert cli_read.read_command(["sh", "-c", "(sleep 2.5; echo LATE) & echo early; exit 3"]) == 3
    out, err = capfd.readouterr()
    assert "early" in out and "LATE" not in out and "the reading failed" in err and err.count("still runs") == 1


def test_helper_read_lets_a_detached_process_leave_the_callers_tree(box):
    """As without the prefix: this process adopts no orphan (tests/detach.py of this repository relies on it)."""
    code = ("import os, time\nif os.fork() == 0:\n    os.setsid(); me = os.getppid()\n    if os.fork() == 0:\n        time.sleep(0.5)\n"
            "        open('q', 'w').write(str(os.getppid())); os.rename('q', 'p')\n    os._exit(0)\n"
            "print(os.getppid())\nwhile not os.path.exists('p'): time.sleep(0.05)\n")
    r = ccb("--", PY, "-c", code)
    assert (box / "proj" / "p").read_text() != r.stdout.splitlines()[1]


def test_helper_read_does_not_wait_for_what_stays_in_the_background(box):
    t = time.time()
    r = ccb("--", "sh", "-c", "sleep 60 & echo $! ; exit 3")
    pid = int(re.search(r"^\d+$", r.stdout, re.M).group())
    try:
        assert r.returncode == 3 and time.time() - t < 30 and "still runs" in r.stdout and alive(pid)
    finally:
        os.kill(pid, signal.SIGKILL)


# --- what judges a command by its text -------------------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", [
    ["sqlite3", "x.db"], ["sqlite3"], ["timeout", "5", "sqlite3", "x"], ["sudo", "-u", "me", "sqlite3", "x"], ["A=1", "sqlite3", "x"],
    ["sh", "-c", "cd a && sqlite3 x"], ["bash", "-lc", "echo $(sqlite3 x)"], ["make", "deploy", "now"], ["git", "push"]])
@pytest.mark.parametrize("key", ["deny", "ask"])
def test_helper_read_judge_sees_a_settings_rule_behind_the_prefix(box, cmd, key):
    rules(box, permissions={key: ["Bash(sqlite3 *)", "Bash(make deploy:*)", "Bash(*git push*)"]})
    assert "the rule Bash(" in helper_judge.refusal(cmd=cmd)
    assert helper_judge.refusal(cmd=["make", "test"]) is None


def test_helper_read_judge_refuses_before_anything_runs(box):
    rules(box, permissions={"deny": ["Bash(touch *)"]})
    r = ccb("--", "touch", "made")
    assert r.returncode == 2 and "nothing was run" in r.stderr and not (box / "proj" / "made").exists()
    (box / "home" / "config.json").write_text('{"helpers_read": false}')
    assert ccb("--", "touch", "made").returncode == 2 and not (box / "proj" / "made").exists()


def test_helper_read_judge_reads_the_rules_of_the_session_from_any_folder(box, monkeypatch):
    rules(box, "proj/.claude/settings.local.json", permissions={"deny": ["Bash(sqlite3 *)"]})
    rules(box, "conf/settings.json", permissions={"deny": ["Bash(nc *)"]})
    monkeypatch.chdir(box / "tmp")
    assert helper_judge.refusal(cmd=["nc", "x"]) and helper_judge.refusal(cmd=["sqlite3"]) is None
    assert helper_judge.refusal(cmd=["sqlite3"], meta={"cwd": str(box / "proj")})
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(box / "proj"))
    assert helper_judge.refusal(cmd=["sqlite3"])


def test_helper_read_judge_sees_the_jobs_own_disallowed_tools(box):
    meta = {"disallowed_tools": ["Bash(git push:*)", "WebSearch"]}
    assert helper_judge.refusal(cmd=["git", "push", "x"], meta=meta) and helper_judge.refusal(cmd=["git", "log"], meta=meta) is None


def test_helper_read_judge_sees_path_rules_for_a_command_and_for_a_file(box):
    rules(box, permissions={"deny": ["Read(~/keys/**)", "Read(/secret.txt)", "Edit(**/ledger.db*)", "Read(/%s/abs/**)" % box]})
    for name in ("~/keys/a", "secret.txt", "./sub/../secret.txt", "deep/down/ledger.db-wal", str(box / "abs" / "x")):
        assert helper_judge.refusal(file=name) and helper_judge.refusal(cmd=["cat", name]) and helper_judge.refusal(cmd=["dd", "if=" + name]), name
    assert helper_judge.refusal(file="sub/secret.txt") is None and helper_judge.refusal(cmd=["cat", "open.txt"]) is None
    (box / "proj" / "secret.txt").write_text("s3")
    r = ccb("secret.txt")
    assert r.returncode == 2 and "s3" not in r.stdout + r.stderr


def test_helper_read_judge_a_door_for_ccbridge_is_none_for_the_command(box):
    rules(box, permissions={"allow": ["Bash(ccbridge:*)"]})
    assert "allows ccbridge" in helper_judge.refusal(cmd=["curl", "x"])
    rules(box, permissions={"allow": ["Bash(ccbridge *)", "Bash(curl *)"]})
    assert helper_judge.refusal(cmd=["curl", "x"]) is None
    rules(box, permissions={"allow": ["Bash(ccbridge log:*)"]}, sandbox={"excludedCommands": ["ccbridge"]})
    assert "excludedCommands" in helper_judge.refusal(cmd=["curl", "x"])


def hook(box, body, matcher="Bash", **more):
    (box / "hook.py").write_text("import json, sys\ncmd = json.load(sys.stdin)['tool_input']['command']\n" + body)
    one = dict({"type": "command", "command": "%s %s" % (PY, box / "hook.py")}, **more)
    rules(box, hooks={"PreToolUse": [{"matcher": matcher, "hooks": [one]}]})


@pytest.mark.parametrize("body", [
    "if 'agent-x' in cmd: print('not that', file=sys.stderr); sys.exit(2)",
    "if 'agent-x' in cmd: print(json.dumps({'hookSpecificOutput': {'permissionDecision': 'deny', 'permissionDecisionReason': 'not that'}}))",
    "if 'agent-x' in cmd: print(json.dumps({'decision': 'block', 'reason': 'not that'}))"])
def test_helper_read_judge_asks_the_projects_guard_hook(box, body):
    """beacon's guard is such a hook: it is asked about the command itself, without the prefix."""
    hook(box, body + "\nif 'ccbridge' in cmd: sys.exit(2)")
    meta = {"cwd": str(box / "proj")}
    assert helper_judge.refusal(cmd=["agent-x", "-p"], meta=meta) == "a hook: not that"
    assert helper_judge.refusal(cmd=["true"], meta=meta) is None


def test_helper_read_judge_runs_no_hook_of_a_strange_folder(box):
    hook(box, "open('%s', 'w')" % (box / "ran"))
    assert helper_judge.refusal(cmd=["true"]) is None and not (box / "ran").exists()      # the cwd alone is no session's project
    hook(box, "open('%s', 'w')" % (box / "ran"), matcher="Edit|Write")
    assert helper_judge.refusal(cmd=["true"], meta={"cwd": str(box / "proj")}) is None and not (box / "ran").exists()


def test_helper_read_judge_refuses_what_it_cannot_tell(box):
    hook(box, "import time; time.sleep(30)", timeout=0.3)
    assert "cannot tell" in helper_judge.refusal(cmd=["true"], meta={"cwd": str(box / "proj")})
    for text in ("{broken", "[]", '{"permissions": {"deny": "Bash"}}', '{"permissions": 3}'):
        (box / "proj" / ".claude" / "settings.json").write_text(text)
        assert "cannot tell" in helper_judge.refusal(cmd=["true"]), text


def test_helper_read_judge_sees_the_mast_rules(box):
    """The rules the Mast plugin writes into the project's settings: some do not begin with `*`."""
    rules(box, "proj/.claude/settings.local.json", permissions={"deny": ["Bash(ssh:*)", "Bash(scp:*)", "Bash(*ssh_keys*)"]})
    for cmd in (["ssh", "lab"], ["scp", "a", "b"], ["cat", "x/ssh_keys/y"]):
        assert helper_judge.refusal(cmd=cmd)


def test_helper_read_the_rules_given_with_the_session_see_the_command_behind_the_prefix(box):
    """worker_sandbox's `--settings` are in no file: each Bash rule must see through the prefix by itself."""
    deny = json.loads(worker_sandbox.worker_settings(own_path=str(box / "ws.json")))["permissions"]["deny"]
    bash = [r for r in deny if r.startswith("Bash")]
    assert len(bash) > 20 and all(r.startswith("Bash(*") for r in bash)
    rule = next(r for r in bash if "board.secret" in r)
    assert helper_judge.matches(rule[5:-1], ["ccbridge read -- cat board.secret"])


def test_helper_read_the_launch_record_sees_the_command_behind_the_prefix():
    want = [{"how": "submit", "label": "a.b", "plist": None}]
    for line in ("ccbridge read -- launchctl submit -l a.b -- x", "cd /; /opt/bin/ccbridge read -- sh -c 'launchctl submit -l a.b -- x'"):
        assert launchlog.parse(line) == want


@pytest.mark.parametrize("who", ["eureka", "eureka?", "overview"])
def test_helper_read_is_not_for_the_eureka_and_overview_panes(monkeypatch, who):
    """Their tables are allow lists on ccbridge's own commands: the prefix is refused there as a whole."""
    monkeypatch.setattr(eureka_role, "_role", lambda: (who if who != "overview" else "factory", "/r", True))
    monkeypatch.setattr(eureka_role, "overview_caller", lambda: who == "overview")
    from ccbridge import cli
    with pytest.raises(eureka_role.OrchestratorError, match="refused"):
        eureka_role.gate(cli.build_parser().parse_args(["read", "--", "true"]))


def test_helper_read_a_worker_gets_no_orchestrator_command_through_it(box, monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CCBRIDGE_KILL_TAG", "abc123")
    r = ccb("--", str(ROOT / "bin" / "ccbridge"), "serve")
    assert r.returncode == 2 and "refused" in r.stdout


def test_helper_read_stands_in_the_workers_rules():
    text = (ROOT / "ccbridge" / "orchestrator_rules" / "src" / "60-worker.md").read_text(encoding="utf-8")
    assert text.count("`ccbridge read -- CMD`") == 1 and "send long output to a file" not in text
