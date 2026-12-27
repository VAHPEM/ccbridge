#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Which finds places better: `ccbridge find` (the local model) or Claude Code on Haiku?

    find_test.py run   --way find|haiku --cases SET --out DIR --checkouts DIR [--parallel N] [--only ID ...]
    find_test.py score --cases SET --out DIR

SET: JSON Lines, a case a line: {"id", "repo", "commit", "question", "truth": [{"file", "from", "to"}]}; `repo` is the path of a local
repository. It and DIR are private: a place inside a git checkout is refused. `run` checks every commit out once below --checkouts (never
under /tmp), asks each case once and appends one record to DIR/<way>.jsonl; started again, it does only what has no record yet. A run that
broke (no answer of either kind) is printed, gets no record and is tried at the next start; the exit code is 1 then.
`score`: right = a returned place lies in a range of the truth. Haiku runs on the plan's login: no API key reaches it."""
import argparse
import concurrent.futures
import fcntl
import json
import math
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from ccbridge import find, localmodel, termlaunch  # noqa: E402

FIND = [str(ROOT / "bin" / "ccbridge"), "find", "--stats", "--"]
CLAUDE = os.environ.get("CCBRIDGE_CLAUDE") or "claude"
TOOLS = "Read,Grep,Glob"
HAIKU_S = 300
FORBIDDEN = ("/tmp", "/var/tmp", "/dev/shm")        # for checkouts
PLACE = re.compile(r"^[\s>*`-]*(?:\d+[.)]\s+)?`?([^\s:`][^:`\n]*):(\d+)`?(?::|\s|$)")
ASK = """You are a file search specialist: explore this repository, read-only, and find the place that answers the question.
Question: %s

Answer with at most 5 places, the best first, each on a line of its own, and nothing else:
file:line: <the exact text of that line>
(file relative to the current folder). If you cannot find it, answer with the one line: not found"""


class Broken(Exception):
    """This run says nothing about the case: no record."""


# --- the private files ---------------------------------------------------------------------------------------------
def private(path):
    path = pathlib.Path(path).expanduser().resolve()
    for d in (path, *path.parents):
        if (d / ".git").exists():
            raise SystemExit("find_test: %s lies in the git checkout %s: the set and its results are private" % (path, d))
    return path


