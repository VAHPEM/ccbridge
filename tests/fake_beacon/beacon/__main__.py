import json
import os
import signal
import sys
import time


def arg(argv, flag, default=None):
    return argv[argv.index(flag) + 1] if flag in argv else default


def main(argv):
    cmd = argv[0]
    log = os.environ.get("FAKE_BEACON_LOG")
    if log:
        with open(log, "a") as fh:
            fh.write(json.dumps(argv) + "\n")
    if cmd == "init":
        run = argv[1]
        os.makedirs(run, exist_ok=True)
        open(os.path.join(run, "ledger.db"), "w").close()
        print(f"created {run} with 1 problem(s)")
        return 0
    if cmd == "setup-project":
        if os.environ.get("FAKE_BEACON_SETUP_FAIL"):
            print("setup broke", file=sys.stderr)
            return 4
        print("Changed:\n  .claude/settings.local.json")
        return 0
    if cmd == "status":
        print("P1 [done] toy problem")
        return 0
    if cmd == "watch":
        run = arg(argv, "--run")
        stop = {"v": False}
        signal.signal(signal.SIGINT, lambda *_: stop.__setitem__("v", True))
        os.makedirs(os.path.join(run, "sessions"), exist_ok=True)
        with open(os.path.join(run, "sessions", "20260101-000000-1-001.jsonl"), "w") as fh:
            fh.write(json.dumps({"type": "user", "beacon": "prompt", "message": {"role": "user", "content": "go"}}) + "\n")
            fh.write(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "x", "name": "mcp__beacon__ledger_view", "input": {}}]}}) + "\n")
            fh.write(json.dumps({"type": "result", "subtype": "success", "result": "solved P1", "num_turns": 2,
                                 "total_cost_usd": 0.5}) + "\n")
        print("[beacon watch] session 1 (fresh)", flush=True)
        end = time.time() + float(os.environ.get("FAKE_BEACON_SLEEP", "0"))
        while time.time() < end and not stop["v"]:
            time.sleep(0.1)
        why = "interrupted" if stop["v"] else os.environ.get("FAKE_BEACON_WHY", "gate_no_open_problems")
        with open(os.path.join(run, "watch.jsonl"), "a") as fh:
            fh.write(json.dumps({"event": "session", "n": 1, "result": {"subtype": "success", "cost_usd": 0.5},
                                 "gate": {"action": "allow", "why": "no_open_problems"}}) + "\n")
        with open(os.path.join(run, "REPORT.md"), "w") as fh:
            fh.write("# Report\nP1 done\n")
        print(f"[beacon watch] stopped: {why} after 1 session(s). Report: {run}/REPORT.md")
        print(json.dumps({"why": why, "sessions": 1, "cost_usd": 0.5, "detail": ""}, indent=2))
        return 0
    print(f"fake beacon: unknown command {cmd}", file=sys.stderr)
    return 2


sys.exit(main(sys.argv[1:]))
