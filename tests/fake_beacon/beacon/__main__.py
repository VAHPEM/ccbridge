import json
import os
import signal
import sys
import time

from beacon import ledger, project


def arg(argv, flag, default=None):
    return argv[argv.index(flag) + 1] if flag in argv else default


def main(argv):
    cmd = argv[0]
    log = os.environ.get("FAKE_BEACON_LOG")
    if log:
        with open(log, "a") as fh:
            fh.write(json.dumps(argv) + "\n")
    if cmd == "init":
        run, ck = argv[1], arg(argv, "--checklist")
        titles = [ln.strip()[6:] for ln in open(ck) if ln.strip().startswith("- [ ]")] or ["the problem"]
        ledger.create(run, titles)
        print(f"created {run} with {len(titles)} problem(s)")
        return 0
    if cmd == "setup-project":
        if os.environ.get("FAKE_BEACON_SETUP_FAIL"):
            print("setup broke", file=sys.stderr)
            return 4
        print("Changed:\n  " + "\n  ".join(project.setup_project(argv[1])))
        return 0
    if cmd == "status":
        print("\n".join(f"{p['id']} [{p['status']}] {p['title']}" for p in ledger.load(arg(argv, "--run"))["problems"]))
        return 0
    if cmd == "watch":
        run, cwd = arg(argv, "--run"), arg(argv, "--cwd")
        if os.environ.get("FAKE_BEACON_ENV"):
            with open(os.environ["FAKE_BEACON_ENV"], "w") as fh:
                json.dump({"PYTHONPATH": os.environ.get("PYTHONPATH"), "argv": argv}, fh)
        if os.environ.get("FAKE_BEACON_EXTRA_LOG") and "--extra" in argv:
            with open(os.environ["FAKE_BEACON_EXTRA_LOG"], "w") as fh:
                fh.write(argv[argv.index("--extra") + 2])
        stop = {"v": False}
        signal.signal(signal.SIGINT, lambda *_: stop.__setitem__("v", True))
        os.makedirs(os.path.join(run, "sessions"), exist_ok=True)
        n = len(os.listdir(os.path.join(run, "sessions"))) + 1
        with open(os.path.join(run, "sessions", f"20260101-00000{n}-1-001.jsonl"), "w") as fh:
            fh.write(json.dumps({"type": "user", "beacon": "prompt", "message": {"role": "user", "content": "go"}}) + "\n")
            fh.write(json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": 41990},
                                                                   "content": [{"type": "tool_use", "id": "x", "name": "mcp__beacon__ledger_view", "input": {}}]}}) + "\n")
            fh.write(json.dumps({"type": "result", "subtype": "success", "result": "worked", "num_turns": 2,
                                 "total_cost_usd": 0.5}) + "\n")
        print(f"[beacon watch] session {n} (fresh)", flush=True)
        end = time.time() + float(os.environ.get("FAKE_BEACON_SLEEP", "0"))
        while time.time() < end and not stop["v"]:
            time.sleep(0.1)
        scenario = os.environ.get("FAKE_BEACON_SCENARIO", "work")
        data = ledger.load(run)
        p1 = data["problems"][0]
        answered = [q for q in data["questions"] if q["status"] == "answered"]
        if stop["v"]:
            why = "interrupted"
        elif scenario == "ask" and not answered and not data["questions"]:
            data["questions"].append({"id": 1, "node_id": "P1", "kind": "need_info", "question": "Which name?",
                                      "options": "[]", "status": "open", "answer": ""})
            p1["status"] = "blocked"
            why = "gate_awaiting_human"
        elif scenario == "pending" and p1["status"] != "done":
            p1.update(status="pending_verification", candidate="the answer is 42")
            why = "gate_awaiting_human"
        else:
            with open(os.path.join(cwd, os.environ.get("FAKE_BEACON_FILE", "work.txt")), "a") as fh:
                fh.write(f"done by the worker{(' with ' + answered[-1]['answer']) if answered else ''}\n")
            for p in data["problems"]:
                p["status"] = "done"
            why = "gate_no_open_problems"
        ledger.save(run, data)
        with open(os.path.join(run, "watch.jsonl"), "a") as fh:
            fh.write(json.dumps({"event": "session", "n": n, "result": {"subtype": "success", "cost_usd": 0.5},
                                 "gate": {"action": "allow", "why": why}}) + "\n")
        with open(os.path.join(run, "REPORT.md"), "w") as fh:
            fh.write(f"# Report\n{why}\n")
        print(f"[beacon watch] stopped: {why} after 1 session(s). Report: {run}/REPORT.md")
        print(json.dumps({"why": why, "sessions": 1, "cost_usd": 0.5, "detail": ""}, indent=2))
        return 0
    print(f"fake beacon: unknown command {cmd}", file=sys.stderr)
    return 2


sys.exit(main(sys.argv[1:]))
