# -*- coding: utf-8 -*-
"""The OS boundary of a --mast worker: Claude Code's Bash sandbox (macOS Seatbelt) plus Read / Edit deny rules.

Deny rules on Bash match the command TEXT (any other spelling passes, pol-rev3 F1-F3); the sandbox is enforced by
the OS on every Bash command and all its children, whatever the spelling. `mast.wire` adds to the project's
`.claude/settings.local.json`, recorded and stripped like its other parts:

  sandbox.enabled true · sandbox.failIfUnavailable true (no sandbox: the session refuses to start) ·
  sandbox.allowUnsandboxedCommands false (no `dangerouslyDisableSandbox` escape)
  sandbox.filesystem.denyRead   labhand's key dir(s), its key file, its .env* files, beacon_home's .env* / .ssh_keys
                                links (and the real path of each); the sandbox denies a path read through a symlink too
  sandbox.filesystem.denyWrite  <run>/mast (policy copy, audit log, taint stores), .mcp.json,
                                .claude/settings.local.json, .claude/settings.json, and what runs OUTSIDE the
                                sandbox (`mast_protect.targets`: beacon_home, the hooks' / upstream's venvs, the
                                source policy and the Mast tree, labhand's dirs, CCBRIDGE_HOME but its worktrees,
                                ~/.claude.json; the mast CLI / its venv / package via `mast.parts`)
  permissions.blockWritesOutsideWorkingDirectories true: Write / Edit refuse every path outside the working dirs
  sandbox.network.deniedDomains the lab hosts (the *_HOST values of labhand's .env, IP literals or names). The sandbox
                                has no raw-TCP path at all (Seatbelt lets a command reach only the sandbox's proxies,
                                so a plain `ssh 192.168.64.5` cannot connect); the deny entries stop the one way left,
                                a client tunnelled through the proxy (ssh ProxyCommand over its SOCKS port).
                                Each host is listed, plus CIDR entries (2.1.325 checks IP / CIDR entries against
                                every resolved address): each private host's /24, the bridge* interfaces' IPv4
                                network and IPv6 prefixes (fc00::/7 when none), plus "*:22" (port 22 on any
                                host). Network restriction is on in a local session (its allowedDomains
                                list is always defined there; unlisted domains are not reachable from a headless
                                worker); ccbridge adds no allowedDomains entry, Ve's own list and WebFetch rules
                                apply.
  permissions.deny              Read(...) / Edit(...) of the same paths in both spellings Claude Code matches
                                (`//absolute`, `~/home-relative`; project files also `/project-relative`): the sandbox
                                covers Bash only, not the built-in Read / Edit / Write tools.

What it cannot do (README says so): MCP servers (Mast and its labhand upstream) run outside the sandbox, which is
what lets the gateway work; an `excludedCommands` entry in Ve's user or the project's settings still exempts a
command (ccbridge never removes a setting of his: `wire` warns when one is set)."""
import json
import os
import re

from . import mast_protect

HOME = "~"
SSH_PORT = "*:22"        # deniedDomains' port form (2.1.325 schema: "*:22"): no ssh through the proxy to any host
_HOST_RE = re.compile(r"^\s*(?:export\s+)?([A-Z0-9_]*HOST[A-Z0-9_]*)\s*=\s*['\"]?([^'\"#\s]+)")
_HOST_OK = re.compile(r"^[A-Za-z0-9.\-]+$|^\[?[0-9A-Fa-f:]+\]?$")
_TOML_PATH = re.compile(r"^\s*(cwd|LABHAND_ENV|LABHAND_SSH_KEY)\s*=\s*\"([^\"]*)\"", re.M)


def _x(p):
    return os.path.abspath(os.path.expanduser(p)) if p else ""


def _both(p):
    """A path and its real path (a symlinked home, /tmp -> /private/tmp), absolute, without duplicates."""
    return list(dict.fromkeys(q for q in (_x(p), os.path.realpath(_x(p))) if q))


