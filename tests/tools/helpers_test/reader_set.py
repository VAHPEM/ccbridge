"""The reader's test set: real outputs of 200 lines and more, copied into the private folder with an id.

  python3 reader_set.py build    reader/picked.jsonl (kind, source, file, exit) -> reader/cases.jsonl, a third of each kind kept aside
  python3 reader_set.py truth    reader/truth.jsonl from code (test runs) and reader/hand.jsonl (everything else)

Truth of an output with a failure: 'first' = every line that belongs to the first failure (its head, its error lines, its line in the
summary). A reader has shown the failure when one of its valid quotes stands on such a line."""
import hashlib
import re
import sys

import common
import plain


def first_lines(text):
    """The lines that name the first failure of a test run, by code: head, error lines up to the next head, summary line."""
    lines = text.split("\n")
    f = plain.facts(text)["failed"]
    if not f:
        return [], 0
    start = f[0]["n"]
    heads = [x["n"] for x in f if x["n"] > start]
    end = heads[0] if heads else len(lines) + 1
    got = [start]
    for n in range(start + 1, end):
        line = lines[n - 1]
        if re.match(r"=+ .* =+$", line):
            break
        if line.startswith("E  ") or plain.RAISED.match(line) or re.match(r"^\S+:\d+: \w*(Error|Exception|Failed)?", line) or line.startswith(">"):
            got.append(n)
    short = re.sub(r"^ERROR at \w+ of ", "", f[0]["name"]).split(" (")[0].split(".")[-1]
    for n, line in enumerate(lines, 1):
        if re.match(r"(FAILED|ERROR)\b", line) and short in line:
            got.append(n)
    return sorted(set(got)), len(f)


def twins(group, texts, same=.6):
    """Groups of outputs that share most of their longer lines (a second run of the same thing): they stay on one side."""
    out = []
    for r in group:
        mine = {x for x in texts[r["file"]].split("\n") if len(x) > 20}
        near = [g for g in out if any(len(mine & o) > same * max(1, min(len(mine), len(o))) for _, o in g)]
        joined = [(r, mine)] + [x for g in near for x in g]
        out = [g for g in out if g not in near] + [joined]
    order = {r["file"]: i for i, r in enumerate(group)}
    return sorted(([r["file"] for r, _ in g] for g in out), key=lambda g: min(order[f] for f in g))


def raw(name):
    with open(common.path("reader", "raw", name), encoding="utf-8", errors="replace", newline="") as f:      # line numbers as in cat -n
        return f.read()


def build():
    picked = common.rows(common.path("reader", "picked.jsonl"))
    by = {}
    for r in picked:
        by.setdefault(r["kind"], []).append(r)
    cases = []
    for kind in sorted(by):
        # The order is the hash of the file: nobody chose which ones are kept aside. Every third group of near copies is.
        group = sorted(by[kind], key=lambda r: hashlib.sha256(r["file"].encode()).hexdigest())
        texts = {r["file"]: raw(r["file"]) for r in group}
        aside = {f for i, g in enumerate(twins(group, texts)) if i % 3 == 2 for f in g}
        for i, r in enumerate(group):
            cases.append(dict(r, id="%s%02d" % (kind[:2], i + 1), aside=r["file"] in aside))
    common.write_rows(common.path("reader", "cases.jsonl"), cases)
    for kind in sorted(by):
        print(kind, len(by[kind]), "aside", sum(c["aside"] for c in cases if c["kind"] == kind))
    print("all", len(cases), "aside", sum(c["aside"] for c in cases))


def truth():
    hand = {r["id"]: r for r in common.rows(common.path("reader", "hand.jsonl"))}
    out = []
    for c in common.rows(common.path("reader", "cases.jsonl")):
        got, n = first_lines(raw(c["file"]))
        r = {"id": c["id"], "failed": bool(got), "first": got, "count": n, "by": "code"}
        if c["id"] in hand:
            h = hand[c["id"]]
            r.update({k: h[k] for k in ("failed", "first", "count", "question", "answer_lines") if k in h}, by=h.get("by", "hand"),
                     doubt=bool(re.search(r"\b(doubt|unsure)", h.get("note") or "", re.I)))      # the first reader's own words
        out.append(r)
    common.write_rows(common.path("reader", "truth.jsonl"), out)
    print(len(out), "outputs,", sum(r["failed"] for r in out), "with a failure,", sum(r["by"] == "code" for r in out), "by code")


if __name__ == "__main__":
    {"build": build, "truth": truth}[sys.argv[1]]()
