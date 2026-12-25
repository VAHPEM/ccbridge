# -*- coding: utf-8 -*-
"""A `systemd --user` of the test's own, for tests that start units: no job's unit ever reaches the real one. It has a home, a runtime
folder and a few empty targets instead of the machine's units. The one thing asked of the real user manager is a transient scope,
`ccbtest-<pid>-<n>.scope`, with a delegated control group for the instance: systemd removes it with its last process. A start that ends before answering is retried for up to a minute, since the account's inotify instances may all be in use by other tests."""
import contextlib
import ctypes
import itertools
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROGRAM = "/usr/lib/systemd/systemd"
CGROUP = "/sys/fs/cgroup"
TARGETS = ("basic", "shutdown", "sockets", "timers", "paths")


COUNT = itertools.count(1)
LIBC = ctypes.CDLL(None)


def _real_env():
    """For the real user manager: the scope only."""
    return {"PATH": os.defpath, "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"}


def why_not():
    """Why no private instance can run here, "" when one can."""
    if not sys.platform.startswith("linux"):
        return "not Linux"
    if not os.access(PROGRAM, os.X_OK):
        return "no systemd on this machine"
    if not os.path.exists(CGROUP + "/cgroup.controllers"):
        return "no cgroup v2"
    try:
        p = subprocess.run(["/usr/bin/systemctl", "--user", "show", "-p", "Version"], env=_real_env(), capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        return str(e)
    return "" if p.returncode == 0 else "no user manager: " + (p.stdout + p.stderr).strip()


def _die_with_starter():
    """In the child, before the exec: SIGKILL once the starting thread ends, however it ends (1 is PR_SET_PDEATHSIG)."""
    LIBC.prctl(1, signal.SIGKILL)


def _inotify_limit():
    try: return Path("/proc/sys/fs/inotify/max_user_instances").read_text().strip()
    except OSError: return "?"


class Manager:
    def __init__(self, tmp):
        self.tmp = tmp
        self.home, units = tmp / "sdhome", tmp / "units"
        for d in (self.home, units, tmp / "gen"):
            d.mkdir(mode=0o700)
        for t in TARGETS:
            (units / f"{t}.target").write_text("[Unit]\nDescription=test\nDefaultDependencies=no\n")
        self.log = tmp / "systemd.log"
        self.group = ""
        # not below `tmp`: a socket's path has room for 108 characters, and a suite run in parts has long folders
        # the same variables point ccbridge at this instance
        deadline, ok = time.monotonic() + 60, False
        while time.monotonic() < deadline:
            self.run = Path(tempfile.mkdtemp(prefix="ccbtest-", dir=f"/run/user/{os.getuid()}"))
            self.scope = f"ccbtest-{os.getpid()}-{next(COUNT)}.scope"
            self.env = {"XDG_RUNTIME_DIR": str(self.run), "CCBRIDGE_SYSTEMCTL": "/usr/bin/systemctl", "CCBRIDGE_SYSTEMD_RUN": "/usr/bin/systemd-run"}
            if self._start_once(units, tmp):
                ok = True
                break
            self.close()
            time.sleep(0.5)
        if not ok: self._fail()
        self.group = self._group()

    def _start_once(self, units, tmp):
        """One start: True when it answers, False when it ends first. A running but silent instance gets 20 s."""
        env = {"PATH": os.defpath, "HOME": str(self.home), "XDG_RUNTIME_DIR": str(self.run), "SYSTEMD_UNIT_PATH": str(units),
               "SYSTEMD_ENVIRONMENT_GENERATOR_PATH": str(tmp / "gen"), "SYSTEMD_GENERATOR_PATH": str(tmp / "gen"),
               "SYSTEMD_LOG_TARGET": "console", "SYSTEMD_LOG_LEVEL": "debug"}
        # --scope: systemd-run moves itself into the scope, then becomes `env`, which becomes systemd: one pid all the way
        with open(self.log, "wb") as log:
            self.p = subprocess.Popen(["/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect", "--property=Delegate=yes",
                                       f"--unit={self.scope}", "--", "/usr/bin/env", "-i", *(f"{k}={v}" for k, v in env.items()),
                                       PROGRAM, "--user", "--unit=basic.target"], env=_real_env(), stdin=subprocess.DEVNULL,
                                      stdout=log, stderr=log, start_new_session=True, preexec_fn=_die_with_starter)
        end = time.monotonic() + 20
        while self.ctl("show", "-p", "Version").returncode:
            if self.p.poll() is not None:
                return False
            if time.monotonic() > end:
                self.close(); self._fail()
            time.sleep(0.05)
        return True

    def _fail(self):
        raise RuntimeError(f"the private systemd did not start (exit code {self.p.returncode}, max_user_instances={_inotify_limit()}): " + self.log.read_text(errors="replace")[-1500:])

    def _group(self):
        """The scope's own folder, "" while the instance is not in it."""
        with contextlib.suppress(OSError):
            with open(f"/proc/{self.p.pid}/cgroup", encoding="utf-8") as fh:
                path = next((ln.strip()[3:] for ln in fh if ln.startswith("0::")), "")
            if f"/{self.scope}" in path:
                return CGROUP + path[:path.index(self.scope)] + self.scope
        return ""

    def ctl(self, *args):
        return subprocess.run(["/usr/bin/systemctl", "--user", *args], capture_output=True, text=True, timeout=60,
                              env={"PATH": os.defpath, "XDG_RUNTIME_DIR": str(self.run)})

    def start(self, name, *argv, **env):
        """A service of the test's own (not a job)."""
        p = subprocess.run(["/usr/bin/systemd-run", "--user", "--quiet", f"--unit={name}", "--property=Type=exec",
                            *(f"--setenv={k}={v}" for k, v in env.items()), "--", *map(str, argv)], capture_output=True, text=True,
                           timeout=60, env={"PATH": os.defpath, "XDG_RUNTIME_DIR": str(self.run)})
        assert p.returncode == 0, p.stderr

    def show(self, unit, *names):
        out = self.ctl("show", unit, *(f"-p{n}" for n in names)).stdout
        return dict(ln.split("=", 1) for ln in out.splitlines() if "=" in ln)

    def jobs(self):
        """The job units there are."""
        return sorted(ln.split()[0] for ln in self.ctl("list-units", "--all", "--plain", "--no-legend", "ccb-job-*").stdout.splitlines())

    def pids(self):
        """Every process below this instance's group, the instance itself left out."""
        out = set()
        for d, _, _ in os.walk(self.group) if self.group else ():
            with contextlib.suppress(OSError):
                with open(d + "/cgroup.procs", encoding="ascii") as fh:
                    out |= {int(x) for x in fh.read().split()}
        return out - {self.p.pid}

    def close(self):
        """End every process of the instance: systemd then removes the scope."""
        if group := self.group or self._group():
            with contextlib.suppress(OSError):
                with open(group + "/cgroup.kill", "w", encoding="ascii") as fh:
                    fh.write("1")
        with contextlib.suppress(OSError):
            self.p.kill()
        self.p.wait(20)
        shut = self.run / "systemd" / "inaccessible"                # systemd makes it read-only, `dir` in it with mode 0000
        with contextlib.suppress(OSError):
            shut.chmod(0o700)
            (shut / "dir").chmod(0o700)
        shutil.rmtree(self.run, ignore_errors=True)
