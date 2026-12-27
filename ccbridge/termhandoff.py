# -*- coding: utf-8 -*-
"""Terminal tab: the handoff summary of a long Claude pane conversation, for a rules restart (`termrestart`).

ccbridge never types into a pane (review F04). While the pane is idle, a separate headless Claude Code process
works on a FORK of the pane's conversation, in the pane's cwd, without touching the pane:
`claude -p --resume <session id> --fork-session --no-session-persistence --permission-mode dontAsk --tools Write
--strict-mcp-config --disable-slash-commands --max-turns 4 --setting-sources "" --settings <only Edit of the handoff
file; hooks off> <request>`. `--setting-sources ""` (no source: what the Agent SDK passes for an empty settingSources)
loads none of the user / project / local settings files, so their allow rules, env and apiKeyHelper never reach the
fork: the `--settings` object is all it has (review round 3, F02). Flags checked against Claude Code's CLI reference / permissions / hooks docs (`claude --help` cannot run
inside a beacon run): `--fork-session` gives the fork a new id, so the pane's own conversation is unchanged;
`--no-session-persistence` (print mode) stores no transcript; `--tools Write` leaves Write as its only built-in tool,
`--strict-mcp-config` without `--mcp-config` loads no MCP server (no plugin is passed; `--disable-slash-commands`
drops skills); `dontAsk` denies every call no allow rule covers, and the one allow rule is `Edit(//<handoff file>)`
(Write calls are checked against Edit rules); `disableAllHooks` keeps Ve's hooks (and the pane's) out of it. Its env
is a pane's (`termlaunch.pane_env`: no API key, no parent-session markers) with its own kill tag; it runs detached
(own session, no pipes: output to `handoff.log`). After `TIMEOUT` its whole tree is killed (`proctree.kill_tree`,
identity-checked), as is one the board server lost track of (it restarted: found by its tag).

The file lives in the pane's own dir under `~/.ccbridge/term` (`worker_sandbox.term_paths`: no worker may read or
write it) and is accepted only when this request wrote it (review F03): a regular file of ours (not a link), modified
after the request, whose first line is `MARK <nonce>` with this request's random nonce.

Token cost (Ve's subscription, no API key, no model call from ccbridge itself): the fork reads the old context once
(about pane_resume_max_tokens+, mostly uncached: its system prompt and tool list differ from the pane's) and writes a
few thousand tokens; the new conversation then starts at a few thousand tokens instead of resending 150k+ each turn.
Standard library only."""
import json
import os
import secrets
import subprocess
import time
from pathlib import Path

from . import accounts, config, proctree, termlaunch

TIMEOUT = 600.0               # seconds the headless fork may take
MARK = "<!-- ccbridge handoff"
NAME = "handoff.md"
MAX_TURNS = "4"
HANDOFF_MAX = 40000           # characters of a handoff given to the new conversation
_procs = {}                   # pane dir -> Popen of its running handoff fork (this board server's)


def path(d):
    return Path(d) / NAME


def request(p, nonce):
    return (f"[ccbridge] The pane running this conversation restarts in a new conversation because its rules "
            f"changed. Write a handoff summary of this whole conversation for your successor with the Write tool to "
            f"{p} (create or overwrite it). Its first line must be exactly: {MARK} {nonce} -->\n"
            f"Then: goal, decisions and why, open task / plan / REQ ids with their state, files involved, next "
            f"actions. Plain Markdown, at most 3000 words. Do nothing else: no other tool, no other file.")


def argv(claude, sid, p, nonce):
    allow = [f"Edit(/{termlaunch._glob_escape(f)})" for f in termlaunch._forms(p)]
    settings = {"permissions": {"allow": allow}, "disableAllHooks": True}
    return [claude, "-p", "--resume", sid, "--fork-session", "--no-session-persistence",
            "--permission-mode", "dontAsk", "--tools", "Write", "--strict-mcp-config", "--disable-slash-commands",
            "--max-turns", MAX_TURNS, "--setting-sources", "", "--settings", json.dumps(settings, separators=(",", ":")), request(p, nonce)]


def start(d, repo, sid, now=None, on=None):
    """Start the fork for the pane in dir `d`, on the account of the record `on` (default: the repository's). -> {"asked", "nonce", "pid", "tag"}; raises OSError when it cannot."""
    from .cli_base import find_claude
    now = time.time() if now is None else now
    cancel(d)
    p, nonce = path(d), secrets.token_hex(16)
    try:
        p.unlink()
    except FileNotFoundError:
        pass
    return dict(spawn(d, argv(find_claude(config.load()), sid, p, nonce), repo, Path(d) / "handoff.log", now, repo=on or repo), nonce=nonce)


def spawn(key, args, cwd, out, now, mode="ab", repo=None):
    """Start the headless program `args` (also `termlimit`'s probe), its output to the file `out`. `key`: what `poll` and
    `cancel` know it by; `repo`: whose Claude account it runs on. -> {"asked", "pid", "tag"}; raises OSError when it cannot."""
    tag = proctree.new_tag()
    env = proctree.tagged_env(accounts.env_start(repo, termlaunch.pane_env()[0]), tag)
    with open(out, mode) as log:
        proc = subprocess.Popen(args, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                start_new_session=True)
    _procs[str(key)] = proc
    return {"asked": now, "pid": proc.pid, "tag": tag}


def _kill(proc, tag):
    proctree.kill_tree(proc, tag)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def cancel(d, ask=None):
    """Kill the pane's running fork (the pane is busy again / restarts), or a lost one by its tag."""
    proc = _procs.pop(str(d), None)
    if proc is not None and proc.poll() is None:
        _kill(proc, (ask or {}).get("tag"))
    elif proc is None and (ask or {}).get("tag"):
        tag = ask["tag"]
        proctree.kill_found(lambda t: proctree.members(t, None, tag))


def poll(d, ask, now=None, limit=None):
    """(`limit`: seconds, else TIMEOUT) -> "running" | "done" | "timeout" | "lost" (not started by this board server: killed by its tag)."""
    now = time.time() if now is None else now
    proc = _procs.get(str(d))
    if proc is None:
        cancel(d, ask)
        return "lost"
    if proc.poll() is None:
        if now - ask.get("asked", now) < (TIMEOUT if limit is None else limit):
            return "running"
        _procs.pop(str(d), None)
        _kill(proc, ask.get("tag"))
        return "timeout"
    _procs.pop(str(d), None)
    return "done"


def read(d, ask):
    """The handoff text this request wrote, else "" (missing, a link, not ours, older than the request, no nonce)."""
    p = path(d)
    try:
        st = os.lstat(p)
        if not (p.is_file() and not p.is_symlink()) or st.st_uid != os.getuid() or st.st_mtime < ask["asked"]:
            return ""
        with open(p, encoding="utf-8") as fh:
            first, _, rest = fh.read().partition("\n")
    except (OSError, UnicodeDecodeError, KeyError):
        return ""
    if not ask.get("nonce") or first.strip() != f"{MARK} {ask['nonce']} -->":
        return ""
    return rest.strip()


def handoff_message(path, text, why="its rules changed", new="The previous conversation was long, so this is a new one"):
    if len(text) > HANDOFF_MAX:
        text = text[:HANDOFF_MAX] + f"\n[handoff cut at {HANDOFF_MAX} characters; the whole file: {path}]"
    return (f"[ccbridge] This pane was restarted because {why}. {new}; "
            f"your previous session wrote this handoff ({path}):\n\n{text}\n\n"
            f"Continue from it under the current rules.")
