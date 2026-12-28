# -*- coding: utf-8 -*-
"""The MCP server `labhand-desktop` (labhand's package `labhand.desktop`): a hidden GNOME session on this machine. Who gets it: an
orchestrator pane (`pane_args`) and the worker of `task new` / `beacon --allow-desktop` (`worker_sandbox.worker_mcp_servers`), nobody else:
every other worker is denied its tools (`deny`), whatever its project or the user registered under that name.

The user's own screen (labhand's `desktop/real.py`): a pane's server has it by `--real`. A worker gets a second, narrow server for it,
`labhand-real` (`--real-only`), only with the hold `desktop` as well (`real_given`); in the box that one runs outside (`realscreen.py`).

The command is the Python of the virtual environment in which the user's registered `labhand` server lives; nothing is registered and no
file of Claude Code is written. Only files are looked at here: nothing is started. In the box the server and its session run INSIDE it
(`box_paths`): `app_open` starts any program, so a server outside would be a way out of the box."""
import glob
import json
import os

from . import config, labcheck, proctree, worker_sandbox

NAME = "labhand-desktop"
REAL = "labhand-real"
HOLD = "desktop"               # one mouse and keyboard: one job at a time
FLAG = "--allow-desktop"
SHELL = "/usr/bin/gnome-shell"
BLOCK = "LABHAND_REAL_BLOCKED"  # labhand's: set in a test run, nothing of it connects to the user's session
EXTENSION = "gnome-shell/extensions/real@labhand/extension.js"      # below the user's data folder


class Refused(OSError):
    """The worker would start without the server its task was given (an OSError: attempted and failed, as `box.BoxError`)."""


def given(meta):
    return bool((meta or {}).get("allow_desktop"))


def real_given(meta):
    """The flag and the hold: a task that gave the hold back has it no more at its next start."""
    return given(meta) and HOLD in (meta.get("holds") or ())


def mark(meta):
    """The board's word for a task or job: "", "desktop", or that with the real screen."""
    return ("desktop (real screen)" if real_given(meta) else "desktop") if given(meta) else ""


def told(meta):
    """What a start and `task show` say of the servers, "" without them."""
    return f"hidden desktop ({NAME})" + (f", the user's real screen ({REAL})" if real_given(meta) else "") if given(meta) else ""


def hint(holds, meta):
    """[] or the line for a hold without its flag."""
    return [f"no desktop tools: --hold {HOLD} alone gives none, {FLAG} is missing"] if HOLD in (holds or ()) and not given(meta) else []


def block(env):
    return {BLOCK: env[BLOCK]} if env.get(BLOCK) else {}


def _venv(program):
    """The virtual environment of a registered server's `program`: its folder, a link's target's, or that of its `#!` line."""
    from . import labside       # here, not above: a start without the box loads no module of it
    first = [program, os.path.realpath(program)]
    try:
        with open(program, "rb") as fh:
            head = fh.readline(1024)
        first += os.fsdecode(head[2:]).split()[:1] if head.startswith(b"#!") else []
    except OSError:
        pass
    return next((v for v in map(labside._venv, first) if v), "")


def _package(venv):
    """The folder of labhand's code as `venv` imports it, when it has the desktop part; else ""."""
    from . import labside
    tops = glob.glob(os.path.join(glob.escape(venv), "lib", "python*", "site-packages")) + labside.checkouts(venv)
    return next((p for p in (os.path.join(t, "labhand") for t in tops)
                 if os.path.isfile(os.path.join(p, "desktop", "__main__.py"))), "")


def look():
    """-> (python, venv, package folder, ""), or ("", "", "", why there is no server)."""
    def no(why):
        return "", "", "", why
    if not proctree._linux():
        return no("the hidden desktop is Linux only")
    reg = labcheck.registered()
    if reg is None:
        return no("no `labhand` MCP server is registered for Claude Code (user scope); `ccbridge doctor`, row `labhand`, has the command")
    exe = labcheck.program(reg.get("command"))
    venv = _venv(exe) if exe else ""
    python = labcheck.program(os.path.join(venv, "bin", "python")) if venv else None
    if not python:
        return no("the registered `labhand` server does not run from a virtual environment with a Python that works")
    package = _package(venv)
    if not package:
        return no("the installed labhand has no hidden desktop (`labhand/desktop`): update labhand")
    return python, venv, package, ""


def _has(package, name):
    return bool(package) and os.path.isfile(os.path.join(package, "desktop", name))


def no_real():
    """Why a worker cannot have the real screen, "" when it can."""
    _python, _venv_dir, package, why = look()
    return why or ("" if _has(package, "real.py") else "the installed labhand has no real screen (`labhand/desktop/real.py`): update labhand, "
                   f"or leave out the hold {HOLD} for the hidden desktop alone")


