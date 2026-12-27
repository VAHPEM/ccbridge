# -*- coding: utf-8 -*-
"""A REQ background run on Linux (`reqbg_bwrap`): real bubblewrap runs, skipped with the reason where it cannot run.
`test_bwrap_limits_*`: what a run writes and reads. `test_bwrap_escape_*`: each tries one way out from inside.
`test_bwrap_lifecycle_*`: start, stop, pause, the end record, the refusal without a sandbox, `doctor`. Secrets are made up,
in a scratch home; a program asked on the machine's real sockets is only asked to list something."""
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import time

import pytest

from ccbridge import (cli_admin, config, eureka_store as store, orch_reqbg, orchestrator, reqbg_bwrap, reqbg_proc,
                      stopall_bg)
from run_sandbox import linux_sandbox
from test_req_bg import _CONNECT, _listen, alive, bgenv, start, state, wait_for  # noqa: F401  (bgenv: a fixture)
from test_stopall import env  # noqa: F401  (the fixture)

pytestmark = linux_sandbox
UID = os.getuid()
RUN = f"/run/user/{UID}"
_WRITE = ("import os, sys\nfor p in sys.argv[1:]:\n    try:\n        os.makedirs(os.path.dirname(p), exist_ok=True)\n"
          "        open(p, 'a').write('x'); print('ok')\n    except OSError:\n        print('denied')\n")
_READ = ("import os, sys\nfor p in sys.argv[1:]:\n    try:\n        os.listdir(p) if os.path.isdir(p) else open(p).read()\n"
         "        print('ok')\n    except PermissionError:\n        print('denied')\n    except OSError:\n"
         "        print('absent')\n")


