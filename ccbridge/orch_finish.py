# -*- coding: utf-8 -*-
"""Ending a task: finish (merge precheck, teardown, commit with trailers, merge, --no-commit) and
abandon, and the beacon backups a teardown or a worktree removal must never destroy."""
import filecmp
import glob
import json
import os
import re
import subprocess
import time

from . import graphserver, jobs, ledgerio, mast, mast_policy, orch_reqtasks, stream, tasks, worktree
from .runner import beacon_env, notify
from .orch_base import (
    OperationFailed, OrchestratorError, WIRED_FILES, beacon_paths, identity, ledger_state, refuse_inside_worker
)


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


TRAILER_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9-]*)[ \t]*:(.*)$")


def _trailer_key(line):
    """A line's identity as a trailer: key case-insensitive, `Key:value` = `key :  value`; other lines by
    their words."""
    m = TRAILER_RE.match(line.strip())
    if m:
        return m.group(1).casefold() + ": " + " ".join(m.group(2).split()).casefold()
    return " ".join(line.split()).casefold()


def dedupe_trailers(trailers, message=""):
    """The trailers not already in `message` (as a whole line, ignoring case and spacing), each once."""
    seen = {_trailer_key(ln) for ln in (message or "").splitlines() if ln.strip()}
    out = []
    for tr in trailers:
        k = _trailer_key(tr)
        if k and k not in seen:
            seen.add(k)
            out.append(tr.strip())
    return out


def _ends_in_trailer_block(message):
    """True when the message's last paragraph (not its subject) is a trailer block: every line `Key: value`
    or an indented continuation, the first one a `Key: value`."""
    paras = [p for p in re.split(r"\n[ \t]*\n", message.strip("\n")) if p.strip()]
    if len(paras) < 2:
        return False
    lines = paras[-1].splitlines()
    return bool(TRAILER_RE.match(lines[0])) and all(TRAILER_RE.match(ln) or ln[:1] in (" ", "\t") for ln in lines)


def with_trailers(message, trailers):
    """`message` plus the trailers it does not already hold; appended to its trailer block when it ends in one
    (a blank line before them would orphan that block), else as a new paragraph."""
    extra = dedupe_trailers(trailers, message)
    if not extra:
        return message
    body = message.rstrip()
    sep = "\n" if _ends_in_trailer_block(body) else "\n\n"
    return body + sep + "\n".join(extra) + "\n"


def _default_message(t, s, trailers):
    lines = [t.data["title"][:72], ""]
    for p in (s or {}).get("problems", []):
        cand = stream.one_line(p.get("candidate") or "", 160)
        lines.append(f"- {p['id']} {stream.one_line(p['title'], 90)}: {p['status']}" + (f" ({cand})" if cand else ""))
    lines += ["", f"ccbridge task {t.id}; beacon run {t.data.get('beacon_run')}."]
    if trailers:
        lines += [""] + list(trailers)
    return "\n".join(lines) + "\n"


def teardown(cfg, t):
    """Remove beacon's wiring that this task added (never wiring that was there before), and the
    backups beacon made of the project's files. -> list of what changed."""
    d = t.data
    out = strip_mast(t)       # first: beacon's teardown then finds its files as its setup left them
    if not d.get("wired") or d.get("pre_wired"):
        return out
    bhome, bpy = beacon_paths(cfg)
    wd = d["workdir"]
    code = ("import json, sys\nfrom beacon.project import teardown_project\n"
            "print(json.dumps(teardown_project(sys.argv[1], dry_run=False)))")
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


def strip_mast(t):
    """Remove exactly the Mast wiring this task added (`mast.strip`), then forget the record; the repo-test stage
    (~/.ccbridge/mast-stage/<task id>) and the worktree's snapshot scratch (`mast_policy.remove_scratch`) go too."""
    try:
        staged = [x for x in [mast_policy.remove_stage(t.id)] if x]
    except OSError as e:
        raise OperationFailed(f"removing the repo-test stage failed: {e}")
    staged += mast_policy.remove_scratch(t.data)
    rec, wd = t.data.get("mast_wiring"), t.data.get("workdir")
    if not rec or not wd or not os.path.isdir(wd):
        return staged
    from . import mast_guard
    gone = mast_guard.drift(wd, rec)      # pol-rev3 F4: a part gone before teardown is named, not passed over
    try:
        lines = mast.strip(wd, rec)
    except (mast.MastError, OSError) as e:
        raise OperationFailed(f"removing the Mast wiring failed: {e}")
    if gone:
        lines.insert(0, f"mast: WARNING: {len(gone)} part(s) of the Mast wiring were changed or removed while the "
                        "task ran: " + ", ".join(gone[:5]) + (" …" if len(gone) > 5 else ""))
    t.update(mast_wiring=None)
    return lines + staged


