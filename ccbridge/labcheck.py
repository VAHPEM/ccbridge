# -*- coding: utf-8 -*-
"""Is labhand (the lab's MCP server) connected? doctor's row `labhand`, and the refusal of a start whose worker would
get the lab tools directly (`--allow-labhand` without Mast) while no `labhand` server is registered: beacon's setup
would allow tools that do not exist.

Only files are looked at: nothing is started, no lab machine contacted. What a text shows are this machine's own paths,
found here; a registered value (command, arguments, env) is shown only once it is known to be an existing program, since
it may hold an address or user name of the lab."""
import glob
import json
import os
import shlex
import shutil

from . import config, siblings, worktree
from .worker_sandbox import LABHAND, _read_obj, user_config, worker_mcp_servers

SERVER = "labhand-mcp"                  # the program labhand's package installs
LINKS = (".env", ".ssh_keys")           # beacon_home's links into the labhand checkout (`cli_frozen` makes them)
CLONE = "git clone https://github.com/VAHPEM/labhand.git"


def registered(where=None):
    """The user-scope `labhand` entry of Claude Code's config, of the account of `where` (`accounts.of`; None: main), or None."""
    servers = user_config(where).get("mcpServers")
    entry = servers.get(LABHAND) if isinstance(servers, dict) else None
    return entry if isinstance(entry, dict) else None


def checkout(cfg):
    """The labhand checkout (config `frozen_source`, else the one beside ccbridge's / in home), or None."""
    for p in (cfg.get("frozen_source"), siblings.locate("~/labhand")):
        d = os.path.realpath(config.expand(p)) if p else ""
        if d and os.path.isdir(os.path.join(d, "labhand")):
            return d
    return None


def program(cmd):
    """The path of the program `cmd` names when it can be started, else None: an executable file whose `#!` interpreter
    exists too (an environment copied from another machine keeps scripts that name that machine's python)."""
    if not isinstance(cmd, str) or not cmd:
        return None
    path = cmd if os.path.isabs(cmd) else shutil.which(cmd) if os.sep not in cmd else None
    if not path or not os.path.isfile(path) or not os.access(path, os.X_OK):
        return None
    try:
        with open(path, "rb") as fh:
            head = fh.readline(1024)
    except OSError:                     # executable, not readable: it can be started
        return path
    words = os.fsdecode(head[2:]).split() if head.startswith(b"#!") else []
    return None if words and not os.path.exists(words[0]) else path


def _found_server(top):
    """An installed `labhand-mcp` of this machine, or None."""
    envs = os.path.expanduser("~/venvs")
    for p in [os.path.join(envs, "lab", "bin", SERVER), os.path.join(top, ".venv", "bin", SERVER),
              *sorted(glob.glob(os.path.join(glob.escape(envs), "*", "bin", SERVER))), SERVER]:
        path = program(p)
        if path:
            return path
    return None


def register_command(cfg, entry=None):
    """The shell command that registers labhand, with this machine's paths; what must exist first (the checkout, its
    Python environment) comes before it, and so does the removal of a registered `entry`: `claude mcp add` refuses a
    name that is taken."""
    top, steps = checkout(cfg), []
    if not top:
        top = os.path.expanduser("~/labhand")
        steps.append(f"{CLONE} {shlex.quote(top)}")
    exe = _found_server(top)
    if not exe:
        env = os.path.expanduser("~/venvs/lab")
        exe = os.path.join(env, "bin", SERVER)
        steps += [f"python3 -m venv {shlex.quote(env)}",
                  f"{shlex.quote(os.path.join(env, 'bin', 'pip'))} install -e {shlex.quote(top + '[mcp]')}"]
    if entry is not None:
        steps.append(f"claude mcp remove --scope user {LABHAND}")
    steps.append(f"claude mcp add --scope user {LABHAND} -e {shlex.quote('LABHAND_ENV=' + os.path.join(top, '.env'))} "
                 f"-- {shlex.quote(exe)}")
    return " && ".join(steps)


def _in_new_worktree(repo, commit, links):
    """A `read` for `worker_mcp_servers`: the project's JSON files as a new worktree of `repo` at `commit` holds them:
    committed, or symlinked from the checkout (itself or a folder it is in) because `links` names it."""
    linked = worktree.would_link(repo, commit, links)

    def read(name):
        if any(name == x or name.startswith(x + "/") for x in linked):
            return _read_obj(os.path.join(repo, name))
        try:
            d = json.loads(worktree.git(["cat-file", "blob", f"{commit}:{name}"], repo).stdout)
        except (worktree.GitError, ValueError):
            return {}
        return d if isinstance(d, dict) else {}
    return read


