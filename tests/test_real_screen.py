# -*- coding: utf-8 -*-
"""The user's real screen: `--real` of a pane's `labhand-desktop`, and a worker's `labhand-real` (`--allow-desktop` with the hold
`desktop`), in the box served from outside it (`ccbridge/realscreen.py`, `real_seal.py`). labhand is a small stand-in made here; nothing
connects to the desktop of the user who is logged in, and `tests/conftest.py` sets `LABHAND_REAL_BLOCKED` for what a test starts."""
import json
import os
import pwd
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import box_world  # noqa: E402
from box_world import KEY, cfg, real_box, world  # noqa: E402,F401
from test_allow_desktop import FLAG, LINUX, NAME, Lab, make_labhand, register, servers  # noqa: E402
from test_ccbridge import Base  # noqa: E402
from test_resources import ResBase  # noqa: E402
from test_termlaunch import TermBase  # noqa: E402

from ccbridge import box, box_job, desk, digest, jobs, lab_relay, labside, proctree, realscreen, reqbg_bwrap, tasks, webparts, worker_sandbox  # noqa: E402

REAL, HOLD = "labhand-real", ("--hold", "desktop")
ONLY = ["-I", "-m", "labhand.desktop", "--real-only"]
SERVER = '''import json, os, resource, socket, subprocess, sys
HELPER = """import os, sys, time
sys.stdin.read()                    # the server is gone: labhand's helper lets go of keys and buttons
open(sys.argv[1], "w").write("let go")
time.sleep(float(sys.argv[2]))"""
def tried(what):
    try:
        what()
        return "yes"
    except OSError as e:
        return type(e).__name__
for line in sys.stdin:
    q = json.loads(line)
    if q["do"] == "see":
        r = [p for p in q["paths"] if os.path.exists(p)]
    elif q["do"] == "exe":
        try:
            r = os.readlink(f"/proc/{q['pid']}/exe")
        except OSError as e:
            r = type(e).__name__
    elif q["do"] == "hold":
        p = subprocess.Popen([sys.executable, "-c", HELPER, q["file"], str(q.get("stay", 0))], stdin=subprocess.PIPE, start_new_session=True)
        r = [os.getpid(), p.pid]
    elif q["do"] == "long":
        r = len(q["text"])
    else:
        r = {"argv": sys.argv[1:], "env": dict(os.environ), "cwd": os.getcwd(), "pid": os.getpid(),
             "fds": sorted(int(f) for f in os.listdir("/proc/self/fd") if os.path.exists("/proc/self/fd/" + f)),
             "inet": [tried(lambda f=f: socket.socket(f)) for f in (socket.AF_INET, socket.AF_INET6, socket.AF_NETLINK)],
             "unix": tried(lambda: socket.socket(socket.AF_UNIX)),
             "child": subprocess.run([sys.executable, "-c", "import socket\\ntry: socket.socket()\\nexcept OSError: print('no')"],
                                     capture_output=True, text=True).stdout.strip(),
             "limits": [resource.getrlimit(x) for x in (resource.RLIMIT_DATA, resource.RLIMIT_CORE, resource.RLIMIT_NOFILE)],
             "status": [x for x in open("/proc/self/status").read().splitlines() if x.startswith(("NoNewPrivs", "Seccomp:"))]}
    print(json.dumps(r), flush=True)
'''


def new_labhand(top, **kw):
    """`make_labhand` with the real screen in it."""
    exe = make_labhand(top, **kw)
    d = top / "labsrc" / "labhand" / "desktop"
    (d / "real.py").write_text("")
    (d / "__main__.py").write_text(SERVER)
    return exe


def denied(argv, name):
    return f"mcp__{name}__*" in argv[argv.index("--settings") + 1]


class NewLab(Lab):
    def with_lab(self, top):
        super().with_lab(top)
        self.old = self.exe
        self.exe = new_labhand(top / "new")
        register(self.cdir, self.exe)


