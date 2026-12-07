# -*- coding: utf-8 -*-
"""What a --mast worker must not write although it runs OUTSIDE the sandbox (pol-rev5 F1), and the lab networks
it must not reach (pol-rev5 F2). `mast_sandbox.spec` turns both into settings parts.

Claude Code runs hooks and MCP servers with the user's full access, and its Write / Edit tools obey permission
rules only (not the sandbox). So everything such a process loads is denied to Edit (permission rule) and to Bash
(`sandbox.filesystem.denyWrite`):
  beacon_home (whole dir), beacon_python (the hook interpreter) and its venv root; the venv root of every
  `command` of the policy's [upstreams.*] (Mast's labhand upstream); labhand's dirs (the upstream's cwd); the
  source policy file and the Mast tree it lives in (`<root>/mast`, root = the dir above `examples/`); the mast CLI,
  its venv root and the `mast` package its `#!` python imports (`cli_paths`, added by `mast.parts`);
  <CCBRIDGE_HOME>'s children except the worktrees dir (config.json, tasks/, jobs/, mast-stage/ (the repo-test
  stage), ...); ~/.claude.json.
Every path is listed as given and as its real path (symlinks resolved). A dir that is the project or holds it is
never denied (the task's own worktree stays writable); `contained_in` names the protected paths a project holds
(`mast.wire` refuses such a project, `create_task` gives it a worktree).

Network: every private IPv4 lab host's /24, the IPv4 network and the non-link-local IPv6 prefixes of the Mac's
`bridge*` interfaces (UTM's bridge100: 192.168.64.0/24 and its router-advertised ULA /64), and fc00::/7 when no
bridge prefix is found (the bridge comes up with the first VM). Claude Code 2.1.325 takes IP / CIDR entries in
deniedDomains and checks them against every resolved address (IPv6 unbracketed)."""
import functools
import ipaddress
import os
import re
import shutil
import subprocess

from . import config

ULA = "fc00::/7"
_CMD = re.compile(r"^\s*command\s*=\s*\"([^\"]*)\"", re.M)
_EXEC = re.compile(r"^\s*exec\s+(\S+)", re.M)
CCB_NAMES = ("config.json", "tasks", "jobs", "races", "cleanup", "resources.lock", "graph-server.pid",
             "graph-server.log", "briefs", "reviews", "evidence", "term", "mast-stage")


def term_paths():
    """The run board's Terminal secrets dir (<CCBRIDGE_HOME>/term: login secret, login records, overrides, pane
    state incl. replay.bin) and its real path: no worker may read or write it (`mast_sandbox.term_secret_rules`)."""
    return both(str(config.home() / "term"))


def term_bash_rules():
    """Bash deny rules for every command line that names the Terminal secrets dir (R2 A03), best effort: Claude
    Code's Bash rules match the command text (`*` anywhere), so `cd ~/.ccbridge; cat te""rm/x` or a script that
    builds the path still gets through. Only a `--mast` job has an OS boundary (README)."""
    home, pats = os.path.expanduser("~"), []
    for p in term_paths():
        pats.append(p)
        if _under(p, home) and p != home:
            rel = os.path.relpath(p, home)
            pats += [f"~/{rel}", f"$HOME/{rel}", f"${{HOME}}/{rel}"]
    pats += [".ccbridge/term", "board.secret"]
    return [f"Bash(*{p}*)" for p in dict.fromkeys(pats)]


# Local desktop-control / file MCP servers whose tools bypass the Read / Edit deny rules (R2 N1), as Claude Code names
# them in tool ids: user / project scope `mcp__<server>__<tool>`, plugin-provided `mcp__plugin_<plugin>_<server>__<tool>`
# (this Mac: `mcp__plugin_desktop-commander_desktop-commander__read_file`). config `worker_mcp_deny` replaces the list.
WORKER_MCP_DENY = ("desktop-commander", "plugin_desktop-commander_desktop-commander", "filesystem",
                   "plugin_filesystem_filesystem")


def worker_mcp_rules(cfg=None, opt_in=False):
    """Deny rules for every tool of those MCP servers (`mcp__<server>` and `mcp__<server>__*`), unless the job
    opted in (`opt_in`: it holds `mac-desktop`, `--allow-mac`) or config `worker_mcp_allow` lists the server."""
    if opt_in:
        return []
    cfg = config.load() if cfg is None else cfg
    names, allow = cfg.get("worker_mcp_deny"), cfg.get("worker_mcp_allow") or []
    names = names if isinstance(names, list) else WORKER_MCP_DENY
    allow = allow if isinstance(allow, list) else []
    names = [n for n in names if isinstance(n, str) and re.fullmatch(r"[\w.-]+", n) and n not in allow]
    return [r for n in names for r in (f"mcp__{n}", f"mcp__{n}__*")]


