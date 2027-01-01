# -*- coding: utf-8 -*-
"""Ending a task: finish (merge precheck, teardown, commit with trailers, merge, --no-commit) and
abandon, and the beacon backups a teardown or a worktree removal must never destroy."""
import filecmp
import glob
import json
import os
import subprocess
import time

from . import (askq_phase, boardserver, commit_author, ext, graphserver, jobs, joinmerge, ledgerio, mergeq, orch_incommit, orch_reqtasks, review_need, stream, tasks, untrusted,
               worktree)
from .runner import beacon_env, notify
from .orch_base import OperationFailed, OrchestratorError, WIRED_FILES, beacon_paths, ledger_state, refuse_inside_worker
from .orch_trailers import (  # noqa: F401 - re-exported (orchestrator, tests)
    TRAILER_RE, _default_message, _ends_in_trailer_block, _trailer_key, dedupe_trailers, tilde, with_trailers
)
from . import approvals, plan_rule, review_trees, store_freeze


def is_wired(path):
    try:
        with open(os.path.join(path, ".mcp.json"), encoding="utf-8") as fh:
            if '"beacon"' in fh.read():
                return True
    except OSError:
        pass
    return os.path.exists(os.path.join(path, ".claude", "beacon"))


def backups_in(path):
    return sorted(f + ".beacon-bak" for f in WIRED_FILES if os.path.exists(os.path.join(path, f + ".beacon-bak")))


def backup_files(path):
    """Every beacon backup of a wired file in `path`: <file>.beacon-bak and <file>.beacon-bak.old* (relative)."""
    out = set(backups_in(path))
    for f in WIRED_FILES:
        pat = glob.escape(os.path.join(path, f + ".beacon-bak.old")) + "*"
        out.update(os.path.relpath(g, path) for g in glob.glob(pat))
    return sorted(out)


def worktree_backups(d):
    """Every backup a worktree still holds, which removing the worktree would destroy: beacon's backups of the
    wired files, the ones teardown kept, and any untracked or ignored `*.beacon-bak*` (git status hides ignored
    files; `git worktree remove` deletes them). -> relative paths."""
    wd = d["workdir"]
    if not os.path.isdir(wd):
        return []
    out = set(backup_files(wd)) | set(worktree.untracked_backups(wd))
    out.update(b for b in d.get("kept_backups") or [] if os.path.lexists(os.path.join(wd, b)))
    return sorted(out)


def redundant_backup(path, bak):
    """None when `bak` (<file>.beacon-bak, relative to `path`) is byte for byte its file (safe to delete), else
    why it is kept: it may hold the only copy of the user's content."""
    f = bak[:-len(".beacon-bak")]
    fp, bp = os.path.join(path, f), os.path.join(path, bak)
    if not os.path.isfile(bp) or os.path.islink(bp):
        return "not a regular file"
    if not os.path.lexists(fp):
        return f"{f} is missing; it may hold the only copy"
    if not os.path.isfile(fp) or not filecmp.cmp(fp, bp, shallow=False):
        return f"differs from {f}; it may hold the only copy"
    return None


def folder_gone(wd):
    """The task's working folder does not exist. None recorded, or the look failed: not gone."""
    try:
        return bool(wd) and not os.stat(wd)
    except OSError as e:
        return isinstance(e, (FileNotFoundError, NotADirectoryError))