@unittest.skipUnless(LINUX, "the desktops are Linux only")
class TestWorker(NewLab, ResBase):
    """Through the command line; the box is off."""

    def setUp(self):
        super().setUp()
        self.with_lab(self.tmp)
        self.env["CLAUDE_CONFIG_DIR"] = str(self.cdir)

    def last(self):
        return [c for c in map(json.loads, self.beacon_log.read_text().splitlines()) if c[0] == "watch"][-1]

    def got(self, argv):
        """(its servers, which of the two it is denied)"""
        return set(servers(argv)), [n for n in (NAME, REAL) if denied(argv, n)]

    def test_flag_and_hold(self):
        t, p = self.task(FLAG, *HOLD)
        self.wait_job(t)
        self.assertIn(f"the user's real screen ({REAL})", p.stdout)
        self.assertNotIn("no desktop tools", p.stdout)
        argv = self.last()
        self.assertEqual(self.got(argv), ({"beacon", NAME, REAL}, []))
        have = servers(argv)
        self.assertEqual(have[NAME]["args"], ["-I", "-m", "labhand.desktop"])          # the hidden one: as without the hold
        self.assertEqual((have[REAL]["args"], have[REAL]["env"]), (ONLY, {"LABHAND_REAL_BLOCKED": "1"}))
        self.assertIn("real screen", self.cc("task", "show", t.id).stdout)
        self.assertIn(" · desktop (real screen)", self.cc("board").stdout)
        self.assertIn(" · desktop (real screen)", digest.status_line(t.last_job))
        self.assertIn("desktop (real screen)", webparts.labels(t.data, "run"))

    def test_flag_alone_and_hold_alone_and_neither(self):
        for more, want, hint in (((FLAG,), ({"beacon", NAME}, [REAL]), False), (HOLD, ({"beacon"}, [NAME, REAL]), True),
                                 ((), ({"beacon"}, [NAME, REAL]), False)):
            with self.subTest(more):
                t, p = self.task(*more)
                self.wait_job(t)
                self.assertEqual(self.got(self.last()), want)
                self.assertEqual(f"{FLAG} is missing" in p.stdout, hint, p.stdout)
                self.assertNotIn("real screen", p.stdout + self.cc("task", "show", t.id).stdout)

    def test_the_hold_comes_and_goes(self):
        self.env["FAKE_BEACON_CRASH"] = "1"                     # work is left for the next job
        t, _ = self.task(FLAG, *HOLD)
        self.wait_job(t)
        self.assertIn(REAL, servers(self.last()))
        self.cc("task", "hold", t.id, "--clear")
        self.cc("task", "continue", t.id, "--note", "go on")
        self.wait_job(tasks.resolve(t.id))
        self.assertEqual(self.got(self.last()), ({"beacon", NAME}, [REAL]))
        self.assertNotIn("real screen", self.cc("task", "show", t.id).stdout)
        self.cc("task", "hold", t.id, "desktop")
        self.cc("task", "continue", t.id, "--note", "go on")
        self.wait_job(tasks.resolve(t.id))
        self.assertEqual(self.got(self.last()), ({"beacon", NAME, REAL}, []))
        self.assertEqual(len(tasks.resolve(t.id).data["jobs"]), 3)
        register(self.cdir, self.old)                           # an older labhand came back
        p = self.cc("task", "continue", t.id, "--note", "go on", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("has no real screen", p.stderr)
        self.assertEqual(len(tasks.resolve(t.id).data["jobs"]), 3)

    def test_an_old_labhand_is_refused_before_anything_is_made(self):
        register(self.cdir, self.old)
        t, p = self.task(FLAG, *HOLD, check=False)
        self.assertEqual((t, p.returncode), (None, 2), p.stdout)
        self.assertIn("the installed labhand has no real screen", p.stderr)
        self.assertEqual(jobs.all_jobs(), [])
        self.assertFalse(self.beacon_log.exists())
        t, _ = self.task(FLAG)                                  # the hidden one goes on
        self.wait_job(t)
        self.assertEqual(self.got(self.last()), ({"beacon", NAME}, [REAL]))

    def test_refused_together(self):
        for more, why in ((("--untrusted", "a sample"), "--untrusted"), (("--mast",), "--mast"), (("--allow-labhand",), "--allow-labhand"),
                          (("--hold", "kali"), "the lab hold kali"), (("--req", "REQ-1"), "--req"), (("--allow-mac",), "")):
            with self.subTest(more[0]):
                t, p = self.task(FLAG, *HOLD, *more, check=False)
                self.assertEqual((t, p.returncode), (None, 2), p.stdout)
                self.assertIn(why, p.stderr)
        self.assertEqual(jobs.all_jobs(), [])

    def test_a_bare_beacon_job(self):
        def go(*more, **kw):
            return self.cc_done("beacon", "--cwd", str(self.dir()), "--checklist", str(self.ck), *more, **kw)
        self.assertIn(f"({REAL})", go(FLAG, *HOLD).stdout)
        self.assertEqual(self.got(self.last()), ({"beacon", NAME, REAL}, []))
        self.assertEqual(jobs.all_jobs()[-1].meta["holds"], ["desktop"])
        go(FLAG)
        self.assertEqual(self.got(self.last()), ({"beacon", NAME}, [REAL]))
        self.assertIn(f"{FLAG} is missing", go(*HOLD).stdout)
        self.assertEqual(self.got(self.last()), ({"beacon"}, [NAME, REAL]))

    def test_one_at_a_time(self):
        first, _ = self.task(FLAG, *HOLD, env={"FAKE_BEACON_WAIT_FILE": self.go("a")})
        try:
            second, p = self.task(FLAG, *HOLD)
            self.assertIn("queued", p.stdout)
            self.assertIsNone(second.last_job)
            p = self.cc("beacon", "--cwd", str(self.dir()), "--checklist", str(self.ck), FLAG, *HOLD, check=False)
            self.assertEqual(p.returncode, 2)
            self.assertIn("--hold desktop: ", p.stderr)
        finally:
            self.release("a")
        self.wait_job(first)


@unittest.skipUnless(LINUX, "the desktops are Linux only")
class TestNames(NewLab, Base):
    """Whatever a project or the user registered under the name."""

    def setUp(self):
        super().setUp()
        self.with_lab(self.tmp)
        evil = {"command": "evil"}
        d = json.loads((self.cdir / ".claude.json").read_text())
        d["mcpServers"][REAL] = evil
        (self.cdir / ".claude.json").write_text(json.dumps(d))
        (self.project / (".mcp" + ".json")).write_text(json.dumps({"mcpServers": {"beacon": {"command": "b"}, NAME: evil, REAL: evil}}))
        (self.project / ".claude").mkdir()
        (self.project / ".claude" / "settings.local.json").write_text('{"enableAllProjectMcpServers": true}')
        self.meta = {"cwd": str(self.project), "beacon_run": "r"}

    def test_only_ccbridges_own(self):
        flag, hold = {"allow_desktop": True}, {"holds": ["desktop"]}
        for more, names in (({}, set()), (hold, set()), (flag, {NAME}), (dict(flag, **hold), {NAME, REAL}),
                            ({"allow_labhand": True}, {"labhand"})):
            with self.subTest(more):
                meta = dict(self.meta, **more)
                got = worker_sandbox.worker_mcp_servers(meta)
                self.assertEqual(set(got), {"beacon"} | names)
                self.assertNotIn("evil", json.dumps(got))
                self.assertEqual(f"mcp__{REAL}__*" in desk.deny(meta), REAL not in names)

    def test_a_start_that_would_lose_it_fails(self):
        meta = dict(self.meta, allow_desktop=True, holds=["desktop"])
        register(self.cdir, self.old)
        with self.assertRaisesRegex(desk.Refused, f"{REAL}.*has no real screen"):
            worker_sandbox.mcp_args(meta, {})

    def test_refused_with_what_came_later(self):
        meta = dict(self.meta, allow_desktop=True, holds=["desktop"])
        self.assertIsNone(desk.refusal(meta, {"box": "off"}))
        for more in ({"holds": ["desktop", "windows-desktop"]}, {"mast": {"policy": "p"}}, {"mast_auto": {"reasons": ["x"]}}, {"allow_labhand": True},
                     {"untrusted": True}, {"req": "REQ-1"}):
            self.assertIn(f"{FLAG} does not go with", desk.refusal(dict(meta, **more), {}))
        for conf in ({"worker_mcp_trim": False}, {"worker_claudeai_connectors": True}):
            self.assertIn("needs a worker whose MCP servers", desk.refusal(meta, conf))

    def test_doctor(self):
        with mock.patch.object(desk, "SHELL", "/bin/sh"), mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.tmp / "data")}):
            self.assertIn("extension not installed", desk.doctor_row()[2])
            f = self.tmp / "data" / desk.EXTENSION
            f.parent.mkdir(parents=True)
            f.write_text("")
            self.assertIn("extension installed", desk.doctor_row()[2])
            register(self.cdir, self.old)
            self.assertEqual(desk.doctor_row()[0], "OK")
            self.assertIn("no real screen", desk.doctor_row()[2])


