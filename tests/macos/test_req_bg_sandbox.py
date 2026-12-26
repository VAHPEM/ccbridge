# -*- coding: utf-8 -*-
"""The sandbox of a REQ background run on a Mac (`ccbridge/macos/sandbox.py`), with the real `sandbox-exec`: what it denies,
and that no run starts without it."""
import os

import pytest

from ccbridge import config, eureka_store as store, orch_reqbg, orchestrator, reqbg_proc
from ccbridge.macos import sandbox
from mac_only import mac_only
from test_req_bg import _CONNECT, _listen, bgenv, start, state, wait_for  # noqa: F401  (bgenv: a fixture)
from test_stopall import env  # noqa: F401  (the fixture)


def _in_sandbox(code, *args, timeout=20):
    import subprocess
    import sys
    return subprocess.run(sandbox.sandboxed([sys.executable, "-c", code] + [str(a) for a in args]),
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)


def _user_home(tmp_path, monkeypatch, *dirs):
    user = tmp_path / "u"                      # a scratch user home (in a temp dir: still denied, it is HOME)
    for d in dirs:
        (user / d).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(user))
    return user


@mac_only("sandbox-exec")
def test_sandbox_denies_store_code_claude_agents_and_launchctl(env, tmp_path, monkeypatch):  # noqa: F811
    # Round 6: an allow-list for writes: only scratch/ (not scratch/orchestrator/), logs/, temp and cache dirs
    user = _user_home(tmp_path, monkeypatch, "beacon-runs", "ccbridge-x", ".claude", "Library/LaunchAgents", "free",
                      "Library/Caches", ".cache")
    h = config.home()
    for d in ("eureka", "scratch/orchestrator", "scratch/eureka", "logs"):
        (h / d).mkdir(parents=True, exist_ok=True)
    (tmp_path / "elsewhere").mkdir()
    targets = {"store": h / "eureka" / "x", "home": h / "x", "orch scratch": h / "scratch" / "orchestrator" / "x",
               "runs": user / "beacon-runs" / "x", "code": user / "ccbridge-x" / "x", "claude": user / ".claude" / "x",
               "agents": user / "Library" / "LaunchAgents" / "x.plist", "free": user / "free" / "x",
               "eureka scratch": h / "scratch" / "eureka" / "x", "logs": h / "logs" / "x",
               "tmp": tmp_path / "elsewhere" / "x", "caches": user / "Library" / "Caches" / "x",
               "cache": user / ".cache" / "x"}
    code = ("import sys, subprocess\nfor p in sys.argv[1:]:\n    try:\n        open(p, 'w').write('x'); print('ok')\n"
            "    except OSError:\n        print('denied')\ntry:\n    subprocess.run(['/bin/launchctl', 'version'], "
            "capture_output=True, timeout=10); print('ran')\nexcept OSError:\n    print('denied')\n")
    got = _in_sandbox(code, *targets.values())
    assert got.returncode == 0, got.stderr
    res = dict(zip(list(targets) + ["launchctl"], got.stdout.split()))
    assert {k for k, v in res.items() if v == "denied"} == {"store", "home", "orch scratch", "runs", "code", "claude",
                                                         "agents", "free", "launchctl"}, res
    assert not (h / reqbg_proc.GATE).exists()                       # confined() / profile() wrote nothing
    assert not reqbg_proc.confined() and not (h / reqbg_proc.GATE).exists()