def teardown(cfg, t):
    """Remove beacon's wiring that this task added (never wiring that was there before), and the backups beacon made. -> list of what changed."""
    d = t.data
    out = strip_mast(t)       # first: beacon's teardown then finds its files as its setup left them
    if folder_gone(d.get("workdir")):     # nothing can run there, and nothing may run anywhere else in its place
        return out + [f"working folder {d['workdir']} is gone: nothing was removed there"]
    if not d.get("wired") or d.get("pre_wired"):
        return out
    bhome, bpy = beacon_paths(cfg)
    wd = d["workdir"]
    code = ("import json, sys\nfrom beacon.project import teardown_project\nprint(json.dumps(teardown_project(sys.argv[1], dry_run=False)))")
    p = subprocess.run([bpy, "-c", code, wd], capture_output=True, text=True, timeout=120,
                       env=beacon_env({"beacon_home": bhome}), cwd=wd)
    if p.returncode != 0:
        raise OperationFailed(f"beacon teardown failed: {(p.stderr or p.stdout).strip()[-800:]}")
    try:
        changes = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        changes = [p.stdout.strip()[-500:]]
    # beacon (new) removes its redundant backups itself and keeps one that differs from its file on purpose; an
    # old beacon leaves redundant ones. Only a backup equal to its file is deleted here, and only one this task's
    # setup made; any other, and every *.beacon-bak.old*, may hold the only copy of Ve's content: kept and named.
    before = d.get("bak_before") or []
    kept = []
    for bak in backup_files(wd):
        if bak.endswith(".beacon-bak") and bak not in before:
            why = redundant_backup(wd, bak)
            if why is None:
                os.remove(os.path.join(wd, bak))
                changes.append(f"removed {bak} (same bytes as its file)")
                continue
        elif bak in before:
            why = "it was there before the task"
        else:
            why = "an older run's backup moved aside; it may hold the only copy"
        kept.append(bak)
        changes.append(f"kept: {bak}: {why}")
    claude_dir = os.path.join(wd, ".claude")
    if os.path.isdir(claude_dir) and not os.listdir(claude_dir):
        os.rmdir(claude_dir)
    t.update(wired=False, kept_backups=kept)
    return out + changes


def has_mast(d):   # a task whose end needs the Mast plugin: --mast (its wiring, record) or --repo-test
    return bool(d.get("mast") or d.get("mast_wiring") or untrusted._repo_test(d))


def mast_refusal(t):
    """None, or why a Mast task's finish / abandon is refused: the plugin absent or broken (checked before teardown,
    so a refusal changes nothing; `task finish --no-commit` too)."""
    if not has_mast(t.data) or ext.status("mast")[0]:
        return None
    return (f"task {t.id} runs with Mast but the ccbridge-mast plugin is not available ({ext.status('mast')[1]}): "
            "only the plugin removes its Mast wiring; install or fix it, then try again. Nothing was changed")


def strip_mast(t):
    """Remove exactly the Mast wiring this task added, the repo-test stage and the worktree's snapshot scratch, then
    forget the record: the plugin's `strip_task` (`ext.require_mast`: absent or broken -> MastUnavailable)."""
    if not has_mast(t.data) and ext.mast() is None:      # with the plugin: always (a stage left by any task goes)
        return []
    return ext.require_mast(f"task {t.id} runs with Mast").strip_task(t)


def finish_checks(t, cfg, commit=True, force=False, queued=False, no_queue_why=None, into=None):
    """Every check that can refuse a finish, with no side effect (`merge enqueue` and the merge queue's runner run
    them too), before anything is touched: a refusal leaves the task as it was (wiring, links, uncommitted work).
    -> (refusal or None, `finish_error` to record with it or None, ledger state or None)."""
    st = t.status()
    if st == "running":
        return f"task {t.id} is running; stop it or wait", None, None
    if st in tasks.FINAL:
        return f"task {t.id} is already {st}", None, None
    why = orch_reqtasks.finish_refusal(t, commit) or mast_refusal(t) or orch_incommit.refusal(t, commit, into) or joinmerge.refusal(t, commit)
    if why:
        return why, None, None
    d = t.data
    if commit and not queued and not (no_queue_why or "").strip() and d.get("mode") != "plan" \
            and mergeq.queue_on(cfg, d.get("repo")):
        return (f"the merge queue is on for {mergeq.name_of(d['repo'])}: `ccbridge merge enqueue {t.id}` (it merges "
                "after the full suite) or `task finish --no-queue --why \"<reason>\"`. Nothing was changed"), None, None
    try:
        s = ledger_state(cfg, t)
    except ledgerio.LedgerOpError as e:
        s = None
        run = d.get("beacon_run")
        # H1: a run whose ledger exists but cannot be read (helper timeout, broken beacon_python, corrupt
        # ledger) must not be merged as if every problem were done; only --force (Ve's choice) overrides.
        if not force and run and os.path.exists(os.path.join(run, "ledger.db")):
            return (f"ledger not readable ({stream.one_line(str(e), 300)}): cannot check the problems; fix it or "
                    "pass --force. Nothing was changed"), None, None
    if s is not None and not force:
        left = [f"{p['id']} {p['status']}" for p in s["problems"] if p["status"] not in ("done", "abandoned") + orch_reqtasks.SETTLED_EXTRA]
        if left:
            return "problems not done: " + ", ".join(left) + " (verify them, or --force)", None, s
    if commit and d.get("worktree") and d.get("base_branch"):
        ok, why = worktree.can_merge(d["repo"], d["base_branch"])
        if not ok:
            return f"merge not possible: {why}. Nothing was changed; fix it, then `task finish` again", why, s
    if commit and not d.get("worktree") and d.get("mode") != "plan" and not d.get("dirty_at_start") \
            and worktree.is_repo(d["repo"]):
        why = checkout_refusal(t, cfg)
        if why:
            return (f"refused: {why}. Nothing was changed; fix it, then `task finish` again (or `task finish "
                    "--no-commit`)"), why, s
    return None, None, s


