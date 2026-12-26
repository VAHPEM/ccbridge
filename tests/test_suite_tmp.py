# -*- coding: utf-8 -*-
"""tests/suite_tmp.py: a suite that is asked to gets a /tmp of its own and nothing of it stays, however it ends; the switch and the ways
back to the shared /tmp; starts that fail; stops; the times files. The real run_suite.sh runs on a scratch tree of a few tiny tests with two
scratch plugin checkouts. That lies in /var/tmp: a tree below /tmp is never wrapped. Entries are looked for by names of this test
alone, processes by a word in their environment: other jobs use /tmp too.

Inside a private /tmp already (a suite run so, the box) nothing would be wrapped: there `test_suite_tmp_in_a_host_of_its_own` runs
this file again where /tmp looks like a machine's."""
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import box_hides  # noqa: E402
from box_world import real_box  # noqa: E402
from ccbridge import box, mergeq_patch, proctree, testenv  # noqa: E402
from tests import run_parallel, suite_tmp  # noqa: E402

BWRAP = shutil.which("bwrap")
HOST = [str(BWRAP), "--dev-bind", "/", "/", "--perms", "1777", "--tmpfs", "/tmp", "--unshare-pid", "--proc", "/proc", "--die-with-parent", "--"]


def _why():
    if not sys.platform.startswith("linux"):
        return "Linux only"
    if not BWRAP:
        return "no bwrap"
    for _ in range(suite_tmp.STARTS):
        r = subprocess.run([*HOST, "true"], stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if not r.returncode:
            return None
    return "bwrap cannot run here: " + r.stderr.strip()[:200]


CANNOT = _why()
PRIVATE = suite_tmp.is_private()
can = pytest.mark.skipif(bool(CANNOT), reason=str(CANNOT))
wraps = pytest.mark.skipif(bool(CANNOT) or PRIVATE, reason=str(CANNOT or "in a private /tmp: runs in `..._in_a_host_of_its_own`"))
LINE = "run_suite: uses the shared /tmp: "

LEAVES = """import os, subprocess, sys, time
W = os.environ["WORD"]
def test_leaves():
    with open(os.environ["LOG"], "a") as f:
        f.write("ran\\n")
    os.mkdir("/tmp/" + W)
    open("/tmp/" + W + "/file", "w").close()
    open("/tmp/" + W + "-2", "w").close()
"""
LONG = LEAVES + """    subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], start_new_session=True)
    open(os.environ["LOG"] + ".up", "w").close()
    time.sleep(300)
"""
RED = LEAVES + "    assert 1 == 2\n"


class Suite:
    def __init__(self, base):
        self.base, self.word = Path(base), "ccb-sutmp-" + secrets.token_hex(8)
        self.tree, self.mast, self.tok = (self.base / x for x in ("ccbridge", "ccbridge-mast", "ccbridge-tokaudit"))
        (self.tree / "tests").mkdir(parents=True)
        for f in ("run_suite.sh", "sibling.sh", "run_parallel.py", "suite_tmp.py"):
            shutil.copy2(str(ROOT / "tests" / f), str(self.tree / "tests" / f))
        for name, d in (("mast", self.mast), ("tokaudit", self.tok)):
            (d / f"ccbridge_{name}").mkdir(parents=True)
            (d / f"ccbridge_{name}" / "__init__.py").write_text("")
            (d / "tests").mkdir()
            (d / "tests" / "test_plug.py").write_text("def test_plug():\n    pass\n")
        self.log, self.cache, self.bin = self.base / "log", self.base / "cache", self.base / "bin"
        self.bin.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("CCBRIDGE_") and k not in suite_tmp.PATHS}
        # the suite's own HOME and user site are below the shared /tmp: pytest by its path
        self.env.update(WORD=self.word, LOG=str(self.log), XDG_CACHE_HOME=str(self.cache), HOME=str(self.base), CCBRIDGE_SUITE_JOBS="3",
                        CCBRIDGE_SUITE_TMP="private",
                        PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(pytest.__file__))),
                        PATH=os.pathsep.join([str(self.bin), os.path.dirname(sys.executable), self.env["PATH"]]))

    def core(self, text, name="test_core.py"):
        (self.tree / "tests" / name).write_text(text)
        return self

    def start(self, *args, prefix=(), **env):
        return subprocess.Popen([*prefix, "tests/run_suite.sh", *args], cwd=str(self.tree), env=dict(self.env, **env), text=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                                # pytest started with `&` by a script: INT is ignored, in all it starts too, and bash cannot trap it
                                preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))

    def run(self, *args, **env):
        p = self.start(*args, **env)
        out, err = p.communicate(timeout=120)
        return p.returncode, out, err

    def runs(self):
        return len(self.log.read_text().splitlines()) if self.log.exists() else 0

    def left(self):
        return sorted(x for x in os.listdir("/tmp") if x.startswith(self.word))

    def pids(self):
        """This suite's processes, in whatever namespace: the word is in their environment."""
        found = []
        for n in os.listdir("/proc"):
            try:
                if n.isdigit() and int(n) != os.getpid() and self.word.encode() in Path("/proc", n, "environ").read_bytes():
                    found.append(int(n))
            except OSError:
                pass
        return found

    def until(self, done, what):
        end = time.monotonic() + 60
        while not done():
            assert time.monotonic() < end, what
            time.sleep(0.05)

    def gone(self):
        self.until(lambda: not self.pids(), "still running")

    def bwrap(self, bad, then=""):
        """A bwrap whose first `bad` starts end as when a mount went meanwhile. -> how many starts there were"""
        count = self.base / "starts"
        count.write_text("")
        (self.bin / "bwrap").write_text(f'#!/bin/sh\necho >> "{count}"\n{then}\nif [ "$(wc -l < "{count}")" -le {bad} ]; then\n'
                                        f'echo "bwrap: Unable to apply mount flags: Invalid argument" >&2; exit 1; fi\nexec {BWRAP} "$@"\n')
        (self.bin / "bwrap").chmod(0o755)
        return lambda: len(count.read_text().splitlines())

    def clean(self):
        for pid in self.pids():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        self.gone()
        for x in self.left():
            p = os.path.join("/tmp", x)
            shutil.rmtree(p) if os.path.isdir(p) else os.unlink(p)
        shutil.rmtree(str(self.base), ignore_errors=True)