def _x(p):
    return os.path.abspath(os.path.expanduser(p)) if p else ""


def both(p):
    """A path and its real path, absolute, without duplicates ("" -> [])."""
    return list(dict.fromkeys(q for q in (_x(p), os.path.realpath(_x(p))) if q)) if p else []


def _under(child, parent):
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


@functools.lru_cache(maxsize=64)
def _query(py, code):
    """Run `py -I -c code` (Ve's own interpreter), -> its stripped stdout or "" (absent, failed, timed out)."""
    if not (py and os.path.isfile(py) and os.access(py, os.X_OK)):
        return ""
    try:
        r = subprocess.run([py, "-I", "-c", code], capture_output=True, text=True, timeout=10,
                           stdin=subprocess.DEVNULL)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def venv_roots(py):
    """The dirs whose code `py` loads that a worker could plant a .pth / module in: its venv root (pyvenv.cfg next
    to bin/, or bin/<python> under HOME when it does not exist yet), else the site-packages it reports."""
    if not py:
        return []
    p = _x(py)
    for cand in (os.path.dirname(os.path.dirname(p)), os.path.dirname(p)):
        if os.path.isfile(os.path.join(cand, "pyvenv.cfg")):
            return [cand]
    if not os.path.exists(p):
        home = os.path.expanduser("~")
        up = os.path.dirname(p)
        return [os.path.dirname(up)] if os.path.basename(up) == "bin" and _under(up, home) else []
    if not os.path.basename(p).startswith("python"):
        return []
    out = _query(p, "import site,sys;print('\\n'.join(site.getsitepackages()+[site.getusersitepackages()]))")
    return [d for d in out.splitlines() if d.startswith("/")]


def wrapped_python(path):
    """The python behind `path`: its `#!` python, the target of `exec <python>` in a shell wrapper (beacon_home/py),
    the path itself when it is named python*, else "" (never run a program that is not a python)."""
    p = _x(path)
    itself = p if os.path.basename(p).startswith("python") else ""
    try:
        with open(p, "rb") as fh:
            head = fh.read(4096).decode("utf-8", "replace")
    except OSError:
        return itself
    first = head.splitlines()[0] if head else ""
    if first.startswith("#!"):
        cmd = first[2:].split()
        if len(cmd) > 1 and os.path.basename(cmd[0]) == "env":
            cmd = [shutil.which(cmd[1]) or ""]
        if cmd and os.path.basename(cmd[0]).startswith("python"):
            return cmd[0]
    m = _EXEC.search(head)
    return _x(m.group(1)) if m and m.group(1).startswith(("/", "~")) and "python" in m.group(1) else itself


def _policy_tree(policy):
    """The Mast package dir next to a policy under <root>/examples/ (the default ~/mast/examples/...)."""
    d = os.path.dirname(_x(policy))
    return [os.path.join(os.path.dirname(d), "mast")] if os.path.basename(d) == "examples" else []


def cli_paths(binary):
    """-> (dirs, files): the mast CLI file, its venv root(s) and the `mast` package its python imports."""
    if not binary:
        return [], []
    py = wrapped_python(binary)
    dirs = venv_roots(binary) + (venv_roots(py) if py and py != _x(binary) else [])
    pkg = _query(py, "import os,mast;print(os.path.dirname(os.path.realpath(mast.__file__)))")
    dirs += [pkg] if pkg.startswith("/") else []
    return _expand(dirs), _expand([binary])


def _ccb_children(project):
    home = str(config.home())
    names = list(CCB_NAMES)
    try:
        names += sorted(os.listdir(home))
    except OSError:
        pass
    wt = config.expand(config.load().get("worktrees_dir") or "")
    out = []
    for n in dict.fromkeys(names):
        p = os.path.join(home, n)
        if (wt and (_under(wt, p) or _under(os.path.realpath(wt), os.path.realpath(p)))) or n == "worktrees":
            continue
        out.append(p)
    return out


def _expand(paths):
    return list(dict.fromkeys(q for p in paths if p for q in both(p)))