@store_freeze.whole
def finish_task(t, cfg, commit=True, message=None, trailers=None, force=False, no_queue_why=None, into=None):
    """Teardown, commit as Ve, merge a worktree's branch into the checkout, close the task. The merge queue runs
    the same steps (`finish_prepare`, its own one fast-forward of every tested merge, `finish_close`). `whole`: a freeze refuses it before the merge."""
    rn = review_need.warning(cfg, t, fresh=True) if commit else None      # printed, never a refusal
    out, res = finish_prepare(t, cfg, commit, message, trailers, force, no_queue_why, into=into)
    out[:0] = [f"WARNING (not blocking): {rn['line']}"] if rn and rn["kind"] != "none" else []
    if commit and (d := t.data).get("worktree") and d.get("base_branch"):
        ok, detail = worktree.merge_into(d["repo"], approvals.direct(cfg, t) or d["branch"], d["base_branch"], merge_message(t, res["trailers"]),
                                         commit_author.identity(cfg, t), approvals.merge_args(cfg, d["repo"]))
        out.append(detail)
        if not ok:
            t.update(finish_error=detail)
            t.note(f"finish: merge not done: {detail}. Branch {d['branch']} and worktree {d['workdir']} kept.")
            raise OperationFailed(f"merge not done: {detail}. The work is committed on {d['branch']} "
                                  f"(worktree {d['workdir']} kept); resolve, then run `task finish` again")
        res["merged"] = True
    out = finish_close(t, cfg, out, res)
    yn = {True: "yes", False: "no"}
    t.log_decision("task finish", t.id, f"commit={yn[bool(commit)]}; merged={yn[bool(res['merged'])]}; queue="
                   + ("off" if no_queue_why else "-"), no_queue_why or "")
    return out


def merge_message(t, trailers):
    return f"Merge ccbridge task {t.id}: {tilde(t.data['title'])[:60]}\n\n" + tilde("\n".join(trailers))


