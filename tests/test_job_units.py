# -*- coding: utf-8 -*-
"""Config `job_units`: a job in a unit of its own (`jobunit`). Real runners, a stand-in for claude, a private `systemd --user`
(`private_systemd`); the worker leaves a daemon that shed everything (own session, no environment, folder /), which only the
control group still ties to the job."""
import json
import os
import resource
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import box_hides
import private_systemd
from box_world import ask, real_box
from ccbridge import autostart_linux, box, config, jobs, jobstray, jobunit, recover_jobs, stopall_parts

ROOT = Path(__file__).resolve().parents[1]
WHY = box_hides.why(private_systemd.why_not())
units = pytest.mark.skipif(bool(WHY), reason=f"no private systemd --user here: {WHY}")
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only: control groups")
SECRET = "made-up-secret-7f3a"

WORKER = r"""#!%s
import json, os, subprocess, sys, time
tmp = %r
quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}   # the runner reads our pipe to its end
d = subprocess.Popen(["/usr/bin/setsid", "--fork", "/usr/bin/env", "-i", "/bin/sleep", "%s"], cwd="/", **quiet)
d.wait()
kid = subprocess.Popen(["/bin/sleep", "2992"], **quiet)
open(tmp + "/worker.tmp", "w").write(json.dumps({"pid": os.getpid(), "kid": kid.pid, "env": dict(os.environ)}))
os.rename(tmp + "/worker.tmp", tmp + "/worker.json")
end = time.time() + 60
while not os.path.exists(tmp + "/go") and time.time() < end:
    time.sleep(0.05)
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "result": "ok"}))
"""


