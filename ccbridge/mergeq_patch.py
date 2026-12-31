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
import time
from pathlib import Path

from . import box, config, gitsafe, mergeq_guards, mergeq_store, store_freeze, suite_scope, testenv_broker, workflow_file, worktree

SUITE_REC = "suite.json"
FAIL_RE = re.compile(r"^(?:FAILED|ERROR) ([^\s\[]*\[.*?\](?= - |$)|\S+)", re.M)


def _run(args, cwd, pre=(), **kw):
    """git, guarded (`gitsafe`): the merged tree holds what the tasks' workers wrote."""
    try:
        return gitsafe.run(args, cwd, pre, **kw)
    except gitsafe.Unsafe as e:
        raise worktree.GitError(f"refused: {e}") from e


def _git(args, cwd, env=None, data=None):
    p = _run(args, cwd, env=env, input=data)
    if p.returncode != 0:
        raise worktree.GitError(f"git {' '.join(args[:3])}: {(p.stderr or p.stdout).decode(errors='replace')[-600:]}")
    return p.stdout


def rev(repo, ref):
    return _git(["rev-parse", "--verify", "-q", ref], repo).decode().strip()


def drop_worktree(repo, wt):
    _run(["worktree", "remove", "--force", str(wt)], repo)
    if os.path.exists(wt):
        shutil.rmtree(wt, ignore_errors=True)
    _run(["worktree", "prune"], repo)


def build(repo, wt, base, merges, ident=None):
    """A fresh temp worktree `wt` (detached) at `base` with each (task id, commit, merge message) merged in order
    like `worktree.merge_into`; `ident["authors"]`: {task id: whose merge commit it is} (`commit_author.batch`). -> (merged ids, {task id: why it did not merge}, the resulting commit), the
    worktree left in place. Config `approvals` on for `repo`: no rename is followed (`approvals.merge_args`)."""
    from . import approvals
    plain = approvals.merge_args(config.load(), repo)
    drop_worktree(repo, wt)
    _git(["worktree", "add", "--detach", str(wt), base], repo)
    merged, conflicts = [], {}
    for tid, commit, message in merges:
        if _run(["merge", "--ff-only", "-q", commit], wt).returncode == 0:
            merged.append(tid)
            continue
        p = _run(["merge", "--no-ff", "-q", "-m", message, commit], wt, (*worktree._identity_args(ident), *plain),
                 env=worktree.author_env(((ident or {}).get("authors") or {}).get(tid)))
        if p.returncode == 0:
            merged.append(tid)
        else:
            _run(["merge", "--abort"], wt)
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


def _stored(wt):
    """(the store's module, the queue's name) when `wt` is a queue's own worktree and its state is in the store: no file then. Else (None, "")."""
    home = Path(wt).parent
    db = mergeq_store.db() if home.parent == config.home() / "mergeq" else None
    return db, home.name if db else ""


def _suite_ended(wt):
    db, name = _stored(wt)
    if db:
        return db.steady(lambda: db.suite(name))
    try:
        with store_freeze.write(suite_record(wt)):
            suite_record(wt).unlink()
    except OSError:
        pass


def kill_suite(wt):
    """Stop all: kill the suite group `suite_record(wt)` names, identity-checked (same start time, a group leader),
    and the groups its own descendants lead (setsid helpers); nothing else of the runner (board server, ledger helpers, finish steps) is touched. -> killed."""
    from . import jobs, jobstop
    db, name = _stored(wt)
    try:
        rec = db.suite_of(name) if db else json.loads(suite_record(wt).read_text())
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
    for c in jobstop.descendants(pid):         # collected first, as a killed parent hands its children to launchd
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
    suite_scope.end_left(wt)                # with config suite_weight: also what left those groups
    return killed


def run_suite(cmd, wt, out_path, timeout, ids=None):
    """One serial suite run in `wt` (its own process group, killed whole at `timeout`), output to `out_path`; while it
    runs, `suite_record(wt)` names it. -> (passed, failing test ids)."""
    from . import jobs
    cfg = config.load()

    def building(pid):                              # Stop all ends the build of the tests' image, as it ends a suite
        db, name = _stored(wt)
        if db:
            db.steady(lambda: db.suite(name, pid, jobs.proc_start(pid)))
        else:
            jobs.write_json(suite_record(wt), {"pid": pid, "start": jobs.proc_start(pid)})
    try:
        with testenv_broker.beside(cfg, str(wt), during=building) as broker:       # for a suite with `ccbridge test`
            return _suite(cmd, wt, out_path, timeout, ids, cfg, broker)
    finally:
        _suite_ended(wt)