def finish_prepare(t, cfg, commit=True, message=None, trailers=None, force=False, no_queue_why=None, queued=False, into=None):
    """A finish up to its merge: every refusal check first (a refusal changes nothing), then teardown and the finish commit (on a worktree's branch, or
    in the checkout). Run again on a prepared task, it commits nothing new. -> (output lines, {"commit", "merged": False, "trailers"})."""
    refuse_inside_worker()
    why, record, s = finish_checks(t, cfg, commit, force, queued, no_queue_why, into)
    if why:
        if record:
            t.update(finish_error=record)
        raise OrchestratorError(why)
    d = t.data
    if commit and (no_queue_why or "").strip() and mergeq.queue_on(cfg, d.get("repo")):
        t.note(f"finished outside the merge queue (--no-queue): {no_queue_why.strip()}")
    trailers = dedupe_trailers([tilde(x) for x in list(cfg.get("commit_trailers") or []) + list(trailers or [])])
    msg = with_trailers(tilde(message), trailers) if message else _default_message(t, s, trailers)
    wd, repo, ident = d["workdir"], d["repo"], commit_author.identity(cfg, t)      # before the teardown: a store that is away changes nothing
    out = teardown(cfg, t)
    res = {"commit": None, "merged": False, "trailers": trailers, "merged_in": orch_incommit.find(t, into)[0], "no_commit": not commit}
    if d.get("worktree") and not commit:
        # --no-commit never creates a commit (no merge commit either) and never discards work: worktree and branch stay for Ve when they hold any, else
        # they are removed (_kept_worktree). The symlinked links go, so a later `git add -A` there cannot sweep them in.
        worktree.unlink_links(wd, d.get("linked"))
        out += _kept_worktree(t.data)     # after teardown: its kept_backups
    elif d.get("worktree"):
        worktree.unlink_links(wd, d.get("linked"))
        res["commit"] = _commit(t, wd, msg, ident, out, "beacon wiring removed, linked files unlinked", cfg)
        out.append(f"committed {res['commit'][:10]} on {d['branch']}" if res["commit"] else "nothing to commit")
        if not d.get("base_branch"):
            res["commit"] = res["commit"] or worktree.own_head(repo, d["branch"], d.get("base_commit"))      # a finish that was cut off made it
            out.append(f"the checkout was on a detached HEAD: branch {d['branch']} is left for Ve to merge")
    elif d.get("mode") == "plan":
        out.append("plan: nothing to commit (the orchestrator commits its own work in each repo as it goes)")
    elif commit and worktree.is_repo(repo):
        if d.get("dirty_at_start"):
            out.append(f"the checkout had {len(d['dirty_at_start'])} uncommitted change(s) before the task started: "
                       "the task's changes are left uncommitted so Ve's are not swept into its commit")
        else:
            res["commit"] = _commit(t, repo, msg, ident, out, "beacon wiring removed", cfg)
            out.append(f"committed {res['commit'][:10]}" if res["commit"] else "nothing to commit")
    return out, res


def finish_close(t, cfg, out, res, queued=False):
    """A finish after its merge (`res["merged"]`: the branch is in its base branch): the worktree and branch
    removed (kept when it holds a backup), the task done (`queued`: the queue restarts the board once per batch).
    -> output lines."""
    d = t.data
    wd, repo = d["workdir"], d["repo"]
    if res["merged"]:
        left = worktree_backups(t.data) or res.get("late", lambda _d: [])(d)
        if left:   # `git worktree remove --force` would delete a backup that may hold the only copy
            out.append(f"worktree {wd} and branch {d['branch']} kept: the worktree still holds "
                       f"{', '.join(left)} (not committed; it may hold the only copy). Save what you need, then "
                       f"`git worktree remove --force {wd}` and `git branch -d {d['branch']}`")
        else:
            try:
                out += worktree.remove(repo, wd, d["branch"])
            except (worktree.GitError, subprocess.TimeoutExpired, OSError) as e:
                # H2: the merge is done; a failed removal must not leave the task unfinished
                out.append(f"WARNING: merged, but worktree {wd} / branch {d['branch']} not removed: "
                           f"{stream.one_line(str(e), 300)}. Remove them by hand: "
                           f"`git worktree remove --force {wd}` and `git branch -d {d['branch']}`")
    out = [tilde(x) if res.get("no_commit") else x for x in out + orch_incommit.lines(res)]     # --no-commit's message
    if not queued and (res["merged"] or (res["commit"] and not d.get("worktree"))):     # new commits
        out += restart_board(cfg, repo)
    with tasks.together([t]):       # a finished task is not closed again: what the note says must not be lost after "done"
        t.update(status="done", finished=jobs.now_iso(), finish_error=None, commit=res["commit"], merged=res["merged"], merged_in=res.get("merged_in"))
        t.note("finished:\n" + "\n".join(out))
    notify(cfg, "ccbridge: task done", d["title"])
    return out + askq_phase.closed(t) + plan_rule.finished(cfg, t) + review_trees.closed(cfg, t)      # its plan's steps


def restart_board(cfg, repo):
    """After a finish merged into `repo` or committed in it (checkout mode): when that is the checkout this ccbridge runs from and the running board server
    started from other code (its record; static files are read per request, Python is not),
    `ledgerio.ensure_server` replaces it, by its own rules (never from a worktree or a copy). Terminal pane hosts
    are detached processes and live on. No server answering: none is started. -> output lines; never raises."""
    try:
        if not any(_same(repo, d) for d in [graphserver.PKG.parent] + [d for _, d in ext.plugin_dirs(cfg)]):
            return []    # neither ccbridge's own checkout nor a plugin repo the board loads
        rec = boardserver.running()
        if not rec or rec.get("code") == graphserver.current_code():     # a fresh process's: the runner's code is older
            return []
        return [f"run board: {ledgerio.ensure_server(cfg)}"]
    except Exception as e:  # noqa: BLE001 - the work is in: a restart failure must not fail the finish
        return [f"run board not restarted: {stream.one_line(str(e), 300)}. Run `ccbridge serve`"]