def until(check, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return bool(check())


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except OSError:
        return False


class World:
    """A ccbridge home, a repository folder, a worker."""

    def __init__(self, tmp, monkeypatch):
        self.tmp, self.mp = tmp, monkeypatch
        self.home, self.repo = tmp / "h", tmp / "repo"
        self.home.mkdir()
        self.repo.mkdir()
        monkeypatch.setenv("CCBRIDGE_HOME", str(self.home))
        monkeypatch.setenv("CCB_TEST_SECRET", SECRET)
        monkeypatch.setenv("PYTHONPATH", str(ROOT))
        self.fake("LOGINCTL", "echo Linger=yes")
        self.set(job_units="on")
        self.mark = f"2991.{os.getpid()}{time.monotonic_ns()}"        # its daemons, by their command line
        self.worker = tmp / "worker.py"
        self.worker.write_text(WORKER % (sys.executable, str(tmp), self.mark))
        self.worker.chmod(0o755)
        self.started = []

    def fake(self, name, line):
        """Program `name` of the machine (CCBRIDGE_<name>) is this line of shell."""
        p = self.tmp / f"fake-{name.lower()}"
        p.write_text(f"#!/bin/sh\n{line}\n")
        p.chmod(0o755)
        self.mp.setenv(f"CCBRIDGE_{name}", str(p))

    def set(self, **cfg):
        (self.home / "config.json").write_text(json.dumps(dict({"window": False}, **cfg)))

    def new(self, title="unit", **meta):
        job = jobs.new_job(title, "claude", **dict({"cwd": str(self.repo), "claude": str(self.worker), "permission_mode": "auto",
                           "model": None, "session_id": "11111111-1111-4111-8111-111111111111", "resume": False, "parent": None,
                           "max_budget_usd": None, "add_dirs": [], "contract": True}, **meta))
        job.p("brief.md").write_text("x", encoding="utf-8")
        self.started.append(job)
        return job

    def working(self, job):
        said = self.tmp / "worker.json"
        assert until(said.exists), job.p("runner.log").read_text()
        w = json.loads(said.read_text())
        assert until(lambda: job.child_pid)
        said.rename(self.tmp / "worker.old.json")
        return w

    def run(self, **meta):
        job = self.new(**meta)
        jobs.spawn_runner(job)
        return job, self.working(job)

    def go(self):
        (self.tmp / "go").write_text("")

    def log(self, job):
        return job.p("runner.log").read_text()

    def close(self):
        self.go()
        for job in self.started:
            if job.status() in jobs.ACTIVE:
                jobs.stop(job, 0, 0)
        for pid in self.daemons():                  # the old way leaves them, as it must: nothing says whose they are
            os.kill(pid, signal.SIGKILL)

    def daemons(self):
        out = []
        for d in Path("/proc").iterdir():
            try:
                if d.name.isdigit() and d.joinpath("cmdline").read_bytes() == b"/bin/sleep\0%s\0" % self.mark.encode():
                    out.append(int(d.name))
            except OSError:
                pass
        return out


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    yield w
    w.close()


@pytest.fixture
def sd(world, tmp_path, monkeypatch):
    m = private_systemd.Manager(tmp_path)
    for k, v in m.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    yield m
    try:
        world.close()
    finally:
        m.close()


def daemon(world):
    """The pid of the one daemon the worker left, None without one."""
    assert len(got := world.daemons()) < 2
    return got[0] if got else None


# --- P1: the unit, and nothing else changes -----------------------------------------------------------------------
@units
def test_a_job_runs_in_its_own_unit_in_the_slice(world, sd):
    job, w = world.run()
    left = daemon(world)
    name = f"ccb-job-{job.id}.service"
    assert job.meta["unit"] == name and sd.jobs() == [name]
    st = sd.show(name, "Slice", "MainPID", "OOMPolicy", "KillMode", "ControlGroup", "Restart")
    assert (st["Slice"], st["MainPID"], st["OOMPolicy"], st["KillMode"], st["Restart"]) == (
        "ccb-jobs.slice", str(job.runner_pid), "continue", "control-group", "no")
    assert {job.runner_pid, w["pid"], w["kid"], left} <= jobunit.pids(job.meta)
    assert job.status() == "running"
    world.go()
    assert until(lambda: job.status() == "done"), world.log(job)
    assert f"killed pid {left} " in world.log(job)              # by the runner's own sweep, before it recorded the end
    assert until(lambda: sd.jobs() == []) and job.result["status"] == "done"


@units
def test_off_starts_the_old_way_and_asks_nobody(world, sd, monkeypatch):
    asked = world.tmp / "asked"
    for name in ("LOGINCTL", "SYSTEMCTL", "SYSTEMD_RUN"):
        world.fake(name, f"echo {name} >>{asked}")
    for cfg in ({}, {"job_units": "off"}, {"job_units": False}):
        world.set(**cfg)
        job, _ = world.run()
        assert "unit" not in job.meta and jobunit.cgroup(job.runner_pid) == jobunit.cgroup()
        jobs.stop(job, 0, 0)
    assert sd.jobs() == [] and not asked.exists()


@units
def test_the_runner_is_the_same_program_either_way(world, sd):
    """Command line, environment, folder, session, umask, output: what `ps`, the role gate and the readers go by."""
    def seen(job):
        p = Path(f"/proc/{job.runner_pid}")
        env = sorted(x for x in p.joinpath("environ").read_bytes().split(b"\0") if x)
        status = dict(ln.split(":\t", 1) for ln in p.joinpath("status").read_text().splitlines() if ":\t" in ln)
        return {"argv": p.joinpath("cmdline").read_bytes().replace(job.id.encode(), b"ID"), "env": env, "umask": status["Umask"],
                "open files": next(x.split()[3] for x in p.joinpath("limits").read_text().splitlines() if x.startswith("Max open files")),
                "cwd": os.readlink(p / "cwd").replace(job.id, "ID"), "leads": os.getsid(job.runner_pid) == job.runner_pid,
                # SIGINT, SIGQUIT left out: a shell's `&` starts a test with them ignored
                "ignored": int(status["SigIgn"], 16) & ~0b110, "blocked": status["SigBlk"], "in": os.readlink(p / "fd/0"),
                "out": os.readlink(p / "fd/1").replace(job.id, "ID"), "err": os.readlink(p / "fd/2").replace(job.id, "ID"),
                "files": {x.name for x in job.dir.iterdir()}}
    os.environ["CCB_TEST_ODD"] = "a $HOME %h \udcff\nb"
    before, files = os.umask(0o027), resource.getrlimit(resource.RLIMIT_NOFILE)
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (2222, files[1]))        # systemd gives a unit 1024
        got = []
        for v in ("off", "on"):
            world.set(job_units=v)
            job, _ = world.run()
            got.append(seen(job))
            assert bool(job.meta.get("unit")) == (v == "on")
            jobs.stop(job, 0, 0)
    finally:
        os.umask(before)
        resource.setrlimit(resource.RLIMIT_NOFILE, files)
        os.environ.pop("CCB_TEST_ODD")
    assert got[0] == got[1] and got[0]["open files"] == "2222"


