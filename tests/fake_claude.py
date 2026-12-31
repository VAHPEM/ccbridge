#!/usr/bin/env python3
"""A stand-in for `claude -p ... --output-format stream-json` used by the tests.

Records its argv to $FAKE_CLAUDE_ARGS (one JSON list per line), then emits a short session.
Prompt keywords: SLEEP<n> sleeps n seconds mid-session (SIGINT ends it as an interrupted turn),
FAIL ends with an error result and exit 1, NOREPORT leaves out the report block. ORPHANS (with
$FAKE_CLAUDE_ORPHANS) leaves a background shell like Claude Code's `run_in_background`: `/bin/zsh -c` (no zsh: bash) in a session
and group of its own running `/bin/sleep` and a python sleeper (ORPHANS_PLATFORM: /bin/sleep only, no process with a
visible environment); the shell writes "<shell pid> <child pids>" to $FAKE_CLAUDE_ORPHANS. $FAKE_CLAUDE_RUN: a shell command
the session runs, like its Bash tool.
"""
import json
import os
import re
import signal
import subprocess
import sys
import time


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def main():
    argv = sys.argv[1:]
    if os.environ.get("FAKE_CLAUDE_ARGS"):
        with open(os.environ["FAKE_CLAUDE_ARGS"], "a") as fh:
            fh.write(json.dumps(argv) + "\n")
    if os.environ.get("FAKE_CLAUDE_ENV"):
        with open(os.environ["FAKE_CLAUDE_ENV"], "a") as fh:
            fh.write(json.dumps({"PYTHONPATH": os.environ.get("PYTHONPATH"), "names": sorted(os.environ)}) + "\n")
    prompt = argv[argv.index("-p") + 1]
    sid = None
    for flag in ("--session-id", "--resume"):
        if flag in argv:
            sid = argv[argv.index(flag) + 1]
    mode = argv[argv.index("--permission-mode") + 1] if "--permission-mode" in argv else "default"
    interrupted = {"v": False}

    def on_int(_s, _f):
        interrupted["v"] = True
    # FAKE_CLAUDE_START_DELAY: a loaded machine's slow start (imports, MCP servers) before the handler exists
    time.sleep(float(os.environ.get("FAKE_CLAUDE_START_DELAY") or 0))
    signal.signal(signal.SIGINT, on_int)

    emit({"type": "system", "subtype": "init", "session_id": sid, "model": "claude-opus-5-5",
          "permissionMode": mode, "cwd": os.getcwd(), "mcp_servers": [{"name": "labhand", "status": "connected"}]})
    emit({"type": "assistant", "session_id": sid, "parent_tool_use_id": None,
          "message": {"content": [{"type": "text", "text": "Looking at the project."},
                                  {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls -la"}}]}})
    emit({"type": "user", "session_id": sid,
          "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "a.py\nb.py"}]}})
    emit({"type": "assistant", "session_id": sid,
          "message": {"content": [{"type": "tool_use", "id": "t2", "name": "Edit",
                                   "input": {"file_path": os.path.join(os.getcwd(), "a.py"), "old_string": "x",
                                             "new_string": "y"}}]}})
    emit({"type": "user", "session_id": sid,
          "message": {"content": [{"type": "tool_result", "tool_use_id": "t2", "is_error": True,
                                   "content": "old_string not found"}]}})
    if os.environ.get("FAKE_CLAUDE_RUN"):
        subprocess.run(["/bin/sh", "-c", os.environ["FAKE_CLAUDE_RUN"]], stdin=subprocess.DEVNULL, stdout=sys.stderr)
    if "ORPHANS" in prompt and os.environ.get("FAKE_CLAUDE_ORPHANS"):
        py = "" if "ORPHANS_PLATFORM" in prompt else f"'{sys.executable}' -c 'import time; time.sleep(600)' & b=$!; "
        script = (f"/bin/sleep 600 & a=$!; {py}echo \"$$ $a{' $b' if py else ''}\" > "
                  f"'{os.environ['FAKE_CLAUDE_ORPHANS']}.tmp'; mv '{os.environ['FAKE_CLAUDE_ORPHANS']}.tmp' "
                  f"'{os.environ['FAKE_CLAUDE_ORPHANS']}'; wait")
        shell = "/bin/zsh" if os.access("/bin/zsh", os.X_OK) else "/bin/bash"
        subprocess.Popen([shell, "-c", script], start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    m = re.search(r"SLEEP(\d+)", prompt)
    if m:
        end = time.time() + int(m.group(1))
        while time.time() < end and not interrupted["v"]:
            time.sleep(0.1)
        if interrupted["v"]:
            emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "session_id": sid,
                  "result": "interrupted", "num_turns": 1, "duration_ms": 100, "total_cost_usd": 0.01})
            return 130
    if "FAIL" in prompt:
        emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "session_id": sid,
              "result": "something broke", "num_turns": 2, "duration_ms": 200, "total_cost_usd": 0.02})
        sys.stderr.write("fatal: something broke\n")
        return 1
    final = "Done with the task."
    if "NOREPORT" not in prompt:
        final += ("\n\n## CCBRIDGE REPORT\nSTATUS: done\nSUMMARY: Changed a.py.\nIt works.\n"
                  "CHANGES: a.py\nVERIFICATION: ran pytest: 3 passed (linux x86-64 only)\nDECISIONS: none\n"
                  "OPEN: none\nNEXT: test on ARM64 Kali")
    emit({"type": "assistant", "session_id": sid, "message": {"content": [{"type": "text", "text": final}]}})
    emit({"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "result": final,
          "num_turns": 3, "duration_ms": 1500, "total_cost_usd": 0.1234, "permission_denials": []})
    return 0


if __name__ == "__main__":
    sys.exit(main())
