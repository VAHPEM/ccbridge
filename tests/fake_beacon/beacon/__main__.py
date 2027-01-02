import json
import os
import signal
import subprocess
import sys
import time

from beacon import ledger, project


def arg(argv, flag, default=None):
    return argv[argv.index(flag) + 1] if flag in argv else default


def main(argv):
    cmd = argv[0]
    if "--help" in argv:        # argparse's help; FAKE_BEACON_SUPERVISED: a beacon whose setup knows --supervised
        print(f"usage: beacon {cmd} [-h]" + (" [--supervised]" if os.environ.get("FAKE_BEACON_SUPERVISED") else ""))
        return 0
    if "--supervised" in argv and not os.environ.get("FAKE_BEACON_SUPERVISED"):
        print("beacon: error: unrecognized arguments: --supervised", file=sys.stderr)
        return 2
    log = os.environ.get("FAKE_BEACON_LOG")
    if log:
        with open(log, "a") as fh:
            fh.write(json.dumps(argv) + "\n")
    if cmd == "init":
        run, ck = argv[1], arg(argv, "--checklist")
        titles = [ln.strip()[6:] for ln in open(ck) if ln.strip().startswith("- [ ]")] or ["the problem"]
        sets = [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "--set"]
        ledger.create(run, titles, dict(kv.partition("=")[::2] for kv in sets), workdir=arg(argv, "--workdir"))
        print(f"created {run} with {len(titles)} problem(s)")
        return 0
    if cmd == "setup-project":
        if os.environ.get("FAKE_BEACON_SETUP_FAIL"):
            print("setup broke", file=sys.stderr)
            return 4
        print("Changed:\n  " + "\n  ".join(project.setup_project(argv[1], allow_labhand="--allow-labhand" in argv)))
        return 0
    if cmd == "graph":      # `beacon graph --run RUN --no-open`: rewrites <run>/graph.json, never opens a browser
        from beacon.board import write_board
        if "--no-open" not in argv:
            print("fake beacon: graph without --no-open would open a browser", file=sys.stderr)
            return 2
        write_board(ledger.Ledger.open(arg(argv, "--run")))
        return 0
    if cmd == "status":
        print("\n".join(f"{p['id']} [{p['status']}] {p['title']}" for p in ledger.load(arg(argv, "--run"))["problems"]))
        return 0
    if cmd == "watch":
        run, cwd = arg(argv, "--run"), arg(argv, "--cwd")
        name = os.path.basename(run.rstrip("/"))

        def per_run():      # <FAKE_BEACON_PER_RUN>/<run name>.json: env for this run only (read again after the wait)
            d = os.environ.get("FAKE_BEACON_PER_RUN")
            if d and os.path.exists(os.path.join(d, name + ".json")):
                with open(os.path.join(d, name + ".json")) as fh:
                    os.environ.update(json.load(fh))
        per_run()
        if os.environ.get("FAKE_BEACON_ENV"):
            with open(os.environ["FAKE_BEACON_ENV"], "w") as fh:
                json.dump({"PYTHONPATH": os.environ.get("PYTHONPATH"), "argv": argv, "names": sorted(os.environ)}, fh)
        extra = argv[argv.index("--extra") + 1:] if "--extra" in argv else []
        if os.environ.get("FAKE_BEACON_EXTRA_LOG") and "--append-system-prompt" in extra:
            with open(os.environ["FAKE_BEACON_EXTRA_LOG"], "w") as fh:
                fh.write(extra[extra.index("--append-system-prompt") + 1])
        stop = {"v": False}
        signal.signal(signal.SIGINT, lambda *_: stop.__setitem__("v", True))
        os.makedirs(os.path.join(run, "sessions"), exist_ok=True)
        # FAKE_BEACON_SESSIONS: a JSON list of shell commands, each one run by a Claude session of its own before the last session (a
        # context rotation); "" = a session that runs nothing
        for cmd in json.loads(os.environ.get("FAKE_BEACON_SESSIONS") or "[]"):
            n = len(os.listdir(os.path.join(run, "sessions"))) + 1
            with open(os.path.join(run, "sessions", f"20260101-00000{n}-1-001.jsonl"), "w") as fh:
                fh.write(json.dumps({"type": "system", "subtype": "init", "session_id": f"sess-{n}"}) + "\n")
            subprocess.run(["/bin/sh", "-c", cmd or ":"], stdout=sys.stderr, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, CLAUDE_CODE_SESSION_ID=f"sess-{n}"))
        n = len(os.listdir(os.path.join(run, "sessions"))) + 1
        with open(os.path.join(run, "sessions", f"20260101-00000{n}-1-001.jsonl"), "w") as fh:
            fh.write(json.dumps({"type": "user", "beacon": "prompt", "message": {"role": "user", "content": "go"}}) + "\n")
            fh.write(json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": 41990},
                                                                   "content": [{"type": "tool_use", "id": "x", "name": "mcp__beacon__ledger_view", "input": {}}]}}) + "\n")
            if not os.environ.get("FAKE_BEACON_OPEN_CALL"):     # set: the tool call stays open, the job is busy
                fh.write(json.dumps({"type": "result", "subtype": "success", "result": "worked", "num_turns": 2,
                                     "total_cost_usd": 0.5}) + "\n")
        print(f"[beacon watch] session {n} (fresh)", flush=True)
        scenario = os.environ.get("FAKE_BEACON_SCENARIO", "work")
        if scenario == "propose":      # the worker finds a problem the checklist lacks, then keeps working
            time.sleep(float(os.environ.get("FAKE_BEACON_PROPOSE_AFTER", "0")))   # mid-job, after a tick began
            when = os.environ.get("FAKE_BEACON_PROPOSE_FILE")     # or: once the test creates this file (an event)
            while when and not os.path.exists(when) and not stop["v"]:
                time.sleep(0.05)
            L = ledger.Ledger.open(run)
            if len(L.problems()) < 2:
                L.propose_problem("a second bug in the parser", "found while fixing P1: the parser also drops "
                                  "the last line", actor="worker")
        end = time.time() + float(os.environ.get("FAKE_BEACON_SLEEP", "0"))
        while time.time() < end and not stop["v"]:
            time.sleep(0.1)
        hold = os.environ.get("FAKE_BEACON_WAIT_FILE")      # runs until the test creates this file (or a stop)
        hold = hold and hold.replace("{run}", name)           # {run}: the run's name (a task id)
        if hold and not os.path.exists(hold):
            with open(hold + ".waiting", "a") as fh:            # the event a test can wait on: held from now on
                fh.write(f"{os.getpid()}\n")
        while hold and not os.path.exists(hold) and not stop["v"]:
            time.sleep(0.05)
        per_run()
        if os.environ.get("FAKE_BEACON_CRASH") and not stop["v"]:
            print("fake beacon: crashed", file=sys.stderr)     # no report: the runner records "failed"
            return 1
        with ledger.transaction(run):         # read to write as one writer (beacon: one sqlite transaction)
            data = ledger.load(run)
            tx_hold = os.environ.get("FAKE_BEACON_TX_HOLD")  # a test seam: wait here, between the read and the write
            if tx_hold:
                with open(tx_hold + ".inside", "a") as fh:
                    fh.write(f"{os.getpid()}\n")
                while not os.path.exists(tx_hold) and not stop["v"]:
                    time.sleep(0.05)
            p1 = data["problems"][0]
            answered = [q for q in data["questions"] if q["status"] == "answered"]
            if stop["v"]:
                why = "interrupted"
            elif scenario == "ask" and not answered and not data["questions"]:
                data["questions"].append({"id": 1, "node_id": "P1", "kind": "need_info", "question": os.environ.get("FAKE_BEACON_QUESTION", "Which name?"),
                                          "options": "[]", "status": "open", "answer": ""})
                p1["status"] = "blocked"
                why = "gate_awaiting_human"
            elif scenario == "blocked":         # the worker can do nothing more, and asks nothing
                p1.update(status="blocked", reason=os.environ.get("FAKE_BEACON_BLOCKED", p1.get("reason") or ""))
                why = "gate_awaiting_human"
            elif scenario == "propose" and any(p["status"] == "proposed" for p in data["problems"]):
                p1["status"] = "done"
                why = "gate_awaiting_human"     # beacon's gate: a proposed problem waits for the human
            elif scenario == "usage_limit":     # the next attempt would be more than 6 h away: beacon gives up
                why = "usage_limit"
            elif scenario == "pending" and p1["status"] != "done":
                p1.update(status="pending_verification", candidate="the answer is 42")
                why = "gate_awaiting_human"
            else:
                out_file = os.environ.get("FAKE_BEACON_FILE", "work.txt")
                if out_file:                    # FAKE_BEACON_FILE="": a read-only task (a review) changes nothing
                    with open(os.path.join(cwd, out_file), "a") as fh:
                        fh.write(f"done by the worker{(' with ' + answered[-1]['answer']) if answered else ''}\n")
                for p in data["problems"]:
                    if p["status"] not in ("abandoned", "proposed"):
                        p["status"] = "done"
                why = "gate_no_open_problems"
            ledger.save(run, data)
        # a test seam: the ledger already holds this session's outcome (a question, a candidate) but the job has not
        # ended yet (a loaded Mac between beacon's write and its exit); held until the test creates this file
        after = os.environ.get("FAKE_BEACON_AFTER_SAVE_HOLD")
        if after and not os.path.exists(after):
            with open(after + ".waiting", "a") as fh:
                fh.write(f"{os.getpid()}\n")
        while after and not os.path.exists(after) and not stop["v"]:
            time.sleep(0.05)
        result = {"subtype": "success", "cost_usd": 0.5}
        if why == "usage_limit":        # as the real beacon: the reset is in the session's result, the end does not name it
            result.update(is_error=True, error_kind="rate_limit", text="You've hit your weekly limit",
                          reset_at=float(os.environ.get("FAKE_BEACON_UNTIL") or time.time() + 7 * 3600),
                          reset_text=os.environ.get("FAKE_BEACON_RESET", ""))
        with open(os.path.join(run, "watch.jsonl"), "a") as fh:
            fh.write(json.dumps({"event": "session", "n": n, "result": result, "gate": {"action": "allow", "why": why},
                                 "ts": time.time()}) + "\n")
            if why == "usage_limit":
                fh.write(json.dumps({"event": "end", "why": why, "detail": "Usage limit reached", "ts": time.time()}) + "\n")
        with open(os.path.join(run, "REPORT.md"), "w") as fh:
            fh.write(f"# Report\n{why}\n")
        print(f"[beacon watch] stopped: {why} after 1 session(s). Report: {run}/REPORT.md")
        print(json.dumps({"why": why, "sessions": 1, "cost_usd": 0.5, "detail": ""}, indent=2))
        return 0
    print(f"fake beacon: unknown command {cmd}", file=sys.stderr)
    return 2


sys.exit(main(sys.argv[1:]))