@units
def test_a_taken_name_gets_a_suffix_and_the_other_unit_stays(world, sd):
    job = world.new()
    name = f"ccb-job-{job.id}.service"
    sd.start(name, "/bin/sleep", "2993")                        # another home's job of the same second and title
    other = sd.show(name, "MainPID")["MainPID"]
    jobs.spawn_runner(job)
    world.working(job)
    assert job.meta["unit"] == f"ccb-job-{job.id}.2.service" and len(sd.jobs()) == 2
    jobs.stop(job, 0, 0)
    assert sd.jobs() == [name] and alive(other)


@units
def test_a_unit_of_the_same_name_that_is_not_this_run_is_never_stopped(world, sd):
    job, _ = world.run()
    meta = job.meta
    jobs.stop(job, 0, 0)
    sd.start(meta["unit"], "/bin/sleep", "2993")                # the name again, another run: another inode
    assert jobunit.finish(job, 0) == [] and jobunit.pids(meta) == set() and sd.jobs() == [meta["unit"]]


# --- P2: stop, restart, kills -------------------------------------------------------------------------------------
@units
@pytest.mark.parametrize("how", ("stop", "stop-all"))
def test_a_stop_leaves_no_process(world, sd, how):
    job, w = world.run()
    left = daemon(world)
    assert left and alive(left)
    if how == "stop":
        done = jobs.stop(job)
        assert done[0] == f"SIGINT -> {w['pid']}"               # asked politely first
    else:
        assert stopall_parts.stop_job({"job": job.id})
    assert job.p("stop.requested").exists() and job.status() == "stopped"
    assert not [p for p in (left, w["pid"], w["kid"], job.runner_pid) if alive(p)] and sd.jobs() == []


@units
def test_a_runner_that_hangs_is_ended_with_its_unit(world, sd, monkeypatch):
    job, w = world.run()
    os.kill(job.runner_pid, signal.SIGSTOP)
    left = daemon(world)
    os.kill(w["pid"], signal.SIGKILL)
    monkeypatch.setattr(jobs, "_wait_gone", lambda pid, seconds: not jobs.pid_alive(pid, fresh=True))       # not 20 seconds here
    monkeypatch.setattr(jobunit.finish, "__defaults__", (0.2,))
    assert f"stopped unit {job.meta['unit']}" in jobs.stop(job, 0, 0)
    assert not alive(left) and not alive(job.runner_pid) and job.status() == "stopped" and job.result["why"]


@units
@pytest.mark.parametrize("mode", ("on", "off"))
def test_a_stop_keeps_the_answer_when_a_daemon_holds_the_pipe(world, sd, mode):
    """The worker has answered and ended, its daemon holds its stdout: the runner still reads. A stop ends the daemon, not the
    runner, which then records answer and cost."""
    world.set(job_units=mode)
    said = world.tmp / "said"
    world.worker.write_text(f"""#!{sys.executable}
import json, subprocess
subprocess.Popen(["/usr/bin/setsid", "--fork", "/usr/bin/env", "-i", "/bin/sleep", "{world.mark}"]).wait()
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "result": "the answer",
                  "total_cost_usd": 1.25}}), flush=True)
open({str(said)!r}, "w").close()
""")
    job = world.new()
    jobs.spawn_runner(job)
    assert until(said.exists) and until(lambda: job.child_pid and not alive(job.child_pid)), world.log(job)
    left = daemon(world)
    assert left and job.status() == "running" and ("unit" in job.meta) == (mode == "on")
    done = jobs.stop(job)
    assert any(f"killed pid {left} " in x for x in done) and not [x for x in done if "stopped unit" in x], done
    assert until(lambda: job.result) and not alive(left)
    assert (job.result["cost_usd"], job.result["final_text"]) == (1.25, "the answer"), job.result
    assert until(lambda: sd.jobs() == [] and not alive(job.runner_pid))