def _suite(cmd, wt, out_path, timeout, ids, cfg, broker):
    from . import jobs
    argv = shlex.split(cmd)
    if ids:
        argv = rerun_argv(argv, wt, ids)
    db, name = _stored(wt)
    with open(out_path, "wb") as fh:
        if broker and broker.p.poll() is not None:
            fh.write(b"suite did not start: stopped while the image for its tests was built\n")
            return False, []
        scope = suite_scope.of(cfg, wt)         # None with config suite_weight 0
        try:
            how = {"cwd": str(wt), "stdin": subprocess.DEVNULL, "stdout": fh, "stderr": subprocess.STDOUT, "start_new_session": True}
            inside = box.suite(cfg, str(wt)) if box.on(cfg) else None
            if inside is None and isinstance(cmd, workflow_file.Boxed):         # the box was switched off since the command was chosen
                raise box.BoxError(f"the suite of {workflow_file.NAME} runs only in the box, and the box is off")
            how["env"] = testenv_broker.give(broker, dict(os.environ), inside) if broker else dict(os.environ)
            how["env"]["CCBRIDGE_SUITE_TMP"] = "shared"        # THE SWITCH: the queue's suites and re-runs, "private" or "shared" /tmp (tests/run_suite.sh)
            if scope:
                p = box.popen(inside, argv, start=scope.popen, **how) if inside else scope.popen(argv, **how)
            else:
                p = box.popen(inside, argv, **how) if inside else subprocess.Popen(argv, **how)
        except (OSError, box.BoxError) as e:
            if scope:
                scope.end()
            fh.write(f"suite did not start: {e}\n".encode())
            return False, []
        try:
            began, start = time.monotonic(), jobs.proc_start(p.pid)
            if db:
                db.suite_runs(name, p, start, timeout)
            else:
                jobs.write_json(suite_record(wt), {"pid": p.pid, "start": start})
            rc = p.wait(timeout=max(0.1, timeout - (time.monotonic() - began)) if db else timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)        # its own group (start_new_session): never by pattern
            p.wait()
            fh.write(f"\nmerge queue: suite killed after {timeout} s\n".encode())
            rc = -1
        finally:
            if scope:
                scope.end()
            if p.poll() is not None and not box.ended(p):       # in the box: what the suite detached is gone before `wt` is used again
                fh.write(b"\nmerge queue: processes of the suite's box are still ending\n")
            _suite_ended(wt)
    with open(out_path, encoding="utf-8", errors="replace") as fh:
        ids_out = list(dict.fromkeys(FAIL_RE.findall(fh.read())))
    return rc == 0, ids_out


def ff_gone(ff):
    """Why a lost batch's recorded fast-forward cannot be trusted (None: `ff.head` holds the tested tree and is on
    the branch, i.e. main still holds exactly what the suite passed)."""
    try:
        if rev(ff["repo"], f"{ff['head']}^{{tree}}") != ff["tree"]:
            return f"{ff['head'][:10]} does not hold the tested tree {str(ff['tree'])[:10]}"
        p = worktree.git(["merge-base", "--is-ancestor", ff["head"], ff["branch"]], ff["repo"], check=False)
        return None if p.returncode == 0 else f"{ff['head'][:10]} is no longer on {ff['branch']}"
    except Exception as ex:  # noqa: BLE001 - cannot check: re-test (the safe side)
        return f"fast-forward {str(ff.get('head'))[:10]} not checkable ({ex})"


# --- cheap runs: the short list, and who is at fault in a red batch ------------------------------------------------
CULPRIT_IDS = 20            # failed tests re-run per task: one is enough to name it, many would be a slow serial suite
NOT_FOUND_RE = re.compile(r"^ERROR: (?:not found|file or directory not found): (\S+)", re.M)


