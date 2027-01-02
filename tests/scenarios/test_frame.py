# -*- coding: utf-8 -*-
"""The frame itself: what a scenario starts from is closed off, and nothing of it stays."""
import json
import os
import pwd
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cell  # noqa: E402
import marks  # noqa: E402
import world  # noqa: E402

ENV = {"PATH": "/usr/bin:/bin", "HOME": "/mnt/w", "LANG": "C.UTF-8"}


def marked(mark):
    """The processes of this machine that have `mark` among their words."""
    found = []
    for p in Path("/proc").iterdir():
        try:
            if p.name.isdigit() and int(p.name) != os.getpid() and mark.encode() in (p / "cmdline").read_bytes():
                found.append(int(p.name))
        except OSError:
            pass
    return found


def until(look, limit, what):
    end = time.monotonic() + limit
    while not look():
        assert time.monotonic() < end, f"not within {limit} s: {what}"
        time.sleep(0.02)


@pytest.fixture
def room():
    c = cell.Cell()
    yield c
    c.close()


def test_a_cell_has_no_network_no_real_home_and_no_service_manager(room):
    home = pwd.getpwuid(os.getuid()).pw_dir
    look = "import os, sys; print(sorted(os.listdir('/sys/class/net')) and [l.split(':')[0].strip() for l in open('/proc/net/dev')][2:], " \
           "os.path.exists(sys.argv[1] + '/.ccbridge/config.json'), os.path.exists(sys.argv[1] + '/.claude'), os.listdir('/run'))"
    a = room.get("run", argv=[cell.PYTHON, "-c", look, home], env=ENV, cwd="/mnt/w", limit=30)
    assert (a["code"], a["out"].strip()) == (0, "['lo'] False False []"), a


def test_closing_a_cell_ends_what_has_left_its_session(room):
    mark = "cell-" + uuid.uuid4().hex
    room.get("run", argv=["sh", "-c", f"setsid sh -c 'trap \"\" TERM INT HUP; while :; do sleep 1; done; : {mark}' >/dev/null 2>&1 &"],
             env=ENV, cwd="/", limit=30)
    until(lambda: marked(mark), 30, "the detached process is there")
    room.close()
    until(lambda: not marked(mark), 10, "the detached process is gone")


FROM_OUTSIDE = f"""import json, os, sys
sys.path.insert(0, {cell.HERE!r})
import world
with world.World() as w:
    t, _ = w.new("Alpha")
    w.working(t)
    w.let_go(t)
    w.ended(t)
    job, = w.jobs().values()
    look = "import os, sys; print(os.path.exists(sys.argv[1]), sys.prefix == sys.base_prefix)"
    print(json.dumps([sys.prefix != sys.base_prefix, job["state"], w.sh(f"python3 -c '{{look}}' {{sys.prefix}}").split()]))
"""


def test_a_world_starts_when_the_python_of_the_suite_is_hidden_inside(tmp_path):
    """The suite's python is a virtual environment in a folder that the room does not show."""
    venv = tmp_path / "environment"
    subprocess.run([cell.PYTHON, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=120)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}        # pytest for `world.py`, outside only
    r = subprocess.run([venv / "bin/python3", "-c", FROM_OUTSIDE], env=env, capture_output=True, text=True, timeout=1200)
    assert r.returncode == 0, r.stderr[-3000:]
    assert json.loads(r.stdout) == [True, "done", ["False", "True"]], "the environment was to be seen inside, or was not what ran the suite"


def test_a_cell_that_ends_before_it_is_ready_says_why():
    with pytest.raises(cell.CellError, match="the cell has ended: bwrap: .*/nowhere.*No such file"):
        cell.Cell(shown=["/nowhere"])


