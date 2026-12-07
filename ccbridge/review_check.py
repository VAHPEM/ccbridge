# -*- coding: utf-8 -*-
"""The findings contract of an independent review (`ccbridge review new` writes it into the review's spec,
`review apply` reads it): review/SUMMARY.md, review/findings.json, review/F<n>.md, review/F<n>_demo.sh.

Standard library only and no ccbridge import: the review's checklist runs this file as a script
(`python3 <this file> review`) in the reviewer's working directory, `orch_review` imports it. One rule set."""
import json
import os
import re
import sys

SEVERITIES = ("high", "medium", "low")
ID_RE = re.compile(r"^F[1-9][0-9]{0,3}$")
FIELDS = ("id", "severity", "title", "where", "demo", "tests")


def _test_ok(x):
    return isinstance(x, str) and x.strip() == x and x and not x.startswith("-") and not re.search(r"\s", x)


def check(review_dir):
    """-> (findings list, list of what is wrong). An empty error list: the folder keeps the contract."""
    errs = []
    if not os.path.isdir(review_dir):
        return [], [f"{review_dir} is not a folder"]
    summary = os.path.join(review_dir, "SUMMARY.md")
    if not os.path.isfile(summary) or not os.path.getsize(summary):
        errs.append("SUMMARY.md is missing or empty")
    path = os.path.join(review_dir, "findings.json")
    try:
        with open(path, encoding="utf-8") as fh:
            found = json.load(fh)
    except OSError:
        return [], errs + ["findings.json is missing (write [] when there are no findings)"]
    except ValueError as e:
        return [], errs + [f"findings.json is not valid JSON: {e}"]
    if not isinstance(found, list):
        return [], errs + ["findings.json must be a JSON list ([] when there are no findings)"]
    ids = []
    for i, f in enumerate(found):
        where = f"findings.json item {i + 1}"
        if not isinstance(f, dict):
            errs.append(f"{where} is not an object")
            continue
        missing = [k for k in FIELDS if k not in f]
        if missing:
            errs.append(f"{where} lacks {', '.join(missing)}")
            continue
        fid = f["id"]
        if not isinstance(fid, str) or not ID_RE.match(fid):
            errs.append(f"{where}: id {fid!r} is not F<n>")
            continue
        where = f"{fid}"
        if fid in ids:
            errs.append(f"{where}: id used twice")
        ids.append(fid)
        if f["severity"] not in SEVERITIES:
            errs.append(f"{where}: severity {f['severity']!r} is not one of {', '.join(SEVERITIES)}")
        for k in ("title", "where"):
            if not isinstance(f[k], str) or not f[k].strip() or "\n" in f[k] or "\r" in f[k]:
                errs.append(f"{where}: {k} must be a non-empty one-line string")
        if f["demo"] != f"{fid}_demo.sh":
            errs.append(f"{where}: demo must be {fid}_demo.sh (got {f['demo']!r})")
        else:
            demo = os.path.join(review_dir, f["demo"])
            if not os.path.isfile(demo):
                errs.append(f"{where}: {f['demo']} is missing")
            elif not os.access(demo, os.X_OK):
                errs.append(f"{where}: {f['demo']} is not executable (chmod +x)")
        if not isinstance(f["tests"], list) or not all(_test_ok(x) for x in f["tests"]):
            errs.append(f"{where}: tests must be a list of test ids like tests/x.py::name (no spaces, no options)")
        md = os.path.join(review_dir, f"{fid}.md")
        if not os.path.isfile(md) or not os.path.getsize(md):
            errs.append(f"{where}: {fid}.md is missing or empty")
    for name in sorted(os.listdir(review_dir)):
        m = re.match(r"^(F[0-9]+)\.md$", name)
        if m and m.group(1) not in ids:
            errs.append(f"{name} has no entry in findings.json")
    return found, errs


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    d = argv[0] if argv else "review"
    found, errs = check(d)
    for e in errs:
        print(f"{d}: {e}")
    if errs:
        return 1
    print(f"{d}: findings contract kept ({len(found)} finding(s))")
    return 0


if __name__ == "__main__":
    sys.exit(main())
