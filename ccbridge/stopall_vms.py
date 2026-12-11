# -*- coding: utf-8 -*-
"""Stop all / Restart all: the started UTM VMs (`stopall_parts` re-exports these; tests patch this module's `_utm`).
A macOS Automation refusal (OSStatus -1743: Apple Events denied to the responsible process; `utmctl list` exits 0 on
it) is `Automation`: one clear line, never fatal, the rest stops / starts as usual."""
import os
import shutil
import subprocess
import time

UTMCTL_APP = "/Applications/UTM.app/Contents/MacOS/utmctl"
VM_WAIT_S, VM_POLL_S, UTM_TIMEOUT = 60.0, 2.0, 30.0
_now, _sleep = time.time, time.sleep

class Automation(OSError):
    """macOS refused Apple Events to the responsible process (OSStatus -1743; `utmctl` exits 0 on it)."""
    def __init__(self):
        super().__init__(AUTOMATION)


AUTOMATION = ("VMs not looked at: macOS refused Automation (Apple Events, OSStatus -1743) to the process that runs "
              "the board / the CLI, so utmctl cannot list, stop or start VMs from it; allow it in System Settings, "
              "Privacy & Security, Automation, or stop / start the VMs from the UTM window")


def automation_refused(text):
    """On utmctl's stderr only: its stdout lists VM names, which may hold the same words."""
    return "OSStatus error -1743" in text or "does not work from SSH sessions" in text


def utmctl(cfg):
    return cfg.get("utmctl") or shutil.which("utmctl") or (UTMCTL_APP if os.path.exists(UTMCTL_APP) else None)


def _utm(cfg, *args):
    """-> (exit code, output); (None, why) when it did not run. Automation when macOS refused it (stderr only)."""
    exe = utmctl(cfg)
    if not exe:
        return None, "utmctl not found"
    try:
        p = subprocess.run([exe, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=UTM_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"{type(e).__name__}: {e}"
    if automation_refused(p.stderr):
        raise Automation()
    return p.returncode, " ".join((p.stdout + " " + p.stderr).split())


def live_vms(cfg):
    """Names of the VMs `utmctl list` shows started; [] without UTM. OSError when the list failed."""
    if not cfg.get("stop_all_vms", True) or not utmctl(cfg):
        return []
    exe = utmctl(cfg)
    try:
        p = subprocess.run([exe, "list"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=UTM_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise OSError(f"utmctl list: {type(e).__name__}: {e}")
    if automation_refused(p.stderr):
        raise Automation()
    if p.returncode != 0 or "Error" in p.stderr:
        raise OSError(f"utmctl list failed (exit {p.returncode}): {' '.join(p.stderr.split())[:200]}")
    out = []
    for ln in p.stdout.splitlines():
        cols = ln.split(None, 2)
        if len(cols) == 3 and cols[1] == "started":
            out.append(cols[2].strip())
    return out


def _status(cfg, name):
    try:
        return _utm(cfg, "status", name)[1].strip()
    except Automation:
        return "unknown"                           # could not look: the stop / start that follows says it


def stop_vm(name, cfg):
    """A clean shutdown request, up to VM_WAIT_S for it, then a forced stop."""
    rc, out = _utm(cfg, "stop", name, "--request")          # Automation: raised to the caller, a warning there
    if rc == 0:
        end = _now() + VM_WAIT_S
        while _now() < end:
            if _status(cfg, name) == "stopped":
                return name
            _sleep(VM_POLL_S)
    rc, out2 = _utm(cfg, "stop", name, "--force")
    if rc != 0:
        raise OSError(f"shutdown request: {out}; forced stop failed: {out2}"[:300])
    return name


def start_vm(x, cfg, by, when):
    name = x if isinstance(x, str) else x["name"]
    if _status(cfg, name) == "started":
        return "skipped", "already started"
    try:
        rc, out = _utm(cfg, "start", name)
    except Automation:
        return "kept", AUTOMATION                  # not started, still Stop all's to bring back
    return ("started", out) if rc == 0 else ("failed", f"utmctl start: {out}"[:300])
