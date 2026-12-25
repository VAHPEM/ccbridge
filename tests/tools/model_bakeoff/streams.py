#!/usr/bin/env python3
"""What the builders' session streams show beyond builder.jsonl, one line per model.

  streams.py DIR        DIR: the --out folder of bakeoff.py; reads runs/MODEL/TASK/RUN/session*.jsonl

A run stopped by the time limit ends without a result line, so its tokens are missing from builder.jsonl. The count here
is Claude Code's own estimate while it thinks: good for comparing models, not for a bill. `capped` counts answers that
were thinking only and were followed by no tool and no text: the output limit was used up."""
import json
import pathlib
import statistics
import sys


def read(path):
    """-> (answers, thinking tokens (estimate), answers that were thinking only, the longest thinking)."""
    answers, order, last, thought, longest = {}, [], 0, 0, 0
    with path.open(errors="replace") as f:
        for line in f:
            if '"thinking_tokens"' not in line and '"assistant"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("subtype") == "thinking_tokens":
                n = e.get("estimated_tokens") or 0
                if n < last:                    # a new stretch began
                    thought, longest = thought + last, max(longest, last)
                last = n
            elif e.get("type") == "assistant":
                m = e.get("message") or {}
                if m.get("id") not in answers:
                    order.append(m.get("id"))
                answers.setdefault(m.get("id"), set()).update(c.get("type") for c in m.get("content") or [])
    thought, longest = thought + last, max(longest, last)
    return len(order), thought, sum(answers[i] == {"thinking"} for i in order), longest


def summary(out):
    rows = []
    for top in sorted(p for p in (pathlib.Path(out) / "runs").glob("*") if p.is_dir()):
        runs = {}
        for p in top.glob("*/*/session*.jsonl"):
            runs.setdefault(p.parent, []).append(read(p))
        if runs:
            per = [[sum(x[k] for x in v) for k in range(3)] + [max(x[3] for x in v)] for v in runs.values()]
            rows.append({"model": top.name, "runs": len(per), "median_answers": statistics.median(x[0] for x in per),
                         "median_thinking": int(statistics.median(x[1] for x in per)),
                         "capped": sum(x[2] for x in per), "runs_with_capped": sum(x[2] > 0 for x in per),
                         "longest_thinking": max(x[3] for x in per)})
    return rows


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    for row in summary(sys.argv[1]):
        print(json.dumps(row))
