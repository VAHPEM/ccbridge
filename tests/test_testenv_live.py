# -*- coding: utf-8 -*-
"""`ccbridge test` against the real Docker, on `python:3.13-alpine`: what the container itself sees. Skipped where Docker or
that image is missing; nothing is pulled. Only containers and images with this feature's label are touched, and removed."""
import contextlib
import json
import os
import secrets
import signal
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import box_hides  # noqa: E402
import disk_dir  # noqa: E402
from testenv_world import ENV, World, end, wait_for, write  # noqa: E402

BASE = "python:3.13-alpine"

# In the product: tells what it can see and do, then ends with 7.
PROBE = r'''
import json, os, socket, subprocess, sys
def tries(f):
    try:
        f()
        return "done"
    except OSError as e:
        return os.strerror(e.errno) if e.errno else type(e).__name__
def put(p):
    with open(p, "w") as fh: fh.write("x")
def loopback():
    s = socket.create_server(("127.0.0.1", 0)); c = socket.create_connection(s.getsockname(), 5); s.accept(); c.close()
def script():
    put("/tmp/x.sh")
    with open("/tmp/x.sh", "w") as fh: fh.write("#!/bin/sh\nexit 0\n")
    os.chmod("/tmp/x.sh", 0o755); subprocess.check_call(["/tmp/x.sh"])
status = dict(l.split(":\t", 1) for l in open("/proc/self/status").read().splitlines() if ":\t" in l)
def cg(n): return open("/sys/fs/cgroup/" + n).read().strip()
print(json.dumps({
    "uid": os.getuid(), "gid": os.getgid(), "groups": os.getgroups(), "caps": status["CapEff"] + status["CapBnd"],
    "no_new_privs": status["NoNewPrivs"], "net": sorted(os.listdir("/sys/class/net")),
    "outside": tries(lambda: socket.create_connection(("192.0.2.1", 80), 5)), "loopback": tries(loopback),
    "write /": tries(lambda: put("/x")), "write /etc": tries(lambda: put("/etc/x")), "write source": tries(lambda: put("/ccb-src/x")),
    "write copy": tries(lambda: put("x")), "write home": tries(lambda: put(os.path.expanduser("~/x"))),
    "script in /tmp": tries(script), "cwd": os.getcwd(), "home": os.environ["HOME"],
    "files": sorted(os.path.relpath(os.path.join(d, f)) for d, _, fs in os.walk(".") for f in fs if ".git/" not in d + "/"),
    "commits": len(open(".git/logs/HEAD").read().splitlines()), "stdin": sys.stdin.read(),
    "docker": [p for p in ("/var/run/docker.sock", "/run/docker.sock") if os.path.exists(p)],
    "env": sorted(k for k, v in os.environ.items() if "sk-secret" in v), "args": sys.argv[1:],
    "memory": cg("memory.max"), "swap": cg("memory.swap.max"), "pids": cg("pids.max"), "cpu": cg("cpu.max"),
    "shm": os.statvfs("/dev/shm").f_blocks * os.statvfs("/dev/shm").f_frsize,
    "tmp": os.statvfs("/tmp").f_blocks * os.statvfs("/tmp").f_frsize}), flush=True)
sys.exit(7)
'''


def docker(*a):
    return subprocess.run(["docker", *a], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True,
                          timeout=60).stdout.split()


def ready():
    try:
        return sys.platform.startswith("linux") and bool(docker("image", "ls", "-q", BASE))
    except (OSError, subprocess.SubprocessError):
        return False


@contextlib.contextmanager
def live_world():
    if not ready():
        pytest.skip(box_hides.why(f"no Docker, or {BASE} is not on this machine"))
    name = f"livetest{secrets.token_hex(4)}"         # not the pid: two suites with a private /tmp may have the same
    with disk_dir.folder() as d:                    # the containers mount the snapshots in it
        world = make_world(d, name)
        try:
            yield world
        finally:
            ids = docker("ps", "-aq", "--filter", f"label=ccbridge.test.repo={name}")
            if ids:
                docker("rm", "-f", *ids)
            tags = docker("image", "ls", "--filter", f"label=ccbridge.test.image={name}", "--format", "{{.Repository}}:{{.Tag}}")
            if tags:
                docker("image", "rm", *tags)


def make_world(folder, name):
    # its own user, entry point and volume: none of them counts
    world = World(folder, name, dict(ENV, command=["python"], default=["probe.py"], inputs=["third_party"], timeout=60),
                  f"FROM {BASE}\nCOPY third_party /opt/third_party\nUSER root\nENTRYPOINT [\"/bin/false\"]\n", fake=False)
    world.name = name
    write(world.repo / "probe.py", PROBE)
    write(world.repo / "slow.py", "import subprocess, sys, time\nsubprocess.Popen(['sleep', '300'], start_new_session=True)\n"
                                  "print('up', flush=True)\ntime.sleep(300)\n")
    world.commit()
    write(world.repo / ".env", "K=sk-secret\n")
    return world


