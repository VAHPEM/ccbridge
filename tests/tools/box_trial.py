#!/usr/bin/env python3
"""The box (docs/design/STORE.md, section 3) on this machine: the same work with box=off and box=on, results and times side by side.

    tests/tools/box_trial.py [start verify demo reqbg suite] [--merge main]    `suite`: the whole merge suite, by config `merge_suite`

No model (real sessions: `box_trial_sessions.py`). A scratch CCBRIDGE_HOME and a clone of this tree (its uncommitted work in a commit of the
clone) in a folder of your home, removed at the end (`--keep`); your tasks and settings are not touched. Exit 0: everything came out the same."""
import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
QUICK = ("start", "verify", "demo", "reqbg")
VERIFY = "python3 -m pytest -q -p no:cacheprovider tests/test_names.py tests/test_pgstore_cli.py"
DEMO = """#!/bin/sh
# a review's demo: its defect is there while the tree has no file `fixed`
[ -e "$1/fixed" ] && echo FIXED && exit 1
echo DEFECT: no file fixed
"""
BG = ("import hashlib, os, sys; b = open(sys.argv[1], 'rb').read(); print(len(b), hashlib.sha256(b).hexdigest())\n"
      "open(os.path.join(sys.argv[2], 'result.txt'), 'w').write('kept')")


def git(cwd, *a):
    return subprocess.run(["git", "-c", "user.name=trial", "-c", "user.email=trial@invalid", "-c", "core.hooksPath=/dev/null", *a], cwd=str(cwd),
                          check=True, capture_output=True, text=True).stdout


class Trial:
    def __init__(self, top, plugins, suite, merge):
        self.suite, self.merge = suite, merge
        self.top, self.H, self.plugins, self.bad = top, top / "H", plugins, []
        self.H.mkdir(mode=0o700)
        os.environ["CCBRIDGE_HOME"] = str(self.H)
        self.set("off")

    def set(self, box, **more):
        (self.H / "config.json").write_text(json.dumps(dict({"box": box, "window": False, "notify": False, "token_audit": False, "plugins": self.plugins,
                                            "beacon_runs": str(self.top / "runs"), "worktrees_dir": str(self.H / "worktrees")}, **more)))

    def say(self, what, off, on, same=None):
        """One line per part: `off` / `on` are (result, seconds)."""
        good = off[0] == on[0] if same is None else same
        self.bad += [] if good else [what]
        print(f"{what}: {'same result' if good else 'NOT the same'}\n    without: {off[1]:8.2f} s  {off[0]}\n    in it:   {on[1]:8.2f} s  {on[0]}",
              flush=True)

    def both(self, what, fn):
        """`fn()` -> its result, with the box and without; a first run of each is not counted (file cache)."""
        out = {}
        for k in ("off", "on") * 3:
            self.set(k)
            t = time.monotonic()
            r = fn()
            out.setdefault(k, []).append((r, time.monotonic() - t))
        got = {k: ([r for r, _ in v], statistics.median(s for _, s in v[1:])) for k, v in out.items()}
        self.say(what, *[(r[0] if all(x == r[0] for x in r) else r, s) for r, s in (got["off"], got["on"])])

    def clone(self):
        """A clone of this tree as it is now, with a commit of what git would take."""
        c = self.top / "repo"
        git(self.top, "clone", "-q", "--no-hardlinks", str(ROOT), str(c))
        files = [f for f in git(ROOT, "ls-files", "-z", "-c", "-o", "--exclude-standard").split("\0") if f]
        from ccbridge import harness
        for f in files:
            if harness.left_out(f) or not (ROOT / f).is_file():
                continue
            (c / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / f, c / f)
        rules = c / harness.RULES_FILE
        rules.write_bytes(harness.BLOCK.sub(b"", rules.read_bytes()))
        git(c, "add", "-A")
        if git(c, "status", "--porcelain"):
            git(c, "commit", "-q", "-m", "the tree under trial")
        if self.merge:
            git(c, "merge", "-q", "--no-edit", "origin/" + self.merge)
        return c

    def worktree(self, name):
        w = self.H / "worktrees" / name
        if not (self.top / "repo").exists():
            self.clone()
        git(self.top / "repo", "worktree", "add", "-q", "--detach", str(w))
        return w