def _same(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def commit_exclude(path, d, droppings=()):
    """What a finish commit in `path` leaves unstaged: every beacon backup (the wired files' ones, any untracked
    or ignored `*.beacon-bak*` anywhere, and the ones teardown kept): they may hold the only copy of Ve's content
    and are never committed; `droppings` (`finish_exclude`: other tools' untracked files); and a --repo-test task's
    snapshot scratch (`untrusted.scratch_exclude`). -> relative paths."""
    return sorted(set(backup_files(path)) | set(worktree.untracked_backups(path)) | set(d.get("kept_backups") or [])
                  | set(droppings or ()) | set(untrusted.scratch_exclude(d)))


def work_end(t):
    """When the task's worker stopped writing: its last job's `ended_ts`, else (a runner that died) its meta's last change. None without a job."""
    job = t.last_job
    if job is None:
        return None
    try:
        return float(job.meta.get("ended_ts") or job.touched)
    except (OSError, TypeError, ValueError):
        return None


def _changed_at(path, rel):
    """When `rel` in `path` last changed: the later of its lstat mtime and ctime (the link itself, never its
    target); a deleted one: its nearest existing parent directory's (an entry removed later bumps both). The
    ctime is the kernel's: a write, rename (`mv`), chmod, a new file (`cp -p`, `rsync -a`, `tar x`, `unzip`) or
    `touch -t` / `os.utime` itself all set it to now, and no tool can backdate it short of the system clock, so a
    file brought in with an old mtime after the job ended still counts as late."""
    p = os.path.join(path, rel)
    while True:
        try:
            st = os.lstat(p)
            return max(st.st_mtime, st.st_ctime)
        except OSError:
            if os.path.normpath(p) == os.path.normpath(path):
                return None
            p = os.path.dirname(p)


def checkout_refusal(t, cfg):
    """Why a checkout-mode finish commit is refused, or None. Checked before teardown, so a refusal changes
    nothing. The checkout must still be on the branch the task started on (a repo that had commits then), and every change the commit would
    take must be the task's: one made after the task's last job ended (mtime or ctime later than `work_end`, `_changed_at`) cannot be the
    worker's, so it is Ve's (or another tool's) and is never committed. Backups and `finish_exclude` droppings are left out of the commit
    anyway. Residuals: a change Ve makes (or moves in) while the job runs cannot be told from the worker's; a clock set back; and anything
    that touches a worker's file's inode later (chmod, an xattr) makes the finish refuse it (the safe side)."""
    d = t.data
    wd = d["workdir"]
    if d.get("base_commit"):
        cur, base = worktree.current_branch(wd), d.get("base_branch") or ""
        if cur != base:
            return (f"the checkout is on {cur or 'a detached HEAD'}, not {base or 'the detached HEAD'} the task "
                    "started on: the task commit would land on the wrong branch")
    end = work_end(t)
    skip = commit_exclude(wd, d, droppings_in(cfg, wd))
    changed = [r for r in worktree.changed_paths(wd)
               if not any(r == x or (x.endswith("/") and r.startswith(x)) for x in skip)]
    late = [r for r in changed if end is None or (_changed_at(wd, r) or float("inf")) > end]
    if not late:
        return None
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(end)) if end else "?"
    return (f"{len(late)} change(s) in the checkout were made after the task's last job ended ({when}), so they "
            f"are not the task's and are never committed: {', '.join(late[:10])}"
            + (f" (+{len(late) - 10} more)" if len(late) > 10 else "")
            + ". Commit, move or revert them yourself")


def droppings_in(cfg, path):
    """The untracked `finish_exclude` paths in `path` (other tools' files: `.codex/`, `AGENTS.md`, ...)."""
    return worktree.untracked_droppings(path, cfg.get("finish_exclude") or [])


