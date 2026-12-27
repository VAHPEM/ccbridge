# -*- coding: utf-8 -*-
"""The settings EVERY worker gets (not Mast): `--settings` deny rules (Terminal secrets dir, desktop / file MCP
servers), the A/B logfilter hook file, and the MCP trimming of a worker's argv / env (G-9 T4). Moved here from
`mast_sandbox` / `mast_protect` (which re-export every name) so core starts a worker without a `mast*` module.
Imports only `config` and the standard library; never a `mast*` module."""
import json
import os
import re

from . import apikey, config, leanstart, repoid

CCB_NAMES = ("config.json", "tasks", "jobs", "races", "cleanup", "resources.lock",
             "graph-server.log", "briefs", "reviews", "evidence", "term", "mast-stage", "run", os.path.basename(apikey.path()))


def _x(p):
    return os.path.abspath(os.path.expanduser(p)) if p else ""


def both(p):
    """A path and its real path, absolute, without duplicates ("" -> [])."""
    return list(dict.fromkeys(q for q in (_x(p), os.path.realpath(_x(p))) if q)) if p else []


def _under(child, parent):
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def _home_form(p):
    home = os.path.expanduser("~")
    return "~" + p[len(home):] if p.startswith(home + os.sep) else None


def _rule_paths(p, project=None):
    """Every spelling Claude Code matches for an absolute path in a project settings file."""
    out = ["/" + p if p.startswith("/") else p]                 # //absolute
    h = _home_form(p)
    if h:
        out.append(h)
    for root in (both(project) if project else []):
        if p.startswith(root + os.sep):
            out.append(p[len(root):])                           # /project-relative
    return out


def term_paths():
    """The run board's Terminal secrets dir (<CCBRIDGE_HOME>/term: login secret, login records, overrides, pane
    state incl. replay.bin) and its real path: no worker may read or write it (`term_secret_rules`)."""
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


def term_secret_rules():
    """Read / Edit deny rules for the Terminal secrets dir (`term_paths`), every spelling; Claude Code's
    Edit rules cover every built-in file-editing tool (Write included). Bash: `term_bash_rules`, best
    effort only; a non-sandboxed worker running as Ve can still read the files (README says so)."""
    out = []
    for d in term_paths():
        for r in _rule_paths(d):
            out += [f"Read({r})", f"Read({r}/**)", f"Edit({r})", f"Edit({r}/**)"]
    return list(dict.fromkeys(out))


def relay_rules():
    """Deny rules against a forged "Ve via Overview:" relay by same-uid writes (`overview_relay`): no worker edits
    the orchestrator messages (<home>/orch), the questions for Ve (<home>/askq), the relay once-store (<home>/overview) or a Claude Code transcript
    (<config dir>/projects/**/*.jsonl; the memory folders there stay writable). Bash, best effort (command text can
    never be complete: --mast is the OS boundary), writes only, reads stay allowed: a write op (`WRITE_OPS`) before a
    dir of theirs (any spelling) or, after `.ccbridge`, `orch/messages.jsonl` / `overview/relayed.json` (a repo's own
    messages.jsonl stays writable), or a dir, then `&&` / `;`, then a write op (`cd <dir> && printf >> file`)."""
    from . import termlaunch
    out, names = [], [".ccbridge/orch", ".ccbridge/askq", ".ccbridge/overview", ".claude/projects"]   # store names only with a path
    for d in [x for n in ("orch", "askq", "overview") for x in both(str(config.home() / n))]:
        out += [f"{t}({r}{s})" for r in _rule_paths(d) for t in ("Edit", "Write") for s in ("", "/**")]
        names += [d] + [q for q in [_home_form(d)] if q]
    for root in both(str(termlaunch._claude_config_dir() / "projects")):
        out += [f"{t}({r}/**/*.jsonl)" for r in _rule_paths(root) for t in ("Edit", "Write")]
        names += [root] + [q for q in [_home_form(root)] if q]
    for n in dict.fromkeys(names):
        out += [f"Bash(*{w}*{n}*)" for w in WRITE_OPS]
        out += [f"Bash(*{n}*{s}*{w}*)" for s in ("&&", ";") for w in WRITE_OPS[:5]]
    for n in ("orch/messages.jsonl", "overview/relayed.json"):       # `cd ~/.ccbridge && printf >> orch/...`
        out += [f"Bash(*.ccbridge*{w}*{n}*)" for w in WRITE_OPS]
    return list(dict.fromkeys(out))


