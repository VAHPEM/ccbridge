# -*- coding: utf-8 -*-
"""A job as a unit of the user's systemd (Linux, config `job_units` = on; default off): `ccb-job-<job id>.service` in
`ccb-jobs.slice`, a control group of its own. ARCHITECTURE "Linux", "A job's own unit".

`start` (from `jobs.spawn_runner`) hands the runner's command, environment, folder and umask over in a file only the owner can read, in the
user's runtime folder (memory, never a disk). The unit runs one line of Python (`_BOOT`) that removes the file, writes
runner.pid and becomes the runner: from then on command line, environment, files and session are those of the old way.
Removing the file is the claim: whoever does it, starts the job. So when systemd-run fails or does not answer, the
starter takes the file back and starts the old way; when it is gone already, the unit has the job. Never two runners, never none.

Only the runner's own control group says which unit is the job's (`fields`: meta `unit`, `unit_cgroup` = [path, inode]; the
kernel gives no inode twice), so a unit of the same name in another home is never this job's. Standard library only."""
import contextlib
import json
import os
import pwd
import re
import resource
import subprocess
import sys
import time

CGROUP = "/sys/fs/cgroup"
NAMES = 9                       # ccb-job-<id>.service, then .2 to .9 when another home has the name (a job id has no dot)
WAIT_S = 30.0                   # for systemd-run, and then for runner.pid
STALE_S = 600                   # no start takes that long, not with every name taken
# SIGKILL: jobs.stop has asked politely before, and a shutdown leaves the job `lost` as ever, which `recover` resumes.
# OOMPolicy: the manager's default would end the whole unit when the kernel kills one child for memory.
PROPERTIES = ("Type=exec", "KillMode=control-group", "KillSignal=SIGKILL", "OOMPolicy=continue", "TimeoutStopSec=10",
              "StandardOutput=null", "StandardError=null")
_BOOT = ("import json, os, resource, sys; d = json.load(open(sys.argv[1])); os.unlink(sys.argv[1]); "
         "fd = os.open(d['log'], os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600); os.dup2(fd, 1); os.dup2(fd, 2); os.close(fd); "
         "r = resource.RLIMIT_NOFILE; top = resource.getrlimit(r)[1]; resource.setrlimit(r, (min(d['files'], top), top)); "
         "os.umask(d['umask']); os.chdir(d['cwd']); fh = open(d['pid'], 'w'); fh.write(f'{os.getpid()}\\n'); fh.close(); "
         "os.execve(d['argv'][0], d['argv'], d['env'])")


def check_config(cfg):
    v = {True: "on", False: "off"}.get(cfg["job_units"], cfg["job_units"]) if isinstance(cfg["job_units"], (bool, str)) else None
    if v not in ("on", "off"):
        raise SystemExit("ccbridge: job_units must be on or off")
    cfg["job_units"] = v


def on(cfg=None):
    from . import config
    return (config.load() if cfg is None else cfg).get("job_units") == "on"


def cannot():
    """Why a job gets no unit on this machine, "" when nothing speaks against it."""
    from . import autostart_linux, proctree
    if not proctree._linux():
        return "this system has no systemd"
    if not os.path.exists(CGROUP + "/cgroup.controllers"):
        return "no unified control groups (cgroup v2)"
    lingers, words = autostart_linux.linger()
    if not lingers:             # the last logout would end the user's systemd, and every unit with it
        return f"lingering is not on: {words}" if lingers is None else "lingering is off (Linger=no)"
    return ""


# --- which unit ---------------------------------------------------------------------------------------------------
def cgroup(pid="self"):
    """The control group of `pid`, a path below `CGROUP`; "" when it cannot be read."""
    from . import proctree
    try:
        with open(f"{proctree.PROC}/{pid}/cgroup", encoding="utf-8", errors="surrogateescape") as fh:
            return next((ln.rstrip("\n")[3:] for ln in fh if ln.startswith("0::")), "")
    except OSError:
        return ""


def fields(job_id, pid="self"):
    """The meta fields of a runner that lives in a unit of its own: {} for the old way."""
    path = cgroup(pid)
    name = path.rpartition("/")[2]
    if not re.fullmatch(rf"ccb-job-{re.escape(job_id)}(\.\d)?\.service", name):
        return {}
    try:
        return {"unit": name, "unit_cgroup": [path, os.stat(CGROUP + path).st_ino]}
    except OSError:
        return {}