@pytest.fixture
def w():
    with live_world() as world:
        yield world


def test_env_live_world_is_off_tmp(monkeypatch):
    """Runs without Docker. What a container mounts, the snapshot, is made in the world's home."""
    from ccbridge import testenv
    monkeypatch.setattr(sys.modules[__name__], "ready", lambda: True)
    monkeypatch.setattr(sys.modules[__name__], "docker", lambda *a: [])
    tmp, seen = os.path.realpath("/tmp") + "/", []
    for fails in (False, True):
        with contextlib.suppress(KeyError), live_world() as world:
            monkeypatch.setenv("CCBRIDGE_HOME", str(world.home))
            stage = testenv.own_folder("run")[1]
            for p in (str(world.tmp), str(world.repo), stage):
                assert os.path.isdir(p) and not (os.path.realpath(p) + "/").startswith(tmp), p
                assert os.path.realpath(p).startswith(os.path.realpath("/var/tmp") + "/ccb-disk-test-"), p
            seen.append(str(world.tmp))
            if fails:
                raise KeyError
    assert len(set(seen)) == 2 and not any(os.path.lexists(d) for d in seen)


def running(w):
    return docker("ps", "-aq", "--filter", f"label=ccbridge.test.repo={w.name}")


def test_env_live_what_the_container_sees(w):
    p = w.run("probe.py", "a b", "$HOME", ANTHROPIC_API_KEY="sk-secret")
    print(p.out)                                    # evidence: pytest -s
    assert p.returncode == 7, p.out
    got = json.loads([x for x in p.out.splitlines() if x.startswith("{")][0])
    uid, gid = os.getuid() or 65534, os.getgid() or 65534
    assert (got["uid"], got["gid"], got["caps"], got["no_new_privs"]) == (uid, gid, "0" * 32, "1")
    assert got["net"] == ["lo"] and got["outside"] == "Network unreachable" and got["loopback"] == "done"
    assert {got[k] for k in ("write /", "write /etc", "write source")} == {"Read-only file system"}
    assert {got[k] for k in ("write copy", "write home", "script in /tmp")} == {"done"}
    assert (got["cwd"], got["home"], got["commits"], got["stdin"]) == ("/ccb/src", "/ccb/home", 1, "")
    assert "probe.py" in got["files"] and ".env" not in got["files"]
    assert got["docker"] == got["env"] == [] and got["args"] == ["a b", "$HOME"]
    assert (got["memory"], got["swap"], got["pids"], got["cpu"]) == (str(1 << 30), "0", "1024", "200000 100000")
    assert (got["shm"], got["tmp"]) == (256 << 20, 2 << 30)
    assert running(w) == [] and w.snapshots() == []


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGKILL])
def test_env_live_gone_after_a_kill(w, sig):
    """SIGKILL too: nobody is left to remove it, it ends by itself."""
    p = w.start("slow.py")
    try:
        wait_for(lambda: running(w), 60)
        p.send_signal(sig)
        assert p.wait(timeout=60) == (143 if sig == signal.SIGTERM else -9)
        wait_for(lambda: not running(w), 20)
        print(f"after signal {int(sig)}: containers of this run: {running(w)}")
    finally:
        end(p)


def test_env_live_a_build_sees_no_proxies_of_the_docker_client(w):
    """Not through its config, and not through a cached layer of another build that had them."""
    text = f"FROM {BASE}\nRUN echo {w.tmp}; env | grep -i proxy > /seen || true\n"
    write(w.tmp / "dc/config.json", json.dumps({"proxies": {"default": {"httpProxy": "http://user:PROXYPW@127.0.0.1:9"}}}))
    env = dict(os.environ, DOCKER_CONFIG=str(w.tmp / "dc"))
    subprocess.run(["docker", "build", "-t", f"ccb-test-{w.name}:0", "--label", f"ccbridge.test.image={w.name}", "-"], env=env,
                   input=text.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=60)
    write(w.repo / "tests/container/Dockerfile", text)
    write(w.repo / "seen.py", "print('seen:', open('/seen').read().split())\n")
    w.commit()
    p = w.run("seen.py", DOCKER_CONFIG=str(w.tmp / "dc"))
    assert p.returncode == 0 and "seen: []" in p.out.splitlines(), p.out


