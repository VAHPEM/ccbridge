#!/usr/bin/env python3
"""`check.py CASE...`: is result.json complete for these cases? Exit 0 only if the hash fits the files here, each named case has its runs with
their numbers, and its verdict is the one that follows from them. A measured fail is complete: this judges completeness, not success."""
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULT = "result.json"
# case -> (the fewest runs, numbers that at least one of its runs must have)
CASES = {
    "database": (1, ("postgres", "temporal", "tcp_sockets_of_postgres")),
    "runner": (2, ("jobs", "interrupted", "lost", "doubled", "noticed_after_s")),
    "servers": (4, ("jobs", "lost", "doubled", "away_s", "answers_again_after_s")),
    "worker": (2, ("jobs", "lost", "doubled", "frozen_s", "activity_attempts_timed_out", "same_runner")),
    "reboot": (1, ("jobs", "lost", "doubled", "running_at_the_reset", "waiting_at_the_reset", "continued_before_any_login")),
    "limit": (2, ("jobs", "lost", "doubled", "started_before_T", "continued_after_T_s", "over_while_off")),
    "access": (4, ("answered", "ports_that_listen")),
    "cost": (4, ("shards", "minutes", "calls_per_s", "wal_mb_per_day_extrapolated", "temporal_memory_mb", "disk_after_mb", "worker_code_lines")),
    "alternative": (5, ("covered",)),
}


def digest(here=HERE):
    """Over the name and the content of every file below `here` but the result itself."""
    h = hashlib.sha256()
    for p in sorted(p for p in here.rglob("*") if p.is_file()):
        name = p.relative_to(here).as_posix()
        if name != RESULT and "__pycache__" not in name:
            h.update(name.encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def verdict(runs):
    return "pass" if runs and all(r.get("ok") is True for r in runs) else "fail"


def faults(result, cases, want_hash):
    """What is missing, in words; [] when complete."""
    out = []
    if result.get("sha256") != want_hash:
        out.append("the hash does not fit: the files changed after the measurement")
    for k in ("date", "releases"):
        if not result.get(k):
            out.append(f"no {k}")
    for name in cases:
        if name not in CASES:
            out.append(f"{name}: no such case")
            continue
        case = (result.get("cases") or {}).get(name)
        if not isinstance(case, dict):
            out.append(f"{name}: not measured")
            continue
        fewest, keys = CASES[name]
        runs = case.get("runs") or []
        if len(runs) < fewest:
            out.append(f"{name}: {len(runs)} runs, at least {fewest} are needed")
        for i, r in enumerate(runs):
            if not isinstance(r.get("ok"), bool) or not r.get("numbers") or not r.get("run"):
                out.append(f"{name}: run {i + 1} has no numbers, no name or no result")
        have = {k for r in runs for k in (r.get("numbers") or {})} | set(case.get("numbers") or {})
        out += [f"{name}: the number {k} is missing" for k in keys if k not in have]
        if name == "cost":
            long = {r["numbers"].get("shards") for r in runs if (r.get("numbers") or {}).get("minutes", 0) >= 30}
            out += [f"cost: no idle run of 30 minutes with {n} shards" for n in (4, 512) if n not in long]
        if name == "runner" and sum((r.get("numbers") or {}).get("interrupted", 0) for r in runs) < 20:
            out.append("runner: fewer than 20 killed runners")
        if not case.get("evidence"):
            out.append(f"{name}: no evidence")
        if case.get("verdict") != verdict(runs):
            out.append(f"{name}: the verdict {case.get('verdict')!r} does not follow from the runs, which say {verdict(runs)!r}")
    return out


def main(argv, here=HERE):
    if not argv:
        print("usage: check.py CASE... (" + " ".join(CASES) + ")", file=sys.stderr)
        return 2
    try:
        result = json.loads((here / RESULT).read_text())
    except (OSError, ValueError) as e:
        print(f"{RESULT} cannot be read: {e}")
        return 1
    bad = faults(result, argv, digest(here))
    print("\n".join(bad) or "complete: " + ", ".join(f"{c} {result['cases'][c]['verdict']}" for c in argv))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