def entry(system=False):
    """The server's MCP entry, or None. `-I`: a session's working folder is not on the import path (a `labhand` or `mcp` folder in the
    project would run in the server's place), nor is anything PYTHONPATH names. `system`: with the `sys_*` tools, which act on this
    machine itself, and the user's real screen, each when the installed labhand has it (an older one refuses the option: no server at all).
    Only `pane_args` asks."""
    python, _venv_dir, package, _why = look()
    more = [o for o, name in (("--system", "system.py"), ("--real", "real.py")) if system and _has(package, name)]
    return _entry(python, *more) if python else None


def _entry(python, *more):
    return {"type": "stdio", "command": python, "args": ["-I", "-m", "labhand.desktop", *more], "env": block(os.environ) if more else {}}


def real_entry():
    """The entry of the narrow server, or None (`no_real`). Its command comes from `look` alone, never from a task or a project."""
    return None if no_real() else _entry(look()[0], "--real-only")


def pane_args():
    """An orchestrator pane's option ([] without the server), with the system tools and the real screen, not strict: the user's own servers stay. An option
    must follow it (the flag takes a list)."""
    e = entry(system=True)
    return ["--mcp-config", json.dumps({"mcpServers": {NAME: e}}, separators=(",", ":"))] if e else []


def pane_env(env, argv):
    """A pane that got the server (`argv`) loads tools on demand, as every worker does (`worker_sandbox.mcp_env`): Claude Code's default,
    said so that no other default puts the schemas into every turn; a value the user set stays. -> the names added to `env`."""
    if "--mcp-config" not in argv or "ENABLE_TOOL_SEARCH" in env:
        return []
    env["ENABLE_TOOL_SEARCH"] = "true"
    return ["ENABLE_TOOL_SEARCH"]


def deny(meta):
    """Deny rules for the servers' tools: every worker without the flag, and for the real screen without the hold too."""
    return [rule for name, has in ((NAME, given(meta)), (REAL, real_given(meta))) if not has for rule in (f"mcp__{name}", f"mcp__{name}__*")]


def lost(meta, why, name=NAME):
    """Raises for a worker that was given the server and would start without it."""
    if given(meta):
        raise Refused(f"refused: {FLAG}, but the worker would not get the server {name}: {why}")


def servers(meta):
    """{name: entry} of a worker, by its job's flag and hold alone."""
    own = {NAME: entry() if given(meta) else None, REAL: real_entry() if real_given(meta) else None}
    return {n: e for n, e in own.items() if e}


def check(meta, have):
    """`lost` when `have`, the servers a worker starts with, lacks one that it was given."""
    if given(meta) and NAME not in have:
        lost(meta, look()[3])
    if real_given(meta) and REAL not in have:
        lost(meta, no_real(), REAL)


# --- the flag ----------------------------------------------------------------------------------------------------------
def add_arg(p, bare=False):
    if bare:                    # `beacon`: a task has its own --hold
        p.add_argument("--hold", choices=[HOLD], help=f"with {FLAG}: the user's real screen too ({REAL}); refused while another job holds it")
    p.add_argument(FLAG, action="store_true", help=f"the MCP server {NAME}: a hidden desktop of this machine for its worker "
                   "(Linux; never with --allow-labhand, --mast, --untrusted, --req). With --hold desktop also the user's real screen "
                   f"({REAL}): the worker then sees all that is on it and can use the programs open there, the box does not contain "
                   "that: only for our own trusted work")


def refusal(d, cfg):
    """Why a start with task or job data `d` is refused, or None. Asked before a task or a bare job exists and at every later start: the
    holds, the settings and labhand may have changed."""
    if not given(d):
        return None
    from . import box
    from .untrusted import LAB_HOLDS
    lab = sorted(LAB_HOLDS & set(d.get("holds") or ()))
    for bad, what in ((d.get("untrusted") or (d.get("mast_auto") or {}).get("reasons"), "work with untrusted data (--untrusted)"),
                      (d.get("mast"), "--mast"),
                      (d.get("allow_labhand"), "--allow-labhand: a lab job's worker must not act on this machine"),
                      (lab, f"the lab hold {', '.join(lab)}: a lab job's worker must not act on this machine"),
                      (d.get("req"), "--req")):
        if bad:
            return f"refused: {FLAG} does not go with {what}"
    if not worker_sandbox.mcp_trimmed(d, cfg):
        why = "config worker_mcp_trim is false"
    elif worker_sandbox._connectors(d, cfg):
        why = "config worker_claudeai_connectors is true"
    elif worker_sandbox.mcp_opt_in(d):
        why = "a job with --allow-mac or the hold mac-desktop loads its own servers"
    else:
        why = look()[3] or (_shown(*look()[1:3], cfg)[1] if box.on(cfg) else "") or (no_real() if real_given(d) else "")
        return f"refused: {FLAG}: {why}" if why else None
    return f"refused: {FLAG} needs a worker whose MCP servers ccbridge lists: {why}"