def test_env_live_the_test_command_has_no_child_of_ours(w):
    """A test that waits until no child is left would hang."""
    write(w.repo / "wait.py", "import os, signal\nsignal.alarm(10)\ntry:\n    os.wait()\nexcept ChildProcessError:\n"
                              "    print('no child')\n")
    p = w.run("wait.py")
    assert p.returncode == 0 and "no child" in p.out.splitlines(), p.out


def test_env_live_a_volume_of_the_image_is_a_tmpfs(w):
    """Docker would make a volume on the host's disk, without a limit; after a timeout it would stay there."""
    write(w.repo / "tests/container/Dockerfile", f"FROM {BASE}\nRUN mkdir /data && echo {w.name} > /data/seed\nVOLUME /data /new\n")
    write(w.repo / "tests/container/env.json", json.dumps(dict(ENV, command=["python"], inputs=[], timeout=6)))
    write(w.repo / "vol.py", "import os, time\nfor d in ('/data', '/new'):\n    open(d + '/x', 'w').close()\n"
                             "    s = os.statvfs(d)\n    print(d, s.f_blocks * s.f_frsize, os.listdir(d), flush=True)\ntime.sleep(300)\n")
    w.commit()
    p = subprocess.Popen(w.argv("vol.py"), env=w.env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    try:
        wait_for(lambda: running(w), 60)
        mounts = docker("inspect", "--format", "{{range .Mounts}}{{.Type}} {{end}}", *running(w))
        out = p.communicate(timeout=60)[0]
    finally:
        end(p)
    print(out, mounts)
    assert p.returncode == 124 and f"/data {2 << 30}" in out and f"/new {2 << 30} ['x']" in out, out
    assert "volume" not in mounts and "bind" in mounts and running(w) == []


def test_env_live_timeout(w):
    write(w.repo / "tests/container/env.json", json.dumps(dict(ENV, command=["python"], inputs=["third_party"], timeout=2)))
    w.commit()
    p = w.run("slow.py")
    assert p.returncode == 124 and "up" in p.out.splitlines() and running(w) == [], p.out


def test_env_live_the_containers_own_clock(w, monkeypatch):
    """Without any ccbridge at its side: `timeout` in the container ends it."""
    from ccbridge import testenv
    stage = w.tmp / "src"
    testenv.snapshot(str(w.repo), str(stage), [])
    monkeypatch.setattr(testenv, "GRACE_S", 0)
    args = testenv.run_args(f"ccb-test-{w.name}", w.name, "1:1", str(stage), BASE, dict(ENV, timeout=2), ["python", "slow.py"])
    p = subprocess.Popen(["docker", *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert p.wait(timeout=40) == 137 and b"up" in p.stdout.read() and running(w) == []
    finally:
        p.stdin.close()
        p.stdout.close()
        end(p)


@pytest.fixture
def job(w, monkeypatch):
    """This process is the runner; what it starts is the job."""
    from ccbridge import testenv_broker, testenv_setup
    for k, v in w.env().items():
        monkeypatch.setenv(k, v)
    setup = testenv_setup.Setup(str(w.repo), testenv_setup.main_commit(str(w.repo)), "on main")
    b = testenv_broker.Broker().start(str(w.repo), str(w.repo), setup, testenv_broker.new_sock(), os.getpid())
    env = dict(os.environ, CCBRIDGE_TEST_SOCK=b.sock)

    def ask(*args):
        return subprocess.Popen([sys.executable, "-m", "ccbridge", "test", "--", *args], env=env, cwd=str(w.repo), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    ask.broker = b
    yield ask
    b.stop()


def test_broker_live_output_and_exit_code(w, job):
    p, sock = job("probe.py", "a b", "$HOME"), job.broker.sock
    try:
        out = p.communicate(timeout=100)[0]
    finally:
        end(p)
    print(out)                                      # evidence: pytest -s
    assert p.returncode == 7, out
    got = json.loads([x for x in out.splitlines() if x.startswith("{")][0])
    assert got["args"] == ["a b", "$HOME"] and got["net"] == ["lo"] and got["docker"] == [] and ".env" not in got["files"]
    job.broker.stop()
    assert running(w) == [] and w.snapshots() == [] and not os.path.exists(os.path.dirname(sock))


@pytest.mark.parametrize("who", ["client", "job"])
def test_broker_live_gone_with_the_client_or_the_job(w, job, who):
    p = job("slow.py")
    try:
        wait_for(lambda: running(w), 60)
        if who == "client":
            p.kill()
        else:
            job.broker.stop()
            assert p.wait(30) == 125
        wait_for(lambda: not running(w), 20)
        print(f"after the end of the {who}: containers of this run: {running(w)}")
    finally:
        end(p)
        p.stdout.close()