def shortlist(cfg, wt, cmd="", env=None):
    """Config `merge_shortlist` (default `mergeq_guards.GUARDS`): the listed files and single tests that the tree, or a
    plugin checkout the suite command `cmd` names, has (none: no short run). `tests/premerge.py` runs the same."""
    return mergeq_guards.present(cfg.get("merge_shortlist") or (), wt, cmd, env)


def clean(wt, head):
    """The temp worktree back to exactly `head` (ignored files, e.g. bytecode, stay)."""
    _git(["reset", "--hard", "-q", head], wt)
    _git(["clean", "-ffdq"], wt)


def short_then_suite(run, cmd, limit, base, merged, head):
    """The short list's tests the tree has, then the whole suite; a red short list ends it there. Stop all: Halt, the
    batch goes back. -> (passed, failing ids); `run.out` = the output of the run that decided."""
    from . import stopall
    short = shortlist(run.cfg, run.wt, cmd)
    if short:
        run.show(base, merged, "-short")
        ok, ids = stopall.halting(run_suite, cmd, run.wt, run.out, limit, short)
        if not ok and ids:
            run.note(f"short list red ({', '.join(ids[:5])}): the whole suite is not run")
            return False, ids
        if not ok:                          # e.g. a listed file without a test: no verdict on the batch
            run.note(f"short list red without a failing test's name ({run.out}): the whole suite decides")
        getattr(run, "still_ours", bool)()  # as in `_failing_on`: replaced meanwhile, `wt` is the new runner's
        clean(run.wt, head)                 # the suite runs on the merge result, not on what the short list left
        run.show(base, merged)
    return stopall.halting(run_suite, cmd, run.wt, run.out, limit)


def sample(ids, n=CULPRIT_IDS):
    """At most `n` of `ids`: the first of each file, then the second of each ..., so every broken file is asked."""
    seen, rank = {}, {}
    for i in ids:
        f = i.split("::")[0]
        rank[i] = seen[f] = seen.get(f, 0) + 1
    return sorted(ids, key=rank.get)[:n]


def _missing(out, ids):
    """The `ids` pytest did not find in this tree (then it runs none of the session's tests)."""
    with open(out, encoding="utf-8", errors="replace") as fh:
        gone = NOT_FOUND_RE.findall(fh.read())
    return [i for i in ids if any(g == i or g.endswith("/" + i) for g in gone)]


def _failing_on(run, base, entries, ids):
    """Only the tests `ids`, on base + `entries`; a test that tree does not have cannot fail there. -> (the ids that
    fail, output); None instead of the ids: unclear (does not merge alone, red without one of the ids)."""
    from . import mergeq, stopall
    from .orch_base import identity
    getattr(run, "still_ours", bool)()                  # the queue's runner (not `merge_checks`): `build` clears `wt`
    merged, conflicts, _ = build(run.repo, run.wt, base, [(e["task"], e["head"], e["msg"]) for e in entries],
                                 identity(run.cfg))
    if conflicts:
        return None, None
    run.n += 1
    run.show(base, merged, "-culprit")
    cmd, limit = mergeq.suite_to_run(run.cfg, getattr(run, "known", run.repo)), float(run.cfg.get("merge_timeout") or 3600)
    left = getattr(run, "left", lambda: limit)          # `merge_checks`: one limit for all its runs
    ids = [i for i in ids if os.path.exists(os.path.join(str(run.wt), i.split("::")[0]))]
    while ids:
        ok, bad = stopall.halting(run_suite, cmd, run.wt, run.out, min(limit, left()), ids)
        if ok:
            break
        gone = _missing(run.out, ids)
        if not gone:
            return [i for i in ids if i in bad] or None, run.out
        ids = [i for i in ids if i not in gone]     # shorter each time: this ends
    return [], run.out


def culprits(run, base, entries, ids):
    """Who broke a red batch of several tasks, without a whole suite run: its failed tests (`sample`) on base + each
    single task. -> [(entry, (failing ids, output))]; [] = unclear, the caller bisects: no failing ids, all of them
    pass alone, a run without a clear answer, or base alone is not green on them: then a red task may be innocent
    (another task of the batch may even repair base)."""
    ids, found = sample(ids), []
    for e in entries if ids else ():
        bad, out = _failing_on(run, base, [e], ids)
        if bad is None:
            return []
        if bad:
            found.append((e, (bad, out)))
    if found and _failing_on(run, base, [], ids)[0] != []:
        return []
    return found