def new_refusal(args, holds, cfg):
    """`refusal` for the options of `task new` / `beacon`. An empty `--mast` or `--req` is given too."""
    d = {k: getattr(args, k, None) for k in ("allow_desktop", "allow_labhand", "allow_mac")}
    d.update({k: getattr(args, k, None) is not None for k in ("untrusted", "mast", "req")}, holds=holds)
    return refusal(d, cfg)


# --- the box, doctor ---------------------------------------------------------------------------------------------------
def _parts(top):
    """What a Python needs of its folder `top` (an environment, an installation). Never `top` itself: an environment made in labhand's own
    checkout has the settings and keys beside it."""
    return [p for p in (os.path.join(top, n) for n in ("pyvenv.cfg", "bin", "lib", "lib64")) if os.path.exists(p)]


def _bases(venv):
    """The Pythons behind the environment's own, as they are spelled: each step of the link `bin/python`, and what `pyvenv.cfg` calls
    `home` (the standard library is looked for there)."""
    out, p = [], os.path.join(venv, "bin", "python")
    while os.path.islink(p) and len(out) < 40:
        to = os.readlink(p)
        p = os.path.join(os.path.dirname(p), to) if os.sep not in to else os.path.join(os.path.realpath(os.path.dirname(p)), to)
        out.append(os.path.normpath(p))
    try:
        with open(os.path.join(venv, "pyvenv.cfg"), encoding="utf-8", errors="surrogateescape") as fh:
            keys = [line.partition("=") for line in fh]
    except OSError:
        keys = []
    homes = [v.strip() for k, _, v in keys if k.strip().lower() == "home"]
    return out + [os.path.join(h, "python") for h in homes if os.path.isabs(h) and os.path.isdir(h)]


def _shown(venv, package, cfg):
    """-> (what a box must show for the server, ""), or ([], why it cannot): the environment's parts, labhand's code and, when it lies
    where the box is empty and is none of its tools, the installation of the environment's Python (pyenv's, below the home)."""
    from . import box, labside
    out, seen = _parts(venv) + [package], box.tools(cfg) + _parts(venv)
    empty = [*box.EMPTY, *box.users(), *box.homes()]
    for p in _bases(venv):
        folder = os.path.dirname(p)
        inst = _parts(os.path.dirname(folder)) if os.path.basename(folder) == "bin" else []
        need = [x for q in [folder] + inst for x in (q, os.path.realpath(q))]
        if not any(box.under(x, e) for x in need for e in empty) or all(any(box.under(x, t) for t in seen) for x in need):
            continue
        if not inst:
            return [], f"its Python comes from {p}, which is in no installation (a `bin` folder) that the box can show"
        out += inst
    out = list(dict.fromkeys(out))
    for p in out:
        if box.secret(p):
            return [], f"{p} lies where the box shows nothing"
    keys = [os.path.realpath(os.path.join(top, n)) for top in labside.checkouts(venv) for n in box.SECRET_LINKS]
    bad = next((p for p in out for k in keys if box.under(k, os.path.realpath(p))), "")
    return ([], f"{bad} holds labhand's settings or keys, which the box must not show") if bad else (out, "")


def box_paths(meta, cfg=None):
    """What a box must show, read-only, for the server of a job that has it: the environment and its Python, labhand's code, not the
    checkout around it, which holds its settings and keys."""
    if not given(meta):
        return []
    _python, venv, package, why = look()
    paths, why = ([], why) if why else _shown(venv, package, cfg or config.load())
    if why:
        lost(meta, why)
    return paths


def doctor_row():
    python, _venv_dir, _package_dir, why = look()
    if why:
        return "INFO", NAME, f"{why}. Orchestrator panes start without it and `{FLAG}` is refused"
    if not os.access(SHELL, os.X_OK):
        return "INFO", NAME, f"installed, but {SHELL} is not: no hidden session can start"
    return "OK", NAME, f"hidden desktop for orchestrator panes and `{FLAG}` · {_doctor_real()} · {python} -I -m labhand.desktop"


def _doctor_real():
    """Files only: whether GNOME has the extension switched on, and whether it runs, is `labhand-desktop-real status`."""
    if no_real():
        return "no real screen (an older labhand: update it)"
    there = os.path.exists(os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), EXTENSION))
    return f"real screen for panes and `{FLAG} --hold {HOLD}`, labhand's shell extension " + \
        ("installed" if there else "not installed (no clicks there; the user's `labhand-desktop-real install`)")