@pytest.fixture
def suite():
    s = Suite(os.path.realpath(tempfile.mkdtemp(prefix="ccb-sutmp-", dir="/var/tmp")))
    yield s
    s.clean()


def long_one(s, *args, **env):
    p = s.core(LONG).start(*args, **env)
    s.until(lambda: os.path.exists(str(s.log) + ".up") or p.poll() is not None, "the long test never ran")
    assert p.poll() is None, p.communicate()
    return p


# --- nothing stays -----------------------------------------------------------------------------------------------------
@wraps
@pytest.mark.parametrize("group", [False, True], ids=["the script", "its group"])
def test_suite_tmp_killed_leaves_no_entry_and_no_process(suite, group):
    p = long_one(suite)
    assert len(suite.pids()) >= 5 and suite.left() == []
    (os.killpg if group else os.kill)(p.pid, signal.SIGKILL)
    p.communicate(timeout=60)
    suite.gone()
    assert p.returncode == -signal.SIGKILL and suite.left() == []


@wraps
@pytest.mark.parametrize("jobs", ["3", "1"])
def test_suite_tmp_green_and_red_leaves_nothing(suite, jobs):
    for text, want in ((LEAVES, 0), (RED, 1)):
        rc, out, err = suite.core(text).run("--", CCBRIDGE_SUITE_JOBS=jobs)
        assert (rc, err) == (want, ""), out + err
        assert suite.left() == []
        suite.gone()
    assert suite.runs() == 2


@can
def test_suite_tmp_killed_in_the_shared_one_does_leave_them(suite):
    """The control: these tests would see an entry that stays."""
    p = long_one(suite, CCBRIDGE_SUITE_TMP="shared", TMPDIR=str(suite.base))        # its pool folder stays, too: not in /tmp
    os.killpg(p.pid, signal.SIGKILL)
    p.communicate(timeout=60)
    assert suite.left() == [suite.word, suite.word + "-2"]