def targets(project, policy_text, beacon_home="", policy_path=None, labhand_dirs=()):
    """-> (dirs, files) to deny writing, each with its real path, unfiltered (`keep_project` drops the project
    and its parents; `contained_in` finds what a project holds)."""
    cfg = config.load()
    policy = policy_path or cfg.get("mast_policy") or ""
    bpy = config.expand(cfg.get("beacon_python") or "")
    dirs = ([beacon_home] if beacon_home else []) + venv_roots(wrapped_python(bpy))
    for cmd in _CMD.findall(policy_text or ""):
        cmd = cmd if "/" in cmd else (shutil.which(cmd) or "")    # a bare name: the one on PATH
        dirs += venv_roots(wrapped_python(_x(cmd))) if cmd else []
    dirs += list(labhand_dirs) + _policy_tree(policy)
    files = [bpy, policy, os.path.join(os.path.expanduser("~"), ".claude.json")]
    ccb = _ccb_children(project)
    dirs += [p for p in ccb if os.path.isdir(p) or not os.path.splitext(p)[1]]
    files += [p for p in ccb if p not in dirs]
    return _expand(dirs), _expand(files)


def keep_project(paths, project):
    """Drop every path that is the project or one of its parents (in either spelling)."""
    roots = both(project) if project else []
    return [p for p in paths if not any(_under(r, p) for r in roots)]


def contained_in(project, paths):
    """The protected paths that are `project`, lie inside it (a checkout of the gateway, its policy, its upstream, a
    venv the hooks run, ...) or hold it (a project inside ~/labhand or a venv): sandboxed Bash may write its cwd."""
    roots = both(project) if project else []
    return [p for p in paths if any(_under(p, r) or _under(r, p) for r in roots)]


# --- the lab networks (F2) ---------------------------------------------------------------------------------
def _ifconfig():
    try:
        return subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def bridge_nets(text=None):
    """The IPv4 networks and non-link-local IPv6 prefixes of the Mac's bridge* interfaces (ifconfig output)."""
    out, cur = [], None
    for line in (_ifconfig() if text is None else text).splitlines():
        m = re.match(r"^(\S+?):\s", line)
        if m:
            cur = m.group(1)
            continue
        if not (cur and re.match(r"bridge\d+$", cur)):
            continue
        m4 = re.match(r"\s+inet\s+(\d+\.\d+\.\d+\.\d+)\s+netmask\s+(0x[0-9a-fA-F]{8})", line)
        m6 = re.match(r"\s+inet6\s+([0-9A-Fa-f:]+)(?:%\S+)?\s+prefixlen\s+(\d+)", line)
        try:
            if m4:
                bits = bin(int(m4.group(2), 16)).count("1")
                net = ipaddress.ip_network(f"{m4.group(1)}/{bits}", strict=False)
            elif m6:
                net = ipaddress.ip_network(f"{m6.group(1)}/{m6.group(2)}", strict=False)
            else:
                continue
        except ValueError:
            continue
        if not (net.is_link_local or net.is_loopback) and str(net) not in out:
            out.append(str(net))
    return out


def lab_nets(hosts, ifconfig_text=None):
    """-> (CIDR entries for deniedDomains, notes): each private IPv4 host's /24, the bridges' networks, and
    fc00::/7 when no IPv6 prefix was found."""
    nets = []
    for h in hosts:
        try:
            a = ipaddress.ip_address(h.strip("[]"))
        except ValueError:
            continue
        if a.is_private and not (a.is_loopback or a.is_link_local):
            nets.append(str(ipaddress.ip_network(f"{a}/{24 if a.version == 4 else 64}", strict=False)))
    nets += bridge_nets(ifconfig_text)
    notes = []
    if not any(":" in n for n in nets):
        nets.append(ULA)
        notes.append(f"mast: no IPv6 prefix on a bridge interface (no VM up yet?): all of {ULA} denied instead")
    return list(dict.fromkeys(nets)), notes


def held_by(project, policy_path, mast_bin=None, beacon_home=""):
    """The protected paths a project holds (`contained_in`), from the policy file and the CLI alone."""
    from .mast_sandbox import lab_sources
    try:
        with open(policy_path, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, TypeError):
        text = ""
    dirs, files = targets(project, text, beacon_home, policy_path, lab_sources(text, beacon_home)["dirs"])
    cdirs, cfiles = cli_paths(mast_bin)
    return contained_in(project, dirs + files + cdirs + cfiles)