# --- without a model ---------------------------------------------------------------------------------------------------
def part_start(t):
    """What a box alone costs: a program that does nothing, 40 times each."""
    from ccbridge import ledgerio
    w = t.worktree("start")
    took = {}
    for k in ("off", "on") * 2:
        t.set(k)
        took[k] = [ledgerio.run_check("true", str(w), 60)["seconds"] for _ in range(40)]
    off, on = (statistics.median(took[k]) for k in ("off", "on"))
    print(f"start of a box: {1000 * (on - off):.0f} ms (median of 40: {1000 * off:.0f} ms without, {1000 * on:.0f} ms in it, "
          f"slowest {1000 * max(took['on']):.0f} ms)", flush=True)


def part_verify(t):
    from ccbridge import ledgerio
    w = str(t.worktree("verify"))

    def one(cmd):
        r = ledgerio.run_check(cmd, w, 600)
        return r["exit"], r["tail"].splitlines()[-1].split(" in ")[0] if r["tail"] else ""
    t.both("verify command, passes", lambda: one(VERIFY))
    t.both("verify command, fails", lambda: one("git status --short && python3 -c 'import ccbridge; raise SystemExit(3)'"))


def part_demo(t):
    from ccbridge import orch_review, tasks
    w = t.worktree("demo")
    impl = tasks.new_task("implementer", workdir=str(w), repo=str(t.top / "repo"))
    demo = impl.p("reviews") / "rev" / "F1.sh"
    demo.parent.mkdir(parents=True)
    demo.write_text(DEMO)
    demo.chmod(0o755)
    t.both("review demo, defect there", lambda: orch_review.run_demo(str(demo), str(w)))
    (w / "fixed").write_text("")
    t.both("review demo, defect fixed", lambda: orch_review.run_demo(str(demo), str(w)))


def part_reqbg(t):
    from ccbridge import eureka_store, orch_reqbg
    w = t.worktree("reqbg")
    eureka_store.create_req({"id": "REQ-1", "repo": str(t.top / "repo"), "state": "running"})
    n = [0]

    def one():
        n[0] += 1
        name = f"run{n[0]}"
        d = orch_reqbg.out_dir("REQ-1", name)
        d.mkdir(parents=True, mode=0o700)
        rec = {"name": name, "argv": [sys.executable, "-c", BG, str(w / "ccbridge" / "jobs.py"), str(d)], "cwd": str(w), "env": {"PATH": os.environ["PATH"]},
               "out": str(d / "out.log"), "err": str(d / "err.log"), "by": "trial", "why": ""}

        def begin(runs):
            orch_reqbg._spawn("REQ-1", name, rec)
            runs[name] = rec
        eureka_store.update_bg("REQ-1", begin)
        end = time.monotonic() + 60
        while (r := eureka_store.read_bg("REQ-1")[name])["state"] == "running" and time.monotonic() < end:
            time.sleep(0.02)
        kept = d / "result.txt"
        return r["state"], r["exit"], (d / "out.log").read_text().strip()[:40], kept.exists() and kept.read_text(), (d / "err.log").read_text()[-300:]
    t.both("REQ background run", one)


SUITE = ("import json, sys, time; sys.path.insert(0, sys.argv[1])\nfrom ccbridge import mergeq_patch\nt = time.monotonic()\n"
         "ok, ids = mergeq_patch.run_suite(sys.argv[2], sys.argv[3], sys.argv[4], 5400, json.loads(sys.argv[5]))\nprint(json.dumps([ok, ids, time.monotonic() - t]))")


def suite_home(t, k, name="suite"):
    """A worktree and an environment whose home says box=`k`: config `box` is a home's, and so is the record of a running suite."""
    w = t.worktree(f"{name}-{k}/wt")
    h = t.top / f"H-{name}-{k}"
    h.mkdir(mode=0o700)
    t.set(k)
    shutil.copy(t.H / "config.json", h)
    mine = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "OTEL_", "CCBRIDGE_"))}      # the starter's own session
    return w, dict(mine, CCBRIDGE_HOME=str(h), CCBRIDGE_MAST_SRC=t.plugins["mast"], CCBRIDGE_TOKAUDIT_SRC=t.plugins["tokaudit"])