@units
def test_a_killed_runner_leaves_no_process_and_the_job_is_lost_as_ever(world, sd):
    job, w = world.run()
    left = daemon(world)
    os.kill(job.runner_pid, signal.SIGKILL)
    assert until(lambda: not any(map(alive, (left, w["pid"], w["kid"])))), sd.pids()
    assert until(lambda: sd.jobs() == []) and job.status() == "lost" and jobs.holds_now(job) == []
    assert recover_jobs.lost_before(job, time.time() + 1)       # what a reboot leaves: `recover` resumes it


@units
def test_a_killed_child_ends_neither_the_unit_nor_another_job(world, sd):
    """What the kernel's memory kill does to one process; OOMPolicy=continue keeps systemd from ending the rest (read back above)."""
    one, w1 = world.run()
    two, w2 = world.run(title="other")
    os.kill(w1["kid"], signal.SIGKILL)
    time.sleep(1)
    assert one.status() == two.status() == "running" and alive(w1["pid"]) and alive(w2["kid"]) and len(sd.jobs()) == 2


@units
def test_the_kernels_memory_kill_of_a_child_leaves_the_job(world, sd):
    """For real: the unit gets a limit (the test's, no job has one), a child runs into it."""
    job, w = world.run()
    unit, group = job.meta["unit"], Path(jobunit.CGROUP + job.meta["unit_cgroup"][0])
    if not (group / "memory.max").exists():
        pytest.skip("the memory controller is not delegated to a user's units here")
    eater = ("import os, sys; open(sys.argv[1] + '/cgroup.procs', 'w').write(str(os.getpid())); "
             "open('/proc/self/oom_score_adj', 'w').write('1000'); x = bytearray(400 << 20)")
    # The job shares the limit: one of its processes asking for memory before the eater's is free would be killed too.
    runner, its = job.runner_pid, [int(x) for x in (group / "cgroup.procs").read_text().split()]
    assert {runner, w["pid"], w["kid"]} <= set(its)
    try:
        for pid in its:
            os.kill(pid, signal.SIGSTOP)
        assert sd.ctl("set-property", "--runtime", unit, "MemoryMax=200M", "MemorySwapMax=0").returncode == 0
        p = subprocess.run([sys.executable, "-c", eater, str(group)], capture_output=True, text=True, timeout=60)
    finally:
        for pid in its:
            os.kill(pid, signal.SIGCONT)
    assert p.returncode == -signal.SIGKILL, p
    assert int(dict(x.split() for x in (group / "memory.events").read_text().splitlines())["oom_kill"]) >= 1
    time.sleep(1)
    assert job.status() == "running" and job.runner_pid == runner and sd.jobs() == [unit]
    assert all(map(alive, (runner, w["pid"], w["kid"])))
    world.go()
    assert until(lambda: job.status() == "done"), world.log(job)


@units
def test_a_restart_of_the_starters_service_leaves_the_job_running(world, sd):
    """The starter's service ends its whole group at a restart (systemd's default); the board's own does not even do that."""
    job = world.new()
    code = ("import sys, time; from ccbridge import jobs; j = jobs.Job(sys.argv[1]); j.runner_pid or jobs.spawn_runner(j); "
            "time.sleep(600)")
    env = dict(sd.env, PYTHONPATH=str(ROOT), CCBRIDGE_HOME=str(world.home), HOME=os.environ["HOME"], PATH=os.environ["PATH"],
               CCBRIDGE_LOGINCTL=os.environ["CCBRIDGE_LOGINCTL"], CCBRIDGE_NO_NOTIFY="1")
    sd.start("starter.service", sys.executable, "-c", code, job.dir, **env)
    w = world.working(job)
    first, runner = sd.show("starter.service", "MainPID")["MainPID"], job.runner_pid
    assert until(lambda: "unit" in job.meta) and sd.ctl("restart", "starter.service").returncode == 0
    assert not alive(first) and sd.show("starter.service", "MainPID")["MainPID"] != first
    assert alive(w["pid"]) and alive(w["kid"]) and alive(runner) and job.runner_pid == runner and job.status() == "running"
    world.go()
    assert until(lambda: job.status() == "done"), world.log(job)