def refusal(allow_labhand, mast, cwd=None, new_worktree=False, base=None, links=()):
    """Why a start is refused, or None. With Mast in front nothing is asked: Mast starts labhand itself. `cwd`: the
    folder the worker runs in, whose own enabled MCP file may provide labhand. `new_worktree`: it will run in a worktree
    still to be made of the repo `cwd` at `base` (default HEAD). That holds the committed files and the untracked ones
    `links` names (config `worktree_links`, --link): the checkout's other untracked files and its `projects` entry do
    not count there, the user's own settings do."""
    if not allow_labhand or mast or registered(cwd) is not None:
        return None
    cfg = config.load()
    if cwd:
        folder = os.path.join(config.expand(cfg["worktrees_dir"]), "new") if new_worktree else cwd
        read = _in_new_worktree(cwd, base or "HEAD", links) if new_worktree else None
        if LABHAND in worker_mcp_servers({"cwd": folder, "repo": cwd, "allow_labhand": True}, read):
            return None
    where = ("a new worktree would have none enabled (it gets only committed and linked files)" if new_worktree
             else "none is enabled in the folder it runs in")
    return ("refused: --allow-labhand without Mast, but no `labhand` MCP server is registered for Claude Code (user "
            f"scope) and {where}: the worker would have no lab tools. Register it: {register_command(cfg)}")


def _settings_file(entry, top):
    """The settings file the registered server reads, as labhand picks it (labhand's `hosts.env_path`)."""
    env = entry.get("env") if isinstance(entry.get("env"), dict) else {}
    value = env.get("LABHAND_ENV") or env.get("DUALVM_ENV")
    return value if isinstance(value, str) else os.path.join(top, ".env")


def _dead(home):
    return [n for n in LINKS if not os.path.exists(os.path.join(home, n))]


def _checkout_part(top, entry, home):
    """(what is missing, the commands that repair it, what the user does by hand) of the two things only the user can
    fill in, each only where it is needed: by the registered server (or the one to register), or as the target of a
    link beacon_home lacks."""
    wrong, fixes, hand = [], [], []
    env, keys = (os.path.join(top, n) for n in LINKS)
    used = os.path.realpath(_settings_file(entry, top)) if entry is not None else os.path.realpath(env)
    if not os.path.isfile(env) and (".env" in _dead(home) or used == os.path.realpath(env)):
        example = env + ".example"
        wrong.append(f"{env} does not exist")
        if os.path.isfile(example):
            fixes.append(f"cp {shlex.quote(example)} {shlex.quote(env)}")
            hand.append(f"after the repair fill in the lab's hosts in {env} (labhand's README, Configure)")
        else:
            hand.append(f"before the repair write {env} with the lab's hosts (labhand's README, Configure)")
    if not os.path.exists(keys) and ".ssh_keys" in _dead(home):
        wrong.append(f"{keys} does not exist")
        fixes.append(f"mkdir -m 700 {shlex.quote(keys)}")
        hand.append(f"after the repair put the lab's SSH key into {keys}")
    return wrong, fixes, hand


def _server_part(cfg, top, entry, exe):
    if entry is None:
        wrong = ["no `labhand` MCP server is registered for Claude Code (user scope)"]
    else:
        wrong = [] if exe else ["the registered server's command does not exist or cannot be started"]
        used = _settings_file(entry, top)       # the checkout's own missing one: `_checkout_part` says it
        if not os.path.isfile(used) and os.path.realpath(used) != os.path.realpath(os.path.join(top, ".env")):
            wrong.append("the settings file the registered server names (LABHAND_ENV) does not exist")
    return wrong, [register_command(cfg, entry)] if wrong else [], []


def _beacon_part(cfg, top, home):
    dead = _dead(home)
    if not dead:
        return [], [], []
    source = os.path.realpath(config.expand(cfg.get("frozen_source") or siblings.locate("~/labhand")))
    return [f"{home} has no working {' / '.join(dead)}, so beacon's VM check cannot find the lab"], \
        [("" if os.path.isdir(home) else f"mkdir -p {shlex.quote(home)} && ") + "ccbridge refresh-frozen"
         + ("" if source == top else f" --source {shlex.quote(top)}")], []


def doctor_row(cfg):
    """-> (level, "labhand", detail): OK, WARN with what is missing, INFO without a checkout. All after `Repair: ` is
    one command line a shell takes as it is; what is left to do by hand is said before it."""
    top = checkout(cfg)
    if not top:
        return "INFO", LABHAND, "no labhand checkout on this machine (config frozen_source, ~/labhand): no lab tools"
    entry, home = registered(), config.expand(cfg["beacon_home"])
    exe = program(entry.get("command")) if entry is not None else None
    parts = [_checkout_part(top, entry, home), _server_part(cfg, top, entry, exe), _beacon_part(cfg, top, home)]
    wrong, fixes, hand = ([x for p in parts for x in p[i]] for i in range(3))
    if wrong:
        return "WARN", LABHAND, ("; ".join(wrong) + (f". By hand: {'; '.join(hand)}" if hand else "")
                                 + (f". Repair: {' && '.join(fixes)}" if fixes else ""))
    return "OK", LABHAND, f"registered (user scope) · {exe} · its settings file, {home}'s {' and '.join(LINKS)} exist"
