#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""How often `ccbridge watch` woke the panes, per merged task: from what ccbridge records itself. Read-only, no model, no transcript.

    python3 tests/tools/pane_wakes.py [--days 3] [--until 2027-01-05T12:00] [--repo ccbridge] [--json]

`<home>/watch/wakes.jsonl` (`ccbridge/watch_digest.py`) has one line per round of a pane's watch that printed or kept something.
  wakes    rounds that printed a line: what the digest leaves (a digest that came alone after 30 minutes counts)
  without  rounds that would have printed without the sorting: a round with an ACT line, or one that only kept lines. An upper
           bound: lines that come while the pane works were one wake before, and are several rounds here
  merged   tasks of the repository that were merged in that time (task.json `merged`, `finished`); reviews are none
The record begins when the watch that writes it runs, so "3 days before" is `without` of the same days: the same work and the same
panes. Pane tokens come from the baseline script of the goal, not from here."""
import argparse
import datetime
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from ccbridge import config, orch_ident, tasks  # noqa: E402


def records(home):
    for name in ("wakes.old.jsonl", "wakes.jsonl"):
        try:
            with open(os.path.join(str(home), "watch", name), encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                        yield float(r["at"]), str(r.get("me") or ""), int(r["act"]), int(r["kept"]), int(r["shown"])
                    except (ValueError, KeyError, TypeError):       # a cut last line
                        continue
        except OSError:
            continue


def repo_of(me):
    """The folder in a pane's name (`shop/p1`, `ana:shop/p1`)."""
    return orch_ident.bare(me).rpartition("/")[0]


def epoch(text):
    try:
        return datetime.datetime.fromisoformat(str(text)).timestamp()
    except ValueError:
        return None


def merged(since, until, repo=None):
    """{repository folder: tasks merged}."""
    out = {}
    for t in tasks.all_tasks():
        d, at = t.data, epoch(t.data.get("finished"))
        name = os.path.basename(str(d.get("repo") or ""))
        if d.get("merged") and not d.get("review_of") and at is not None and since <= at < until and repo in (None, name):
            out[name] = out.get(name, 0) + 1
    return out


def count(home, since, until, repo=None):
    """{repository folder: {"wakes", "without", "lines_kept", "merged", and both per merged task (None: none merged)}}."""
    out, done = {}, merged(since, until, repo)
    for at, me, act, kept, shown in records(home):
        name = repo_of(me)
        if not since <= at < until or repo not in (None, name):
            continue
        r = out.setdefault(name, {"wakes": 0, "without": 0, "lines_kept": 0})
        r["wakes"] += bool(act or shown)
        r["without"] += bool(act or kept)
        r["lines_kept"] += kept
    for name in done:
        out.setdefault(name, {"wakes": 0, "without": 0, "lines_kept": 0})
    for name, r in out.items():
        n = r["merged"] = done.get(name, 0)
        r["wakes_per_merged"], r["without_per_merged"] = (round(r[k] / n, 1) if n else None for k in ("wakes", "without"))
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--days", type=float, default=3.0)
    p.add_argument("--until", help="local time, 2027-01-05T12:00; default: now")
    p.add_argument("--repo", help="only this repository's folder name")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    until = epoch(a.until) if a.until else time.time()
    if until is None:
        p.error(f"--until {a.until!r} is no time")
    got = count(config.home(), until - a.days * 86400, until, a.repo)
    if a.json:
        print(json.dumps(got, indent=1, sort_keys=True))
        return 0
    print(f"{'repository':24} {'wakes':>7} {'without':>8} {'merged':>7} {'wakes/merged':>13} {'without/merged':>15}")
    for name, r in sorted(got.items()):
        per = ["-" if r[k] is None else r[k] for k in ("wakes_per_merged", "without_per_merged")]
        print(f"{name or '(no name)':24} {r['wakes']:>7} {r['without']:>8} {r['merged']:>7} {per[0]:>13} {per[1]:>15}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
