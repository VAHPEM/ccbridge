"""A killed store bench or test cluster leaves no container behind (tests/store_cluster.py, tests/tools/store_bench.py).
A fake `docker` program stands in; one test starts one real container where Docker and the image are."""
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import types
from pathlib import Path

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.join(HERE, "tools"))
import box_hides  # noqa: E402
import disk_dir  # noqa: E402
import store_bench  # noqa: E402
import store_cluster  # noqa: E402

# containers: {name: labels}, in state.json beside it; every call's arguments in `calls`
FAKE = '''#!%s
import json, os, sys, tarfile
here = os.path.dirname(os.path.abspath(__file__))
state, a = os.path.join(here, "state.json"), sys.argv[1:]
with open(os.path.join(here, "calls"), "a") as fh:
    fh.write(json.dumps(a) + "\\n")
have = json.load(open(state)) if os.path.exists(state) else {}
def labels():
    return dict(a[i + 1].split("=", 1) for i, x in enumerate(a) if x == "--label")
if a[0] == "ps":
    want = a[a.index("--filter") + 1].split("=", 1)[1] if "--filter" in a else None
    for name, lab in have.items():
        if want is None or want in [k + "=" + v for k, v in lab.items()]:
            print("\\t".join([name, lab.get("ccbridge.test", ""), lab.get("ccbridge.owner", "")]))
elif a[0] == "run" and "--name" in a:
    have[a[a.index("--name") + 1]] = labels()
elif a[0] == "run":
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as t:
        usr = tarfile.TarInfo("usr")
        usr.type, usr.mode = tarfile.DIRTYPE, 0o755
        t.addfile(usr)
elif a[0] == "rm":
    if os.path.exists(os.path.join(here, "busy")):      # the first `rm` fails, as a busy daemon's does
        os.remove(os.path.join(here, "busy"))
        sys.exit(1)
    have.pop(a[-1], None)
json.dump(have, open(state + ".new", "w"))
os.replace(state + ".new", state)
''' % sys.executable


class Docker:
    def __init__(self, d):
        self.d = d
        (d / "docker").write_text(FAKE)
        (d / "docker").chmod(0o755)

    def have(self, **containers):
        if containers:
            (self.d / "state.json").write_text(json.dumps(containers))
        p = self.d / "state.json"
        return json.loads(p.read_text()) if p.exists() else {}

    def calls(self):
        p = self.d / "calls"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