WRITE_OPS = (">", "tee ", "cp ", "mv ", "rm ", "dd ", "ln ", "install ", "truncate ", "sed -i", "rsync ", "touch ",
             "unlink ")


def bash_max_chars(repo, cfg=None):
    """Config `worker_bash_max_output` (repo name -> chars) for `repo` -> the `bashOutputMaxChars` cap; 0 = off
    (repo not listed, or a value not an int in 4000..128000)."""
    n = repoid.setting((config.load() if cfg is None else cfg).get("worker_bash_max_output"), repo, 0, strict=False)
    return n if type(n) is int and 4000 <= n <= 128000 else 0


def worker_settings(mcp_opt_in=False, bash_hook=None, own_path=None, repo=None, api_helper=None, meta=None):
    """The `--settings` JSON every worker session gets (`runner`): deny rules only, never an allow or a mode: the
    Terminal secrets dir (Read / Edit / Bash) and the desktop / file MCP servers (`worker_mcp_rules`,
    R2 N1) unless the job opted in. `bash_hook`: a PreToolUse command hook for Bash (the A/B feature `logfilter`:
    the line the coach's `logfilter hook-command` printed, which never exits 2); then written to a file
    (`write_worker_settings`) that the hook reads for these deny rules, the file `own_path` denied too (Read is
    allowed: the hook and the worker may read it). `repo`: the job's repo (`meta["repo"]`): its config cap
    (`bash_max_chars`), above 0, is `bashOutputMaxChars` in the JSON. `api_helper`: `apiKeyHelper` (`billing`; Claude
    Code runs it, not the Bash tool, whose reads of the stored key are denied: best effort, Mast is the only OS boundary). `meta`: the job's
    meta, for what its role leaves out (`leanstart.job_settings`; None: a plain worker's)."""
    from . import desk
    deny = term_secret_rules() + term_bash_rules() + worker_mcp_rules(opt_in=mcp_opt_in) + desk.deny(meta) + \
        [f"{t}({r})" for r in _rule_paths(str(config.home() / "launchlog.jsonl")) for t in ("Edit", "Write")] + \
        ["Bash(*launchlog.jsonl*)"] + relay_rules() + \
        [f"Bash(*{p}*)" for p in (*apikey.deny_bash(), "find-generic-password", "dump-keychain")] + \
        [f"{t}({r})" for p in apikey.paths() for r in _rule_paths(p) for t in ("Read", "Edit")]   # the API key: best effort
    if own_path:
        home = _home_form(own_path)
        deny += [f"{tool}({r})" for r in _rule_paths(own_path) for tool in ("Edit", "Write")] + \
            [f"Bash(*{p}*)" for p in [own_path] + ([home, "$HOME" + home[1:]] if home else [])]
    out = dict(leanstart.job_settings(meta or {}), permissions={"deny": deny})
    cap = bash_max_chars(repo)
    if cap:
        out["bashOutputMaxChars"] = cap
    if api_helper:
        out["apiKeyHelper"] = api_helper
    log = [launchlog_hook("job")]          # launchctl labels for Stop all (`launchlog`); with logfilter: both run
    out["hooks"] = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": h}]}
                                   for h in ([bash_hook] if bash_hook else []) + log]}
    for event in ("PostToolUse", "PostToolUseFailure"):     # the launch log records what the call newly loaded
        out["hooks"][event] = [{"matcher": "Bash", "hooks": [{"type": "command", "command": log[0]}]}]
    return json.dumps(out, separators=(",", ":"))


def launchlog_hook(who, *more):
    """The PreToolUse Bash hook that records launchctl submit / bootstrap / load labels (`launchlog`)."""
    import shlex
    import sys
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "launchlog.py")
    rec = str(config.home() / "launchlog.jsonl")
    return " ".join([shlex.quote(sys.executable), "-I", "-S", shlex.quote(script), shlex.quote(rec), who, *more])


