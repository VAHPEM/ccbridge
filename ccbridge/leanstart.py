# -*- coding: utf-8 -*-
"""Lean starts: what a session ccbridge starts leaves out because its role never uses it. The sets, per role, are here
and nowhere else; config `lean_starts` (default true; false: the start as it was before).

Measured 2026-12-25 on Claude Code 2.1.358 (sonnet): a worker's first request 43,756 tokens, with the worker set 29,836.
`disableBundledSkills` saves tokens only together with a denied Workflow tool (alone it costs 3,848), so the two go
together. Panes 1-6 and Eureka: the two sync settings, `disableBundledSkills` and `PANE_TOOLS` (an orchestrator draws no
charts, publishes no artifacts, edits no notebooks; Monitor, SendMessage, Agent, TaskStop, web and MCP tools stay, and
so does AskUserQuestion in panes 1-6). A headless measurement of a pane was not reliable: a real pane's first request
after this set is measured by the orchestrator (before: 50,937 tokens, `docs/token-costs.md`).

Only tools and skills are left out: no set names a hook, a permission rule or a mode. What a task asks for stays:
- lab or untrusted work (`--allow-labhand`, `--untrusted`, a lab hold, Mast) keeps the plugins synced from claude.ai (the
  reverse-engineering tools), `--allow-mac` / the hold `mac-desktop` too (its desktop plugin may be a synced one);
- a tool named in the job's `allowed_tools` is not denied;
- `--plugin-dir`, `--chrome` and MCP servers are not touched here.
The token audit's worker (`strict_mcp`) stays as it was."""
import re
import subprocess

SYNC_OFF = {"syncClaudeAiSkills": False, "syncClaudeAiPlugins": False}
BUNDLED = "disableBundledSkills"
WORKER_TOOLS = ("Workflow", "NotebookEdit", "CronCreate", "CronDelete", "CronList", "ScheduleWakeup", "PushNotification",
                "RemoteTrigger", "SavePlugin", "ListAgents", "EnterWorktree", "ExitWorktree", "ListMcpResourcesTool",
                "ReadMcpResourceTool", "ReadMcpResourceDirTool")       # SendMessage and Monitor stay
_WORKER = {"settings": dict(SYNC_OFF, **{BUNDLED: True}), "tools": WORKER_TOOLS}
PANE_TOOLS = ("Workflow", "NotebookEdit", "CronCreate", "CronDelete", "CronList", "ScheduleWakeup", "RemoteTrigger",
              "SavePlugin", "EnterWorktree", "ExitWorktree", "PushNotification")
_PANE = {"settings": _WORKER["settings"], "tools": PANE_TOOLS}
SETS = {"builder": _WORKER, "small": _WORKER, "reviewer": _WORKER,
        "orchestrator": _PANE, "eureka": _PANE}


def _cfg(cfg):
    from . import config
    return config.load() if cfg is None else cfg


def on(cfg=None):
    return _cfg(cfg).get("lean_starts", True) is not False


def pane_settings(role, cfg=None):
    """The `--settings` keys a Terminal or Eureka pane adds."""
    return dict(SETS[role]["settings"]) if on(cfg) else {}


def pane_args(role, own=(), cfg=None):
    """A pane's one `--disallowedTools` option (the flag takes a list: an option must follow it): the pane's `own`
    denied tools, then its role's set; [] when there is none."""
    tools = list(dict.fromkeys([*own, *(SETS[role]["tools"] if on(cfg) else ())]))
    return ["--disallowedTools", ",".join(tools)] if tools else []


def _job_set(meta, cfg):
    return SETS.get(meta.get("node")) or _WORKER if on(cfg) and not meta.get("strict_mcp") else None


def keeps_plugins(meta):
    """Lab, untrusted or Mac desktop work: the synced plugins stay (module docstring)."""
    from . import untrusted, worker_sandbox
    return bool(meta.get("allow_labhand") or meta.get("mast") or meta.get("untrusted")
                or (meta.get("mast_auto") or {}).get("reasons")
                or untrusted.LAB_HOLDS & set(meta.get("holds") or ()) or worker_sandbox.mcp_opt_in(meta))


def task_meta(d):
    """What a task's job meta gets from task.json for this module."""
    from . import rulepack
    return {"node": rulepack.task_node(d), "untrusted": bool((d.get("mast_auto") or {}).get("reasons"))}


def job_tools(meta, cfg=None):
    """The tools a job's `--disallowedTools` names: its own `disallowed_tools`, then its role's set."""
    own, lean = list(meta.get("disallowed_tools") or []), _job_set(meta, cfg)
    asked = {re.split(r"[(\s]", t.strip(), maxsplit=1)[0] for t in meta.get("allowed_tools") or []}
    return list(dict.fromkeys(own + [t for t in (lean["tools"] if lean else ()) if t not in asked]))


def tool_args(meta, cfg=None):
    tools = job_tools(meta, cfg)
    return ["--disallowedTools", ",".join(tools)] if tools else []


def job_settings(meta, cfg=None):
    """The `--settings` keys a job adds."""
    lean = _job_set(meta, cfg)
    if not lean:
        return {}
    out = dict(lean["settings"])
    if keeps_plugins(meta):
        out.pop("syncClaudeAiPlugins", None)
    if "Workflow" not in job_tools(meta, cfg):
        out.pop(BUNDLED, None)
    return out


def supervised_args(meta, cmd, env, cwd=None, cfg=None):
    """`["--supervised"]` for beacon's setup step `cmd` (beacon then writes only the ledger's rules into the project),
    else []. Only for a job whose session gets its role's whole rule pack (`node` in its meta, `rulepack.rules`): the
    built-in fallback does not replace the rules beacon leaves out. The beacon that runs is asked by its `--help`: an older copy
    refuses an option it does not know."""
    from . import rulepack
    node = meta.get("node")
    if not on(cfg) or node not in rulepack.FALLBACK or not rulepack.rules(node)[1]:
        return []
    try:
        p = subprocess.run(cmd[:4] + ["--help"], cwd=cwd, env=env, capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    return ["--supervised"] if p.returncode == 0 and re.search(r"(?<![\w-])--supervised(?![\w-])", p.stdout) else []


def doctor_text(cfg=None):
    return "lean starts on" if on(cfg) else "lean starts off (config lean_starts)"