@mac_only("sandbox-exec")
def test_sandbox_denies_user_startup_code(env, tmp_path, monkeypatch):  # noqa: F811
    # P12: nothing an unconfined process runs at its next start is writable: Python user site, shell rc files, git
    # config, a repo's hooks and sources
    import subprocess
    import sys
    user = _user_home(tmp_path, monkeypatch)
    monkeypatch.delenv("PYTHONUSERBASE", raising=False)      # the suite points it at temp: the real layout here
    site = subprocess.run([sys.executable, "-s", "-c", "import site; print(site.getusersitepackages())"],
                          capture_output=True, text=True, timeout=20).stdout.strip()
    assert site.startswith(str(user)), site
    repo = user / "repo"                        # a repo lives under the home (temp dirs stay writable)
    (repo / ".git" / "hooks").mkdir(parents=True)
    targets = {"usercustomize": os.path.join(site, "usercustomize.py"), "zshrc": user / ".zshrc",
               "zprofile": user / ".zprofile", "gitconfig": user / ".gitconfig",
               "hook": repo / ".git" / "hooks" / "pre-commit", "repo file": repo / "x.py"}
    got = _in_sandbox("import os, sys\nfor p in sys.argv[1:]:\n    try:\n        os.makedirs(os.path.dirname(p), "
                      "exist_ok=True); open(p, 'a').write('x'); print('ok')\n    except OSError:\n        print('denied')\n",
                      *targets.values())
    assert got.returncode == 0, got.stderr
    assert got.stdout.split() == ["denied"] * len(targets), dict(zip(targets, got.stdout.split()))
    assert not os.path.exists(site) and not (user / ".zshrc").exists() and not (repo / "x.py").exists()


@mac_only("sandbox-exec")
def test_sandbox_blocks_launchservices_escape(env, tmp_path):  # noqa: F811
    # P11: no app starts from a run: `open`, a copy of it, osascript, and LaunchServices called directly all fail
    import subprocess
    import sys
    app = tmp_path / f"Esc{os.getpid()}.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    marker = tmp_path / "launched"
    (app / "Contents" / "Info.plist").write_text(
        '<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict><key>CFBundleExecutable</key><string>e'
        f'</string><key>CFBundleIdentifier</key><string>local.ccbridge-test.esc{os.getpid()}</string>'
        '<key>CFBundlePackageType</key><string>APPL</string><key>LSBackgroundOnly</key><true/></dict></plist>')
    exe = app / "Contents" / "MacOS" / "e"
    exe.write_text(f"#!/bin/sh\necho ran > '{marker}'\n")
    exe.chmod(0o755)
    ls = ("import ctypes, ctypes.util, sys\ncf = ctypes.CDLL(ctypes.util.find_library('CoreFoundation'))\n"
          "cs = ctypes.CDLL(ctypes.util.find_library('CoreServices'))\n"
          "f = cf.CFURLCreateFromFileSystemRepresentation\nf.restype = ctypes.c_void_p\n"
          "f.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_bool]\n"
          "a = sys.argv[1].encode()\ncs.LSOpenCFURLRef.argtypes = [ctypes.c_void_p, ctypes.c_void_p]\n"
          "print(cs.LSOpenCFURLRef(f(None, a, len(a), True), None))\n")
    tries = {"open": ["/usr/bin/open", "-g", str(app)],
             "copy of open": ["/bin/sh", "-c", f"cp /usr/bin/open '{tmp_path}/o' && exec '{tmp_path}/o' -g '{app}'"],
             "osascript": ["/usr/bin/osascript", "-l", "JavaScript", "-e", "1"],
             "launchservices": [sys.executable, "-c", ls, str(app)]}
    lsreg = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
    try:
        for what, argv in tries.items():
            p = subprocess.run(sandbox.sandboxed(argv), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               timeout=30)
            if what == "launchservices":                  # the call returns an error status, never 0 (launched)
                assert p.returncode == 0 and p.stdout.strip() not in ("", "0"), (p.stdout, p.stderr)
            else:
                assert p.returncode != 0, (what, p.stdout, p.stderr)
        assert not wait_for(marker.exists, 3.0), "an app started from inside the run's sandbox"
    finally:
        subprocess.run([lsreg, "-u", str(app)], capture_output=True, timeout=30)


