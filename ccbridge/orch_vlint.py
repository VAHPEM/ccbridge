# -*- coding: utf-8 -*-
"""Verify lint at `task new` (REQ-16 C3): every checklist `verify:` runs once on the code the task starts from, as
`problem add --verify` pre-runs one (`ledgerio.run_check`: `sh -c`, BEACON_CANDIDATE empty, its process group killed
at the timeout = the run's `verify_timeout`: `--set verify_timeout=`, else config `beacon_defaults`, else beacon's
default). A verify that already PASSES cannot tell done from not done: the task is refused, naming the problems,
before anything exists (no dossier, worktree or beacon run), unless `--allow-passing P<n>` names it. A timeout or a
failure passes the lint. Problems without a verify are skipped; plans never come here; a race lints once (`cli_tasks`
runs it before `create_race`).

Where it runs: a git repository with commits gets a throw-away detached worktree at the task's base (`--base`, else
HEAD) with the same `worktree_links` / `--link` symlinks a task worktree gets, removed after; `--worktree no` or a
folder without git: the checkout itself (the task's own working directory)."""
import os
import re
import shutil
import subprocess
import time

from . import config, ledgerio, orch_problems, worktree
from .orch_base import OrchestratorError, refuse_inside_worker
from .orch_decisions import _INNER, _ITEM

PID = re.compile(r"P[1-9][0-9]{0,3}")


def add_args(p):
    p.add_argument("--allow-passing", action="append", metavar="P<n>[,P<n>...]",
                   help="this checklist problem's verify may already pass on the base (the verify lint refuses it else)")


def parse(text):
    """The checklist -> [(problem id by beacon's numbering, title, verify command or "")], read like beacon's
    parse_checklist: every item counts in the numbering, an item's last `verify:` line wins, and an item checked
    `[x]` (beacon: already done) has nothing to lint."""
    out = []
    for raw in (text or "").splitlines():
        line = raw.rstrip()
        m = _ITEM.match(line)
        if m:
            pid = f"P{len(out) + 1}"
            done = (m.group(1) or " ") in "xX"
            out.append([pid, re.sub(rf"^{pid}\b[:.]?\s*", "", m.group(2).strip()), "", done])
            continue
        m = _INNER.match(line)
        if out and m and m.group(1).lower() == "verify":
            out[-1][2] = m.group(2).strip()
    return [(pid, title, "" if done else cmd) for pid, title, cmd, done in out]


def allowed(values, steps):
    """`--allow-passing` values -> the set of ids; an id with no verify in the checklist is refused (a typo)."""
    ids = {x.strip().upper() for v in values or () for x in str(v).split(",") if x.strip()}
    bad = sorted(i for i in ids if not PID.fullmatch(i))
    if bad:
        raise OrchestratorError(f"--allow-passing {bad[0]!r}: expected P<n>")
    have = {pid for pid, _t, v in steps if v}
    unknown = sorted(ids - have)
    if unknown:
        raise OrchestratorError(f"--allow-passing {', '.join(unknown)}: no such checklist problem with a verify")
    return ids


def timeout_of(cfg, sets=()):
    for s in reversed(list(sets or ())):
        k, _, v = str(s).partition("=")
        if k.strip() == "verify_timeout":
            try:
                return float(v)
            except ValueError:
                break
    try:
        return float((cfg.get("beacon_defaults") or {}).get("verify_timeout") or ledgerio.BEACON_VERIFY_TIMEOUT)
    except (TypeError, ValueError):
        return float(ledgerio.BEACON_VERIFY_TIMEOUT)


def lint(cfg, repo, checklist_text, allow=(), worktree_mode="auto", links=(), base=None, sets=()):
    """-> report lines; OrchestratorError (exit 2) when a verify passes on the base and is not allowed."""
    refuse_inside_worker()          # before anything runs or is created: a worker never starts a lint
    steps = parse(checklist_text)
    ok = allowed(allow, steps)
    todo = [s for s in steps if s[2]]
    top = config.expand(repo)
    if not todo or not os.path.isdir(top):
        return []           # nothing to lint / create_task refuses the folder itself
    vt = timeout_of(cfg, sets)
    scratch = None
    if worktree_mode != "no" and worktree.is_repo(top) and worktree.has_commits(worktree.toplevel(top)):
        top = worktree.toplevel(top)
        scratch = os.path.join(str(config.home()), "vlint", f"{os.getpid()}-{int(time.time() * 1000)}")
    try:
        wd = _scratch(top, scratch, base, list(cfg.get("worktree_links") or []) + list(links or ())) if scratch else top
        passed, notes = [], []
        env = orch_problems.check_env(cfg, _NoTask())        # what beacon's verify gets in a task's run
        for pid, title, cmd in todo:
            r = ledgerio.run_check(cmd, wd, vt, env=env)
            if r["timed_out"]:
                notes.append(f"{pid} timed out after {vt:g} s (counted as failing)")
            elif r["exit"] == 0 and pid in ok:
                notes.append(f"{pid} passes (--allow-passing)")
            elif r["exit"] == 0:
                passed.append((pid, title, r))
    finally:
        if scratch:
            _drop(top, scratch)
    where = f"the base ({'a scratch worktree at ' + (base or 'HEAD') if scratch else wd})"
    if passed:
        raise OrchestratorError(
            "refused: these checklist verifies already pass on " + where + ", so they cannot tell done from not "
            "done: " + "; ".join(f"{pid} ({title[:80]}) exit 0 in {r['seconds']:.1f} s" for pid, title, r in passed)
            + ". Make each fail on the current code, or pass `--allow-passing "
            + ",".join(p for p, _t, _r in passed) + "` if that is intended. Nothing was created.")
    return [f"verify lint: {len(todo)} verify(s) run on {where}: "
            + ("; ".join(notes) + "; the rest fail, as they should" if notes else "all fail, as they should")]


class _NoTask:
    """`check_env`'s task before it exists: not a plan, no beacon run yet (its run variable empty)."""
    data = {}


def _scratch(top, wt, base, links):
    os.makedirs(os.path.dirname(wt), mode=0o700, exist_ok=True)
    ref = "HEAD"
    if base:
        ref = worktree.git(["rev-parse", "--verify", "-q", f"{base}^{{commit}}"], top, check=False).stdout.strip()
        if not ref:
            raise OrchestratorError(f"--base {base}: not a commit of {top}")
    p = subprocess.run(["git", "worktree", "add", "--detach", "-q", wt, ref], cwd=top, capture_output=True, text=True,
                       timeout=300)
    if p.returncode != 0:
        raise OrchestratorError(f"verify lint: could not create a scratch worktree: {(p.stderr or p.stdout).strip()[-300:]}")
    worktree.link(top, wt, links)
    return wt


def _drop(top, wt):
    subprocess.run(["git", "worktree", "remove", "--force", wt], cwd=top, capture_output=True, timeout=300)
    if os.path.lexists(wt):
        shutil.rmtree(wt, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], cwd=top, capture_output=True, timeout=300)