# --- P3: nothing of the environment shows -------------------------------------------------------------------------
@units
def test_no_value_of_the_environment_shows(world, sd):
    lines, over = set(), threading.Event()

    def look():
        while not over.is_set():
            for d in Path("/proc").iterdir():
                if d.name.isdigit():
                    try:
                        lines.add(d.joinpath("cmdline").read_bytes())
                    except OSError:
                        pass
    t = threading.Thread(target=look)
    t.start()
    seen = world.tmp / "modes"
    world.fake("SYSTEMD_RUN", f'stat -c "%a %n" "$XDG_RUNTIME_DIR"/ccbridge-jobs "$XDG_RUNTIME_DIR"/ccbridge-jobs/* >>{seen}\n'
                              'exec /usr/bin/systemd-run "$@"')
    try:
        job, w = world.run()
    finally:
        over.set()
        t.join()
    assert w["env"]["CCB_TEST_SECRET"] == SECRET                # it did arrive
    show = sd.ctl("show", job.meta["unit"]).stdout + sd.ctl("cat", job.meta["unit"]).stdout + sd.ctl("show-environment").stdout
    assert f"Id={job.meta['unit']}" in show and "CCB_TEST_SECRET" not in show and SECRET not in show
    journal = sd.log.read_text(errors="replace")                # this instance logs to a file instead, with debug on
    assert job.meta["unit"] in journal and "CCB_TEST_SECRET" not in journal and SECRET not in journal
    assert any(b"_runner" in x for x in lines) and not [x for x in lines if SECRET.encode() in x]
    assert [ln.split()[0] for ln in seen.read_text().splitlines()] == ["700", "600"]
    assert list((sd.run / "ccbridge-jobs").iterdir()) == []     # removed once read
    assert SECRET not in world.log(job) and SECRET not in job.p("meta.json").read_text()


# --- P4: the old way when no unit can be had ----------------------------------------------------------------------
def runs_the_old_way(world, words):
    job, _ = world.run()
    assert "unit" not in job.meta and jobunit.cgroup(job.runner_pid) == jobunit.cgroup()
    said = [ln for ln in world.log(job).splitlines() if "started the old way" in ln]
    assert len(said) == 1 and words in said[0], world.log(job)
    world.go()
    assert until(lambda: job.status() == "done"), world.log(job)


@linux
@pytest.mark.parametrize("name, line, words", (
    ("LOGINCTL", "echo Linger=no", "lingering is off"),
    ("LOGINCTL", "echo nobody home; exit 1", "lingering is not on"),
    ("SYSTEMD_RUN", "echo Failed to connect to bus; exit 1", "Failed to connect to bus"),
    ("SYSTEMD_RUN", "exit 0", "the unit ended before its runner began")))
def test_no_unit_means_the_old_way_and_one_line(world, monkeypatch, tmp_path, name, line, words):
    if not os.path.exists(jobunit.CGROUP + "/cgroup.controllers"):
        pytest.skip("no cgroup v2")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    world.fake("SYSTEMCTL", "exit 3")
    world.fake("SYSTEMD_RUN", "exit 1")
    world.fake(name, line)
    runs_the_old_way(world, words)
    assert not [p for p in tmp_path.glob("ccbridge-jobs/*")]


@linux
def test_no_program_no_folder_no_answer(world, monkeypatch, tmp_path):
    if not os.path.exists(jobunit.CGROUP + "/cgroup.controllers"):
        pytest.skip("no cgroup v2")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("CCBRIDGE_SYSTEMD_RUN", "/nonexistent/systemd-run")
    runs_the_old_way(world, "/nonexistent/systemd-run")
    monkeypatch.setattr(jobunit, "WAIT_S", 0.3)
    world.fake("SYSTEMD_RUN", "sleep 5")
    runs_the_old_way(world, "exit -9")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(world.worker))    # a file
    runs_the_old_way(world, "Not a directory")