@mac_only("sandbox-exec")
def test_sandbox_term_secret_and_ssh_unreadable_eureka_readable(env, tmp_path, monkeypatch):  # noqa: F811
    # P13: the home's term/ folder (login secret, cookies, pane sockets) and ~/.ssh cannot be read from a run (it
    # could log in to the board and type into a pane); the REQ store (no secret) can
    user = _user_home(tmp_path, monkeypatch, ".ssh")
    h = config.home()
    for d in ("term", "eureka"):
        (h / d).mkdir(parents=True, exist_ok=True)
    (h / "term" / "secret").write_text("s3cret")
    (h / "eureka" / "reqs.json").write_text("{}")
    (user / ".ssh" / "id_x").write_text("key")
    code = ("import os, sys\nfor p in sys.argv[1:]:\n    try:\n        open(p).read() if os.path.isfile(p) else "
            "os.listdir(p); print('ok')\n    except OSError:\n        print('denied')\n")
    got = _in_sandbox(code, h / "term" / "secret", h / "term", user / ".ssh" / "id_x", h / "eureka" / "reqs.json")
    assert got.returncode == 0, got.stderr
    assert got.stdout.split() == ["denied", "denied", "denied", "ok"], got.stdout


@mac_only("sandbox-exec")
def test_sandbox_cannot_drive_a_pane_socket(env, tmp_path):  # noqa: F811
    # P14: connect() to a unix socket is network-outbound, not file-read: a run that computes a pane host's socket
    # under term/ gets EPERM and nothing reaches the pane; a plain process still connects (control)
    import subprocess
    import sys
    pane = config.home() / "term" / "abcd"
    pane.mkdir(parents=True)
    got, close = _listen(pane, "s")
    try:
        r = _in_sandbox(_CONNECT, pane, "s")
        assert r.returncode == 0 and r.stdout.split() == ["denied"], (r.stdout, r.stderr)
        assert not wait_for(lambda: got, 1.0), got
        c = subprocess.run([sys.executable, "-c", _CONNECT, str(pane), "s"], capture_output=True, text=True,
                           timeout=20)
        assert c.stdout.split() == ["connected"] and wait_for(lambda: got, 5.0), (c.stdout, c.stderr)
    finally:
        close()


@mac_only("sandbox-exec")
def test_sandbox_any_unix_socket_denied_dns_and_tcp_allowed(env, tmp_path):  # noqa: F811
    # P14: every unix socket (any agent's, MCP's, one the run makes under temp) is refused; DNS's and syslog's stay
    import socket
    import tempfile
    d = tempfile.mkdtemp(dir="/tmp")
    got, close = _listen(d, "agent.sock")
    tcp = socket.socket()
    tcp.bind(("127.0.0.1", 0))
    tcp.listen(1)
    try:
        r = _in_sandbox(_CONNECT, d, "agent.sock", "/var/run/mDNSResponder")
        assert r.returncode == 0 and r.stdout.split() == ["denied", "connected"], (r.stdout, r.stderr)
        assert not got
        r = _in_sandbox("import socket, sys\nsocket.create_connection(('127.0.0.1', int(sys.argv[1])), 5).close()\n"
                        "import syslog\nsyslog.syslog('ccbridge test')\nprint('ok')\n", tcp.getsockname()[1])
        assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr
    finally:
        close()
        tcp.close()
        import shutil
        shutil.rmtree(d, ignore_errors=True)


@mac_only("sandbox-exec")
def test_sandbox_fail_closed_start_and_resume_refused(bgenv, monkeypatch):
    rid = bgenv.req()
    start(bgenv, rid, "pipe", "sleep 30")
    bgenv.factory()
    orch_reqbg.control(rid, "pause", "pipe", why="Ve asked to pause the run")
    for broken in ({"SANDBOX_EXEC": "/nonexistent/sandbox-exec"}, {"profile": lambda home=None: "(version 1)(bogus"}):
        with monkeypatch.context() as m:
            for k, v in broken.items():
                m.setattr(sandbox, k, v)
            n = len(store.read_bg(rid))
            bgenv.eureka()
            with pytest.raises(orchestrator.OrchestratorError, match="sandbox"):
                orch_reqbg.start(rid, "other", ["/bin/sh", "-c", "sleep 30"], cwd=str(bgenv.repo))
            assert len(store.read_bg(rid)) == n                      # nothing recorded, nothing started
            bgenv.factory()
            with pytest.raises(orchestrator.OrchestratorError, match="sandbox"):
                orch_reqbg.control(rid, "resume", "pipe", why="Ve asked to resume the run")
            assert state(rid, "pipe") == "paused"