# --- the switch, the defaults, the ways back ---------------------------------------------------------------------------
@wraps
def test_suite_tmp_switch_private_or_shared(suite):
    suite.core(LEAVES)
    for args in ((), ("--", "tests/test_core.py::test_leaves")):
        assert suite.run(*args, CCBRIDGE_SUITE_TMP="private")[0::2] == (0, "") and suite.left() == []
    assert suite.run(CCBRIDGE_SUITE_TMP="shared")[0::2] == (0, "") and len(suite.left()) == 2


@pytest.mark.parametrize("args", [(), ("--", "tests/test_core.py::test_leaves")], ids=["whole", "ids"])
@pytest.mark.parametrize("value", [None, ""], ids=["unset", "empty"])
def test_suite_tmp_switch_unset_means_shared(suite, value, args):
    """The merge queue runs a tree's script by the code of main, which may not know the switch. No bwrap is even tried."""
    starts = suite.bwrap(99)
    del suite.env["CCBRIDGE_SUITE_TMP"]
    env = {} if value is None else {"CCBRIDGE_SUITE_TMP": value}
    rc, out, err = suite.core(LEAVES).run(*args, **env)
    assert (rc, err, starts(), suite.runs()) == (0, "", 0, 1), out + err
    assert suite.left() == [suite.word, suite.word + "-2"]


def test_suite_tmp_switch_takes_two_words_only(suite):
    rc, out, err = suite.core(LEAVES).run(CCBRIDGE_SUITE_TMP="mine")
    assert (rc, out, len(err.splitlines()), suite.runs()) == (2, "", 1, 0) and "CCBRIDGE_SUITE_TMP" in err


def test_suite_tmp_switch_of_the_merge_queue_is_shared(tmp_path, monkeypatch):
    """Its suite and its re-run of failing ids, whatever the queue's own environment says."""
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CCBRIDGE_SUITE_TMP", "private")
    monkeypatch.setenv("SUITE_TMP_OTHER", "kept")
    wt = tmp_path / "q" / "wt"
    wt.mkdir(parents=True)
    script = tmp_path / "suite.sh"
    script.write_text('#!/bin/sh\necho "$CCBRIDGE_SUITE_TMP $SUITE_TMP_OTHER $*"\n')
    script.chmod(0o755)
    for ids, args in ((None, "--"), (["tests/test_a.py::t"], "-- tests/test_a.py::t")):
        assert mergeq_patch.run_suite(f"{script} --", str(wt), tmp_path / "out", 60, ids) == (True, [])
        assert (tmp_path / "out").read_text() == f"shared kept {args}\n"


NESTED = """import os, subprocess
def test_outer():
    open("/tmp/outer-was-here", "w").close()
    env = {k: v for k, v in os.environ.items() if not k.startswith("CCBRIDGE_") and k != "TMPDIR"}
    r = subprocess.run(["tests/run_suite.sh", "tests/inner.py"], env=dict(env, CCBRIDGE_SUITE_TMP="private"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert r.returncode == 0 and "run_suite:" not in r.stdout, r.stdout
"""
INNER = "import os\ndef test_inner():\n    assert os.path.exists('/tmp/outer-was-here')\n"


@wraps
def test_suite_tmp_nested_suite_gets_no_second_one(suite):
    assert not suite_tmp.is_private()                   # this machine's own
    suite.core(INNER, "inner.py")
    rc, out, err = suite.core(NESTED).run()
    assert (rc, err) == (0, ""), out


