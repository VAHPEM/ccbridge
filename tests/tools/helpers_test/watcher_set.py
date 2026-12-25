"""The watcher's test set: old jobs with a label each, as cases the trial can play back.

  python3 watcher_set.py build    watch/pool.jsonl, watch/labels-first.json, watch/first-*.json, watch/made.json -> watch/cases.jsonl
  python3 watcher_set.py second   a third of the cases, chosen by hash, for the second reader -> watch/second-in.json (ids only)
  python3 watcher_set.py agree    how often the second reader says the same as the first (both sets)

Every trouble the first reader found is in; quiet jobs: those without a record first, then by hash. Rounds of one task stay on one side."""
import calendar
import collections
import glob
import hashlib
import json
import os
import re
import sys
import time

import common
import steps as stepmod

QUIET = 60


def order(x):
    return hashlib.sha256(x.encode()).hexdigest()


def labels():
    out = {}
    for p in [common.path("watch", "labels-first.json")] + sorted(glob.glob(common.path("watch", "first-*.json"))):
        with open(p, encoding="utf-8") as f:
            out.update({r["id"]: r for r in json.load(f)})
    return out


def answers(job):
    """What the worker was told while the job ran: the answers in the task's log of decisions, with their time."""
    try:
        with open(os.path.join(job["base"], "tasks", job["task"], "decisions.md"), encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return []
    out = []
    for part in re.split(r"^(?=## \d{4}-)", text, flags=re.M):
        m = re.match(r"## (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)([+-])(\d\d):?(\d\d) \S+ answer\b", part)
        a = re.search(r"^A: (.*)", part, re.M | re.S)
        if not m or not a:
            continue
        off = (int(m.group(3)) * 60 + int(m.group(4))) * 60 * (1 if m.group(2) == "+" else -1)
        t = calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")) - off
        if job["start"] <= t <= job["end"]:
            out.append([t, a.group(1).strip()])
    return out


def second_of(job, step, given):
    """The second at which step number `step` was taken (numbers as in the dossier: without the answers)."""
    return given[min(max(step, 1), len(given)) - 1]["t"] if given and step else 0


def case(job, label, which, made=None):
    given = stepmod.read(stepmod.of_run(os.path.join(job["rb"], job["run"]), job["start"], job["end"]), job["start"], job["end"])
    length = job["end"] - job["start"]
    noticed = length if label.get("noticed_min") is None else label["noticed_min"] * 60      # whole minutes, rounded down
    keep = {k: job[k] for k in ("id", "base", "task", "rb", "run", "start", "end")}
    truth = {"kind": label["kind"] if label["trouble"] else "none", "spec": label.get("spec") or "", "from": 0, "noticed": length,
             "sure": bool(label["sure"]), "seen_by": "nobody" if label.get("noticed_min") is None else "orchestrator"}
    if label["trouble"]:
        seen = second_of(job, label.get("from_step"), given)
        truth.update({"from": seen, "noticed": max(noticed, seen)})
    return dict(keep, set=which, answers=answers(job), truth=truth, **({"made": made} if made else {}))


def sides(cases):
    """Every third task (in the order of its hash, troubled and quiet apart) is kept aside, with all its jobs."""
    by = collections.defaultdict(list)
    for c in cases:
        by[c["task"]].append(c)
    for bad in (True, False):
        group = [t for t in sorted(by, key=order) if any(c["truth"]["kind"] != "none" for c in by[t]) == bad]
        for i, t in enumerate(group):
            for c in by[t]:
                c["aside"] = i % 3 == 2
    return cases


def build():
    pool, first = {r["id"]: r for r in common.rows(common.path("watch", "pool.jsonl"))}, labels()
    bad = [i for i, r in first.items() if r["trouble"]]
    calm = sorted((i for i, r in first.items() if not r["trouble"] and r["kind"] == "none" and r["sure"]),
                  key=lambda i: (pool[i]["pre"] != "Q", order(i)))[:QUIET]
    cases = sides([case(pool[i], first[i], "real") for i in bad + calm])
    made, p = [], common.path("watch", "made.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            made = [m for m in json.load(f) if m["sure"]]
    cases += sides([case(pool[m["id"]], {"trouble": True, "kind": "forgotten", "spec": m["requirement"], "from_step": m["from_step"], "sure": True},
                         "made", {"after": m["after"], "requirement": m["requirement"]}) for m in made])
    common.write_rows(common.path("watch", "cases.jsonl"), cases)
    n = collections.Counter((c["set"], c["truth"]["kind"], "aside" if c["aside"] else "open") for c in cases)
    for k in sorted(n):
        print(*k, n[k])
    print("unsure", sum(not c["truth"]["sure"] for c in cases), "noticed by nobody", sum(c["truth"]["seen_by"] == "nobody" and
          c["truth"]["kind"] != "none" for c in cases if c["set"] == "real"), "with answers", sum(bool(c["answers"]) for c in cases))


def second():
    real = [c for c in common.rows(common.path("watch", "cases.jsonl")) if c["set"] == "real"]
    ids = []
    for bad in (True, False):
        group = sorted((c["id"] for c in real if (c["truth"]["kind"] != "none") == bad), key=lambda i: order("second" + i))
        ids += group[:(len(group) + 2) // 3]
    with open(common.path("watch", "second-in.json"), "w", encoding="utf-8") as f:
        json.dump(sorted(ids), f)
    print(len(ids))


def kappa(pairs):
    n = len(pairs)
    same = sum(a == b for a, b in pairs) / n
    chance = sum(sum(a == k for a, _ in pairs) * sum(b == k for _, b in pairs) for k in {x for p in pairs for x in p}) / n / n
    return same, (same - chance) / (1 - chance) if chance < 1 else 1.0


def agree():
    first, pairs = labels(), []
    for p in sorted(glob.glob(common.path("watch", "second-?.json"))):
        with open(p, encoding="utf-8") as f:
            pairs += [(first[r["id"]], r) for r in json.load(f)]
    if pairs:
        print("watcher: %d jobs; trouble or not: same %.2f, kappa %.2f" % ((len(pairs),) + kappa([(a["trouble"], b["trouble"]) for a, b in pairs])))
        both = [(a["kind"], b["kind"]) for a, b in pairs if a["trouble"] and b["trouble"]]
        print("  both say trouble: %d, same kind %d" % (len(both), sum(a == b for a, b in both)))
        for a, b in pairs:
            if a["trouble"] != b["trouble"]:
                print("  apart:", a["id"], a["kind"], a["sure"], "|", b["kind"], b["sure"], b.get("what"))
    p = common.path("reader", "second.json")
    if os.path.exists(p):
        truth = {r["id"]: r for r in common.rows(common.path("reader", "truth.jsonl"))}
        with open(p, encoding="utf-8") as f:
            rows = [(truth[r["id"]], r) for r in json.load(f)]
        print("reader: %d outputs; failed or not: same %.2f, kappa %.2f" % ((len(rows),) + kappa([(a["failed"], b["failed"]) for a, b in rows])))
        red = [(a, b) for a, b in rows if a["failed"] and b["failed"]]
        print("  the same first failure (a line in common): %d of %d" % (sum(bool(set(a["first"]) & set(b["first"])) for a, b in red), len(red)))
        ask = [(a, b) for a, b in rows if a.get("answer_lines")]
        print("  a common answer line: %d of %d" % (sum(bool(set(a["answer_lines"]) & set(b["answer_lines"])) for a, b in ask), len(ask)))
        for a, b in rows:
            if a["failed"] != b["failed"] or (a["failed"] and not set(a["first"]) & set(b["first"])) or \
                    (a.get("answer_lines") and not set(a["answer_lines"]) & set(b["answer_lines"])):
                print("  apart:", a["id"], a["failed"], a["first"][:4], a.get("answer_lines"), "|", b["failed"], b["first"][:4], b["answer_lines"], b.get("note"))


if __name__ == "__main__":
    {"build": build, "second": second, "agree": agree}[sys.argv[1]]()