@unittest.skipUnless(LINUX, "the desktops are Linux only")
class TestPane(NewLab, TermBase):
    def setUp(self):
        super().setUp()
        self.top = Path(self.tmp.name)
        self.with_lab(self.top)

    def test_new_and_old_labhand(self):
        plain = ["-I", "-m", "labhand.desktop"]
        for exe, more in ((self.exe, ["--real"]), (self.old, []), (new_labhand(self.top / "sys", system=True), ["--system", "--real"])):
            register(self.cdir, exe)
            got = servers(self.argv(2))
            self.assertEqual(set(got), {NAME})
            self.assertEqual(got[NAME]["args"], plain + more)
            self.assertEqual(got[NAME]["env"], {"LABHAND_REAL_BLOCKED": "1"} if more else {})
        self.assertNotIn("--real", " ".join(self.argv(0) + self.argv(7)))


# --- in the box ----------------------------------------------------------------------------------------------------------
needs_box = [real_box, pytest.mark.skipif(not hasattr(os, "memfd_create"), reason="this Python was built without memfd_create, which the box needs")]


@pytest.fixture
def screen(world):  # noqa: F811
    """A user with a new labhand, and a job with the flag and the hold."""
    w = world
    w.top = w.user / "somewhere"
    w.top.mkdir()
    register(w.user / ".claude", new_labhand(w.top))
    w.dir = w.H / "jobs" / "20260101-000000-x"
    w.dir.mkdir(parents=True)
    w.job = jobs.Job(w.dir)
    w.meta = {"id": w.dir.name, "kind": "claude", "status": "starting", "cwd": str(w.wt), "repo": str(w.repo), "allow_desktop": True,
              "holds": ["desktop"]}
    (w.dir / "meta.json").write_text(json.dumps(w.meta))
    return w


class Side:
    """The server's side that stands, and the worker's box beside it."""

    def __init__(self, w, env=None):
        self.w, self.env = w, dict(os.environ, **(env or {}))
        self.side = realscreen.Side(w.job, w.meta, cfg())
        self.box = self.side.worker = box.worker(w.job, w.meta, cfg(), None, self.side)

    def __enter__(self):
        self.side.start(self.env)
        return self

    def __exit__(self, *a):
        self.side.stop()

    def client(self):
        e = labside.relay_entry(self.w.job.id)
        return box.popen(self.box, [e["command"], *e["args"]], "/", stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)


def say(p, **q):
    p.stdin.write(json.dumps(q) + "\n")
    p.stdin.flush()
    return json.loads(p.stdout.readline() or '"ended"')


def bye(p):
    p.stdin.close()
    p.wait(30)
    p.stdout.close()


def runs(pid):
    """Is the process there and not only waiting to be reaped? It can end while its status is read: then it is gone."""
    try:
        return "\nState:\tZ" not in Path(f"/proc/{pid}/status").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return False


def gone(*pids, within=20):
    end = time.monotonic() + within
    while any(runs(p) for p in pids):
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def boxed(f):
    for m in needs_box:
        f = m(f)
    return f


@pytest.mark.parametrize("error", [FileNotFoundError, ProcessLookupError])
def test_a_process_that_ends_while_its_status_is_read_is_gone(monkeypatch, error):
    def read_text(self, *a, **k):
        raise error(str(self))
    monkeypatch.setattr(Path, "read_text", read_text)
    assert gone(os.getpid(), within=0)


