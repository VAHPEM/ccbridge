# -*- coding: utf-8 -*-
"""What Ve touches goes first on the processor (Linux with the user's systemd; config `front_weight`, 0 = off). ARCHITECTURE "The board and the
panes first on the CPU".

- The board, the terminal server and the pane hosts (`ptyhost`) stay in the board's service, which gets the weight (`autostart_linux.unit_text`).
- `put`: the program of a new pane, and so all it will start, goes into a scope of its own, `ccb-pane-<pid>-<random>.scope` in `ccb-panes.slice`
  beside the jobs' slice. That slice has the weight from the file that `ccbridge autostart install` writes (`slice_text`). Without that file it
  would stand at systemd's 100 beside a merge test run's `suite_weight`, so the pane stays in its host's group, as before.

The program is not started by systemd: the host has forked it already and holds it back (`ptyhost.spawn`), and systemd is asked to put that very
process into the scope. So no answer, or a refusal, changes nothing but the group: the host lets the same process go on. Never a second start, and
a late answer moves a pane that runs, which is harmless.

`KillMode=process`: a scope has no main process, so stopping it (a shutdown, someone's `systemctl stop`) kills nothing by itself, as the board's
service does; `proctree` ends a pane, as ever. What outlives its pane today does so in the scope. Standard library only; config imports this at every
start: keep it light."""
import os
import subprocess
import sys
import time

SLICE = "ccb-panes.slice"
WAIT_S = 5.0                    # for systemd's answer; the pane's program waits as long
MOVE_S = 2.0                    # after its answer, for the move: a manager that may not move the process says nothing more
MOST = 10000                    # systemd's highest CPUWeight
_MANAGER = ("org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager")


def check_config(cfg):
    n = cfg["front_weight"]
    if type(n) is not int or not 0 <= n <= MOST:
        raise SystemExit(f"ccbridge: front_weight must be 0 (off) or a whole number from 1 to {MOST}")


def slice_text(weight):
    """The unit file of the panes' slice."""
    return "\n".join(["# Written by `ccbridge autostart install`; remove it with `ccbridge autostart uninstall`.",
                      "[Unit]", "Description=ccbridge panes", "", "[Slice]", f"CPUWeight={weight}", ""])


def _request(unit, pid):
    props = (("Description", "s", "ccbridge pane"), ("Slice", "s", SLICE), ("CollectMode", "s", "inactive-or-failed"), ("KillMode", "s", "process"),
             # as the board's service: a child killed for memory does not end the rest, and systemd-oomd takes other groups first
             ("OOMPolicy", "s", "continue"), ("ManagedOOMPreference", "s", "avoid"), ("PIDs", "au", "1", str(pid)))
    return [os.environ.get("CCBRIDGE_BUSCTL") or "busctl", "--user", "--quiet", f"--timeout={WAIT_S:g}", "call", *_MANAGER, "StartTransientUnit",
            "ssa(sv)a(sa(sv))", unit, "fail", str(len(props)), *(x for p in props for x in p), "0"]


def put(pid, cut=lambda: False):
    """Put the held process `pid` into a scope of its own. -> "" (it is there, or this is off or not installed), else why not. Never raises, takes `WAIT_S` at most;
    `cut`: true when the caller cannot wait any longer."""
    try:
        from . import config
        if not sys.platform.startswith("linux") or not config.load()["front_weight"] or not weighed():
            return ""
        why = _put(pid, cut)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - whatever it is (a broken config too), the pane starts
        why = f"{type(e).__name__}: {' '.join(str(e).split())[:300]}"
    if why:
        print(f"ccbridge: this pane runs without a control group of its own: {why}", file=sys.stderr, flush=True)     # the pane's host.log
    return why


def weighed():
    """Does the installed unit file give the panes' slice a weight?"""
    from . import autostart_linux
    return bool(_weight(autostart_linux.unit_path().with_name(SLICE)))


def _put(pid, cut):
    from . import autostart_linux, jobunit
    unit, end = f"ccb-pane-{pid}-{os.urandom(4).hex()}.scope", time.monotonic() + WAIT_S
    moved = 0.0
    p = subprocess.Popen(_request(unit, pid), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=autostart_linux.session_env())
    try:
        # the answer comes before the move: only the kernel's word counts
        while jobunit.cgroup(pid).rpartition("/")[2] != unit:
            if p.poll() == 0:
                end = min(end, (moved := moved or time.monotonic()) + MOVE_S)
            elif p.returncode:
                said = p.stdout.read(2000).decode("utf-8", "replace")       # it has ended, so this does not wait
                return f"systemd: {' '.join(said.split())[:300] or f'exit {p.returncode}'}"
            if cut():
                return "stopped meanwhile"
            if time.monotonic() > end:
                return f"systemd: made no {unit}" if moved else f"systemd: no answer in {WAIT_S:g} s"
            time.sleep(0.005)
        return ""
    finally:
        if p.poll() is None:
            p.kill()
        p.wait()
        p.stdout.close()


# --- is it installed? ---------------------------------------------------------------------------------------------
def _weight(path):
    """The CPUWeight in a unit file: 0 without one, None without the file."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return None
    return next((int(v) for k, _, v in (ln.partition("=") for ln in lines) if k == "CPUWeight" and v.strip().isdigit()), 0)


def doctor_row(cfg):
    """`ccbridge doctor`: do the installed unit files have the weight of the config?"""
    from . import autostart_linux
    name, n = "board and panes first on the CPU", cfg["front_weight"]
    board = autostart_linux.unit_path()
    have, panes = _weight(board), _weight(board.with_name(SLICE))
    if have is None:
        return "INFO", name, "no weight for the board, and new panes stay in its group: its service is not installed (`ccbridge autostart install`)"
    if have != n or (panes or 0) != n:
        return "WARN", name, f"the installed units have the weights {have} (board) and {panes or 0} (panes), config front_weight is {n}: run `ccbridge autostart install`"
    return ("OK", name, f"weight {n}; a pane started before this stays in the board's group until it is started again") if n else (
        "INFO", name, "off (config front_weight=0)")