def finish_task(t, cfg, commit=True, message=None, trailers=None, force=False):
    """Teardown, commit as Ve, merge a worktree's branch into the checkout, close the task."""
    refuse_inside_worker()
    st = t.status()
    if st == "running":
        raise OrchestratorError(f"task {t.id} is running; stop it or wait")
    if st in tasks.FINAL:
        raise OrchestratorError(f"task {t.id} is already {st}")
    why = orch_reqtasks.finish_refusal(t, commit)
    if why:
        raise OrchestratorError(why)
    d = t.data
    try:
        s = ledger_state(cfg, t)
    except ledgerio.LedgerOpError as e:
        s = None
        run = d.get("beacon_run")
        # H1: a run whose ledger exists but cannot be read (helper timeout, broken beacon_python, corrupt
        # ledger) must not be merged as if every problem were done; only --force (Ve's choice) overrides.
        if not force and run and os.path.exists(os.path.join(run, "ledger.db")):
            raise OrchestratorError(f"ledger not readable ({stream.one_line(str(e), 300)}): cannot check the "
                                    "problems; fix it or pass --force. Nothing was changed")
    if s is not None and not force:
        left = [f"{p['id']} {p['status']}" for p in s["problems"] if p["status"] not in ("done", "abandoned") + orch_reqtasks.SETTLED_EXTRA]
        if left:
            raise OrchestratorError("problems not done: " + ", ".join(left) + " (verify them, or --force)")
    trailers = dedupe_trailers(list(cfg.get("commit_trailers") or []) + list(trailers or []))
    msg = with_trailers(message, trailers) if message else _default_message(t, s, trailers)
    # Check what can refuse the merge before touching anything: a refusal then leaves the task as it was
    # (wiring, links, uncommitted work), ready for `task continue` or another `task finish`.
    if commit and d.get("worktree") and d.get("base_branch"):
        ok, why = worktree.can_merge(d["repo"], d["base_branch"])
        if not ok:
            t.update(finish_error=why)
            raise OrchestratorError(f"merge not possible: {why}. Nothing was changed; fix it, then `task finish` again")
    if commit and not d.get("worktree") and d.get("mode") != "plan" and not d.get("dirty_at_start") \
            and worktree.is_repo(d["repo"]):
        why = checkout_refusal(t, cfg)
        if why:
            t.update(finish_error=why)
            raise OrchestratorError(f"refused: {why}. Nothing was changed; fix it, then `task finish` again "
                                    "(or `task finish --no-commit`)")
    from .orch_race import after_finish, before_finish     # orch_race imports this module
    race_out = before_finish(cfg, t)    # refused when another sibling won; else this one is (or becomes) the winner
    out = race_out + teardown(cfg, t)
    wd, repo, ident = d["workdir"], d["repo"], identity(cfg)
    result = {"commit": None, "merged": False}
    if d.get("worktree") and not commit:
        # --no-commit never creates a commit (no merge commit either) and never discards work: the worktree
        # and its branch stay for Ve when they hold any, else they are removed (_kept_worktree). The symlinked links go, so a later `git add -A` there cannot sweep them in.
        worktree.unlink_links(wd, d.get("linked"))
        out += _kept_worktree(t.data)     # after teardown: its kept_backups
    elif d.get("worktree"):
        worktree.unlink_links(wd, d.get("linked"))
        result["commit"] = _commit(t, wd, msg, ident, out, "beacon wiring removed, linked files unlinked", cfg)
        out.append(f"committed {result['commit'][:10]} on {d['branch']}" if result["commit"] else "nothing to commit")
        if not d.get("base_branch"):
            out.append(f"the checkout was on a detached HEAD: branch {d['branch']} is left for Ve to merge")
        else:
            ok, detail = worktree.merge_into(repo, d["branch"], d["base_branch"],
                                             f"Merge ccbridge task {t.id}: {d['title'][:60]}\n\n" + "\n".join(trailers),
                                             ident)
            out.append(detail)
            if not ok:
                t.update(finish_error=detail)
                t.note(f"finish: merge not done: {detail}. Branch {d['branch']} and worktree {wd} kept.")
                raise OperationFailed(f"merge not done: {detail}. The work is committed on {d['branch']} "
                                      f"(worktree {wd} kept); resolve, then run `task finish` again")
            result["merged"] = True
            left = worktree_backups(t.data)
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
    elif d.get("mode") == "plan":
        out.append("plan: nothing to commit (the orchestrator commits its own work in each repo as it goes)")
    elif commit and worktree.is_repo(repo):
        if d.get("dirty_at_start"):
            out.append(f"the checkout had {len(d['dirty_at_start'])} uncommitted change(s) before the task started: "
                       "the task's changes are left uncommitted so Ve's are not swept into its commit")
        else:
            result["commit"] = _commit(t, repo, msg, ident, out, "beacon wiring removed", cfg)
            out.append(f"committed {result['commit'][:10]}" if result["commit"] else "nothing to commit")
    t.update(status="done", finished=jobs.now_iso(), finish_error=None, **result)
    out += after_finish(cfg, t)         # a race's winner: its losers are abandoned now, not before
    if result["merged"] or (result["commit"] and not d.get("worktree")):     # `repo` has new commits
        out += restart_board(cfg, repo)
    t.note("finished:\n" + "\n".join(out))
    notify(cfg, "ccbridge: task done", d["title"])
    return out