@linux
def test_a_start_removes_old_launch_files(world, monkeypatch, tmp_path):
    """The starter was killed and no unit took the file: a later start removes it, but not one of a start under way."""
    if not os.path.exists(jobunit.CGROUP + "/cgroup.controllers"):
        pytest.skip("no cgroup v2")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    world.fake("SYSTEMCTL", "exit 3")
    world.fake("SYSTEMD_RUN", "exit 1")
    where, now = tmp_path / "ccbridge-jobs", time.time()
    (where / "folder").mkdir(parents=True)          # not ours: it stays, and the start does not fail of it
    for name, age in (("old", 3600), ("ahead", -3600), ("fresh", 60), ("folder", 3600)):
        if name != "folder":
            (where / name).write_text(SECRET)
        os.utime(where / name, (now - age,) * 2)
    runs_the_old_way(world, "exit 1")
    assert sorted(p.name for p in where.iterdir()) == ["folder", "fresh"]


def test_another_system_starts_the_old_way(world, monkeypatch):
    """macOS, with the switch on: nobody is asked."""
    said = []
    monkeypatch.setattr("ccbridge.proctree._linux", lambda: False)
    monkeypatch.setattr("ccbridge.jobkill.log", lambda job, lines: said.extend(lines))
    monkeypatch.setattr(autostart_linux, "_run", lambda *a: pytest.fail("asked"))
    assert jobunit.start(world.new(), ["x"], {}) is False
    assert said == ["no unit of its own, started the old way: this system has no systemd"]


@units
def test_a_unit_that_began_is_never_doubled(world, sd):
    """systemd-run reports a failure although the unit runs (a lost answer): the job has one runner, that one."""
    world.fake("SYSTEMD_RUN", '/usr/bin/systemd-run "$@"; sleep 1; echo lost; exit 1')
    job, w = world.run()
    assert job.meta["unit"] == sd.jobs()[0] and job.runner_pid == int(sd.show(job.meta["unit"], "MainPID")["MainPID"])
    assert "old way" not in world.log(job)
    # and the other way round: the starter took the file back, the unit that comes late starts nothing
    world.fake("SYSTEMD_RUN", '(sleep 1; exec /usr/bin/systemd-run "$@") >/dev/null 2>&1 & echo late; exit 1')
    late, w2 = world.run(title="late")
    time.sleep(2.5)
    assert "unit" not in late.meta and alive(w2["pid"]) and "old way: late" in world.log(late)
    assert sd.jobs() == [job.meta["unit"]] and not (world.tmp / "worker.json").exists()


@units
def test_a_start_that_cannot_write_meta_is_no_failed_start(world, sd, monkeypatch):
    """A full disk at the starter: the unit runs the job, so the start must not be reported as failed."""
    def full(*a, **k):
        raise OSError(28, "No space left on device")
    job = world.new()
    monkeypatch.setattr(job, "update", full)
    assert jobs.spawn_runner(job) == job.runner_pid
    world.working(job)
    assert job.meta["unit"] == sd.jobs()[0] and job.status() == "running"


@units
def test_an_interrupt_while_the_unit_starts(world, sd, monkeypatch):
    """Ctrl-C at the starter: either the job runs and its pid is known, or it never will."""
    real, fired = subprocess.Popen.wait, []

    def wait(p, timeout=None):
        if not fired and "systemd-run" in str(p.args[0]):
            fired.append(1)
            raise KeyboardInterrupt
        return real(p, timeout)
    monkeypatch.setattr(subprocess.Popen, "wait", wait)
    job = world.new()
    with pytest.raises(KeyboardInterrupt):
        jobs.spawn_runner(job)
    monkeypatch.setattr(subprocess.Popen, "wait", real)
    time.sleep(1)
    assert fired and bool(job.runner_pid) == (world.tmp / "worker.json").exists() == bool(sd.jobs())


@linux
def test_doctor_says_what_is_used(world, monkeypatch):
    def rows(**cfg):
        out = []
        jobunit.doctor_rows(dict(config.load(), **cfg), lambda *r: out.append(r))
        assert len(out) == 1 and out[0][1] == "job units"
        return out[0][0], out[0][2]
    if not os.path.exists(jobunit.CGROUP + "/cgroup.controllers"):
        pytest.skip("no cgroup v2")
    world.fake("SYSTEMCTL", "echo Version=259")
    level, text = rows()
    assert level == "OK" and text.startswith("used") and "lingering: on" in text
    world.fake("SYSTEMCTL", "echo Failed to connect to bus; exit 1")
    level, text = rows()
    assert level == "WARN" and "not used" in text and "Failed to connect to bus" in text and "lingering: on" in text
    world.fake("LOGINCTL", "echo Linger=no")
    level, text = rows()
    assert level == "WARN" and "lingering: off" in text and autostart_linux.LINGER in text
    level, text = rows(job_units="off")
    assert level == "INFO" and "job_units=off" in text and "lingering: " in text