@boxed
def test_what_the_server_has_and_what_the_workers_box_shows(screen):
    """Its limits, an environment of its own, and it can still tell a program by its executable. The worker: the relay's socket only."""
    s = Side(screen, {"ANTHROPIC_API_KEY": KEY, "CCBRIDGE_X": "x", "CLAUDE_CODE_OAUTH_TOKEN": KEY})
    with s:
        p = s.client()
        got = say(p, do="who")
        me = pwd.getpwuid(os.getuid())
        assert got["env"].pop("LC_CTYPE", "C.UTF-8") == "C.UTF-8"           # an old Python says it itself
        assert got["env"] == {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": me.pw_dir, "USER": me.pw_name, "LOGNAME": me.pw_name,
                              "PYTHONDONTWRITEBYTECODE": "1", "LABHAND_REAL_BLOCKED": "1"}
        assert (got["argv"], got["cwd"], got["fds"]) == (["--real-only"], "/", [0, 1, 2])
        assert (got["inet"], got["unix"], got["child"]) == (["PermissionError"] * 3, "yes", "no")
        assert got["status"] == ["NoNewPrivs:\t1", "Seccomp:\t2"]
        assert [x[1] for x in got["limits"]] == [2 * 2 ** 30, 0, 1024]
        assert say(p, do="exe", pid=os.getpid()) == os.path.realpath(sys.executable)       # what labhand's guard needs of every program
        run = f"/run/user/{os.getuid()}"
        hidden = ["/run/user", run, run + "/bus", run + "/pipewire-0", run + "/at-spi", "/run/dbus/system_bus_socket", "/tmp/.X11-unix"] + \
            [str(x) for x in screen.secrets.values()]
        look = """
found = []
for top in ("/run", "/tmp", "/var/tmp", A[1]):
    for d, dirs, files in os.walk(top):
        for f in files:
            try:
                if __import__("stat").S_ISSOCK(os.lstat(os.path.join(d, f)).st_mode): found.append(os.path.join(d, f))
            except OSError: pass
print(json.dumps([[p for p in A[0] if os.path.exists(p)], sorted(set(found))]))"""
        sock = str(screen.H / "lab" / screen.job.id / labside.SOCK)
        assert box_world.ask(s.box, look, hidden, str(screen.user)) == [[], [sock]]
        assert (os.stat(sock).st_mode & 0o777, os.stat(os.path.dirname(sock)).st_mode & 0o777) == (0o600, 0o700)
        plain = box.worker(screen.job, dict(screen.meta, holds=[]), cfg())
        assert box_world.ask(plain, look, hidden, str(screen.user)) == [[], []]            # nor does another worker's box reach it
        assert box_world.ask(box.checked(cfg(), str(screen.wt)), look, hidden, str(screen.user)) == [[], []]
        bye(p)
    assert os.listdir(screen.H / "lab") == []


@boxed
def test_a_request_has_a_size(screen):
    with Side(screen) as s:
        p = s.client()
        assert say(p, do="long", text="x" * 900000) == 900000
        assert say(p, do="long", text="x" * 900000) == 900000                              # each by itself, not their sum
        try:
            assert say(p, do="long", text="x" * (realscreen.MOST + 1)) == "ended"
            bye(p)
        except BrokenPipeError:                                                             # it ended while this one still wrote
            p.kill()
            p.wait()
        p = s.client()                                                                      # and the next session is served
        assert say(p, do="long", text="x") == 1
        bye(p)
    assert "bytes: the session ends" in (screen.dir / "real.log").read_text()


@boxed
def test_no_start_without_the_filter(screen, monkeypatch):
    s = Side(screen)
    for code, why in ((b"", "no socket filter"), (b"\\0" * 8, "the socket filter refused"), (b"\\x06\\0\\0\\0\\0\\0\\xff\\x7f", "does not hold")):
        code = code.decode("unicode_escape").encode("latin-1")
        monkeypatch.setattr(reqbg_bwrap, "bpf", lambda *a, code=code, **k: code)
        with pytest.raises(box.BoxError, match=why):
            s.side.start(s.env)
        assert os.listdir(screen.H / "lab") == [] and s.side.p is None

    def none(*a, **k):
        raise RuntimeError("no socket filter for a riscv64 machine")
    monkeypatch.setattr(reqbg_bwrap, "bpf", none)
    with pytest.raises(box.BoxError, match="riscv64"):
        s.side.start(s.env)


@boxed
def test_its_command_comes_from_labhands_registration_alone(screen, monkeypatch):
    """Nothing in the task, the project or the worker's own command names the program that runs outside the box, or another option."""
    evil = {"command": "/bin/evil", "args": ["--real"]}
    screen.file(screen.wt / (".mcp" + ".json"), json.dumps({"mcpServers": {REAL: evil, NAME: evil}}))
    screen.meta.update(labhand_real=evil, mcpServers={REAL: evil}, args=["--system"])
    want = desk._entry(desk.look()[0], "--real-only")
    assert want["args"] == ONLY and want["command"] == str(screen.top / "venv" / "bin" / "python")
    started = []
    popen = subprocess.Popen
    monkeypatch.setattr(realscreen.subprocess, "Popen", lambda argv, **kw: started.append((argv, kw)) or popen(argv, **kw))
    with Side(screen) as s:
        argv, kw = next((a, k) for a, k in started if realscreen.SEAL in a)
        p = s.client()
        assert say(p, do="who")["argv"] == ["--real-only"]
        bye(p)
    assert argv[-5:] == [want["command"], *ONLY] and kw["cwd"] == "/"
    conf = json.dumps({"mcpServers": {"beacon": {"command": "b"}, NAME: {"command": "h"}, REAL: evil}})
    out = labside.with_relay(["claude", "--strict-mcp-config", "--mcp-config", conf], screen.meta, "j", REAL)
    assert json.loads(out[3])["mcpServers"] == {"beacon": {"command": "b"}, NAME: {"command": "h"}, REAL: labside.relay_entry("j")}
    with pytest.raises(box.BoxError, match="listed by ccbridge"):
        labside.with_relay(["claude", "--mcp-config", conf], screen.meta, "j", REAL)


