#!/usr/bin/env python3
"""Finds tasks in our own history: finished commits that changed code and tests, whose tests fail on the parent commit
and pass on the commit, here, in the closed room.

  mine.py list                         every commit that changed code and tests, with its size
  mine.py probe [--jobs N] [--out F]   runs the tests of the listed commits on both sides (resumable, JSONL)
  mine.py freeze PICKS                 PICKS: lines `id repo commit difficulty`; writes tasks.json with the test names
  mine.py check [--jobs N]             the judge on every frozen task: the finished code is solved, the base is not"""
import argparse
import concurrent.futures as cf
import json
import pathlib
import re
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import judge  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
REPOS = ("ccbridge", "labhand", "mast", "ccbridge-mast", "ccbridge-tokaudit")
SLOW_S = 240


def commits(repo):
    for line in judge.git(repo, "log", "--no-merges", "--format=%h|%ad|%s", "--date=short", "main").splitlines():
        h, day, title = line.split("|", 2)
        row = size(repo, h)
        if row:
            yield dict(repo=repo, commit=h, day=day, title=title, **row)


def size(repo, commit):
    code, tests, other = {}, {}, []
    for n in judge.git(repo, "show", "--numstat", "--no-renames", "--format=", commit).splitlines():
        a, b, f = n.split("\t")
        if a == "-":
            other.append(f)
        elif judge.is_test(f):
            tests[f] = int(a) + int(b)
        elif f.endswith(".md") or f.endswith(".txt"):
            other.append(f)
        else:
            code[f] = int(a) + int(b)
    if not code or not any(re.search(r"(^|/)test_\w+\.py$", f) for f in tests):
        return None
    return {"code_files": len(code), "code_lines": sum(code.values()), "code": sorted(code), "tests": sorted(tests)}


def level(row):
    if row["code_files"] == 1 and row["code_lines"] < 40:
        return "easy"
    return "medium" if row["code_files"] <= 4 and row["code_lines"] <= 160 else "hard"


def test_files(repo, commit, row):
    """The test files the commit touched, and those that name a module it changed (at most 12: what else could break)."""
    have = [f for f in judge.test_paths(repo, commit) if re.search(r"(^|/)test_\w+\.py$", f)]
    mine = [f for f in row["tests"] if f in have]
    mods = [pathlib.PurePath(f).stem for f in row["code"] if f.endswith(".py")]
    near = []
    for f in have:
        if f not in mine and mods:
            text = judge.git(repo, "show", f"{commit}:{f}")
            hits = sum(len(re.findall(rf"\b{re.escape(m)}\b", text)) for m in mods if m != "__init__")
            if hits:
                near.append((-hits, f))
    return mine, [f for _, f in sorted(near)[:max(0, 12 - len(mine))]]


def probe(row):
    repo, commit = row["repo"], row["commit"]
    mine, near = test_files(repo, commit, row)
    after = judge.tests_on(repo, commit, mine, base=commit, timeout=SLOW_S)
    before = judge.tests_on(repo, commit, mine, base=commit + "^", timeout=SLOW_S) if after else {}
    hidden = sorted(t for t, s in after.items() if s == "pass" and before.get(t) != "pass")
    return dict(row, level=level(row), files=mine, near=near, passed=sum(s == "pass" for s in after.values()),
                failed=sum(s == "fail" for s in after.values()), hidden=len(hidden),
                red=sum(before.get(t) == "fail" for t in hidden), names=hidden[:12])


def freeze(line, ex):
    """One row of tasks.json: three runs on the commit and two on its parent, independent of each other, in pool `ex`."""
    tid, repo, commit, lv = line.split()[:4]
    row = size(repo, commit)
    mine, near = test_files(repo, commit, row)
    files = mine + near
    runs = [ex.submit(judge.tests_on, repo, commit, files, base=b) for b in [commit] * 3 + [commit + "^"] * 2]
    runs = [f.result() for f in runs]
    after, before = runs[:3], runs[3:]
    always = {t for t in after[0] if all(r.get(t) == "pass" for r in after)}
    hidden = sorted(t for t in always if all(r.get(t) != "pass" for r in before))
    keep = sorted(t for t in always if all(r.get(t) == "pass" for r in before))
    full = judge.git(repo, "rev-parse", commit).strip()
    return dict(id=tid, repo=repo, commit=full, base=judge.git(repo, "rev-parse", full + "^").strip(), difficulty=lv,
                code_files=row["code_files"], code_lines=row["code_lines"], files=files, hidden=hidden, keep=keep)