def restart_board(cfg, repo):
    """After a finish merged into `repo` or committed in it (checkout mode): when that is the checkout this ccbridge runs from and the running board server
    started from other code (`X-Ccbridge-Code`; static files are read per request, Python is not),
    `ledgerio.ensure_server` replaces it, by its own rules (never from a worktree or a copy). Terminal pane hosts
    are detached processes and live on. No server answering: none is started. -> output lines; never raises."""
    try:
        if not os.path.samefile(repo, graphserver.PKG.parent):
            return []
        ours, code = ledgerio._probe(ledgerio.server_url(cfg) + "/")
        if not ours or code == graphserver.fingerprint():
            return []
        url, what = ledgerio.ensure_server(cfg)
        return [f"run board {url}: {what}"]
    except Exception as e:  # noqa: BLE001 - the work is in: a restart failure must not fail the finish
        return [f"run board not restarted: {stream.one_line(str(e), 300)}. Run `ccbridge serve`"]


def commit_exclude(path, d, droppings=()):
    """What a finish commit in `path` leaves unstaged: every beacon backup (the wired files' ones, any untracked
    or ignored `*.beacon-bak*` anywhere, and the ones teardown kept): they may hold the only copy of Ve's content
    and are never committed; `droppings` (`finish_exclude`: other tools' untracked files); and a --repo-test task's
    snapshot scratch (`mast_policy.scratch_exclude`). -> relative paths."""
    return sorted(set(backup_files(path)) | set(worktree.untracked_backups(path)) | set(d.get("kept_backups") or [])
                  | set(droppings or ()) | set(mast_policy.scratch_exclude(d)))


def work_end(t):
    """When the task's worker stopped writing: its last job's `ended_ts`, else (a runner that died without
    recording its end) the job's meta.json mtime, its last recorded change. None without a job."""
    job = t.last_job
    if job is None:
        return None
    try:
        return float(job.meta.get("ended_ts") or os.stat(job.p("meta.json")).st_mtime)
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
    nothing. The checkout must still be on the branch the task started on (a repo that had commits then), and
    every change the commit would take must be the task's: one made after the task's last job ended (mtime or
    ctime later than `work_end`, `_changed_at`) cannot be the worker's, so it is Ve's (or another tool's) and is
    never committed. Backups and `finish_exclude` droppings are left out of the commit anyway. Residuals: a change
    Ve makes (or moves in) while the job runs cannot be told from the worker's; a clock set back; and anything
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
        return worktree.commit_all(path, msg, ident, exclude=commit_exclude(path, t.data, drop))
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
    if st in tasks.FINAL:     # a finished task is merged (or already abandoned): nothing to abandon, no race reopens
        raise OrchestratorError(f"task {t.id} is {st}: a finished task cannot be abandoned")
    if st == "running":
        jobs.stop(t.last_job)
    out = []
    try:   # beacon's wiring is ccbridge's: never leave it in Ve's checkout
        out += teardown(cfg, t)
    except OrchestratorError as e:
        out.append(f"(beacon wiring not removed: {e})")
    t.update(status="abandoned", abandoned_why=why, finished=jobs.now_iso())
    t.note(f"abandoned: {why}")
    d = t.data
    keep = f"; work kept in worktree {d['workdir']} on branch {d['branch']}" if d.get("worktree") else ""
    from .orch_race import after_abandon    # a race's winner rejected: the race reopens
    return out + [f"task {t.id} abandoned (beacon wiring removed{keep})"] + after_abandon(cfg, t, why)
