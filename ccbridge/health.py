# -*- coding: utf-8 -*-
"""Health checks of a hold's service (a lab VM, ollama) before recover resumes a task that holds it.

`check(hold, cfg) -> (True | False | None, why)`: True = up (or no check: today's behaviour), False = down (a timeout,
a missing program, a non-zero exit, no connection), None = the configured check is malformed (could not look).
Config `hold_health` maps a hold to its check, run with a `TIMEOUT` s limit and never through a shell:
- an argv list: exit 0 = up (own session, kill-tagged; a timeout kills its tree through `proctree.kill_tree`);
- `{"http": "<url>"}`: urllib GET without proxies, 2xx = up;
- `{"tcp": "<host>:<port>"}`: a TCP connect = up.
Defaults when a hold has no entry: `VM_HOLDS` -> `["utmctl", "status", <vm>]` with the VM
from config `hold_health_vm` (a name, or a {hold: name} map; no name = no check); `ollama` -> GET `OLLAMA_URL`.
`unchecked(cfg)`: the holds `resources.WELL_KNOWN` names that have no check (`mac-desktop` and
`desktop`, this machine's own screen, need none), for `doctor`.

Known risk: `utmctl` drives UTM through Apple events. Run from the board's LaunchAgent (or a pane under another
responsible process) it may fail with OSStatus -1743 (macOS Automation permission, charged to the responsible
process; it cannot prompt there). The fallback is the `tcp` form on the VM's SSH port, e.g.
`"hold_health": {"kali": {"tcp": "192.168.64.5:22"}}`. Standard library only."""
import os
import socket
import subprocess
import urllib.error
import urllib.request

from . import proctree, resources

TIMEOUT = 10.0
UTMCTL = "utmctl"
VM_HOLDS = ("utm", "kali", "windows-desktop", "ubuntu-desktop")
OLLAMA_URL = "http://127.0.0.1:11434/api/tags"
NO_CHECK_NEEDED = (resources.MAC, "desktop")     # this machine's own screen: there when ccbridge runs


def _vm(hold, cfg):
    vm = cfg.get("hold_health_vm")
    if isinstance(vm, dict):
        vm = vm.get(hold)
    return vm if isinstance(vm, str) and vm.strip() else None


def spec_for(hold, cfg):
    """The check of `hold`: configured, else the default, else None (no check)."""
    cfg = cfg or {}
    conf = cfg.get("hold_health")
    if isinstance(conf, dict) and hold in conf:
        return conf[hold]
    if hold in VM_HOLDS:
        vm = _vm(hold, cfg)
        return [UTMCTL, "status", vm] if vm else None
    if hold == "ollama":
        return {"http": OLLAMA_URL}
    return None


def _argv(argv, timeout):
    tag = proctree.new_tag()
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True, env=proctree.tagged_env(os.environ, tag))
    except FileNotFoundError:
        return False, f"program not found: {argv[0]}"
    except OSError as e:
        return False, f"cannot run {argv[0]}: {e.strerror or e}"
    try:
        rc = p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proctree.kill_tree(p, tag)
        finally:
            proctree.wait_through(p, 5.0)
        return False, f"{argv[0]}: timed out after {timeout:g} s"
    return (True, f"{argv[0]}: exit 0") if rc == 0 else (False, f"{argv[0]}: exit {rc}")


def _http(url, timeout):
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return None, f"bad http check: {url!r}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(urllib.request.Request(url, method="GET"), timeout=timeout) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except (urllib.error.URLError, OSError, ValueError) as e:
        return False, f"{url}: {getattr(e, 'reason', None) or e}"
    return (True, f"{url}: HTTP {code}") if 200 <= code < 300 else (False, f"{url}: HTTP {code}")


def _tcp(target, timeout):
    host, sep, port = target.rpartition(":") if isinstance(target, str) else ("", "", "")
    host = host.strip("[]")
    if not sep or not host or not port.isdigit() or not 0 < int(port) < 65536:
        return None, f"bad tcp check: {target!r}"
    try:
        socket.create_connection((host, int(port)), timeout=timeout).close()
    except OSError as e:
        return False, f"tcp {target}: {e.strerror or e}"
    return True, f"tcp {target}: connected"


def check(hold, cfg):
    """-> (True | False | None, why): see the module docstring."""
    spec = spec_for(hold, cfg)
    if spec is None:
        return True, "no check"
    if isinstance(spec, list) and spec and all(isinstance(a, str) and a for a in spec):
        return _argv(spec, TIMEOUT)
    if isinstance(spec, dict) and len(spec) == 1 and "http" in spec:
        return _http(spec["http"], TIMEOUT)
    if isinstance(spec, dict) and len(spec) == 1 and "tcp" in spec:
        return _tcp(spec["tcp"], TIMEOUT)
    return None, f"bad hold_health entry for {hold}: {spec!r}"


def unchecked(cfg):
    """Holds ccbridge knows (`resources.WELL_KNOWN`) without a check, sorted; `mac-desktop` and `desktop` need none."""
    return sorted(h for h in resources.WELL_KNOWN if h not in NO_CHECK_NEEDED and spec_for(h, cfg) is None)
