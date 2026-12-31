# -*- coding: utf-8 -*-
"""Characters per call of the commands `ccbridge/brief.py` shortens, by replay: each command runs twice on the same
prepared state (a small, medium and large board), once with `--full` (the old output) and once as a pane gets it.

    python3 -m pytest tests/test_brief.py -k replayed -s

It runs under the suite's conftest, which is what lets a worker's process call the orchestrator's commands on a scratch
home; from a shell outside any job `python3 tests/tools/brief_replay.py` works too.
Everything is made up and lives in a scratch CCBRIDGE_HOME that is removed afterwards; the ledger, the merge queue's
text and the REQ's document are stand-ins. No transcript and no real record is read."""
import contextlib
import io
import os
import sys
from unittest import mock

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(TESTS), TESTS]

import tmp_owner  # noqa: E402
from ccbridge import (cli, cli_rules, config, jobs, orch_base, orch_ident, orch_owner, orch_problems, orchestrator,  # noqa: E402
                      proctree, store_public, tasks)

ME = "app:me"
SIZES = {"small": 3, "medium": 12, "large": 40}
WORDS = "The importer keeps one key of two and the check that should see it passes anyway. "


def ledger(cfg, t):
    """Every fourth task waits for an answer and a verification."""
    if not t.data.get("title", "").endswith(("0", "4", "8")):
        return {"questions": [], "pending": [], "problems": [], "proposed": []}
    return {"questions": [{"id": 4, "kind": "need_info", "node_id": "P1", "question": "Which key stays? " + WORDS}],
            "pending": [{"id": "P2", "title": "the importer keeps both keys", "candidate": "/w/importer"}],
            "problems": [], "proposed": []}


def req(ident):
    return {"id": "R1", "state": "open", "kind": "experiment", "repo": "repo", "question": "Which parser is faster? " + WORDS,
            "decision": "which one to keep", "default": "keep the old one", "goal": "G-1", "base": "abc", "dir": "/d",
            "budget": {"sessions": 3, "usd": 10}, "blocks": ["plan"], "files": ["brief.md"], "analysis_sha256": "f" * 64,
            "rule_sha256": "e" * 64, "history": [{"at": "t", "from": "new", "to": "open", "actor": "a", "why": WORDS}] * 6}


def queue(n):
    lines = ["merge queue repo (/repo): 0 queued; runner none; flakes 3"]
    for i in range(n):
        state = "merge_failed: 1 test(s) failed; suite failed: tests/test_x.py" if i % 6 == 5 else \
            "merge_done: merged into main (batch b1, 1 task(s), main fast-forwarded to the tested commit)"
        lines.append(f"  2026-12-31T12:{i % 60:02d}:00 t1231-1200{i % 60:02d}-task-{i}: {state}")
        lines.append("  outside the box: passed (41 files)")
    return "\n".join(lines)


def state(n, root):
    """`n` open tasks (a third the caller's own), a job of the first with `n` tool calls, `n // 3` messages."""
    repo = os.path.join(root, "repo")
    os.makedirs(repo)
    made = []
    for i in range(n):
        t = tasks.new_task(f"repair importer {i}", repo=repo, workdir=repo, error="boom" if i % 4 == 0 else "",
                           owner=ME if i % 3 == 0 else "app:busy")
        t.update(status="failed_to_start" if i % 4 == 0 else "review")
        (t.dir / "spec.md").write_text((WORDS + "\n") * 60, encoding="utf-8")
        (t.dir / "decisions.md").write_text(("answer: " + WORDS + "\n") * n, encoding="utf-8")
        (t.dir / "progress.md").write_text(("note: " + WORDS + "\n") * n, encoding="utf-8")
        made.append(t)
    jid = "20261231-120000-repair"
    d = config.home() / "jobs" / jid
    d.mkdir(parents=True)
    jobs.write_json(d / "meta.json", {"id": jid, "kind": "claude", "cwd": repo, "created": "2026-12-31T12:00:00"})
    jobs.write_json(d / "result.json", {"cost_usd": 1.0, "num_turns": n})
    call = '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Bash","input":{"command":"pytest -q"}}]}}'
    final = '{"type":"result","subtype":"success","result":"' + (WORDS + "\\n") * 8 + '"}'
    (d / "stream.jsonl").write_text("\n".join([call] * (n * 4) + [final]) + "\n", encoding="utf-8")
    for i in range(max(1, n // 3)):
        run(["--as", "app:busy", "orch", "msg", ME, f"message {i}: " + WORDS * (2 + 8 * (i % 2))])
    return made[0].id, jid


def run(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        orch_ident.forget()
        code = cli.main(argv)
    if code not in (0, 3):
        raise SystemExit(f"{argv}: exit {code}: {out.getvalue()[-500:]}")
    return out.getvalue().rstrip("\n")


def measure(n):
    """-> {command: (characters with --full, characters short)}."""
    scratch = tmp_owner.TemporaryDirectory()
    root = scratch.name
    seen = set()

    def claim(conv, steps, now=None):
        new = [s for s in steps if (conv, s) not in seen]
        seen.update((conv, s) for s in new)
        return new
    env = {k: v for k, v in os.environ.items()
           if k not in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV)}
    env["CCBRIDGE_HOME"] = os.path.join(root, "home")
    try:
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(orch_base, "_known_pane_hosts", return_value={}), \
                mock.patch.object(orch_ident, "worker_above", return_value=False), \
                mock.patch.object(orch_owner, "pane_hosts", return_value={}), \
                mock.patch.object(orch_problems, "ledger_state", side_effect=ledger), \
                mock.patch.object(orchestrator, "ledger_state", side_effect=ledger), \
                mock.patch.object(orchestrator, "req_show", side_effect=req), \
                mock.patch.object(orchestrator, "usage", return_value={"sessions": 1, "usd": 2.0}), \
                mock.patch.object(store_public, "merges", side_effect=lambda repo, log: queue(n)), \
                mock.patch.object(cli_rules, "claim", side_effect=claim), \
                mock.patch.object(cli_rules, "caller", return_value=("orchestrator", "s:1")):
            tid, jid = state(n, root)
            out = {}
            for name, argv in (("task show", ["task", "show", tid]), ("board", ["board"]), ("tick", ["tick"]),
                               ("questions", ["questions"]), ("orch inbox", ["orch", "inbox", "--peek"]),
                               ("merge status", ["merge", "status"]), ("req show", ["req", "show", "R1"]),
                               ("digest", ["digest", jid]), ("rules step", ["rules", "step", "merge"])):
                full = run(["--as", ME] + argv + ["--full"])
                if name == "rules step":
                    run(["--as", ME] + argv)        # the first call prints the card: measured is the next one
                out[name] = (len(full), len(run(["--as", ME] + argv)))
            return out
    finally:
        orch_ident.forget()
        scratch.cleanup()


def main():
    got = {size: measure(n) for size, n in SIZES.items()}
    print("| command | " + " | ".join(f"{s} ({n} tasks): `--full` → short" for s, n in SIZES.items()) + " |")
    print("|---|" + "---:|" * len(SIZES))
    for name in got["small"]:
        print(f"| `{name}` | " + " | ".join(f"{got[s][name][0]:,} → {got[s][name][1]:,}" for s in SIZES) + " |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