def suite_run(cmd, w, env, log, ids=None):
    """-> (passed, failing ids, seconds, the output) of one `run_suite`, as the merge queue calls it."""
    p = subprocess.run([sys.executable, "-c", SUITE, str(ROOT), cmd, str(w), str(log), json.dumps(ids)], env=env, stdout=subprocess.PIPE, text=True, check=True)
    return (*json.loads(p.stdout), log.read_text(errors="replace"))


def by_chance(fails, places, cmd, logs):
    """The tests that failed on one side only and pass on it when run again alone, up to 3 times (the queue's re-run is one)."""
    out = set()
    for k in fails:
        for x in sorted(fails[k] - fails["on" if k == "off" else "off"]):
            again = [suite_run(cmd, *places[k], logs / f"alone-{k}.log", [x])[0] for _ in range(3)]
            print(f"    failed only {'in it' if k == 'on' else 'without'}: {x}; alone there: {again.count(True)} of 3 pass", flush=True)
            out |= {x} if any(again) else set()
    return out


def part_suite(t):
    """The whole merge suite by the queue's own command, first without the box, then in it: each has the machine for itself."""
    places = {k: suite_home(t, k) for k in ("off", "on")}
    got = {k: suite_run(t.suite, *places[k], t.top / f"suite-{k}.log") for k in places}
    fails = {k: set(r[1]) for k, r in got.items()}
    chance = by_chance(fails, places, t.suite, t.top)
    out = {}
    for k, (ok, ids, took, text) in got.items():
        sums = [x.split(" in ")[0].strip("= ") for x in text.splitlines() if re.match(r"(=+ )?(\d+ \w+, )*\d+ passed", x)]
        out[k] = {"passed": ok, "failed": sorted(ids), "sums": sums}, took
    # a test skipped on one side only shows in the sums; one that did not run at all makes them differ in total
    ran = {k: [sum(int(n) for n in re.findall(r"(\d+) (?:passed|failed|skipped|error)", x)) for x in r[0]["sums"]] for k, r in out.items()}
    t.say("merge suite", out["off"], out["on"], fails["off"] - chance == fails["on"] - chance and len(ran["on"]) == 3 and ran["off"] == ran["on"])


def scratch(work, keep, merge=None):
    """`work(trial)` in a scratch folder. -> the exit code"""
    from ccbridge import config
    cfg = config.load()             # before the scratch home: the queue's own command, with its Python
    plugins = {k: config.expand(v) for k, v in cfg["plugins"].items()}
    # not /tmp (the box empties it) nor ~/.cache (a REQ run may write there): a worktree of the real kind lies in neither
    t = Trial(Path(tempfile.mkdtemp(prefix=".ccbridge-box-trial-", dir=Path.home())), plugins, cfg["merge_suite"]["ccbridge"], merge)
    print(f"scratch folder: {t.top}", flush=True)
    try:
        work(t)
    finally:
        if not keep:
            for _ in range(20):         # a run's last writer may still be at its log
                shutil.rmtree(t.top, ignore_errors=True)
                time.sleep(0.1)
                if not t.top.exists():
                    break
    print("NOT as it should be: " + "; ".join(t.bad) if t.bad else "all the same")
    return 1 if t.bad else 0


def main():
    parts = {k[5:]: v for k, v in globals().items() if k.startswith("part_")}
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parts", nargs="*", default=QUICK, help=" ".join(parts))
    ap.add_argument("--keep", action="store_true", help="leave the scratch folder there")
    ap.add_argument("--merge", metavar="BRANCH", help="try this tree merged with BRANCH, as the merge queue would")
    a = ap.parse_args()
    if set(a.parts) - set(parts):
        ap.error(f"parts: {' '.join(parts)}")
    return scratch(lambda t: [parts[p](t) for p in a.parts], a.keep, a.merge)


if __name__ == "__main__":
    raise SystemExit(main())