def cases(path):
    out = {}
    for n, line in enumerate(private(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            c = json.loads(line)
            ok = all(isinstance(c[k], str) and c[k] for k in ("id", "repo", "commit", "question")) and c["truth"] \
                and all(isinstance(t["file"], str) and 1 <= t["from"] <= t["to"] for t in c["truth"])
        except (ValueError, LookupError, TypeError):
            ok = False
        if not ok or c["id"] in out or c["commit"].startswith("-"):
            raise SystemExit("find_test: line %d of the set is not a case, or its id is there twice" % n)
        out[c["id"]] = c
    return out


def records(path):
    """{id: record}; a line cut by a kill is no record."""
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                r = json.loads(line)
                out[r["id"]] = r
            except (ValueError, LookupError, TypeError):
                pass
    return out


def same(record, case):
    return all(record.get(k) == case[k] for k in ("question", "commit"))


# --- the checkouts --------------------------------------------------------------------------------------------------
def checkout(case, folder):
    """The commit's tree in a clone of its own, made once; the repository itself is only read."""
    repo = os.path.realpath(os.path.expanduser(case["repo"]))
    at = folder / ("%s-%s" % (os.path.basename(repo), case["commit"][:12]))
    if at.exists():
        return at
    part = folder / (".part-%d" % os.getpid())
    shutil.rmtree(part, ignore_errors=True)         # of a killed run that had this number
    part.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_LFS_SKIP_SMUDGE="1", GIT_TERMINAL_PROMPT="0")
    try:
        for args in (["clone", "-q", "--shared", "--no-checkout", "--", repo, str(part / "t")],
                     ["-C", str(part / "t"), "-c", "core.hooksPath=/dev/null", "checkout", "-q", "--detach", case["commit"]]):
            p = subprocess.run(["git", *args], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace")
            if p.returncode:
                raise SystemExit("find_test: no checkout for the case %s: %s" % (case["id"], p.stderr.strip()[-300:]))
        os.rename(part / "t", at)
    finally:
        shutil.rmtree(part, ignore_errors=True)
    return at


# --- the two ways ---------------------------------------------------------------------------------------------------
def places(text, tree):
    """[[file, line]] of the lines `file:line: text`, at most 5."""
    out = []
    for line in text.splitlines():
        m = PLACE.match(line)
        if m:
            name = m.group(1).strip()
            if os.path.isabs(name):
                name = os.path.relpath(os.path.realpath(name), os.path.realpath(tree))
            out.append([os.path.normpath(name), int(m.group(2))])
    return out[:5]


def ask_find(case, tree):
    p = subprocess.run([*FIND, case["question"]], cwd=str(tree), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    got = re.search(r"requests=(\d+) tokens_in=(\d+) tokens_out=(\d+)", p.stderr)
    if p.returncode not in (0, 1) or not got:
        raise Broken("exit %d: %s" % (p.returncode, (p.stderr or p.stdout).strip()[-300:]))
    return {"places": places(p.stdout, tree) if p.returncode == 0 else [], "answer": p.stdout,
            "tokens_in": int(got.group(2)), "tokens_out": int(got.group(3))}


def haiku_env():
    """The plan's login: no key, no other provider, no session of a Claude Code above."""
    return {k: v for k, v in os.environ.items()
            if k == "CLAUDE_CODE_OAUTH_TOKEN"           # the plan's own login token
            or not k.startswith(localmodel.DROP) and k not in termlaunch.API_KEYS and k not in termlaunch.SESSION_MARKERS}


def ask_haiku(case, tree, tools=TOOLS):
    cmd = [CLAUDE, "-p", ASK % case["question"], "--model", "haiku", "--output-format", "json", "--tools", tools, "--allowedTools", tools,
           "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence"]
    try:
        p = subprocess.run(cmd, cwd=str(tree), env=haiku_env(), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=HAIKU_S)
    except subprocess.TimeoutExpired:
        return {"places": [], "answer": "no answer within %d s" % HAIKU_S, "tokens_in": 0, "tokens_out": 0}
    try:
        d = json.loads(p.stdout)
        if p.returncode or d.get("is_error") or not isinstance(d["result"], str):
            raise ValueError(str(d.get("result")))
        used = list((d.get("modelUsage") or {}).values())
        return {"places": places(d["result"], tree), "answer": d["result"], "turns": d.get("num_turns"),
                "tokens_in": sum(u.get(k) or 0 for u in used for k in ("inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")),
                "tokens_out": sum(u.get("outputTokens") or 0 for u in used)}
    except (ValueError, LookupError, TypeError, AttributeError) as e:
        raise Broken("exit %d: %s" % (p.returncode, (p.stderr.strip() or str(e))[-300:]))


# --- run ------------------------------------------------------------------------------------------------------------
def run(args):
    todo = cases(args.cases)
    if args.only:
        todo = {k: v for k, v in todo.items() if k in args.only}
    out, trees = private(args.out), pathlib.Path(args.checkouts).expanduser().resolve()
    if any(trees == pathlib.Path(x).resolve() or pathlib.Path(x).resolve() in trees.parents for x in FORBIDDEN):
        raise SystemExit("find_test: --checkouts must not lie under a temporary folder of the machine")
    private(trees)
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    trees.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = out / (args.way + ".jsonl")
    ask = ask_find if args.way == "find" else lambda c, t: ask_haiku(c, t, args.tools)
    with open(out / (args.way + ".lock"), "w") as held:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit("find_test: another run of this way is writing to %s" % path)
        done = records(path)
        kept = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in done.values() if r["id"] not in todo or same(r, todo[r["id"]]))
        part = path.with_suffix(".part")                # without a cut line, and without the answers to a question that changed
        part.write_text(kept, encoding="utf-8")
        os.replace(part, path)
        left = [c for c in todo.values() if not (c["id"] in done and same(done[c["id"]], c))]
        where = {c["id"]: checkout(c, trees) for c in left}
        lock, broken = threading.Lock(), []
        with open(path, "a", encoding="utf-8") as f, concurrent.futures.ThreadPoolExecutor(max(1, min(args.parallel, len(find.SEATS)) if args.way == "find" else args.parallel)) as pool:
            def one(c):
                began = time.monotonic()
                try:
                    r = ask(c, where[c["id"]])
                except (Broken, OSError, subprocess.TimeoutExpired) as e:
                    with lock:
                        broken.append(c["id"])
                        print("%s: broken, no record: %s" % (c["id"], e), file=sys.stderr)
                    return
                r = dict(id=c["id"], way=args.way, question=c["question"], commit=c["commit"], seconds=round(time.monotonic() - began, 2), **r)
                with lock:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
                    f.flush()
            list(pool.map(one, left))
    print("%s: %d asked now, %d had a record, %d broken" % (args.way, len(left) - len(broken), len(todo) - len(left), len(broken)))
    return 1 if broken else 0


# --- score ----------------------------------------------------------------------------------------------------------
def rank(record, case):
    """The number of the first right place, 0: none."""
    for n, (name, line) in enumerate(record["places"][:5], 1):
        if any(name == os.path.normpath(t["file"]) and t["from"] <= line <= t["to"] for t in case["truth"]):
            return n
    return 0


def percentile(values, share):
    values = sorted(values)
    return values[max(0, math.ceil(share * len(values)) - 1)] if values else 0


def scored(rs, known):
    ranks = [rank(r, known[r["id"]]) for r in rs]
    seconds = [r["seconds"] for r in rs]
    return {"cases": len(rs), "first": sum(k == 1 for k in ranks), "first5": sum(k > 0 for k in ranks),
            "not_found": sum(not r["places"] for r in rs), "wrong": sum(bool(r["places"]) and not k for r, k in zip(rs, ranks)),
            "median_s": round(percentile(seconds, 0.5), 1), "p95_s": round(percentile(seconds, 0.95), 1),
            "tokens_in": sum(r["tokens_in"] for r in rs), "tokens_out": sum(r["tokens_out"] for r in rs)}


def score(args):
    known, out = cases(args.cases), private(args.out)
    keys = ("cases", "first", "first5", "not_found", "wrong", "median_s", "p95_s", "tokens_in", "tokens_out")
    print("%-6s" % "way" + "".join("%11s" % k for k in keys))
    for way in ("find", "haiku"):
        rs = [r for r in records(out / (way + ".jsonl")).values() if r["id"] in known and same(r, known[r["id"]])]
        if rs:
            s = scored(rs, known)
            print("%-6s" % way + "".join("%11s" % s[k] for k in keys) + ("" if len(rs) == len(known) else "   (of %d)" % len(known)))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="op", required=True)
    for name, fn in (("run", run), ("score", score)):
        p = sub.add_parser(name)
        p.add_argument("--cases", required=True, metavar="SET")
        p.add_argument("--out", required=True, metavar="DIR")
        p.set_defaults(fn=fn)
        if name == "run":
            p.add_argument("--way", required=True, choices=("find", "haiku"))
            p.add_argument("--checkouts", required=True, metavar="DIR")
            p.add_argument("--parallel", type=int, default=1, metavar="N", help="asked at once; `find` never more than its cap")
            p.add_argument("--only", nargs="+", metavar="ID")
            p.add_argument("--tools", default=TOOLS, help="Haiku's tools (default %(default)s); read-only ones only")
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