def in_unit(pid):
    """Is `pid` in some job's unit? Then that unit's end is its end."""
    return any(re.fullmatch(r"ccb-job-.+\.service", x) for x in cgroup(pid).split("/"))


def _folder(meta):
    """The folder of this very run of the job's unit, None when it has ended (or there was none)."""
    try:
        path, ino = meta.get("unit_cgroup") or ("", 0)
        return CGROUP + path if path and os.stat(CGROUP + path).st_ino == ino else None
    except (OSError, TypeError, ValueError):
        return None


def pids(meta):
    """Every process in the job's unit, groups below it included."""
    out, top = set(), _folder(meta)
    for d, _, _ in os.walk(top) if top else ():
        try:
            with open(d + "/cgroup.procs", encoding="ascii") as fh:
                out |= {int(x) for x in fh.read().split()}
        except (OSError, ValueError):       # that group ended meanwhile
            pass
    return out


def left_behind(meta, table):
    """For a sweep: what is in the unit but its runner and the runner's helpers. Also for the sweep of `jobs.stop`: a runner
    comes to its own only when the worker's output has ended, and a daemon can hold that open. Nothing when the runner is
    gone: systemd then ends the unit."""
    from . import proctree
    inside, runner = pids(meta) & set(table), meta.get("runner_pid")
    if runner not in inside:
        return set()
    return inside - {runner} - proctree.members(table, runner, None)


# --- start --------------------------------------------------------------------------------------------------------
def _hand_over(job, argv, env):
    """Write the launch file. -> its path."""
    from . import autostart_linux
    where = os.path.join(autostart_linux.session_env().get("XDG_RUNTIME_DIR") or "", "ccbridge-jobs")
    if not os.path.isabs(where):
        raise OSError("this user has no runtime folder")
    os.makedirs(where, mode=0o700, exist_ok=True)
    _clear(where)
    mask = os.umask(0o077)
    os.umask(mask)
    path = os.path.join(where, f"{job.id}.{os.urandom(8).hex()}")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with open(fd, "w", encoding="ascii") as fh:
            json.dump({"argv": argv, "env": env, "cwd": str(job.dir), "log": str(job.p("runner.log")),
                       "pid": str(job.p("runner.pid")), "umask": mask,
                       "files": resource.getrlimit(resource.RLIMIT_NOFILE)[0]}, fh)      # systemd's own: 1024
    except BaseException:
        _take_back(path)
        raise
    return path


def _clear(where):
    """Remove launch files nobody will take: the starter was killed and no unit began. By age, as a start of another home may be
    under way; an age below zero is a clock that was set back."""
    with contextlib.suppress(OSError):
        for f in os.scandir(where):
            with contextlib.suppress(OSError):      # gone meanwhile
                if abs(time.time() - f.stat(follow_symlinks=False).st_mtime) > STALE_S:
                    os.unlink(f.path)


def _take_back(path):
    """Remove the launch file. True: it was still there, so no unit will start this job."""
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return False


def _systemd_run(name, job, launch, argv):
    """-> (exit code, what it said, an interrupt that came meanwhile)."""
    from . import autostart_linux, proctree
    line = [sys.executable, "-I", "-S", "-c", _BOOT, launch, *argv[1:]]        # ends like the runner's own line in `ps`
    cmd = [os.environ.get("CCBRIDGE_SYSTEMD_RUN") or "systemd-run", "--user", "--quiet", "--collect", "--no-ask-password",
           f"--unit={name}", "--slice=ccb-jobs.slice", f"--description=ccbridge job {job.id}",
           *(f"--property={p}" for p in PROPERTIES), "--", *(x.replace("$", "$$") for x in line)]
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             env=autostart_linux.session_env(), start_new_session=True)
    except OSError as e:
        return 1, str(e), None
    cut = proctree.wait_through(p, WAIT_S)
    with p.stdout:
        said = p.stdout.read().decode("utf-8", "replace")
    return p.returncode, " ".join(said.split())[:300] or f"systemd-run: exit {p.returncode}", cut


def _await_pid(job, name):
    """Wait for runner.pid, through an interrupt too. -> (it is there, the interrupt)."""
    from . import autostart_linux
    cut, end, look = None, time.monotonic() + WAIT_S, time.monotonic() + 1
    while time.monotonic() < end:
        try:
            if job.runner_pid:
                break
            if time.monotonic() >= look:
                if autostart_linux.systemctl("is-active", name, timeout=5)[0] in (3, 4):       # it has ended already
                    break
                look = time.monotonic() + 1
            time.sleep(0.02)
        except BaseException as e:  # noqa: BLE001 - handed back, not swallowed
            cut = cut or e
    return bool(job.runner_pid), cut