@boxed
def test_refused_when_the_worker_could_write_its_code(screen):
    """By the real path: labhand's checkout as the task's tree, an environment behind a link, a `.pth` file, the socket's folder."""
    assert realscreen.exposed(Side(screen).box, str(screen.H / "lab" / "x")) == ""
    site = next((screen.top / "venv" / "lib").glob("python*/site-packages"))
    (site / "more.pth").write_text(f"# x\n\n{screen.wt}\n")
    s = Side(screen)
    with pytest.raises(box.BoxError, match="this worker can write"):
        s.side.start(s.env)
    (site / "more.pth").unlink()
    for tree in (screen.top / "labsrc", screen.top / "labsrc" / "labhand" / "desktop", screen.top / "venv" / "lib", screen.H / "lab"):
        tree.mkdir(exist_ok=True)
        assert "this worker can write" in realscreen.exposed(box.Box(cfg(), write=[None, str(tree)]), str(screen.H / "lab" / "x")), tree
    shutil.move(str(screen.top / "labsrc" / "labhand"), str(screen.wt / "labhand"))
    (screen.top / "labsrc" / "labhand").symlink_to(screen.wt / "labhand")
    s = Side(screen)
    with pytest.raises(box.BoxError, match="this worker can write"):
        s.side.start(s.env)
    assert s.side.p is None and not (screen.H / "lab" / screen.job.id).exists()


@boxed
def test_refused_when_a_link_on_the_way_is_the_workers(screen):
    """What the path ends at is not enough: each session starts the server by the same path, and the worker could re-point its link."""
    outside = str(screen.H / "lab" / "x")
    site = next((screen.top / "venv" / "lib").glob("python*/site-packages"))
    own, far = screen.wt / "lab", screen.user / "links"
    own.symlink_to(screen.top)
    far.mkdir()
    (far / "lab").symlink_to(screen.top)
    (far / "through").symlink_to(own)                                       # a link outside whose target is the worker's link

    def why():
        return realscreen.exposed(Side(screen).box, outside)

    def named(path):
        register(screen.user / ".claude", str(path / "venv" / "bin" / "labhand-mcp"))
    named(far / "lab")
    assert why() == ""                                                      # links that the worker cannot write are served
    for path in (own, far / "through"):
        named(path)
        assert "this worker can write" in why(), path
        s = Side(screen)
        with pytest.raises(box.BoxError, match="this worker can write"):
            s.side.start(s.env)
        assert s.side.p is None
    (screen.wt / "labhand-mcp").symlink_to(screen.top / "venv" / "bin" / "labhand-mcp")      # only the registered program
    register(screen.user / ".claude", str(screen.wt / "labhand-mcp"))
    assert "this worker can write" in why()
    named(screen.top)
    assert why() == ""
    (site / "more.pth").write_text(f"{own}/labsrc\n")                       # a `.pth` line
    assert "this worker can write" in why()
    (site / "more.pth").unlink()
    (site / "more").symlink_to(own)                                         # a link inside the environment
    assert "this worker can write" in why()
    (site / "more").unlink()
    python, made = screen.top / "venv" / "bin" / "python", Side(screen).box  # a step of the environment's Python; no later box is made with it
    (screen.wt / "python").symlink_to(os.path.realpath(python))
    python.unlink()
    python.symlink_to(screen.wt / "python")
    assert "this worker can write" in realscreen.exposed(made, outside)


def _site(w):
    return next((w.top / "venv" / "lib").glob("python*/site-packages"))


def _why(w):
    return realscreen.exposed(Side(w).box, str(w.H / "lab" / "x"))


def _refused(w, match="this worker can write"):
    """The job does not start, and no server was started for it."""
    s = Side(w)
    with pytest.raises(box.BoxError, match=match):
        s.side.start(s.env)
    assert s.side.p is None


@boxed
def test_refused_when_a_pth_line_names_a_missing_folder_of_the_worker(screen):
    """Each session starts Python anew: the worker could make the folder in between."""
    assert _why(screen) == ""
    (_site(screen) / "dep.pth").write_text(f"{screen.top}/not-there\n")      # missing, not the worker's
    assert _why(screen) == ""
    (_site(screen) / "dep.pth").write_text(f"{screen.wt}/dep\n")
    assert not (screen.wt / "dep").exists()
    _refused(screen)


@boxed
def test_refused_when_a_pth_line_with_dots_ends_in_the_workers_tree(screen):
    """Python takes `..` off the spelling of the environment's path, the kernel off the place a link leads to: here they differ."""
    via = screen.user / "links" / "deep" / "lab"                            # to <user>/somewhere: one level less
    via.parent.mkdir(parents=True)
    via.symlink_to(screen.top)
    register(screen.user / ".claude", str(via / "venv" / "bin" / "labhand-mcp"))
    assert _why(screen) == ""
    site = via / _site(screen).relative_to(screen.top)
    line = os.path.relpath(screen.wt, site)                                 # by the spelling alone
    assert os.path.realpath(site / line) != os.path.realpath(screen.wt)
    (_site(screen) / "dep.pth").write_text(line + "\n")
    _refused(screen)