def write_worker_settings(path, mcp_opt_in, bash_hook, repo=None, api_helper=None, meta=None):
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
        fh.write(worker_settings(mcp_opt_in, bash_hook, own_path=path, repo=repo, api_helper=api_helper,
                                 meta=meta))
    os.replace(tmp, path)
    return path


def logfilter_file(co, path, logs, mcp_opt_in):
    """A/B feature logfilter: the coach's `logfilter hook-command` line (`co`: `config.coach`) as the PreToolUse Bash
    hook of the worker settings file `path` (full logs in `logs`) -> (hook line, None), or (None, why not)."""
    r = config.coach_run(co, ["logfilter", "hook-command", "--log-dir", logs, "--settings-file", path], timeout=60)
    line = (r.stdout or "").strip() if r is not None and r.returncode == 0 else ""
    if not line or "\n" in line:
        return None, (config.coach_failed("logfilter hook-command", r) if not line else
                      "`logfilter hook-command` printed more than one line")
    write_worker_settings(path, mcp_opt_in, line)
    return line, None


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
# worker_bash_max_output ({repo name: characters}, default {}; a value outside 4000..128000 is refused at load): the
# `--settings` JSON of a job of a listed repo, trimmed or not, gets "bashOutputMaxChars": <n>. Claude Code 2.1.341's binary (`strings`,
# 2026-12-11) describes that key as the inline cap ("default 30000; values clamp to 4000-128000. Output past this is
# saved to a file and Claude receives a short preview plus the path. When set, this also replaces
# BASH_MAX_OUTPUT_LENGTH, which on its own only sizes the read-back window"), so that env var is not used.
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


def user_config():
    """Claude Code's user-scope file: ~/.claude.json, or the one in CLAUDE_CONFIG_DIR; {} when unreadable. Read only."""
    cdir = os.environ.get("CLAUDE_CONFIG_DIR")
    return _read_obj(os.path.join(cdir, ".claude.json") if cdir else "~/.claude.json")


def _names(srcs, key):
    return {n for x in srcs if isinstance(x.get(key), list) for n in x[key] if isinstance(n, str)}


def worker_mcp_servers(meta, read=None):
    """{name: entry} a trimmed worker loads. A project server counts only when enabled the way Claude Code enables
    it (enabledMcpjsonServers / enableAllProjectMcpServers, minus disabledMcpjsonServers). ~/.claude.json: read only.
    `read(name)` -> dict: how a JSON file of the project is read (default: from the folder `cwd`)."""
    cwd, user = meta.get("cwd") or ".", user_config()
    read = read or (lambda name: _read_obj(os.path.join(cwd, name)))
    projects = user.get("projects") if isinstance(user.get("projects"), dict) else {}
    # enabling counts from local / user sources only: a repo's committed .claude/settings.json could enable itself
    srcs = [read(".claude/settings.local.json"), projects.get(cwd),
            projects.get(os.path.realpath(cwd)), _read_obj("~/.claude/settings.json")]
    srcs = [x for x in srcs if isinstance(x, dict)]
    shared = read(".claude/settings.json")
    on, off = _names(srcs, "enabledMcpjsonServers"), _names(srcs + [shared], "disabledMcpjsonServers")
    every = any(x.get("enableAllProjectMcpServers") is True for x in srcs)
    proj = read(".mcp.json").get("mcpServers")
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
    from . import desk          # the hidden desktop: by the job's flag alone, never by the project's own file
    out.pop(desk.NAME, None)
    if desk.given(meta) and (own := desk.entry()):
        out[desk.NAME] = own
    return out


def mcp_args(meta, cfg):
    """The MCP part of a worker's claude argv ([] when not trimmed). `desk.Refused`: a job with `--allow-desktop` would
    start without its server."""
    from . import desk
    if not mcp_trimmed(meta, cfg) or mcp_opt_in(meta) or _connectors(meta, cfg):
        desk.lost(meta, "ccbridge does not list this worker's MCP servers (worker_mcp_trim, connectors, mac-desktop)")
        return []
    servers = worker_mcp_servers(meta)
    if desk.given(meta) and desk.NAME not in servers:
        desk.lost(meta, desk.look()[3])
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