def test_the_switch_takes_on_and_off_only(world):
    for v, want in ((True, "on"), ("off", "off"), (False, "off")):
        world.set(job_units=v)
        assert config.load()["job_units"] == want
    for v in ("yes", 1, None, []):
        world.set(job_units=v)
        with pytest.raises(SystemExit, match="job_units must be on or off"):
            config.load()
    assert config.DEFAULTS["job_units"] == "off"


# --- strays, holds ------------------------------------------------------------------------------------------------
@units
def test_a_process_in_another_jobs_unit_is_no_stray_of_this_one(world, sd):
    """A job of another home works in a folder of this job's: its process is an orphan there without an environment."""
    one, _ = world.run()
    since = time.time() - 2
    sd.start("ccb-job-elsewhere.service", "/usr/bin/env", "-i", "--chdir", world.repo, "/bin/sleep", "2994")
    pid = int(sd.show("ccb-job-elsewhere.service", "MainPID")["MainPID"])
    assert until(lambda: os.readlink(f"/proc/{pid}/cwd") == str(world.repo))
    kill, listed = jobstray.strays([str(world.repo)], since, (), one.meta["kill_tag"], [], [sd.p.pid, jobs.proc_start(sd.p.pid)], one.meta)
    assert pid not in kill and pid not in [x[0] for x in listed]


@units
def test_a_job_in_a_unit_holds_its_resources_and_its_folder(world, sd):
    job, _ = world.run(holds=["utm"])
    assert jobs.holds_now(job) == ["utm"] and jobs.active_job_in(str(world.repo)).id == job.id
    jobs.stop(job, 0, 0)
    assert jobs.holds_now(job) == [] and jobs.active_job_in(str(world.repo)) is None


# --- the box ------------------------------------------------------------------------------------------------------
TRY = """import subprocess
env = dict(os.environ, XDG_RUNTIME_DIR=A[0])
p = subprocess.run(["/usr/bin/systemd-run", "--user", "--collect", "/usr/bin/touch", A[1]], env=env, capture_output=True, text=True)
q = subprocess.run(["/usr/bin/systemctl", "--user", "stop", A[2]], env=env, capture_output=True, text=True)
moved = []
for d in A[3]:
    try:
        with open(d + "/cgroup.procs", "w") as fh:
            fh.write(str(os.getpid()))
        moved.append(d)
    except OSError:
        pass
print(json.dumps([p.returncode, q.returncode, moved]))"""


@units
@real_box
@pytest.mark.skipif(not hasattr(os, "memfd_create"), reason="this Python was built without memfd_create, which the box needs")
def test_a_worker_in_the_box_cannot_reach_the_users_systemd(world, sd, tmp_path):
    """The same program outside starts a unit, and could stop a job's; inside it does neither, nor leaves its control group."""
    job, w = world.run()
    unit, group = job.meta["unit"], jobunit.CGROUP + job.meta["unit_cgroup"][0]
    out, inside = tmp_path / "outside", tmp_path / "inside"
    p = subprocess.run([sys.executable, "-c", "import json, os, sys\nA = json.loads(sys.argv[1])\n" + TRY,
                        json.dumps([str(sd.run), str(out), "ccb-job-none.service", []])], capture_output=True, text=True, timeout=60)
    assert json.loads(p.stdout)[0] == 0 and until(out.exists), p
    got = ask(box.worker(job, job.meta, config.load()), TRY, str(sd.run), str(inside), unit, [group, sd.group])
    assert got[0] != 0 and got[1] != 0 and got[2] == []
    time.sleep(0.5)
    assert not inside.exists() and alive(w["pid"]) and sd.jobs() == [unit]