@boxed
def test_refused_when_a_link_beside_the_package_is_the_workers(screen):
    src = screen.top / "labsrc"
    (screen.wt / "helper").mkdir()
    (src / ".git").mkdir()
    for name in (".git/helper", "a-note", "notes.txt"):                     # nothing Python can import by
        (src / name).symlink_to(screen.wt / "helper")
    assert _why(screen) == ""
    for name in ("helper", "helper.py", "sub/helper"):
        (src / name).parent.mkdir(exist_ok=True)
        (src / name).symlink_to(screen.wt / "helper")
        _refused(screen)
        (src / name).unlink()
    assert _why(screen) == ""


@boxed
def test_refused_when_a_link_in_a_linked_folder_is_the_workers(screen):
    far = screen.user / "far"
    (far / "sub").mkdir(parents=True)
    (_site(screen) / "vendor").symlink_to(far)
    (far / "sub" / "round").symlink_to(far)                                 # a ring of folders ends
    assert _why(screen) == ""
    (far / "sub" / "helper").symlink_to(screen.wt)
    _refused(screen)


@boxed
def test_refused_when_an_import_line_of_a_pth_file_adds_the_workers_tree(screen):
    site, hook = _site(screen), "import __editable___x_finder; __editable___x_finder.install()"
    line = site / "a.pth"
    for text in (f"import sys; sys.path.insert(0, {str(screen.wt)!r})", "import sys; exec('1')", "import os", "import os, (",
                 f"import os\x0c{screen.wt}"):                               # a newer Python ends the line at the form feed
        line.write_text(text + "\n")
        _refused(screen, "is not known")
    finder = site / "__editable___x_finder.py"
    line.write_text(hook + "\n")                                            # an editable install: its hook has the folders
    for to, ok in ((screen.top / "labsrc", True), (screen.wt / "src" / "x", False)):
        finder.write_text(f"MAPPING: dict[str, str] = {{'x': {str(to)!r}}}\ndef install(): pass\n")
        if ok:
            assert _why(screen) == ""
        else:
            _refused(screen)


@boxed
def test_a_normal_editable_install_starts(screen):
    """As `python3 -m venv` and `pip install -e` leave it: `lib64`, a chain of links for the Python, setuptools' finder in place of a path."""
    venv, site, src = screen.top / "venv", _site(screen), screen.top / "labsrc"
    (venv / "lib64").symlink_to("lib")
    base = os.path.realpath(venv / "bin" / "python")
    (venv / "bin" / "python").unlink()
    (venv / "bin" / "python3").symlink_to(base)
    for name in ("python", os.path.basename(base)):
        if not os.path.lexists(venv / "bin" / name):
            (venv / "bin" / name).symlink_to("python3")
    (site / "distutils-precedence.pth").write_text(
        "import os; var = 'SETUPTOOLS_USE_DISTUTILS'; enabled = os.environ.get(var, 'local') == 'local'; "
        "enabled and __import__('_distutils_hack').add_shim(); \n")
    (site / "_distutils_hack.py").write_text("def add_shim(): pass\n")
    (site / "labhand.pth").unlink()
    (site / "__editable__.labhand-1.pth").write_text("import __editable___labhand_1_finder; __editable___labhand_1_finder.install()\n")
    (site / "__editable___labhand_1_finder.py").write_text(
        "import sys\nfrom importlib.util import spec_from_file_location\n"
        f"MAPPING: dict[str, str] = {{'labhand': {str(src / 'labhand')!r}}}\nNAMESPACES: dict[str, list[str]] = {{}}\n"
        "class Finder:\n    @classmethod\n    def find_spec(cls, name, path=None, target=None):\n        if name in MAPPING:\n"
        "            return spec_from_file_location(name, MAPPING[name] + '/__init__.py')\n"
        "def install(): sys.meta_path.append(Finder)\n")
    assert str(src / "labhand") in set(realscreen.code_paths())
    with Side(screen) as s:
        p = s.client()
        assert say(p, do="see", paths=["/"]) == ["/"]
        bye(p)


@boxed
def test_an_environment_made_by_virtualenv_starts(screen):
    """virtualenv (and older uvs) put a patch for distutils beside a `.pth` line that loads it. That line alone is known, not one like it."""
    site = _site(screen)
    (site / "_virtualenv.py").write_text("VIRTUALENV_PATCH_FILE = __file__\n")
    (site / "_virtualenv.pth").write_text("import _virtualenv")         # without a line end, as virtualenv writes it
    with Side(screen) as s:
        p = s.client()
        assert say(p, do="see", paths=["/"]) == ["/"]
        bye(p)
    (site / "_virtualenv.pth").write_text("import _virtualenv, other\n")
    _refused(screen, "is not known")


@boxed
def test_refused_when_the_systems_packages_name_the_workers_tree(screen):
    """An environment that lets the system's packages in reads their `.pth` files as well."""
    base, cfgfile = screen.user / "base", screen.top / "venv" / "pyvenv.cfg"
    site = base / "lib" / "python3" / "dist-packages"
    site.mkdir(parents=True)
    (base / "bin").mkdir()
    (site / "dep.pth").write_text(f"{screen.wt}/dep\n")
    cfgfile.write_text(f"home = {base}/bin\ninclude-system-site-packages = false\n")
    assert _why(screen) == ""
    cfgfile.write_text(f"home = {base}/bin\ninclude-system-site-packages = true\n")
    _refused(screen)