@pytest.mark.parametrize("anew", [False, True], ids=["first", "restarted"])
def test_a_killed_scenario_leaves_no_process(anew):
    if anew and cell.no_restart():
        pytest.skip(cell.no_restart())
    mark = "cell-" + uuid.uuid4().hex
    code = f"import sys, time; sys.path.insert(0, {cell.HERE!r}); import cell; c = cell.Cell(anew={anew}); " \
           f"c.get('spawn', argv=['sh', '-c', 'while :; do sleep 1; done; : ' + sys.argv[1][::-1]], env={ENV!r}, cwd='/', log='/mnt/w/log'); " \
           "print('up', flush=True); time.sleep(600)"
    p = subprocess.Popen([sys.executable, "-c", code, mark[::-1]], stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline() == "up\n"
        assert marked(mark)
    finally:
        p.send_signal(signal.SIGKILL)
        p.wait()
        p.stdout.close()
    until(lambda: not marked(mark), 10, "the killed scenario's process is gone")


@pytest.mark.parametrize("said", ["queue=rust", "queue=shadow", "control=rust"])
def test_a_side_without_code_is_an_error_that_says_so(said, monkeypatch):
    monkeypatch.setenv(world.SWITCH, said)
    with pytest.raises(world.WorldError, match=f"the part {said.partition('=')[0]} has no Rust code"):
        world.World(store=False)


@pytest.mark.parametrize("said", ["quue=python", "queue=rst", "queue"])
def test_a_wrong_switch_is_an_error(said):
    with pytest.raises(world.WorldError, match="is not PART=python, shadow or rust"):
        world.parts(said)


def test_the_switch_takes_a_part_whose_rust_code_is_there(tmp_path):
    (tmp_path / "core/crates/factoryd/src").mkdir(parents=True)
    (tmp_path / "core/crates/factoryd/src/queue.rs").touch()
    assert world.parts("queue=rust, control=python", tree=tmp_path) == {"queue": "rust", "control": "python"}


def test_a_part_on_rust_is_proved_by_who_holds_its_lock():
    """`flock` stands for both sides: as a system program (not the core's) and as a copy below `core/`."""
    with world.World(store=False) as w:
        lock = world.STATE + "/run/part-queue.lock"
        w.write(lock, "")
        w.tree = world.TOP + "/made"
        other = w.spawn(["/usr/bin/flock", lock, "sleep", "600"], "/dev/null")
        with pytest.raises(world.WorldError, match="nothing proves that queue runs on Rust"):
            w.proved("queue", 1)
        w.cell.kill(other, group=True)
        w.sh(f"mkdir -p {w.tree}/core && cp /usr/bin/flock {w.tree}/core/factoryd")
        w.spawn([w.tree + "/core/factoryd", lock, "sleep", "600"], "/dev/null")
        w.proved("queue")


@pytest.mark.parametrize("store", [True, False], ids=["store", "files"])
def test_a_task_runs_in_a_world(store):
    with world.World(store=store) as w:
        t, said = w.new("Alpha")
        w.working(t)
        job, = w.live()
        assert job["id"] in said.out and job["task"] == t
        assert any(p["pid"] == job["pid"] for p in w.cell.ps())
        w.let_go(t)
        w.ended(t)
        assert w.jobs()[job["id"]]["state"] == "done"


def test_a_process_is_not_found_by_the_path_of_the_tree_under_test():
    """The merge queue runs the suite in a folder whose path holds words that scenarios look for."""
    path = os.sep.join(cell.TREE.split(os.sep)[-2:])
    with world.World(store=False) as w:
        t, _ = w.new("Alpha")
        w.working(t)
        worker = [p for p in w.cell.ps() if " watch " in " ".join(p["argv"]) and path in " ".join(p["argv"])]
        assert worker, "no worker has the tree's path in its words: this shows nothing"
        assert not w.processes(path) and not w.commands(path)
        assert {p["pid"] for p in worker} <= {p["pid"] for p in w.processes(" watch ", t)}
        assert path not in w.state()


@pytest.mark.parametrize("store", [True, False], ids=["store", "files"])
def test_no_world_waits_for_the_memory_of_this_machine(store):
    with world.World(store=store, config={"max_parallel": 2}) as w:
        now = json.loads(w.path(world.STATE + "/config.json").read_text())
        assert (now["boot_mem_free_min_pct"], now["boot_swap_free_min_mb"], now["max_parallel"]) == (0, 0, 2)


def test_a_restart_of_the_machine_keeps_the_files_and_nothing_else():
    with world.World() as w:
        t, _ = w.new("Alpha")
        w.working(t)
        before, boot = {p["pid"]: p["start"] for p in w.cell.ps()}, w.sh("cat /proc/sys/kernel/random/boot_id")
        w.reboot()
        assert w.sh("cat /proc/sys/kernel/random/boot_id") != boot and float(w.sh("cat /proc/uptime").split()[0]) < 600
        assert not w.processes(t) and w.tasks()[t]["title"] == "Alpha", before


REFUSED = "unshare: failed to write to /proc/self/timens_offsets: Operation not permitted"


@pytest.fixture
def system(tmp_path, monkeypatch):
    """A system whose `unshare` ends with these words instead of setting a time."""
    def says(words):
        (tmp_path / "unshare").write_text(f"#!/bin/sh\ncase \"$*\" in *--boottime*) echo '{words}' >&2; exit 1;; esac\nexec /usr/bin/unshare \"$@\"\n")
        (tmp_path / "unshare").chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
        cell.no_restart.cache_clear()
    yield says
    cell.no_restart.cache_clear()


def test_where_the_system_refuses_a_restart_the_scenario_is_skipped_and_says_why(system):
    system(REFUSED)

    @marks.differs("QUEUE-0", "queue", ".")
    def scenario():
        with world.World(store=False) as w:
            w.reboot()
    with pytest.raises(pytest.skip.Exception, match="no restart can be shown: unshare: .*not permitted"):
        scenario()


def test_a_restart_that_breaks_otherwise_is_red_not_skipped(system):
    system("unshare: out of order")
    with world.World(store=False) as w, pytest.raises(cell.CellError, match="the cell has ended"):
        w.reboot()


@pytest.mark.parametrize("text,ends", [("it waits", None), ("other", "other"), ("", "holds on Python now")])
def test_a_scenario_python_differs_in_is_red_when_it_passes_or_fails_otherwise(text, ends):
    @marks.differs("QUEUE-0", "queue", "it waits")
    def scenario():
        assert not text, text
    if ends is None:
        return scenario()
    with pytest.raises(AssertionError, match=ends):
        scenario()