def check(task, commit):
    """The judge's word on a tree with the code of `commit`, as if a model had left it."""
    with tempfile.TemporaryDirectory(prefix="bakeoff-check-") as d:
        judge.export(task["repo"], commit, pathlib.Path(d) / "t")
        return judge.judge(task, pathlib.Path(d) / "t")


def check_all(jobs):
    rows, bad = json.loads((HERE / "tasks.json").read_text()), 0
    with cf.ThreadPoolExecutor(jobs) as ex:
        ends = [(t, ex.submit(check, t, t["commit"]), ex.submit(check, t, t["base"])) for t in rows]
        print("task|repository|commit|difficulty|code files|code lines|hidden|keep|finished code|base")
        for t, done, base in ends:
            done, base = done.result(), base.result()
            ok = done["solved"] and not base["solved"] and base["hidden_passed"] == 0 and not base["broken"]
            bad += not ok
            print(t["id"], t["repo"], t["commit"][:7], t["difficulty"], t["code_files"], t["code_lines"], done["hidden"],
                  len(t["keep"]), *(f"{x['hidden_passed']}/{x['hidden']} hidden, {len(x['broken'])} broken"
                                    for x in (done, base)), "ok" if ok else "WRONG", sep="|", flush=True)
    return 1 if bad else 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", choices=("list", "probe", "freeze", "check"))
    p.add_argument("picks", nargs="?")
    p.add_argument("--jobs", type=int, default=8)
    p.add_argument("--out", default="probe.jsonl")
    p.add_argument("--repo", action="append", choices=REPOS, help="only these (default: all)")
    a = p.parse_args()
    if a.what == "check":
        return check_all(a.jobs)
    if a.what == "freeze":
        lines = [x for x in pathlib.Path(a.picks).read_text().splitlines() if x.strip() and x[0] != "#"]
        have = json.loads((HERE / "tasks.json").read_text()) if (HERE / "tasks.json").exists() else []
        old = {(r["id"], r["repo"]): r for r in have}       # delete a row to freeze it again
        with cf.ThreadPoolExecutor(a.jobs) as ex, cf.ThreadPoolExecutor(len(lines) or 1) as each:
            rows = list(each.map(lambda x: old.get(tuple(x.split()[:2])) or freeze(x, ex), lines))
        (HERE / "tasks.json").write_text(json.dumps(rows, indent=1) + "\n")
        for r in rows:
            print(r["id"], r["difficulty"], "hidden", len(r["hidden"]), "keep", len(r["keep"]))
        return
    rows = [r for repo in a.repo or REPOS for r in commits(repo)]
    if a.what == "list":
        for r in rows:
            print(r["repo"], r["commit"], r["day"], level(r), r["code_files"], r["code_lines"], r["title"][:90], sep="|")
        return
    out = pathlib.Path(a.out)
    done = {(r["repo"], r["commit"]) for r in map(json.loads, out.read_text().splitlines())} if out.exists() else set()
    todo = [r for r in rows if (r["repo"], r["commit"]) not in done and r["code_lines"] <= 450]
    with cf.ThreadPoolExecutor(a.jobs) as ex, out.open("a") as f:
        for r in cf.as_completed([ex.submit(probe, r) for r in todo]):
            try:
                f.write(json.dumps(r.result()) + "\n")
            except Exception as e:                      # one commit that cannot be probed ends nothing
                print("skipped:", str(e)[:200], file=sys.stderr)
            f.flush()


if __name__ == "__main__":
    raise SystemExit(main())