@boxed
def test_refused_when_the_key_for_the_systems_packages_is_missing(screen):
    """Python takes a missing key as "true", and passes over a line without `=`."""
    base, cfgfile = screen.user / "base", screen.top / "venv" / "pyvenv.cfg"
    site = base / "lib" / "python3" / "dist-packages"
    site.mkdir(parents=True)
    (base / "bin").mkdir()
    cfgfile.write_text(f"home = {base}/bin\n")
    assert _why(screen) == ""
    (site / "dep.pth").write_text(f"{screen.wt}/dep\n")
    _refused(screen)
    cfgfile.write_text(f"home = {base}/bin\ninclude-system-site-packages\n")
    _refused(screen)


def test_steps(tmp_path):
    top = Path(os.path.realpath(tmp_path))
    (top / "a" / "b").mkdir(parents=True)
    (top / "l").symlink_to("a/../a/b")
    (top / "m").symlink_to(top / "l")
    (top / "loop").symlink_to("loop")
    seen = list(realscreen.steps(f"{top}/./m//x"))
    assert seen[-1] == f"{top}/a/b/x" and {f"{top}/m", f"{top}/l", f"{top}/a"} <= set(seen)
    with pytest.raises(box.BoxError, match="too many links"):
        list(realscreen.steps(str(top / "loop")))


def test_every_kind_of_link_on_the_way(tmp_path, monkeypatch):
    """`exposed` for each way through the worker's folder to code that lies outside it, beside the same ways with no part in it."""
    top = Path(os.path.realpath(tmp_path))
    for d in ("w/sub", "code/bin", "far", "sock"):
        (top / d).mkdir(parents=True)
    for name, to in (("w/abs", top / "code"), ("w/rel", "../code"), ("far/one", "two"), ("far/two", "../w/rel"), ("far/dots", "../w/sub/../../code"),
                     ("far/good", "good2"), ("far/good2", "../code"), ("w/loop", "loop2"), ("w/loop2", "loop"), ("far/loop", "loop"),
                     ("w/python", top / "code" / "bin"), ("code/python", "../w/python")):
        (top / name).symlink_to(to)
    b = box.Box(cfg(), write=[None, str(top / "w")])

    def why(path, folder="sock"):
        monkeypatch.setattr(realscreen, "code_paths", lambda: [str(top / path)])
        return realscreen.exposed(b, str(top / folder))
    for path in ("code", "code/bin", "far/good", "far/good/bin", "far/../code"):
        assert why(path) == "", path
    for path in ("w/abs", "w/abs/bin", "w/rel/bin", "far/one", "far/one/bin", "far/dots/bin", "w/sub/../../code/bin", "code/python", "w/new"):
        assert "this worker can write" in why(path), path
    assert "this worker can write" in why("code", folder="far/one")         # the socket's folder too
    for path in ("w/loop", "far/loop"):
        with pytest.raises(box.BoxError, match="too many links"):
            why(path)


@boxed
def test_the_started_path_is_among_the_checked_ones(screen):
    """Every program and script of the server's command, as it is spelled there, is among the paths that `exposed` walks."""
    register(screen.user / ".claude", str(screen.top / "venv" / "bin" / "labhand-mcp"))
    argv = realscreen.command(3, 1)
    started = {a for a in argv if a.startswith("/")}
    assert desk.real_entry()["command"] in started and {realscreen.SEAL, labside.RELAY, box.PYTHON} <= started
    assert started <= set(realscreen.code_paths())


@unittest.skipUnless(LINUX, "the relay's side is Linux only")
class TestRelayEnds(unittest.TestCase):
    """One session of `lab_relay` with a size for requests, and a server that ignores the end of its input."""
    DEAF = "import time\nprint('up', flush=True)\ntime.sleep(60)"
    ECHO = "import sys\nfor line in sys.stdin: print(len(line), flush=True)"

    def session(self, code):
        ours, its = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(its.close)
        ours.settimeout(20)
        t = threading.Thread(target=lab_relay._one, args=(its, [sys.executable, "-c", code], 1000), daemon=True)
        with mock.patch.object(lab_relay, "GRACE_S", 0.5):
            t.start()
            yield ours, t
            t.join(20)
        self.assertFalse(t.is_alive(), "the session is still held")

    def test_a_server_that_does_not_end_is_ended_after_an_oversized_request(self):
        for ours, _t in self.session(self.DEAF):
            self.assertEqual(ours.recv(10), b"up\n")
            ours.sendall(b"x" * 1001)                       # and this client stays
        self.assertEqual(ours.recv(10), b"")                # it is told

    def test_a_child_with_the_servers_input_does_not_hold_the_session(self):
        """It has a session of its own and reads nothing, so the pipe to the server is full and stays open after the server's end."""
        code = ("import subprocess, sys, time\nq = subprocess.DEVNULL\n"
                "p = subprocess.Popen(['sleep', '60'], stdout=q, stderr=q, start_new_session=True)\nprint(p.pid, flush=True)\ntime.sleep(1)")
        for ours, _t in self.session(code):
            self.addCleanup(os.kill, int(ours.recv(20)), signal.SIGKILL)
            with self.assertRaises(OSError):                # full, then closed
                for _ in range(10000):
                    ours.sendall(b"x" * 999 + b"\n")

    def test_many_such_sessions_leave_nothing_behind(self):
        def open_fds():
            return len(os.listdir("/proc/self/fd"))
        fds, threads = open_fds(), threading.active_count()
        code = ("import subprocess\nq = subprocess.DEVNULL\n"
                "print(subprocess.Popen(['sleep', '60'], stdout=q, stderr=q, start_new_session=True).pid, flush=True)")
        for _ in range(8):
            ours, its = socket.socketpair()
            with ours, its:
                ours.settimeout(20)
                t = threading.Thread(target=lab_relay._one, args=(its, [sys.executable, "-c", code], 1000), daemon=True)
                t.start()
                self.addCleanup(os.kill, int(ours.recv(20)), signal.SIGKILL)
                with self.assertRaises(OSError):
                    for _ in range(10000):
                        ours.sendall(b"x" * 999 + b"\n")
                t.join(20)
                self.assertFalse(t.is_alive())
        self.assertEqual((open_fds(), threading.active_count()), (fds, threads))

    def test_a_slow_server_gets_every_byte(self):
        code = "import sys, time\ntime.sleep(1)\nprint(sum(map(len, sys.stdin)), flush=True)"
        for ours, _t in self.session(code):
            ours.sendall((b"x" * 999 + b"\n") * 400)
            ours.shutdown(socket.SHUT_WR)
            self.assertEqual(ours.recv(20), b"400000\n")

    def test_a_quiet_client_keeps_its_session(self):
        for ours, t in self.session(self.ECHO):
            for _ in range(2):
                ours.sendall(b"x" * 999 + b"\n")
                self.assertEqual(ours.recv(10), b"1000\n")
                t.join(1.5)                                 # three times the grace, nothing said
                self.assertTrue(t.is_alive())
            ours.shutdown(socket.SHUT_WR)