def _commit(t, path, msg, ident, out, done, cfg):
    """The finish commit (backups and `finish_exclude` droppings excluded, the droppings named in `out`). A git
    failure (a pre-commit hook, a timeout) becomes an OperationFailed naming what already happened (`done`),
    recorded as finish_error and in progress.md."""
    drop = droppings_in(cfg, path)
    if drop:
        out.append(f"not committed (finish_exclude, other tools' untracked files): {', '.join(drop)}")
    try:
        return worktree.commit_all(path, msg, ident, exclude=commit_exclude(path, t.data, drop), main=t.data.get("base_branch") or "")
    except (worktree.GitError, subprocess.TimeoutExpired) as e:
        why = f"commit failed: {stream.one_line(str(e), 500)}"
        t.update(finish_error=why)
        t.note("finish: " + why + f". Already done: {done}; nothing committed or merged.\n" + "\n".join(out))
        raise OperationFailed(f"{why}. Already done: {done}; nothing was committed or merged and the work is "
                              f"still uncommitted in {path}. Fix it, then run `task finish` again")


def _kept_worktree(d):
    """--no-commit on a worktree task: nothing is committed or merged. With nothing to lose (no uncommitted
    change, tracked or untracked, once the links are gone, no commit of the branch's own, and no backup in it,
    ignored or not: `worktree_backups`) the worktree is removed and the branch deleted; otherwise both are kept
    for Ve. -> output lines."""
    wd, branch, repo = d["workdir"], d["branch"], d["repo"]
    if not os.path.isdir(wd):
        return [f"--no-commit: nothing committed or merged; worktree {wd} is gone, branch {branch} kept"]
    dirty = worktree.status_lines(wd)
    own = worktree.own_commits(repo, branch, d.get("base_commit") or d.get("base_branch"))
    left = worktree_backups(d)    # ignored ones included: `git worktree remove` would delete them
    if not dirty and own == 0 and not left:
        removed = worktree.remove_clean(repo, wd, branch)
        if removed is not None:
            return [f"--no-commit: nothing committed or merged; nothing uncommitted and no commits of its own, so "
                    + (", ".join(removed) or f"worktree {wd} and branch {branch} removed")]
    base = d.get("base_branch")
    ahead = ""
    if base:
        p = worktree.git(["rev-list", "--count", f"{base}..{branch}"], wd, check=False)
        if p.returncode == 0 and p.stdout.strip() not in ("", "0"):
            ahead = f", {p.stdout.strip()} commit(s) not in {base}"
    held = f"; it holds {', '.join(left)}, which may hold the only copy" if left else ""
    return [f"--no-commit: nothing committed or merged; worktree {wd} and branch {branch} kept for Ve "
            f"({len(dirty)} uncommitted change(s){ahead}{held})"]


def abandon_task(t, cfg, why):
    refuse_inside_worker()
    st = t.status()
    if st in tasks.FINAL:     # a finished task is merged (or already abandoned): nothing to abandon
        raise OrchestratorError(f"task {t.id} is {st}: a finished task cannot be abandoned")
    if mast_refusal(t):       # before the job is stopped: a refusal changes nothing
        raise OrchestratorError(mast_refusal(t))
    if st == "running":             # its first step is a write: refused before the signal. Not in `_abandon`: the runner's end is a write too
        jobs.stop(t.last_job)
    return _abandon(t, cfg, why, st) + plan_rule.finished(cfg, t) + review_trees.closed(cfg, t)


@store_freeze.whole
def _abandon(t, cfg, why, st):
    out = []
    try:   # beacon's wiring is ccbridge's: never leave it in Ve's checkout
        out += teardown(cfg, t)
    except OrchestratorError as e:
        out.append(f"(beacon wiring not removed: {e})")
    t.update(status="abandoned", abandoned_why=why, finished=jobs.now_iso())
    t.note(f"abandoned: {why}")
    t.log_decision("task abandon", t.id, f"was={st}", why)
    out, d = out + askq_phase.closed(t), t.data
    if folder_gone(d.get("workdir")):
        return out + [f"task {t.id} abandoned" + (f" (work on branch {d['branch']} not touched)" if d.get("worktree") else "")]
    keep = f"; work kept in worktree {d['workdir']} on branch {d['branch']}" if d.get("worktree") else ""
    return out + [f"task {t.id} abandoned (beacon wiring removed{keep})"]