@real_box
def test_suite_tmp_nested_in_the_box_gets_no_second_one(suite):
    suite.core("import os\ndef test_core():\n    assert os.path.exists('/tmp/outer-was-here')\n")
    look = "import sys; sys.path.insert(0, 'tests'); import suite_tmp; print(suite_tmp.is_private())"
    cmd = f'touch /tmp/outer-was-here; {sys.executable} -c "{look}"; exec tests/run_suite.sh tests/test_core.py'
    p = box.popen(box.Box({}, write=[str(suite.base)], read=[suite.env["PYTHONPATH"]]), ["/bin/bash", "-c", cmd], str(suite.tree), env=suite.env,
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out, err = p.communicate(timeout=120)
    assert (p.returncode, err, out.splitlines()[:1]) == (0, "", ["True"]), out + err


def test_suite_tmp_nested_is_told_by_the_mount_and_its_owner(tmp_path):
    """Not the file system: a mount of its own, this user's, closed to others."""
    def look(mounted=True, uid=os.getuid(), mode=0o40755):
        st = mock.Mock(st_uid=uid, st_mode=mode)
        with mock.patch.object(suite_tmp.os, "stat", lambda p: st), mock.patch.object(suite_tmp.os.path, "ismount", lambda p: mounted):
            return suite_tmp.is_private()
    assert look()
    assert not look(mounted=False) and not look(uid=os.getuid() + 1) and not look(mode=0o41777)
    assert not suite_tmp.is_private(str(tmp_path / "missing"))


@wraps
@pytest.mark.parametrize("which", ["the tree", "CCBRIDGE_MAST_SRC", "CCBRIDGE_TOKAUDIT_SRC", "TMPDIR"])
def test_suite_tmp_fallback_what_lies_below_tmp_stays_visible(suite, which):
    s, env = suite, {}
    d = tempfile.mkdtemp(prefix=suite.word + "-", dir="/tmp")          # `clean` removes it
    if which == "the tree":
        s = Suite(d)
        s.word = s.env["WORD"] = suite.word
    elif which == "TMPDIR":
        env[which] = d
    else:
        env[which] = shutil.copytree(str(suite.mast if "MAST" in which else suite.tok), os.path.join(d, "x"))
    rc, out, err = s.core(LEAVES).run(**env)
    assert rc == 0 and err.splitlines() == [f"{LINE}{which} lies below it ({env.get(which, s.tree)})"], out + err
    assert suite.word + "-2" in suite.left()


@wraps
def test_suite_tmp_fallback_tmpdir_is_tmp_itself_or_elsewhere(suite):
    for d in ("/tmp", "/tmp/", str(suite.base)):
        assert suite.core(LEAVES).run(TMPDIR=d)[0::2] == (0, "") and suite.left() == []


@wraps
def test_suite_tmp_fallback_without_bwrap_says_one_line(suite):
    for x in ("bash", "sh", "env", "python3", "git", "dirname", "basename", "getconf", "sed", "mkdir", "mktemp", "rm", "cat", "ps"):
        (suite.bin / x).symlink_to(sys.executable if x == "python3" else shutil.which(x))
    rc, out, err = suite.core(LEAVES).run(PATH=str(suite.bin))
    assert (rc, err) == (0, LINE + "no bwrap here (bubblewrap)\n"), out + err
    assert len(suite.left()) == 2 and suite.runs() == 1


@wraps
def test_suite_tmp_fallback_bwrap_refused_after_five_starts_no_more_restart(suite):
    starts = suite.bwrap(99)
    rc, out, err = suite.core(RED).run()
    assert rc == 1 and starts() == suite_tmp.STARTS == 5 and suite.runs() == 1, out + err
    assert err == LINE + "bwrap does not start here (bwrap: Unable to apply mount flags: Invalid argument)\n"


@pytest.mark.parametrize("name, ignored", [("SIGTERM", 0), ("SIGHUP", 0), ("SIGINT", 0), ("SIGHUP", 1)])
def test_suite_tmp_fallback_stops_in_its_last_moment(name, ignored):
    """A stop that comes while the line is written, after the last failed start, is not lost; an ignored one stays ignored."""
    code = f"""import os, signal, sys
sys.path.insert(0, {str(ROOT / "tests")!r})
import suite_tmp
for s in suite_tmp.STOPS:
    signal.signal(s, signal.SIG_IGN if {ignored} else signal.SIG_DFL)
class Failed:
    returncode = 1
run = suite_tmp.Run("script", [])
run.start = lambda: (Failed, False, "no")
suite_tmp.say = lambda text: os.kill(os.getpid(), signal.{name})
suite_tmp.become = lambda script, args: print("ran", signal.getsignal(signal.{name}) == signal.SIG_IGN)
run.main()
"""
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert (r.returncode, r.stdout) == ((0, "ran True\n") if ignored else (-getattr(signal, name), "")), r.stderr


def test_suite_tmp_fallback_not_linux():
    with mock.patch.object(suite_tmp.sys, "platform", "darwin"):
        assert suite_tmp.why_shared("/x/run_suite.sh") == "a private one needs Linux"


@can
def test_suite_tmp_fallback_python_without_pidfd():
    with mock.patch.object(suite_tmp.os, "pidfd_open"):
        del suite_tmp.os.pidfd_open
        try:
            assert suite_tmp.why_shared("/x/run_suite.sh") == "this Python has no pidfd"
        finally:
            suite_tmp.os.pidfd_open = None          # `patch` puts the real one back


# --- starts and stops --------------------------------------------------------------------------------------------------
@wraps
@pytest.mark.parametrize("bad", [1, 4])
def test_suite_tmp_restart_after_a_failed_start(suite, bad):
    starts = suite.bwrap(bad)
    rc, out, err = suite.core(RED).run()
    assert (rc, starts(), suite.runs(), suite.left()) == (1, bad + 1, 1, []), out + err
    assert len(err.splitlines()) == 1 and "started again" in err


@wraps
def test_suite_tmp_no_restart_once_begun_and_the_exit_code_is_kept(suite):
    starts = suite.bwrap(0)
    # exit 1, bwrap's own code for a failed start; the script itself killed; its own exit code 2
    assert suite.core(RED).run()[0] == 1 and (starts(), suite.runs()) == (1, 1)
    kill = LEAVES + "    import signal\n    os.kill(os.getppid(), signal.SIGKILL)\n    time.sleep(300)\n"
    rc, out, err = suite.core(kill).run("tests/test_core.py")
    assert (rc, err, starts(), suite.runs()) == (137, "", 2, 2), out
    rc, out, err = suite.run("/nowhere/tests/test_x.py")
    assert rc == 2 and starts() == 3 and "in no plugin checkout" in err


@wraps
@pytest.mark.parametrize("how, jobs, private, code", [
    ("ctrl-c", "3", True, 130), ("ctrl-c", "3", False, 130), ("ctrl-c", "1", True, 130), ("ctrl-c", "1", False, 130),
    ("TERM", "3", True, 130), ("TERM", "3", False, 130), ("TERM", "1", True, -signal.SIGTERM), ("TERM", "1", False, -signal.SIGTERM),
    ("HUP", "3", True, 130), ("INT", "3", True, 130)])
def test_suite_tmp_stops_all_with_the_same_exit_code(suite, how, jobs, private, code):
    p = long_one(suite, CCBRIDGE_SUITE_JOBS=jobs, CCBRIDGE_SUITE_TMP="private" if private else "shared")
    if how == "ctrl-c":
        os.killpg(p.pid, signal.SIGINT)                  # as a terminal does: the whole group
    else:
        os.kill(p.pid, getattr(signal, "SIG" + how))
    p.wait(timeout=60)
    assert p.returncode == code
    if private:                                         # shared, TERM and one job: today the pytest stays (`clean`)
        out = p.communicate(timeout=60)[0]
        suite.gone()
        assert suite.left() == [] and out.count("== run_suite: ") == 1, out


@wraps
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_suite_tmp_stops_before_it_stands_and_begins_nothing(suite, sig):
    up = suite.base / "starting"
    starts = suite.bwrap(0, then=f'touch "{up}"; while [ ! -e "{up}.go" ]; do sleep 0.05; done')
    p = suite.core(LEAVES).start()
    suite.until(up.exists, "no start")
    os.kill(p.pid, sig)
    Path(str(up) + ".go").touch()
    p.communicate(timeout=60)
    suite.gone()
    assert (p.returncode, starts(), suite.runs()) == (-sig, 1, 0)


@wraps
def test_suite_tmp_stops_not_at_a_hang_up_under_nohup(suite):
    suite.core(LEAVES + "    open(os.environ['LOG'] + '.up', 'w').close()\n    while not os.path.exists(os.environ['LOG'] + '.go'):\n"
               "        time.sleep(0.05)\n")
    p = suite.start(prefix=["nohup"])
    suite.until(lambda: os.path.exists(str(suite.log) + ".up"), "the test never ran")
    os.killpg(p.pid, signal.SIGHUP)
    Path(str(suite.log) + ".go").touch()
    out = p.communicate(timeout=60)[0]
    assert p.returncode == 0 and out.count("1 passed in ") == 3, out


@wraps
@pytest.mark.parametrize("sig", [None, signal.SIGTERM, signal.SIGKILL])
def test_suite_tmp_leaves_nothing_in_docker_either(suite, sig):
    """A stand-in for docker keeps one container per file. Only this namespace's go: not one of another namespace, or of nobody."""
    have = suite.base / "containers"
    have.mkdir()
    (suite.bin / "docker").write_text(
        f'#!/bin/sh\ncd "{have}"\ncase $1 in\nps) for f in *; do printf "%s\\t%s\\n" "$f" "$(cat "$f")"; done ;;\n'
        'rm) shift 3; rm -f "$@" ;;\nesac\n')
    (suite.bin / "docker").chmod(0o755)
    (have / "other").write_text(f"{os.getuid()}|pid:[1]|7|7")
    (have / "nobody").write_text("")
    sys.path.insert(0, str(ROOT / "tests"))
    import store_cluster
    sys.path.pop(0)
    assert (suite_tmp.OURS, suite_tmp.OWNER) == (store_cluster.OURS, store_cluster.OWNER)
    begin = f"import os\nME = '%d|%s|7|7' % (os.getuid(), os.readlink('/proc/self/ns/pid'))\nopen('{have}/mine', 'w').write(ME)\n"
    if sig is None:
        assert suite.core(begin + LEAVES).run("tests/test_core.py")[0::2] == (0, "")
    else:
        p = suite.core(begin + LONG).start("tests/test_core.py")
        suite.until(lambda: os.path.exists(str(suite.log) + ".up"), "the long test never ran")
        assert (have / "mine").exists()
        os.kill(p.pid, sig)
        p.communicate(timeout=60)
    suite.until(lambda: not (have / "mine").exists(), "its container is still there")
    assert sorted(os.listdir(str(have))) == ["nobody", "other"]


DOCKER = r'''#!%s -IS
import json, os, re, sys
os.chdir(%r)
a = sys.argv[1:]
if a[0] == "ps":
    key, _, want = a[a.index("--filter") + 1][len("label="):].partition("=")
    for n in os.listdir("."):
        with open(n) as f:
            lab = json.load(f)
        if "-a" in a and lab.get(key) == want:
            row = a[a.index("--format") + 1].replace("{{.ID}}", n)
            print(re.sub(r'\{\{\.Label "([^"]+)"\}\}', lambda m: lab.get(m.group(1), ""), row))
elif a[:3] == ["rm", "-f", "-v"]:
    for n in a[3:]:
        os.unlink(n)
'''


@pytest.mark.skipif(not os.path.exists("/proc/self/ns/pid"), reason="no pid namespaces here")
def test_suite_tmp_cleaner_knows_the_test_label(tmp_path, monkeypatch):
    """`ccbridge test` killed between "create" and "start": no `--rm`, no watcher, and a sweep judges only its own namespace's. The
    stand-in for docker answers for the labels it is asked for; this process's namespace plays the ended one."""
    have, programs = tmp_path / "containers", tmp_path / "bin"
    have.mkdir()
    programs.mkdir()
    (programs / "docker").write_text(DOCKER % (sys.executable, str(have)))
    (programs / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", str(programs), prepend=os.pathsep)
    monkeypatch.setattr(suite_tmp, "GRACE", 0)      # one look
    ns = os.open("/proc/self/ns/pid", os.O_RDONLY)
    number = os.fstat(ns).st_ino

    def made(name, space):
        """With the labels that the real `ccbridge test` gives in the namespace `space`."""
        monkeypatch.setattr(proctree, "pid_space", lambda: space)
        a = testenv.run_args(name, "product", "7:7", "/stage", "img", {"memory": "1g", "cpus": 1, "timeout": 60}, ["true"])
        (have / name).write_text(json.dumps(dict(a[i + 1].split("=", 1) for i, x in enumerate(a) if x == "--label")))
    made("mine", f"@{number}")
    made("other", f"@{number + 1}")
    made("longer", f"@1{number}")
    made("machine", "")
    (have / "server").write_text(json.dumps({suite_tmp.OURS: "1", suite_tmp.OWNER: f"{os.getuid()}|pid:[{number}]|7|7"}))
    (have / "nobody").write_text(json.dumps({suite_tmp.OURS: "1"}))
    (have / "foreign").write_text(json.dumps({suite_tmp.TEST_OWNER: f"7:7@{number}"}))
    alive, theirs = os.pipe()
    os.close(theirs)                                # as after a SIGKILL
    try:
        suite_tmp.cleaner(alive, ns)
    finally:
        os.close(alive)
        os.close(ns)
    assert sorted(os.listdir(str(have))) == ["foreign", "longer", "machine", "nobody", "other"]


@wraps
@pytest.mark.skipif(bool(suite_tmp.hidden([("", str(ROOT))])), reason="this tree is below /tmp: its suite is never wrapped")
@pytest.mark.parametrize("mode", ["private", "shared"])
def test_suite_tmp_bench_folder_is_outside_tmp_and_gone(suite, mode):
    """The real test_store_bench.py as part of a run, with the real Docker behind a recorder: what the containers mount, and the
    command line of store_bench.py, which starts it, for the --dir that the test passed."""
    before = set(os.listdir("/tmp"))
    docker, calls = shutil.which("docker"), suite.base / "docker-calls"
    if not docker or subprocess.run([docker, "image", "inspect", "postgres:18"], capture_output=True).returncode:
        pytest.skip(box_hides.why("needs Docker and the image postgres:18"))
    (suite.bin / "docker").write_text(f'''#!/bin/sh
if [ "$1" = run ]; then printf "%s\\n" "$@" >> "{calls}"; tr "\\0" "\\n" < /proc/$PPID/cmdline > "{calls}.argv.$$"; fi
exec {docker} "$@"
''')
    (suite.bin / "docker").chmod(0o755)
    suite.tree = ROOT
    rc, out, err = suite.run("tests/test_store_bench.py", "-rs", CCBRIDGE_SUITE_TMP=mode)
    assert (rc, err) == (0, "") and " passed" in out and "skipped" not in out, out + err
    argvs = [p.read_text().splitlines() for p in suite.base.glob("docker-calls.argv.*")]
    dirs = {a[a.index("--dir") + 1] for a in argvs}
    mounted = [x.split(":")[0] for x in calls.read_text().splitlines() if ":/var/" in x]
    assert len(dirs) == 1 and mounted
    d = dirs.pop()
    assert os.path.isabs(d) and not (os.path.realpath(d) + "/").startswith("/tmp/") and not os.path.lexists(d)
    assert all(m.startswith(d + "/") for m in mounted)
    names = {x for m in [d, *mounted] for x in m.split("/")[3:]}
    assert not names & (set(os.listdir("/tmp")) - before)


# --- the times files ---------------------------------------------------------------------------------------------------
def times_of(s):
    d = s.cache / "ccbridge" / "suite-times"
    return {p.name: json.loads(p.read_text()) for p in d.iterdir()} if d.is_dir() else {}


@wraps
def test_suite_tmp_times_live_from_one_private_run_to_the_next(suite):
    suite.core(LEAVES)
    assert suite.run()[0] == 0
    first = times_of(suite)
    assert set(first) == {"core.json", "ccbridge-mast.json", "ccbridge-tokaudit.json"} and "tests/test_core.py" in first["core.json"]
    # the next run reads them (what it does not run stays) and takes the longest first
    for n, secs in (("a", 1), ("b", 99), ("c", 50)):
        suite.core(f"import os\ndef test_x():\n    open(os.environ['LOG'] + '.order', 'a').write('{n}')\n", f"test_{n}.py")
        first["core.json"][f"tests/test_{n}.py"] = secs
    first["core.json"]["tests/test_gone.py"] = 7.0
    (suite.cache / "ccbridge" / "suite-times" / "core.json").write_text(json.dumps(first["core.json"]))
    assert suite.run(CCBRIDGE_SUITE_JOBS="2")[0] == 0
    now = times_of(suite)["core.json"]
    assert now["tests/test_gone.py"] == 7.0 and now["tests/test_b.py"] < 99
    assert sorted(Path(str(suite.log) + ".order").read_text()) == ["a", "b", "c"]
    units = [("tests/test_%s.py" % n, []) for n in "abc"]
    assert [u for u, _ in run_parallel.plan([u + "::test_x" for u, _ in units], first["core.json"], 20, True)] == [
        "tests/test_b.py", "tests/test_c.py", "tests/test_a.py"]


def test_suite_tmp_times_written_by_two_at_once(tmp_path):
    """Whole after every write, no rest; the writers have the same pid, as two suites in namespaces of their own may."""
    path = tmp_path / "core.json"
    code = ("import os, sys; sys.path.insert(0, sys.argv[1]); from tests import run_parallel as r\nos.getpid = lambda: 4\n"
            "for i in range(150): r.save_times(sys.argv[2], {f'{sys.argv[3]}{n}': i for n in range(3000)}, [])\n")
    ps = [subprocess.Popen([sys.executable, "-c", code, str(ROOT), str(path), w], stderr=subprocess.PIPE, text=True) for w in "ab"]
    seen = 0
    while any(p.poll() is None for p in ps):
        if path.exists():
            got = json.loads(path.read_text())
            assert len(got) == 3000 and len({k[0] for k in got}) == 1
            seen += 1
    assert [(p.communicate()[1], p.returncode) for p in ps] == [("", 0)] * 2 and seen
    assert os.listdir(str(tmp_path)) == ["core.json"]


def test_suite_tmp_times_place_that_cannot_be_written_fails_nothing(suite):
    suite.cache.write_text("a file, no folder")
    rc, out, err = suite.core(LEAVES).run(CCBRIDGE_SUITE_TMP="shared")
    assert (rc, err) == (0, ""), out + err


def test_suite_tmp_times_of_the_real_home_are_never_the_tests(suite):
    """Without XDG_CACHE_HOME it is ~/.cache; the suite's tests have a HOME of their own (tests/conftest.py)."""
    import pwd
    assert os.path.realpath(os.path.expanduser("~")) != os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
    assert "XDG_CACHE_HOME" not in os.environ
    del suite.env["XDG_CACHE_HOME"]
    assert suite.core(LEAVES).run(CCBRIDGE_SUITE_TMP="shared")[0] == 0
    assert len(list((suite.base / ".cache" / "ccbridge" / "suite-times").iterdir())) == 3 and not suite.cache.exists()


# --- this file inside a private /tmp -----------------------------------------------------------------------------------
@can
@pytest.mark.skipif(not PRIVATE, reason="the machine's own /tmp: the tests above run")
def test_suite_tmp_in_a_host_of_its_own():
    env = {k: v for k, v in os.environ.items() if k not in ("TMPDIR", "TMP", "TEMP", "HOME", "PYTHONUSERBASE", "CLAUDE_CONFIG_DIR")}
    env.update(HOME="/var/tmp", PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(pytest.__file__))))
    r = subprocess.run([*HOST, sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", "tests/test_suite_tmp.py"], cwd=str(ROOT), env=env,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
    assert r.returncode == 0 and "in a private /tmp: runs in" not in r.stdout, r.stdout[-6000:] + r.stderr[-2000:]