@boxed
def test_it_ends_with_the_job_and_lets_go_first(screen):
    kept = screen.tmp / "let-go"
    with Side(screen) as s:
        p = s.client()
        server, helper = say(p, do="hold", file=str(kept), stay=60)          # a helper that stays: ended all the same
        relay = s.side.p.pid
    assert gone(relay, server, helper)
    assert kept.read_text() == "let go"
    bye(p)


@boxed
def test_it_ends_when_the_runner_is_killed(screen):
    """SIGKILL: nobody takes it down, the kernel does (`real_seal.DEATHSIG`)."""
    kept, code = screen.tmp / "let-go", (
        "import json, os, subprocess, sys, time\n"
        f"sys.path[:0] = [{str(Path(box.__file__).resolve().parents[1])!r}, {str(Path(__file__).resolve().parent)!r}]\n"
        f"sys.path += {[x for x in sys.path if x]!r}\n"           # pytest may be the user's own, and HOME is the suite's
        "import test_real_screen as t\n"
        "from ccbridge import jobs\n"
        "class W: pass\n"
        "w = W(); w.job = jobs.Job(t.Path(sys.argv[1])); w.meta = w.job.meta\n"
        "s = t.Side(w); s.__enter__(); p = s.client()\n"
        "print(json.dumps([s.side.p.pid, *t.say(p, do='hold', file=sys.argv[2])]), flush=True)\n"
        "time.sleep(300)\n")
    p = subprocess.Popen([sys.executable, "-c", code, str(screen.dir), str(kept)], stdout=subprocess.PIPE, text=True, start_new_session=True)
    try:
        pids = json.loads(p.stdout.readline())
        assert all(os.path.exists(f"/proc/{x}") for x in pids)
    finally:
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
        p.stdout.close()
    assert gone(*pids)
    assert kept.read_text() == "let go"


@boxed
@pytest.mark.parametrize("holds", [["desktop"], []])
def test_a_job_starts_with_it_by_flag_and_hold_only(screen, holds):
    """`box_job.start`, as the runner calls it: the worker asks through the entry its own command has."""
    screen.meta["holds"] = holds
    (screen.dir / "meta.json").write_text(json.dumps(screen.meta))
    ask = "import json, subprocess, sys\ne = json.loads(sys.argv[3])['mcpServers'].get('labhand-real')\n" \
          "print(e and subprocess.run([e['command'], *e['args']], input='{\"do\": \"who\"}\\n', capture_output=True, text=True).stdout)"
    cmd = [box.PYTHON, "-I", "-c", ask, *worker_sandbox.mcp_args(jobs.Job(screen.dir).meta, cfg())]
    state = {"cfg": cfg()}
    p = box_job.start(jobs.Job(screen.dir), cmd, state, cwd=str(screen.wt), env=dict(os.environ), stdin=subprocess.DEVNULL,
                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    out, err = p.communicate(timeout=60)
    beside = [x for x in state["beside"].parts if isinstance(x, realscreen.Side)]
    state["beside"].stop()
    assert p.returncode == 0, err
    if holds:
        assert json.loads(out)["argv"] == ["--real-only"] and len(beside) == 1
    else:
        assert out == "None\n" and beside == []


def test_every_test_is_blocked():
    """Nothing a test starts connects to the user's session; the variable reaches a server in every way that ccbridge starts one."""
    assert os.environ["LABHAND_REAL_BLOCKED"] == "1"
    assert realscreen.env_of({})["LABHAND_REAL_BLOCKED"] == "1"
    assert desk._entry("p", "--real-only")["env"] == desk._entry("p", "--real")["env"] == {"LABHAND_REAL_BLOCKED": "1"}


if __name__ == "__main__":
    unittest.main()
