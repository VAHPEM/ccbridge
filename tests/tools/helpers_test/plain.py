"""Baseline (b) for the reader: what plain code says about the output of a command. No model.

Written before it was run on the test set. Lines are numbered from 1; the text of a line is never changed, only cut."""
import re

CUT = 200
# pytest pads a long name with one underscore only: the name itself must look like a test then.
HEAD = re.compile(r"^(?:_+ (?P<py>(?:ERROR (?:at \w+ of|collecting) )?[\w./:-]*(?:\[.*\])?(?: \(.*\))?(?: \[.*\])?) _+|(?:FAIL|ERROR): (?P<un>\S+ \(.+\)))\s*$")
SUMMARY_NAME = re.compile(r"^(?:FAILED|ERROR) (?P<name>\S+(?:::|\.py)\S*.*)$")
E_LINE = re.compile(r"^E\s{1,}\S")
RAISED = re.compile(r"^(?:[\w.]+(?:Error|Exception|Failure|Exit|Interrupt|Expired|Warning)|AssertionError)\b.*")
COUNTS = re.compile(r"^(?:=+ )?.*\b\d+ (?:passed|failed|errors?|skipped)\b.*(?: in |$)|^Ran \d+ tests? in|^(?:FAILED|OK)(?: \(.*\))?$")
# Lines that say "error" in a build, a container's log or a script's output (not in quoted code: anchored or with a level mark).
BAD = re.compile(
    r"^\S+:\d+(?::\d+)?: (?:fatal )?error\b|^(?:error|ERROR|fatal|FATAL|panic|npm ERR!)(?:\[\w+\])?:? |^(?:#\d+ [\d.]+ )?(?:ERROR|error|fatal)\b[:\[ ]"
    r"|\blevel=(?:error|fatal|critical)\b|\"level\":\s*\"(?:error|fatal)\"|\blvl=eror\b|\] (?:ERROR|FATAL|PANIC):|\b(?:ERROR|CRITICAL|FATAL)\b[ (]"
    r"|^make(?:\[\d+\])?: \*\*\*|^Traceback \(most recent call last\)|exit code:? [1-9]|command not found$|No such file or directory$")


def cut(s):
    return s if len(s) <= CUT else s[:CUT] + "..."


def facts(text):
    """{'lines': n, 'counts': [(n, line)], 'failed': [{'n', 'name', 'why': (n, line) or None}], 'bad': [(n, line)]}"""
    lines = text.split("\n")
    failed, named, bad, counts, cur, trace = [], [], [], [], None, False
    for n, line in enumerate(lines, 1):
        m = HEAD.match(line)
        if m:
            cur = {"n": n, "name": m.group("py") or m.group("un"), "why": None}
            failed.append(cur)
            trace = False
            continue
        m = SUMMARY_NAME.match(line)
        if m:
            named.append({"n": n, "name": m.group("name"), "why": (n, line)})
        if COUNTS.match(line) and len(line) < 300:
            counts.append((n, line))
        if cur and cur["why"] is None:
            trace = trace or line.startswith("Traceback (most recent call last)")
            if E_LINE.match(line) or (trace and RAISED.match(line)):
                cur["why"] = (n, line)
        if BAD.search(line):
            bad.append((n, line))
    return {"lines": len(lines), "counts": counts, "failed": failed or named, "bad": bad}


def frame(text, exit_code=None, where=""):
    """What code always adds, with or without a model."""
    f = facts(text)
    out = ["exit code: %s" % ("not known" if exit_code is None else exit_code), "output: %d lines%s" % (f["lines"], ", whole: " + where if where else "")]
    out += ["counts: %d: %s" % (n, cut(x.strip())) for n, x in f["counts"][-2:]]
    if f["failed"]:
        out.append("failed tests: %d" % len(f["failed"]))
    return out, f


def answer(text, exit_code=None, where="", names=20, whys=5, tail=30):
    """-> (the text a worker would see, the line numbers it shows)."""
    out, f = frame(text, exit_code, where)
    shown = [n for n, _ in f["counts"][-2:]]
    for i, x in enumerate(f["failed"][:names]):
        out.append("%d: %s" % (x["n"], cut(x["name"])))
        shown.append(x["n"])
        if x["why"] and i < whys and x["why"][0] != x["n"]:
            out.append("  %d: %s" % (x["why"][0], cut(x["why"][1])))
            shown.append(x["why"][0])
    if not f["failed"]:
        seen = set()
        for n, line in f["bad"]:
            key = re.sub(r"\d+", "#", line)[:120]
            if key not in seen and len(seen) < 6:
                seen.add(key)
                out.append("%d: %s" % (n, cut(line)))
                shown.append(n)
    lines = text.split("\n")
    if tail:
        out.append("last %d lines:" % tail)
    for n in range(max(1, len(lines) - tail + 1), len(lines) + 1):
        out.append(cut(lines[n - 1]))
        shown.append(n)
    return "\n".join(out), sorted(set(shown))


def short(text, exit_code=None, where=""):
    """The same without the last lines when it has found a failure (thought of after the measure was frozen: its own row, marked so)."""
    f = facts(text)
    return answer(text, exit_code, where, tail=5 if f["failed"] or f["bad"] else 30)