def _labhand_conf():
    """The user-scope labhand MCP server of ~/.claude.json (cwd / env), {} when absent or unreadable."""
    try:
        with open(os.path.expanduser("~/.claude.json"), encoding="utf-8") as fh:
            srv = (json.load(fh).get("mcpServers") or {}).get("labhand") or {}
        return srv if isinstance(srv, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def lab_sources(policy_text, beacon_home=""):
    """-> {"dirs": labhand dirs, "keys": SSH key files, "envs": .env files, "links": beacon_home's links}."""
    found = {k: v for k, v in _TOML_PATH.findall(policy_text or "")}
    srv = _labhand_conf()
    env = srv.get("env") if isinstance(srv.get("env"), dict) else {}
    dirs = [HOME + "/labhand", found.get("cwd", ""), srv.get("cwd") or ""]
    keys = [found.get("LABHAND_SSH_KEY", ""), env.get("LABHAND_SSH_KEY") or ""]
    envs = [found.get("LABHAND_ENV", ""), env.get("LABHAND_ENV") or ""]
    links = []
    if beacon_home:
        links = [os.path.join(beacon_home, ".ssh_keys"), os.path.join(beacon_home, ".env")]
    clean = lambda xs: list(dict.fromkeys(_x(x) for x in xs if isinstance(x, str) and x.strip()))
    return {"dirs": clean(dirs), "keys": clean(keys), "envs": clean(envs), "links": clean(links)}


def secrets(src):
    """-> (dirs, files) to deny reading: key dirs, key files, .env* patterns, each with its real path."""
    dirs, files = [], []
    for d in src["dirs"]:
        dirs += _both(os.path.join(d, ".ssh_keys"))
        files += [os.path.join(p, ".env*") for p in _both(d)]
    for k in src["keys"]:
        dirs += _both(os.path.dirname(k))
        files += _both(k)
    for e in src["envs"]:
        files += _both(e) + [os.path.join(os.path.dirname(p), ".env*") for p in _both(e)]
    for link in src["links"]:
        if os.path.basename(link) == ".ssh_keys":
            dirs += _both(link)
        else:
            files += [os.path.join(os.path.dirname(link), ".env*")] + _both(link)
    return list(dict.fromkeys(dirs)), list(dict.fromkeys(f for f in files if f not in dirs))


def lab_hosts(src):
    """The *_HOST values of labhand's .env files (an IP literal or a host name each), in file order."""
    out = []
    for path in dict.fromkeys(src["envs"] + [os.path.join(d, ".env") for d in src["dirs"]]):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = _HOST_RE.match(line)
                    host = m.group(2).split("@")[-1] if m else ""
                    if host and _HOST_OK.match(host) and host not in out:
                        out.append(host)
        except OSError:
            continue
    return out


def _home_form(p):
    home = os.path.expanduser("~")
    return "~" + p[len(home):] if p.startswith(home + os.sep) else None


def _rule_paths(p, project=None):
    """Every spelling Claude Code matches for an absolute path in a project settings file."""
    out = ["/" + p if p.startswith("/") else p]                 # //absolute
    h = _home_form(p)
    if h:
        out.append(h)
    for root in (_both(project) if project else []):
        if p.startswith(root + os.sep):
            out.append(p[len(root):])                           # /project-relative
    return out


def spec(project, run, policy_text, beacon_home="", policy_path=None, mast_bin=None):
    """-> {"sandbox": [(key path, value, kind)], "deny": [rules], "hosts": [...], "nets": [CIDR], "held": [paths
    the project holds that run unsandboxed: `mast.wire` refuses], "project", "notes": [...]}. `policy_path`: the
    source policy (default: config `mast_policy`); `mast_bin`: the CLI (its write denies come from `mast.parts`)."""
    src = lab_sources(policy_text, beacon_home)
    sdirs, sfiles = secrets(src)
    tdirs = mast_protect.term_paths()                           # Terminal secrets: no read, no write
    sdirs = list(dict.fromkeys(sdirs + tdirs))
    hosts = lab_hosts(src)
    nets, net_notes = mast_protect.lab_nets(hosts)
    pdirs, pfiles = mast_protect.targets(project, policy_text, beacon_home, policy_path, src["dirs"])
    cdirs, cfiles = mast_protect.cli_paths(mast_bin)
    held = mast_protect.contained_in(project, pdirs + pfiles + cdirs + cfiles)
    wdirs = list(dict.fromkeys(_both(os.path.join(run, "mast")) + mast_protect.keep_project(pdirs + tdirs, project)))
    wfiles = mast_protect.keep_project(pfiles, project)
    for rel in (".mcp.json", os.path.join(".claude", "settings.local.json"), os.path.join(".claude", "settings.json")):
        wfiles += _both(os.path.join(project, rel))
    wfiles = [f for f in dict.fromkeys(wfiles) if f not in wdirs]
    sb = [(("sandbox", "enabled"), True, "set"), (("sandbox", "failIfUnavailable"), True, "set"),
          (("sandbox", "allowUnsandboxedCommands"), False, "set"),
          (("permissions", "blockWritesOutsideWorkingDirectories"), True, "set")]
    sb += [(("sandbox", "filesystem", "denyRead"), p, "item") for p in sdirs + sfiles]
    sb += [(("sandbox", "filesystem", "denyWrite"), p, "item") for p in wdirs + wfiles]
    sb += [(("sandbox", "network", "deniedDomains"), h, "item") for h in dict.fromkeys(hosts + nets + [SSH_PORT])]
    deny = []
    for d in sdirs:
        for r in _rule_paths(d):
            deny += [f"Read({r})", f"Read({r}/**)", f"Edit({r})", f"Edit({r}/**)"]
    for f in sfiles:
        for r in _rule_paths(f):
            deny += [f"Read({r})", f"Edit({r})"]
    for d in wdirs:
        for r in _rule_paths(d, project):
            deny += [f"Edit({r})", f"Edit({r}/**)"]
    for f in wfiles:
        deny += [f"Edit({r})" for r in _rule_paths(f, project)]
    notes = net_notes + ([] if hosts else ["mast: WARNING: no lab host found in labhand's .env (*_HOST=): only the "
                                           "bridge networks are denied"])
    for where, ex in user_excluded(project):
        notes.append(f"mast: WARNING: {where} sets sandbox.excludedCommands " + ", ".join(map(str, ex[:5]))
                     + ": those commands run outside the sandbox (ccbridge does not remove a setting of yours)")
    return {"sandbox": sb, "deny": list(dict.fromkeys(deny)), "hosts": hosts, "nets": nets, "held": held,
            "project": project, "notes": notes}


def term_secret_rules():
    """Read / Edit deny rules for the Terminal secrets dir (`mast_protect.term_paths`), every spelling; Claude Code's
    Edit rules cover every built-in file-editing tool (Write included). Bash: `mast_protect.term_bash_rules`, best
    effort only; a non-sandboxed worker running as Ve can still read the files (README says so)."""
    out = []
    for d in mast_protect.term_paths():
        for r in _rule_paths(d):
            out += [f"Read({r})", f"Read({r}/**)", f"Edit({r})", f"Edit({r}/**)"]
    return list(dict.fromkeys(out))


def worker_settings(mcp_opt_in=False, bash_hook=None, own_path=None):
    """The `--settings` JSON every worker session gets (`runner`): deny rules only, never an allow or a mode: the
    Terminal secrets dir (Read / Edit / Bash) and the desktop / file MCP servers (`mast_protect.worker_mcp_rules`,
    R2 N1) unless the job opted in. `bash_hook`: a PreToolUse command hook for Bash (the A/B feature `logfilter`:
    the line the coach's `logfilter hook-command` printed, which never exits 2); then written to a file
    (`write_worker_settings`) that the hook reads for these deny rules, the file `own_path` denied too (Read is
    allowed: the hook and the worker may read it)."""
    deny = term_secret_rules() + mast_protect.term_bash_rules() + mast_protect.worker_mcp_rules(opt_in=mcp_opt_in)
    if own_path:
        home = _home_form(own_path)
        deny += [f"{tool}({r})" for r in _rule_paths(own_path) for tool in ("Edit", "Write")] + \
            [f"Bash(*{p}*)" for p in [own_path] + ([home, "$HOME" + home[1:]] if home else [])]
    out = {"permissions": {"deny": deny}}
    if bash_hook:
        out["hooks"] = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": bash_hook}]}]}
    return json.dumps(out, separators=(",", ":"))


def write_worker_settings(path, mcp_opt_in, bash_hook):
    """`worker_settings` with the hook into `path` (0600, atomically, never through a link planted at the temp
    name) -> path. Written by `logfilter_file` and again by the runner at each job start: a worker's edit of the
    file never reaches a later session."""
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(worker_settings(mcp_opt_in, bash_hook, own_path=path))
    os.replace(tmp, path)
    return path


def logfilter_file(co, path, logs, mcp_opt_in):
    """A/B feature logfilter: the coach's `logfilter hook-command` line (`co`: `config.coach`) as the PreToolUse Bash
    hook of the worker settings file `path` (full logs in `logs`) -> (hook line, None), or (None, why not)."""
    from . import config
    r = config.coach_run(co, ["logfilter", "hook-command", "--log-dir", logs, "--settings-file", path], timeout=60)
    line = (r.stdout or "").strip() if r is not None and r.returncode == 0 else ""
    if not line or "\n" in line:
        return None, (config.coach_failed("logfilter hook-command", r) if not line else
                      "`logfilter hook-command` printed more than one line")
    write_worker_settings(path, mcp_opt_in, line)
    return line, None


def write_guard(dirs, files, project=None):
    """Write denies for dirs / files (sandbox denyWrite + Edit rules), never the project or a parent of it."""
    dirs, files = mast_protect.keep_project(dirs, project), mast_protect.keep_project(files, project)
    deny = []
    for d in dirs:
        for r in _rule_paths(d, project):
            deny += [f"Edit({r})", f"Edit({r}/**)"]
    for f in files:
        deny += [f"Edit({r})" for r in _rule_paths(f, project)]
    return {"sandbox": [(("sandbox", "filesystem", "denyWrite"), p, "item") for p in dirs + files], "deny": deny}


def user_excluded(project=None):
    """-> [(file, sandbox.excludedCommands)] of Ve's user settings and the project's settings files (they exempt
    commands from the sandbox), only those that set a non-empty list."""
    files = [os.path.join("~", ".claude", "settings.json")]
    if project:
        files += [os.path.join(project, ".claude", n) for n in ("settings.json", "settings.local.json")]
    out = []
    for f in files:
        try:
            with open(os.path.expanduser(f), encoding="utf-8") as fh:
                ex = ((json.load(fh).get("sandbox") or {}).get("excludedCommands")) or []
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(ex, list) and ex:
            out.append((f, ex))
    return out


def mcp_opt_in(meta):
    """A job holding `mac-desktop` (`--allow-mac`: this Mac's desktop, chosen explicitly) keeps the desktop MCP tools."""
    return bool(meta.get("allow_mac")) or "mac-desktop" in (meta.get("holds") or [])


# --- the worker's MCP servers (G-9 T4): every MCP tool's schema rides in every turn ------------------------------
# config worker_mcp_trim (default true): `--strict-mcp-config --mcp-config JSON` holding the project's .mcp.json
# servers that the project enabled (beacon; mast / labhand-mac when the task wired them) plus the user-scope
# `labhand` only for --allow-labhand without --mast (Mast starts its own upstream, the direct tools are denied); so
# no other user-scope server, no plugin server and no claude.ai connector. Not strict: a job holding `mac-desktop`
# (keeps the desktop plugin, `mcp_opt_in`) or asking for connectors (config worker_claudeai_connectors). Env of every
# trimmed job: ENABLE_TOOL_SEARCH=true (deferred schemas, also in -p) and ENABLE_CLAUDEAI_MCP_SERVERS=false unless
# connectors are asked for. Switches read from Claude Code 2.1.337's binary (2026-12-06). `strict_mcp` jobs (token
# audit) stay as they were.
LABHAND = "labhand"


def mcp_trimmed(meta, cfg):
    return not meta.get("strict_mcp") and cfg.get("worker_mcp_trim", True) is not False


def _connectors(meta, cfg):
    return meta.get("claudeai_connectors") is True or cfg.get("worker_claudeai_connectors") is True


def _read_obj(path):
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _names(srcs, key):
    return {n for x in srcs if isinstance(x.get(key), list) for n in x[key] if isinstance(n, str)}


def worker_mcp_servers(meta):
    """{name: entry} a trimmed worker loads. A project server counts only when enabled the way Claude Code enables
    it (enabledMcpjsonServers / enableAllProjectMcpServers, minus disabledMcpjsonServers). ~/.claude.json: read only."""
    cwd, cdir = meta.get("cwd") or ".", os.environ.get("CLAUDE_CONFIG_DIR")
    user = _read_obj(os.path.join(cdir, ".claude.json") if cdir else "~/.claude.json")
    projects = user.get("projects") if isinstance(user.get("projects"), dict) else {}
    # enabling counts from local / user sources only: a repo's committed .claude/settings.json could enable itself
    srcs = [_read_obj(os.path.join(cwd, ".claude", "settings.local.json")), projects.get(cwd),
            projects.get(os.path.realpath(cwd)), _read_obj("~/.claude/settings.json")]
    srcs = [x for x in srcs if isinstance(x, dict)]
    shared = _read_obj(os.path.join(cwd, ".claude", "settings.json"))
    on, off = _names(srcs, "enabledMcpjsonServers"), _names(srcs + [shared], "disabledMcpjsonServers")
    every = any(x.get("enableAllProjectMcpServers") is True for x in srcs)
    proj = _read_obj(os.path.join(cwd, ".mcp.json")).get("mcpServers")
    # beacon's setup rewrites the project's `beacon` entry at every job start but never enables it (workers are
    # denied editing that file): a beacon run, or a tree whose local settings allow mcp__beacon (that setup's
    # shape), keeps it; every other project server keeps the rule above (G-9 T4-fix)
    allow = {a for x in srcs if isinstance(x.get("permissions"), dict)
             and isinstance(x["permissions"].get("allow"), list) for a in x["permissions"]["allow"]}
    if meta.get("beacon_run") or "mcp__beacon" in allow or "mcp__beacon__*" in allow:
        on.add("beacon")
    out = {n: e for n, e in (proj if isinstance(proj, dict) else {}).items()
           if isinstance(e, dict) and (every or n in on) and n not in off}
    lab = user.get("mcpServers").get(LABHAND) if isinstance(user.get("mcpServers"), dict) else None
    if meta.get("allow_labhand") and not meta.get("mast") and isinstance(lab, dict):
        out.setdefault(LABHAND, lab)
    return out


def mcp_args(meta, cfg):
    """The MCP part of a worker's claude argv ([] when not trimmed)."""
    if not mcp_trimmed(meta, cfg) or mcp_opt_in(meta) or _connectors(meta, cfg):
        return []
    servers = worker_mcp_servers(meta)
    conf = json.dumps({"mcpServers": servers}, separators=(",", ":"))
    return ["--strict-mcp-config"] + (["--mcp-config", conf] if servers else [])


def strips_beacon(args):
    """True when MCP args are strict but their --mcp-config lacks `beacon`: a `beacon watch` worker would have no
    ledger tools (G-9 T4-fix), so the runner falls back to the untrimmed command."""
    if "--strict-mcp-config" not in args:
        return False
    try:
        conf = json.loads(args[args.index("--mcp-config") + 1])
    except (IndexError, ValueError):
        return True
    return not isinstance(conf, dict) or "beacon" not in (conf.get("mcpServers") or {})


def mcp_env(meta, cfg):
    """On top of child_env for a trimmed job's claude (beacon watch passes its env on to claude)."""
    if not mcp_trimmed(meta, cfg):
        return {}
    return dict({"ENABLE_TOOL_SEARCH": "true"}, **({} if _connectors(meta, cfg) else
                                                  {"ENABLE_CLAUDEAI_MCP_SERVERS": "false"}))
