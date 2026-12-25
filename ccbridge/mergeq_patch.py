# -*- coding: utf-8 -*-
"""The merge queue's git and suite steps: one temp worktree at a base commit with each task's prepared branch
commit merged in order, exactly as `task finish` merges (fast-forward when possible, else a merge commit with
finish's message; a conflict is aborted), and one serial suite run. What is tested is that merge result itself:
main is later fast-forwarded to it, so main never holds a tree the suite did not run on."""
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
from pathlib import Path

from . import box, config, worktree

SUITE_REC = "suite.json"
FAIL_RE = re.compile(r"^(?:FAILED|ERROR) (\S+)", re.M)


def _git(args, cwd, env=None, data=None):
    p = subprocess.run(["git", *args], cwd=str(cwd), env=env, input=data, capture_output=True, timeout=300)
    if p.returncode != 0:
        raise worktree.GitError(f"git {' '.join(args[:3])}: {(p.stderr or p.stdout).decode(errors='replace')[-600:]}")
    return p.stdout


def rev(repo, ref):
    return _git(["rev-parse", "--verify", "-q", ref], repo).decode().strip()


def drop_worktree(repo, wt):
    subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=str(repo), capture_output=True, timeout=300)
    if os.path.exists(wt):
        shutil.rmtree(wt, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], cwd=str(repo), capture_output=True, timeout=300)


def build(repo, wt, base, merges, ident=None):
    """A fresh temp worktree `wt` (detached) at `base` with each (task id, commit, merge message) merged in order
    like `worktree.merge_into`. -> (merged ids, {task id: why it did not merge}, the resulting commit), the
    worktree left in place."""
    drop_worktree(repo, wt)
    _git(["worktree", "add", "--detach", str(wt), base], repo)
    merged, conflicts = [], {}
    for tid, commit, message in merges:
        if subprocess.run(["git", "merge", "--ff-only", "-q", commit], cwd=str(wt), capture_output=True,
                          timeout=300).returncode == 0:
            merged.append(tid)
            continue
        p = subprocess.run(["git", *worktree._identity_args(ident), "merge", "--no-ff", "-q", "-m", message, commit],
                           cwd=str(wt), capture_output=True, timeout=300)
        if p.returncode == 0:
            merged.append(tid)
        else:
            subprocess.run(["git", "merge", "--abort"], cwd=str(wt), capture_output=True, timeout=300)
            conflicts[tid] = " ".join((p.stdout + p.stderr).decode(errors="replace").split())[-300:] or "merge failed"
    return merged, conflicts, rev(wt, "HEAD")


def tree_of(wt):
    return _git(["write-tree"], wt).decode().strip()


def changed_tests(wt, base, head):
    """Test files (`tests/.../test_*.py`, `*_test.py`) changed from `base` to `head` and present at `head`, in path
    order (the order the suite collects them)."""
    out = _git(["diff", "--name-only", "--no-renames", base, head, "--", "tests"], wt).decode(errors="replace")
    names = {x.strip() for x in out.splitlines() if x.strip()}
    return sorted(x for x in names if x.endswith(".py") and (os.path.basename(x).startswith("test_") or
                  x.endswith("_test.py")) and os.path.isfile(os.path.join(str(wt), x)))


def together_ids(ids, files):
    """`ids` and `files` for one session in path order (a stable sort by file: ids keep their collection order); an
    id of one of `files` runs with its file."""
    return sorted([i for i in ids if i.split("::")[0] not in files] + list(files), key=lambda x: x.split("::")[0])


def rerun_argv(argv, wt, ids):
    """The suite command for just `ids`: its trailing relative path arguments that exist in the tree (pytest's
    `tests`) are replaced by the ids."""
    argv = list(argv)
    while argv and not os.path.isabs(argv[-1]) and not argv[-1].startswith("-") \
            and os.path.exists(os.path.join(str(wt), argv[-1])):
        argv.pop()
    return argv + list(ids)


def suite_record(wt):
    """The running suite's record (pid, start time) next to the batch's worktree: Stop all kills only that group."""
    return Path(wt).parent / SUITE_REC


def kill_suite(wt):
    """Stop all: kill the suite group `suite_record(wt)` names, identity-checked (same start time, a group leader),
    and the groups its own descendants lead (setsid helpers); nothing else of the runner (board server, ledger helpers, finish steps) is touched. -> killed."""
    from . import jobs
    try:
        rec = json.loads(suite_record(wt).read_text())
        pid, start = int(rec["pid"]), rec.get("start")
    except (OSError, ValueError, KeyError, TypeError):
        return False                        # no suite runs now
    if not start or jobs.proc_start(pid) != start:
        return False                        # gone, or its pid reused / start unknown: never kill a stranger
    try:
        if os.getpgid(pid) != pid:
            return False
    except (ProcessLookupError, PermissionError):
        return False
    leaders = []                            # the suite's own descendants leading their own group (setsid helpers):
    for c in jobs.descendants(pid):         # collected first, as a killed parent hands its children to launchd
        try:
            if os.getpgid(c) == c:
                leaders.append(c)
        except (ProcessLookupError, PermissionError):
            pass
    killed = False
    for g in [pid] + leaders:
        try:
            os.killpg(g, signal.SIGKILL)
            killed = killed or g == pid
        except (ProcessLookupError, PermissionError):
            pass
    return killed


def run_suite(cmd, wt, out_path, timeout, ids=None):
    """One serial suite run in `wt` (its own process group, killed whole at `timeout`), output to `out_path`; while it
    runs, `suite_record(wt)` names it. -> (passed, failing test ids)."""
    from . import jobs
    argv = shlex.split(cmd)
    if ids:
        argv = rerun_argv(argv, wt, ids)
    rec = suite_record(wt)
    with open(out_path, "wb") as fh:
        try:
            how = {"cwd": str(wt), "stdin": subprocess.DEVNULL, "stdout": fh, "stderr": subprocess.STDOUT, "start_new_session": True}
            cfg = config.load()
            p = box.popen(box.suite(cfg, str(wt)), argv, **how) if box.on(cfg) else subprocess.Popen(argv, **how)
        except (OSError, box.BoxError) as e:
            fh.write(f"suite did not start: {e}\n".encode())
            return False, []
        try:
            jobs.write_json(rec, {"pid": p.pid, "start": jobs.proc_start(p.pid)})
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)        # its own group (start_new_session): never by pattern
            p.wait()
            fh.write(f"\nmerge queue: suite killed after {timeout} s\n".encode())
            rc = -1
        finally:
            try:
                rec.unlink()
            except OSError:
                pass
    with open(out_path, encoding="utf-8", errors="replace") as fh:
        ids_out = list(dict.fromkeys(FAIL_RE.findall(fh.read())))
    return rc == 0, ids_out