@pytest.fixture
def docker(tmp_path, monkeypatch):
    d = tmp_path / "fake-docker"
    d.mkdir()
    monkeypatch.setenv("PATH", str(d) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(store_cluster, "GRACE", 0.0, raising=False)
    return Docker(d)


def ours(owner):
    return {"ccbridge.test": "1", "ccbridge.owner": owner}


def of_dead_process():
    f = store_cluster.owner_label().split("|")
    p = subprocess.Popen(["sleep", "60"])
    f[2], f[3] = str(p.pid), str(store_cluster._stat(p.pid)[1])
    p.kill()
    p.wait()
    return "|".join(f)


def until(true, s=20):
    end = time.monotonic() + s
    while not true():
        assert time.monotonic() < end, "not in time"
        time.sleep(0.05)


def test_bench_leftover_only_ours_of_a_gone_owner_are_removed(docker):
    me, dead = store_cluster.owner_label(), of_dead_process()
    f = me.split("|")
    reused = "|".join(f[:3] + [str(int(f[3]) - 1)])             # the pid lives, but as a later process
    elsewhere = "|".join([f[0], "pid:[1]"] + dead.split("|")[2:])
    other_user = "|".join(["999999"] + dead.split("|")[1:])
    docker.have(dead=ours(dead), reused=ours(reused), alive=ours(me), elsewhere=ours(elsewhere), other_user=ours(other_user),
                unreadable=ours("nonsense"), no_owner={"ccbridge.test": "1"}, **{"ccb-bench-x": {}, "foreign": {"ccbridge.owner": dead}})
    assert sorted(store_cluster.sweep_containers()) == ["dead", "reused"]
    assert sorted(docker.have()) == sorted(["alive", "elsewhere", "other_user", "unreadable", "no_owner", "ccb-bench-x", "foreign"])


def test_bench_leftover_no_docker_is_no_error(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert store_cluster.sweep_containers() == []


@pytest.mark.parametrize("restarts", [False, True])
def test_bench_leftover_server_labels_and_removes_old_ones_first(docker, tmp_path, monkeypatch, restarts):
    monkeypatch.setattr(store_bench.Server, "wait", lambda *a, **k: None)
    monkeypatch.setattr(store_bench.Server, "_setup", lambda self: None)
    docker.have(old=ours(of_dead_process()))
    s = store_bench.Server(str(tmp_path / "s"), "docker", restarts=restarts)
    try:
        assert docker.have() == {s.name: ours(store_cluster.owner_label())}
        run = next(c for c in docker.calls() if c[0] == "run")
        assert ("--rm" in run) is not restarts
        assert s.watcher.poll() is None
    finally:
        s.remove()
    assert docker.have() == {} and s.watcher.returncode is not None


def test_bench_leftover_failed_remove_keeps_the_watcher(docker, tmp_path, monkeypatch):
    monkeypatch.setattr(store_bench.Server, "wait", lambda *a, **k: None)
    monkeypatch.setattr(store_bench.Server, "_setup", lambda self: None)
    s = store_bench.Server(str(tmp_path / "s"), "docker")
    try:
        (docker.d / "busy").touch()
        s.remove()
        assert list(docker.have()) == [s.name] and s.watcher.poll() is None
        s.remove()                                              # the daemon answers again
        assert docker.have() == {} and s.watcher.returncode is not None
    finally:
        s.watcher.kill()
        s.watcher.wait()


def test_bench_leftover_bench_start_removes_old_ones(docker, tmp_path, monkeypatch):
    monkeypatch.setattr(store_bench, "psycopg2", types.SimpleNamespace(__version__="0 x"))
    monkeypatch.setattr(store_bench, "local_bin", lambda: "/nowhere")
    monkeypatch.setattr(store_bench, "one", lambda *a: {"fails": []})
    docker.have(old=ours(of_dead_process()), alive=ours(store_cluster.owner_label()))
    assert store_bench.main(["--server", "local", "--quick", "--part", "load", "--dir", str(tmp_path)]) == 0
    assert list(docker.have()) == ["alive"]


def test_bench_leftover_new_cluster_removes_old_ones(docker, monkeypatch):
    class Stop(Exception):
        pass

    def stop():
        raise Stop
    docker.have(old=ours(of_dead_process()))
    monkeypatch.setattr(store_cluster, "sweep", lambda: None)
    monkeypatch.setattr(store_cluster, "client", stop)
    own = (os.getpid(), 1)                              # a folder of no run: this test makes it new, and removes it
    d = f"{store_cluster.BASE}/ccb-pg-{os.getuid()}-{own[0]}-{own[1]}"
    try:
        with pytest.raises(Stop):
            store_cluster.server(own)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    assert docker.have() == {}


def test_bench_leftover_cluster_programs_container_is_labelled(docker, tmp_path, monkeypatch):
    monkeypatch.setattr(store_cluster, "CACHE", str(tmp_path / "cache"))
    store_cluster.programs()
    run = next(c for c in docker.calls() if c[0] == "run")
    assert "--rm" in run and "ccbridge.test=1" in run and "ccbridge.owner=" + store_cluster.owner_label() in run


# a bench that makes one server and then hangs, so that the test can kill it
OWNER = '''import sys, time
sys.path[:0] = sys.argv[1:3]
import store_bench, store_cluster
store_cluster.GRACE = 0.0
store_bench.Server.wait = lambda *a, **k: None
store_bench.Server._setup = lambda self: None
s = store_bench.Server(sys.argv[3], "docker", restarts=sys.argv[4] == "1")
print(s.name, flush=True)
time.sleep(120)
'''


def killed_owner(tmp_path, restarts, look):
    """A server's owner, killed with SIGKILL once `look(name)` is true. -> the container's name."""
    p = subprocess.Popen([sys.executable, "-c", OWNER, os.path.join(HERE, "tools"), HERE, str(tmp_path / "s"), restarts],
                         stdout=subprocess.PIPE, text=True)
    try:
        name = p.stdout.readline().strip()
        assert name.startswith("ccb-bench-")
        look(name)
    finally:
        p.kill()
        p.wait()
        p.stdout.close()
    return name


def test_bench_leftover_container_ends_when_its_owner_is_killed(docker, tmp_path):
    def there(name):
        assert list(docker.have()) == [name]
    killed_owner(tmp_path, "0", there)
    until(lambda: docker.have() == {})


@pytest.mark.skipif(not store_bench.docker_ok(), reason=box_hides.why("needs Docker with the store's image"))
def test_bench_leftover_real_container_ends_when_its_owner_is_killed():
    def names(name):
        r = subprocess.run(["docker", "ps", "-a", "--filter", f"name=^/{name}$", "--format", "{{.Names}}"], capture_output=True,
                           text=True, check=True, timeout=30)
        return r.stdout.split()
    started = []

    def up(name):
        started.append(name)
        until(lambda: names(name) == [name])
    with disk_dir.folder() as d:                                # the container mounts it
        try:
            name = killed_owner(Path(d), "1", up)               # without --rm: only the watcher removes it
            until(lambda: not names(name), 60)
        finally:
            for name in started:
                subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True, timeout=60)
