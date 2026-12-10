# -*- coding: utf-8 -*-
"""Fixture sessions for the token audit tests: Claude Code stream-json with known numbers and secret strings that
must never reach an audit file."""
import json
import os
import time

SECRETS = ("PROMPT-SECRET-7781", "ASSISTANT-SECRET-5512", "TOOLOUT-SECRET-9934", "BASHCMD-SECRET-4410",
           "TITLE-SECRET-2207")


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + "Z"


def session_lines(start, cwd, model="claude-opus-5-5", ctx=(160_000, 90_000), gap_s=10, mcp_tools=25,
                  big_result=25_000, reads=4, whole=None, result=True, tool="Bash", extra_tools=()):
    """One session: init, a user prompt, per context value one assistant turn (its tool_use + a tool_result), a
    result event. Usage per turn: input 100, cache_read ctx - 1100, cache_write 1000, output 50."""
    ev = [{"type": "system", "subtype": "init", "model": model, "cwd": cwd, "session_id": "s1",
           "tools": ["Read", "Bash"] + [f"mcp__srv__t{i}" for i in range(mcp_tools)]},
          {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": SECRETS[0]}]}}]
    t = start
    for i, c in enumerate(ctx):
        t += gap_s
        content = [{"type": "text", "text": SECRETS[1]}]
        if i < reads:
            content.append({"type": "tool_use", "id": f"tu{i}", "name": tool,
                            "input": {"command": f"sed -n 1,5p src/a.py # {SECRETS[3]}"} if tool == "Bash" else
                            {"file_path": os.path.join(cwd, "src", "a.py"), "offset": 1, "limit": 5}})
        for j, name in enumerate(extra_tools if i == 0 else ()):
            content.append({"type": "tool_use", "id": f"x{j}", "name": name, "input": {"pattern": SECRETS[3]}})
        if whole and i == 0:
            content.append({"type": "tool_use", "id": "w0", "name": "Read", "input": {"file_path": whole}})
        ev.append({"type": "assistant", "timestamp": _iso(t), "message": {
            "id": f"m{i}", "role": "assistant", "content": content,
            "usage": {"input_tokens": 100, "cache_read_input_tokens": c - 1100, "cache_creation_input_tokens": 1000,
                      "output_tokens": 50}}})
        size = big_result if i == 0 else 100
        ev.append({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"tu{i}", "content": (SECRETS[2] + "x" * size)[:size]}]}})
    if result:
        n = len(ctx)
        ev.append({"type": "result", "subtype": "success", "is_error": False, "num_turns": n, "result": SECRETS[1],
                   "total_cost_usd": 1.0, "usage": {
                       "input_tokens": 100 * n, "cache_read_input_tokens": sum(c - 1100 for c in ctx),
                       "cache_creation_input_tokens": 1000 * n, "output_tokens": 50 * n}})
    return ev


def write_session(run_dir, start, **kw):
    d = os.path.join(run_dir, "sessions")
    os.makedirs(d, exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M%S", time.localtime(start)) + f"-{len(os.listdir(d))}.jsonl"
    with open(os.path.join(d, name), "w") as f:
        for e in session_lines(start, **kw):
            f.write(json.dumps(e) + "\n")
    return os.path.join(d, name)