def start(job, argv, env):
    """Start the runner `argv` with `env` in a unit of its own. True: it runs, runner.pid is written. False: start it the old
    way (the switch is off; or no unit can be had, which the job's log says). OSError: a unit took the job and died of it."""
    from . import jobkill
    if not on():
        return False
    why, launch = cannot(), None
    try:
        if not why:
            launch = _hand_over(job, argv, env)
            why = _start(job, argv, launch)
    except OSError as e:
        if launch and not _take_back(launch):       # a unit has the job: never a second runner
            raise
        why = str(e)
    finally:
        if launch:
            _take_back(launch)
    if why:
        jobkill.log(job, [f"no unit of its own, started the old way: {why}"])
    return not why


def _start(job, argv, launch):
    """-> "" when the job runs in its unit, else why it does not (and never will: the launch file is taken back)."""
    from . import autostart_linux
    said, cut = "", None
    for n in range(1, NAMES + 1):
        name = f"ccb-job-{job.id}{'' if n == 1 else f'.{n}'}.service"
        rc, said, cut = _systemd_run(name, job, launch, argv)
        if rc == 0 or cut or "already" not in said:
            break
    there = False
    if rc == 0 and not cut:
        there, cut = _await_pid(job, name)
        said = "the unit ended before its runner began"
    if not there:
        if _take_back(launch):
            if cut:
                raise cut
            return said
        there, late = _await_pid(job, name)         # the unit took it, whatever systemd-run said
        cut = cut or late
    if there:
        with contextlib.suppress(OSError):          # a full disk: the job runs all the same, and the runner notes this too
            job.update(**fields(job.id, job.runner_pid))    # {} when it has ended
    elif not cut:
        autostart_linux.systemctl("stop", name)     # it must not begin after this start was reported as failed
        raise OSError(f"the runner did not start in {name}: see {job.p('runner.log')}")
    if cut:
        raise cut
    return ""


# --- stop ---------------------------------------------------------------------------------------------------------
def finish(job, wait=10.0):
    """The last step of `jobs.stop`: end the job's unit with all that is in it. The runner first gets `wait` seconds to record
    the end. Only the unit in this job's meta, and only while it is that very run. -> what was done."""
    from . import autostart_linux, jobs
    meta = job.meta
    end = time.monotonic() + wait
    while _folder(meta) and time.monotonic() < end:
        time.sleep(0.05)
    if not _folder(meta):
        return []
    rc, out = autostart_linux.systemctl("stop", meta["unit"])
    if _folder(meta):
        return [f"unit {meta['unit']} not stopped ({rc}): {out}"]
    if job.meta.get("status") in jobs.ACTIVE:       # the runner hung: it can no longer say how the job ended
        if not job.result:
            jobs.write_json(job.p("result.json"), {"status": "stopped", "exit_code": None, "why": "its runner did not end when asked"})
        job.update(status="stopped", ended=jobs.now_iso(), ended_ts=time.time())
    return [f"stopped unit {meta['unit']}"]


def doctor_rows(cfg, row):
    from . import autostart_linux, proctree
    if not proctree._linux():
        if on(cfg):
            row("INFO", "job units", "not used, jobs start the old way: this system has no systemd")
        return
    if not on(cfg):         # nobody is asked: lingering is a file of logind's
        stays = os.path.exists(f"/var/lib/systemd/linger/{pwd.getpwuid(os.getuid()).pw_name}")
        row("INFO", "job units", "not used (config job_units=off): a job runs in the control group of the program that started it; "
            f"lingering: {'on' if stays else 'off'}")
        return
    why = cannot()
    if not why:
        rc, out = autostart_linux.systemctl("show", "-p", "Version")
        why = f"the user's systemd does not answer: {out}" if rc else ""
    lingers = autostart_linux.linger()[0]
    words = "lingering: " + {True: "on", False: "off"}.get(lingers, "could not tell")
    fix = "" if lingers else f"; to turn it on: {autostart_linux.LINGER}"
    row("WARN" if why else "OK", "job units", (f"not used, jobs start the old way: {why}" if why else
        "used: each new job runs in its own ccb-job-<id>.service") + f"; {words}{fix}")