def inside(argv, timeout=60, cwd=None, create=True):
    """(exit code, stdout, stderr) of a real run in this home's sandbox."""
    p = reqbg_bwrap.popen([str(a) for a in argv], cwd=cwd or "/", create=create, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out, err = p.communicate(timeout=timeout)
    return p.returncode, out, err


def py(code, *args, **kw):
    rc, out, err = inside([sys.executable, "-c", code, *args], **kw)
    assert rc == 0, (rc, out, err)
    return out.split()


@pytest.fixture
def user(env, tmp_path, monkeypatch):  # noqa: F811
    """A scratch user home beside the scratch ccbridge home, both in a temp folder: still closed."""
    u = tmp_path / "u"
    u.mkdir()
    monkeypatch.setenv("HOME", str(u))
    return u


# --- the limits ------------------------------------------------------------------------------------------------------
def test_bwrap_limits_writes_only_the_allowed_folders(user, tmp_path):
    h, repo = config.home(), user / "repo"
    (h / "scratch" / "orchestrator").mkdir(parents=True)
    (repo / ".git" / "hooks").mkdir(parents=True)
    ok = {"scratch": h / "scratch" / "eureka" / "x", "logs": h / "logs" / "x", "tmp": tmp_path / "elsewhere" / "x",
          "var tmp": f"/var/tmp/ccb-bwrap-{os.getpid()}/x", "cache": user / ".cache" / "x"}
    no = {"home": h / "x", "store": h / "eureka" / "x", "tasks": h / "tasks" / "x", "term": h / "term" / "x",
          "gate": h / reqbg_proc.GATE, "orchestrator": h / "scratch" / "orchestrator" / "x", "repo": repo / "x.py",
          "hook": repo / ".git" / "hooks" / "pre-commit", "bashrc": user / ".bashrc", "profile": user / ".profile",
          "gitconfig": user / ".gitconfig", "claude": user / ".claude" / "x", "ssh": user / ".ssh" / "authorized_keys",
          "autostart": user / ".config" / "autostart" / "x.desktop", "cron": "/var/spool/cron/crontabs/x",
          "user unit": user / ".config" / "systemd" / "user" / "x.service", "etc": "/etc/x", "run": "/run/x",
          "marker": reqbg_bwrap.MARK + "/x", "user site": user / ".local" / "lib" / "python3" / "x.py",
          "code": os.path.join(reqbg_proc.PKG_PARENT, "ccbridge", "x-from-a-run.py")}
    try:
        got = py(_WRITE, *ok.values(), *no.values())
    finally:
        shutil.rmtree(f"/var/tmp/ccb-bwrap-{os.getpid()}", ignore_errors=True)
    assert dict(zip([*ok, *no], got)) == {**dict.fromkeys(ok, "ok"), **dict.fromkeys(no, "denied")}
    assert (h / "scratch" / "eureka" / "x").read_text() == "x" and (user / ".cache" / "x").exists()
    assert not (user / ".bashrc").exists() and not (repo / "x.py").exists()


def test_bwrap_limits_the_users_default_home_is_read_only_too(user):
    other = user / ".ccbridge"                              # not this run's home: CCBRIDGE_HOME names another
    for d in ("scratch", "logs", "term"):
        (other / d).mkdir(parents=True)
    (other / "term" / "made-up").write_text("made-up")
    (other / reqbg_proc.GATE).write_text("")
    assert py(_WRITE, other / "scratch" / "x", other / "logs" / "x", other / "x") == ["denied"] * 3
    assert py(_READ, other / "term" / "made-up", other / "term", other / reqbg_proc.GATE) == ["denied"] * 3


def test_bwrap_limits_secrets_unreadable_store_readable(user):
    h = config.home()
    for d in (h / "term", h / "eureka", user / ".ssh"):
        d.mkdir(parents=True, exist_ok=True)
    (h / "term" / "made-up").write_text("made-up")
    (user / ".ssh" / "id_x").write_text("made-up")
    (h / "eureka" / "reqs.json").write_text("{}")
    reqbg_proc.make_gate()
    assert py(_READ, h / "term", h / "term" / "made-up", user / ".ssh", user / ".ssh" / "id_x", h / reqbg_proc.GATE,
              h / "eureka" / "reqs.json") == ["denied"] * 5 + ["ok"]
    chmod = ("import os, sys\nfor p in sys.argv[1:]:\n    try:\n        os.chmod(p, 0o700); print('ok')\n"
             "    except OSError:\n        print('denied')\n")
    assert py(chmod, h / "term", user / ".ssh", h / reqbg_proc.GATE) == ["denied"] * 3


def test_bwrap_limits_a_secret_made_later_is_covered(user):
    """Neither term/ nor ~/.ssh is there at the start: made empty first, so what lands in them later stays unseen."""
    h, go = config.home(), user.parent / "go"
    code = ("import os, sys, time\nprint('up', flush=True)\nwhile not os.path.exists(sys.argv[1]):\n    time.sleep(0.05)\n"
            + _READ.replace("sys.argv[1:]", "sys.argv[2:]"))
    p = reqbg_bwrap.popen([sys.executable, "-c", code, str(go), str(h / "term"), str(user / ".ssh")], cwd="/",
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline() == "up\n"
    (h / "term" / "made-up").write_text("made-up")
    (user / ".ssh" / "id_x").write_text("made-up")
    go.touch()
    assert p.communicate(timeout=30)[0].split() == ["denied"] * 2


def test_bwrap_limits_a_trial_changes_nothing(user):
    before = sorted(str(p) for p in user.parent.rglob("*"))
    assert reqbg_bwrap.probe() is None
    assert sorted(str(p) for p in user.parent.rglob("*")) == before


def test_bwrap_limits_a_trial_beside_another_runs_start(user, monkeypatch):
    """Another run's wrapper makes term/, the gate and ~/.ssh after the trial's command was built: the trial cannot cover
    them and says nothing about them; the run it stands for makes and covers them itself."""
    real, made = reqbg_bwrap.argv, [config.home() / "term", user / ".ssh"]

    def argv(*a, **kw):
        out = real(*a, **kw)
        for d in made:
            d.mkdir(parents=True)
        reqbg_proc.make_gate()
        return out
    monkeypatch.setattr(reqbg_bwrap, "argv", argv)
    assert reqbg_bwrap.probe() is None
    monkeypatch.setattr(reqbg_bwrap, "argv", real)
    assert py(_READ, *made, reqbg_proc.gate_file()) == ["denied"] * 3


@pytest.mark.parametrize("what", ["term", "gate", "ssh"])
def test_bwrap_limits_a_trial_reports_a_secret_left_open(user, monkeypatch, what):
    """What was there before the trial's command was built and is not covered by it is named: no start."""
    p = {"term": config.home() / "term", "gate": reqbg_proc.gate_file(), "ssh": user / ".ssh"}[what]
    reqbg_proc.make_gate() if what == "gate" else p.mkdir(parents=True)
    assert reqbg_bwrap.probe() is None
    real = reqbg_bwrap.argv

    def argv(*a, **kw):                                     # the same command without the cover over `p`
        out = real(*a, **kw)
        i = max(n for n, x in enumerate(out[:out.index("--")]) if x == str(p) and out[n - 1] in ("--tmpfs", "/dev/null"))
        cut = slice(i - 3, i + 3) if out[i - 1] == "--tmpfs" else slice(i - 2, i + 1)
        del out[cut]
        return out
    monkeypatch.setattr(reqbg_bwrap, "argv", argv)
    assert reqbg_bwrap.probe() == f"the run's sandbox does not hold here: {p} is readable"
    with pytest.raises(RuntimeError, match="is readable"):
        reqbg_proc.preflight()


def test_bwrap_limits_symlinks_do_not_widen_them(user, tmp_path):
    real = tmp_path / "real-ssh"                            # ~/.ssh kept elsewhere: covered there as well
    real.mkdir()
    (real / "id_x").write_text("made-up")
    (user / ".ssh").symlink_to(real)
    config.home().joinpath("scratch").mkdir(parents=True)
    (config.home() / "scratch" / "out").symlink_to(user)     # a link a run left in its own folder
    assert py(_READ, user / ".ssh", real) == ["denied"] * 2
    assert py(_WRITE, config.home() / "scratch" / "out" / ".bashrc") == ["denied"]


def test_bwrap_limits_a_planted_cache_link_opens_nothing(user, tmp_path, monkeypatch):
    planted = config.home() / "scratch" / "u"               # by an earlier run; then a start with HOME naming it
    planted.mkdir(parents=True)
    (planted / ".cache").symlink_to(reqbg_proc.PKG_PARENT)
    monkeypatch.setenv("HOME", str(planted))
    assert py(_WRITE, os.path.join(reqbg_proc.PKG_PARENT, "x-from-a-run"), planted / ".cache" / "x-from-a-run") == \
        ["denied"] * 2


def test_bwrap_limits_tmpdir_and_home_of_the_caller_add_nothing(user, monkeypatch):
    import pwd
    elsewhere = os.path.join(reqbg_proc.PKG_PARENT, "docs")  # not a temp folder, whatever TMPDIR says
    monkeypatch.setenv("TMPDIR", elsewhere)
    assert py(_WRITE, os.path.join(elsewhere, "x-from-a-run")) == ["denied"]
    assert py("import os; print(os.environ.get('TMPDIR'))") == ["None"]
    mine = os.path.join(pwd.getpwuid(UID).pw_dir, f"ccb-bwrap-{os.getpid()}")
    assert py(_WRITE, mine) == ["denied"] and not os.path.exists(mine)      # HOME says another folder


def test_bwrap_limits_network_and_names_stay(user):
    s = socket.create_server(("127.0.0.1", 0))
    try:
        code = ("import socket, sys\nsocket.create_connection(('127.0.0.1', int(sys.argv[1])), 5).close()\n"
                "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).close(); socket.socketpair()[0].close()\n"
                "print(socket.getaddrinfo('localhost', 1)[0][4][1], bool(open('/etc/resolv.conf').read()))")
        assert py(code, s.getsockname()[1]) == ["1", "True"]
    finally:
        s.close()


# --- the ways out ----------------------------------------------------------------------------------------------------
def refused(argv, *says, **envs):
    """`argv` fails inside a run, for want of a connection or a right."""
    if not shutil.which(argv[0]):
        pytest.skip(f"no {argv[0]} here")
    rc, out, err = inside(["/usr/bin/env", *[f"{k}={v}" for k, v in envs.items()], *argv])
    assert rc != 0 or "can't connect" in err, (argv, rc, out, err)
    assert any(s in out + err for s in says or ("not permitted", "ermission denied")), (argv, rc, out, err)


def test_bwrap_escape_session_bus_and_systemd_user_manager(user):
    bus = {"XDG_RUNTIME_DIR": RUN, "DBUS_SESSION_BUS_ADDRESS": f"unix:path={RUN}/bus"}
    # by path: PATH has the suite's refusing shims first, which would prove nothing about the sandbox (harmless commands)
    refused(["/usr/bin/systemd-run", "--user", "true"], **bus)
    refused(["/usr/bin/busctl", "--user", "list"], **bus)
    refused(["/usr/bin/systemctl", "--user", "list-units"], **bus)


def test_bwrap_escape_system_bus(user):
    refused(["/usr/bin/busctl", "--system", "list"])


def test_bwrap_escape_docker(user):
    refused(["docker", "-H", "unix:///var/run/docker.sock", "ps"])


def test_bwrap_escape_libvirt(user):
    refused(["virsh", "-c", "qemu:///system", "list"])


def test_bwrap_escape_ssh_and_gpg_agents(user):
    for sock in ("openssh_agent", "gcr/ssh", "keyring/ssh", "gnupg/S.gpg-agent.ssh"):
        refused(["ssh-add", "-l"], SSH_AUTH_SOCK=f"{RUN}/{sock}")
    refused(["gpg-connect-agent", "--no-autostart", "getinfo version", "/bye"], "can't connect")


def test_bwrap_escape_run_is_not_the_machines(user):
    """The second lock beside the socket filter: what listens in /run is not even there."""
    names = ["/run/docker.sock", "/var/run/docker.sock", "/run/libvirt", "/run/dbus", "/run/user", "/run/systemd/private",
             "/run/containerd", "/run/snapd.socket"]
    assert py("import os, sys; print(*[os.path.lexists(p) for p in sys.argv[1:]])", *names) == ["False"] * len(names)


def test_bwrap_escape_displays(user):
    code = ("import socket, sys\nfor a in sys.argv[1:]:\n    try:\n        socket.socket(socket.AF_UNIX).connect("
            "a.replace('@', chr(0))); print('connected')\n    except PermissionError:\n        print('denied')\n")
    assert py(code, "/tmp/.X11-unix/X0", "@/tmp/.X11-unix/X0", RUN + "/wayland-0") == ["denied"] * 3
    refused(["xdpyinfo"], "unable to open display", DISPLAY=":0")


def test_bwrap_escape_tmux(user, tmp_path):
    if not shutil.which("tmux"):
        pytest.skip("no tmux here")
    sock, typed = str(tmp_path / "t.sock"), tmp_path / "typed"
    if subprocess.run(["tmux", "-S", sock, "-f", "/dev/null", "new-session", "-d", "/bin/sh"]).returncode:
        pytest.skip("tmux does not start here")
    try:
        keys = ["tmux", "-S", sock, "send-keys", f"touch {typed}", "Enter"]
        refused(keys)
        assert not wait_for(typed.exists, 1.0)
        subprocess.run(keys, check=True)                    # the control: outside a run it types
        assert wait_for(typed.exists, 5.0)
    finally:
        subprocess.run(["tmux", "-S", sock, "kill-server"])


def test_bwrap_escape_cron_at_and_setuid_programs(user):
    assert py("print(open('/proc/self/status').read().split('NoNewPrivs:')[1].split()[0])") == ["1"]
    if shutil.which("at"):
        refused(["atq"], "ermission", "not permitted", "annot")
    if shutil.which("sudo"):
        refused(["sudo", "-n", "true"], "no new privileges")
    refused(["crontab", "-l"])                              # its setgid right is gone: the user's own table is closed


def test_bwrap_escape_any_unix_socket(user, tmp_path):
    """Wherever it lies (a temp folder, ~/.cache) or has only a name: seccomp, not the hidden /run, refuses it."""
    (user / ".cache").mkdir()
    pane = config.home() / "term" / "abcd"
    pane.mkdir(parents=True)
    for d in (tmp_path, user / ".cache", pane):
        got, close = _listen(d, "s")
        try:
            rc, out, err = inside([sys.executable, "-c", _CONNECT, d, "s"])
            assert rc != 0 and out == ""                     # a pane's: not even its folder; else: not even a socket
            assert ("Permission denied" if d == pane else "Operation not permitted") in err
            assert not wait_for(lambda: got, 0.5)
            out = subprocess.run([sys.executable, "-c", _CONNECT, str(d), "s"], capture_output=True, text=True).stdout
            assert out.split() == ["connected"]              # the control
        finally:
            close()
    name = f"\0ccb-bwrap-{os.getpid()}"
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    s.bind(name)
    s.settimeout(0.5)
    code = ("import socket, sys\nn = chr(0) + sys.argv[1]\nfor make in (lambda: socket.socket(socket.AF_UNIX, "
            "socket.SOCK_DGRAM), lambda: socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)[0]):\n    try:\n"
            "        make().sendto(b'x', n); print('sent')\n    except PermissionError:\n        print('denied')\n")
    try:
        assert py(code, name[1:]) == ["denied"] * 2          # a datagram pair could be pointed at another socket
        with pytest.raises(OSError):
            s.recv(8)
        assert subprocess.run([sys.executable, "-c", code, name[1:]], capture_output=True,
                              text=True).stdout.split() == ["sent"] * 2          # the control
    finally:
        s.close()


def test_bwrap_escape_calls_around_the_filter(user):
    """io_uring opens sockets seccomp does not see; x32 has the same calls by other numbers; vsock reaches VMs."""
    code = ("import ctypes, socket, sys\nl = ctypes.CDLL(None, use_errno=True)\nb = ctypes.create_string_buffer(256)\n"
            "print(l.syscall(425, 4, b), ctypes.get_errno())\n"
            "for f in (40, 38, 17, 31):\n    print(l.socket(f, 3, 0), ctypes.get_errno())\n")
    assert py(code) == ["-1", "1"] * 5
    if platform.machine() == "x86_64":
        rc, out, _err = inside([sys.executable, "-c", "import ctypes\nl = ctypes.CDLL(None)\n"
                                                      "print(l.syscall(0x40000000 + 41, 1, 1, 0))"])
        assert rc == 128 + signal.SIGSYS and out == ""


def test_bwrap_escape_other_processes_and_namespaces(user):
    code = ("import ctypes, os, sys\npid = int(sys.argv[1])\nprint(os.path.exists(f'/proc/{pid}/environ'))\n"
            "try:\n    os.kill(pid, 0); print('seen')\nexcept ProcessLookupError:\n    print('unseen')\n"
            "l = ctypes.CDLL(None, use_errno=True)\nprint(l.unshare(0x10000000))\n"
            "print(l.umount2(sys.argv[2].encode(), 2))\n")
    assert os.getpid() > 50                                 # a pid no run has: its pid namespace is new and small
    assert py(code, os.getpid(), "/run") == ["False", "unseen", "-1", "-1"]


def test_bwrap_escape_the_boards_login_secret(user):
    """The board's port answers (as on macOS), its secret does not: not in term/, nor in a process's environment."""
    h = config.home()
    (h / "term").mkdir(parents=True)
    (h / "term" / "made-up").write_text("made-up-secret")
    holder = subprocess.Popen(["/bin/sleep", "30"], env={"S": "made-up-secret"})
    try:
        _rc, out, _err = inside(["/bin/sh", "-c", f"cat {h}/term/* /proc/[0-9]*/environ; grep -r made-up- {h}"])
        assert "made-up-secret" not in out
    finally:
        holder.kill()
        holder.wait()


# --- start, stop, the end ---------------------------------------------------------------------------------------------
def tree(rec):
    return stopall_bg._tree(reqbg_proc.table(), rec["pid"])


def left(pids):
    t = reqbg_proc.table()
    return [p for p, s in pids if p in t and t[p][2] == s]


@pytest.mark.parametrize("what,after", [("pause", "paused"), ("stop", "stopped")])
def test_bwrap_lifecycle_pause_and_stop_reach_every_process(bgenv, what, after):  # noqa: F811
    """The record's pid is the wrapper, outside bwrap; below it bwrap, its pid 1, and the run, one part of which left the
    session and ignores SIGTERM."""
    rid = bgenv.req()
    rec = start(bgenv, rid, "pipe", "setsid sh -c 'trap \"\" TERM; while :; do sleep 1; done' & sleep 60 & wait")
    assert wait_for(lambda: len(tree(rec)) >= 7), tree(rec)
    t, pids = reqbg_proc.table(), tree(rec)
    assert "ccbridge.reqbg_proc" in t[rec["pid"]][3] and any("bwrap" in t[p][3] for p, _s in pids if p in t)
    bgenv.factory()
    assert orch_reqbg.control(rid, what, "pipe", why="needs the machine now") == [("pipe", after)]
    assert wait_for(lambda: not left(pids), 5.0), left(pids)
    assert state(rid, "pipe") == after


def bwraps_of(sid):
    return [p for p in reqbg_proc._members(sid) or [] if "bwrap" in reqbg_proc.table().get(p, ("",) * 4)[3]]


def test_bwrap_lifecycle_a_stop_right_after_the_start_leaves_nothing(bgenv, monkeypatch):  # noqa: F811
    """bwrap may fork its pid 1, which ignores SIGTERM, after the stop listed the tree (seen in the pause tests under
    load): here the stop sees the wrapper alone, and the run ignores SIGTERM too."""
    rid = bgenv.req()
    rec = start(bgenv, rid, "pipe", "trap '' TERM; while :; do sleep 1; done")
    assert wait_for(lambda: len(tree(rec)) >= 5)
    with monkeypatch.context() as m:
        m.setattr(stopall_bg, "_tree", lambda t, top: [[top, t[top][2]]])
        bgenv.factory()
        assert orch_reqbg.control(rid, "stop", "pipe", why="needs the machine now") == [("pipe", "stopped")]
    assert bwraps_of(rec["pid"]) == []


def test_bwrap_lifecycle_a_stop_finds_what_a_killed_wrapper_left(bgenv):  # noqa: F811
    rid = bgenv.req()
    rec = start(bgenv, rid, "pipe", "echo up; sleep 48")
    # the run itself, not only bwrap's processes: a wrapper killed before it lets the run begin leaves nothing
    assert wait_for(lambda: open(rec["out"]).read() == "up\n", 60)
    os.kill(rec["pid"], signal.SIGKILL)                     # only the wrapper (out of memory, a kill by hand)
    assert wait_for(lambda: not alive(rec["pid"], rec["start"])) and bwraps_of(rec["pid"])
    bgenv.factory()
    assert orch_reqbg.control(rid, "stop", "pipe", why="needs the machine now") == [("pipe", "stopped")]
    assert bwraps_of(rec["pid"]) == []


@pytest.mark.parametrize("script,code", [("exit 0", 0), ("exit 7", 7), ("kill -TERM $$", 128 + signal.SIGTERM)])
def test_bwrap_lifecycle_the_end_is_recorded(bgenv, script, code):  # noqa: F811
    rid = bgenv.req()
    start(bgenv, rid, "pipe", script)
    assert wait_for(lambda: state(rid, "pipe") == "ended", 60)
    rec = store.read_bg(rid)["pipe"]
    assert rec["exit"] == code and rec["ended_at"]
    assert wait_for(lambda: not alive(rec["pid"], rec["start"]))


def test_bwrap_lifecycle_what_a_run_leaves_behind_keeps_the_wrapper(bgenv):  # noqa: F811
    """`setsid cmd &` outlives the run's end, as on macOS, and the wrapper stays above it until it is gone."""
    rid, go = bgenv.req(), bgenv.repo.parent / "go"
    rec = start(bgenv, rid, "pipe", f"setsid sh -c 'until [ -e {go} ]; do sleep 0.1; done; echo late' & exit 3")
    assert wait_for(lambda: state(rid, "pipe") == "ended", 60) and store.read_bg(rid)["pipe"]["exit"] == 3
    time.sleep(reqbg_proc.LINGER_S + 0.5)
    assert alive(rec["pid"], rec["start"])
    go.touch()
    assert wait_for(lambda: not alive(rec["pid"], rec["start"]))
    assert "late" in open(rec["out"]).read()


def test_bwrap_lifecycle_inside_a_run_ccbridge_knows_it(bgenv):  # noqa: F811
    code = (f"import sys; sys.path.insert(0, {reqbg_proc.PKG_PARENT!r})\nfrom ccbridge import reqbg_proc\n"
            "print(reqbg_proc.confined())")
    assert py(code) == ["True"] and not reqbg_proc.confined()
    assert inside(["/usr/bin/env", "-i", sys.executable, "-c", code])[1].split() == ["True"]     # whatever its environment


def no_userns(tmp_path):
    """A bwrap that is refused user namespaces for real: run inside one that forbids more of them."""
    f = tmp_path / "bwrap-refused"
    f.write_text(f'#!/bin/sh\nexec {reqbg_bwrap.BWRAP} --unshare-user --disable-userns --dev-bind / / '
                 f'{reqbg_bwrap.BWRAP} "$@"\n')
    f.chmod(0o755)
    return str(f)


@pytest.mark.parametrize("kind", ["none", "refused", "leaky"])
def test_bwrap_lifecycle_no_sandbox_no_run(bgenv, tmp_path, monkeypatch, kind):  # noqa: F811
    rid = bgenv.req()
    start(bgenv, rid, "pipe", "sleep 30")
    bgenv.factory()
    orch_reqbg.control(rid, "pause", "pipe", why="Ve asked to pause the run")
    ran = tmp_path / "ran"
    if kind == "none":
        path, says = str(tmp_path / "none"), "sudo apt install bubblewrap"
    elif kind == "refused":
        path, says = no_userns(tmp_path), "user namespaces may be refused"
    else:                                                   # runs the command, but confines nothing
        path, says = str(tmp_path / "leaky"), "unix sockets are open"
        with open(path, "w") as f:
            f.write('#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done\nshift\nexec "$@"\n')
        os.chmod(path, 0o755)
    monkeypatch.setattr(reqbg_bwrap, "BWRAP", path)
    with pytest.raises(orchestrator.OrchestratorError, match=says):
        start(bgenv, rid, "other", f"touch {ran}")
    assert "other" not in store.read_bg(rid)
    bgenv.factory()
    with pytest.raises(orchestrator.OrchestratorError, match=says):
        orch_reqbg.control(rid, "resume", "pipe", why="Ve asked to resume the run")
    assert state(rid, "pipe") == "paused" and not ran.exists()
    level, detail = reqbg_bwrap.doctor_row()
    assert level == "WARN" and "start is refused" in detail and says in detail


def test_bwrap_lifecycle_the_wrapper_never_runs_it_unconfined(bgenv, tmp_path):  # noqa: F811
    """bwrap gone between the check and the start: exit 127 in the record, nothing ran."""
    ran = tmp_path / "ran"
    code = (f"import sys; sys.path.insert(0, {reqbg_proc.PKG_PARENT!r})\nfrom ccbridge import reqbg_bwrap, reqbg_proc\n"
            "reqbg_bwrap.BWRAP = '/nonexistent/bwrap'\nreqbg_proc._linger = lambda: None\n"
            "reqbg_proc._ended = lambda rid, name, token, code, began: print('ended', code)\n"
            "reqbg_proc.main(sys.argv[1:])")
    p = subprocess.run([sys.executable, "-c", code, "REQ-1", "pipe", "tok", "/", "--", "/bin/sh", "-c", f"touch {ran}"],
                       capture_output=True, text=True, timeout=60)
    assert p.stdout.split() == ["ended", "127"] and "could not start" in p.stderr and not ran.exists()


def test_bwrap_lifecycle_doctor_tries_a_real_run(env, monkeypatch):  # noqa: F811
    rows = {}
    cli_admin.linux_rows(lambda level, what, detail="": rows.update({what: (level, detail)}))
    assert rows["REQ background runs"][0] == "OK" and reqbg_bwrap.BWRAP in rows["REQ background runs"][1]
    monkeypatch.setattr(reqbg_bwrap, "probe", lambda home=None: 1 / 0)
    cli_admin.linux_rows(lambda level, what, detail="": rows.update({what: (level, detail)}))
    assert rows["REQ background runs"][0] == "WARN" and "could not tell" in rows["REQ background runs"][1]
