# -*- coding: utf-8 -*-
"""Main comes into a task's worktree without its worker (`ccbridge task join-main TASK`): in the box the repository's `.git` is read-only, so
the worker cannot run `git merge`; ccbridge does, outside, and the worker only edits the files in conflict.

`bring` (the owner's command) and `for_back` (`next_back`, box on), under the start lock, so no job starts meanwhile: the
worker's work is committed on its branch as a finish commits it (`orch_finish.teardown`, `_commit`), then `git merge --no-commit --no-ff` of
the exact commit the queue tests against. No conflict: it stays staged. A conflict: the files keep their markers, their names go into the note
of a `continue_task`.
After the worker: `refusal` (every finish check) names a file that still has a conflict marker, and `stage` (`merge enqueue`) stages the
resolved ones as the worker's tree has them, only paths that git calls unmerged.

Any step may die. What a second run finds: a merge in progress (`MERGE_HEAD`) goes on from there; without one, `task.json` `join`
(written before the merge) says that a merge had begun on a clean commit: what it left half written is kept in a commit under
`refs/ccbridge/join/<task>`, the worktree goes back to that commit and the merge is made anew.
git runs here on a tree that a boxed worker wrote: every call is guarded, box on or off (`gitsafe.always`)."""
import collections
import contextlib
import hashlib
import os
import re
import subprocess

from . import box, commit_author, gitsafe, jobs, mergeq, mergeq_clones, orch_person, resources, review_need, review_steps, stopall, store_freeze, tasks, watch_round, worktree
from .orch_base import WORKER_OPEN, OperationFailed, OrchestratorError, ledger_state, refuse_inside_worker

_content = gitsafe.content
KEY = "join"            # task.json: the last one: {main, step: merge | conflict | staged, head, job, seen: {path: _sign}}
SHOW = 10
# the user's own settings that would change what a merge leaves behind
PLAIN = ("-c", "rerere.enabled=false", "-c", "merge.conflictStyle=merge", "-c", "merge.autoStash=false")
MARK = rb"<{7,}(?: .*)?|\|{7,}(?: .*)?|>{7,}(?: .*)?|={7}"
HOW = {(1, 2, 3): "changed on both sides", (2, 3): "added on both sides", (1, 2): "changed here, deleted on main",
       (1, 3): "deleted here, changed on main", (1,): "deleted or renamed on both sides", (2,): "new here, its place is taken on main",
       (3,): "new on main, its place is taken here"}


def _git(args, wd, pre=(), check=True, env=None):
    """git's output as bytes (`check=False`: the finished process). A git that fails, hangs or would run a program of the tree: GitError."""
    try:
        p = gitsafe.run(args, wd, pre, env=env)
    except gitsafe.Unsafe as e:
        raise worktree.GitError(f"refused: {e}") from e
    except (OSError, subprocess.SubprocessError) as e:
        raise worktree.GitError(f"git {args[0]}: {e}") from e
    if check and p.returncode != 0:
        raise worktree.GitError(f"git {args[0]}: {(p.stderr or p.stdout).decode(errors='replace').strip()[-600:]}")
    return p.stdout if check else p


def _names(files):
    rest = len(files) - SHOW
    return ", ".join(review_steps._line(f, 160) for f in list(files)[:SHOW]) + (f" (+{rest} more)" if rest > 0 else "")


# --- the unmerged files --------------------------------------------------------------------------------------------------------
def unmerged(wd):
    """{path: {stage: blob}} of what git calls unmerged: stage 1 the common base, 2 the task's side, 3 main's."""
    out = {}
    for row in _git(["ls-files", "-u", "-z"], wd).split(b"\0"):
        head, tab, name = row.partition(b"\t")
        if tab:
            _mode, blob, stage = head.split()
            out.setdefault(os.fsdecode(name), {})[int(stage)] = blob.decode()
    return out


def _sign(wd, path):
    data = _content(wd, path)
    return hashlib.sha256(data).hexdigest() if data is not None else str(os.path.lexists(os.path.join(wd, path)))


def _marks(data, heads):
    """Counter of the lines that look like git's conflict markers. A worker's `.gitattributes` may make them shorter
    (`conflict-marker-size`): the last one still names the commit that is merged."""
    more = b"".join(b"|>+ " + h.encode() + b"(?::.*)?" for h in heads)
    return collections.Counter(x.rstrip(b"\r") for x in re.findall(rb"^(?:" + MARK + more + rb")\r?$", data or b"", re.M))


def marked(wd, path, blobs, heads):
    """Does `path` still hold a conflict marker of this merge? A file may be meant to hold such lines (a test's text): those that
    both sides brought, counted as a merge adds them up, are none. But where each side has as many first, middle and last lines of a
    conflict, the file has too: else half of one is left."""
    now = _marks(_content(wd, path), heads)
    if not now:
        return False
    base, ours, theirs = (_marks(_git(["cat-file", "blob", blobs[s]], wd), heads) if s in blobs else collections.Counter() for s in (1, 2, 3))
    if any(n > max(ours[x], theirs[x], ours[x] + theirs[x] - base[x]) for x, n in now.items()):
        return True
    (a, m, z), *sides = [[sum(n for x, n in c.items() if x[:1] == k) for k in (b"<", b"=", b">")] for c in (now, ours, theirs)]
    return a != z and all(s[0] == s[2] for s in sides) or a != m and all(s[0] == s[1] for s in sides)


def _look(t, wd, heads):
    """(the unmerged paths, those that still hold markers, those without any that nobody has looked at since the merge)."""
    un, rec = unmerged(wd), t.data_now.get(KEY) or {}
    left = [p for p, blobs in un.items() if marked(wd, p, blobs, heads)]
    if rec.get("main") not in heads or rec.get("job") != _job(t):
        return un, left, []
    seen, died = rec.get("seen") or {}, rec.get("step") == "merge"        # died before it wrote `seen`
    return un, left, [p for p in un if p not in left and (died or p in seen and seen[p] == _sign(wd, p))]


def _job(t):
    return t.last_job.id if t.last_job else None


def _stage(wd, paths):
    """The worktree decides: a file as it is, a missing one is deleted."""
    if paths:
        gitsafe.check(wd)
        _git(["add", "-A", "-f", "--", *paths], wd, ("--literal-pathspecs",))


def _worktree(t):
    d = t.data
    return d["workdir"] if d.get("worktree") and os.path.isdir(d.get("workdir") or "") else None


def refusal(t, commit=True):
    """For `orch_finish.finish_checks`: why the task cannot be committed now, or None. Changes nothing."""
    wd = _worktree(t)
    if not commit or not wd:
        return None
    try:
        with gitsafe.always():
            heads = worktree.merge_heads(wd)
            _un, left, unseen = _look(t, wd, heads) if heads else ({}, [], [])
    except (worktree.GitError, OSError, subprocess.SubprocessError):
        return None                     # no repository, or git does not work there: the commit itself will say it
    if left:
        return (f"the merge in {wd} is not resolved, conflict markers are still in {_names(left)}: `ccbridge task join-main {t.id}` starts "
                "its worker on them. Nothing was changed")
    if unseen:
        return (f"nobody has looked at the conflict in {_names(unseen)} since main came into {wd} (no markers in it): `ccbridge task "
                f"join-main {t.id}` starts its worker on it. Nothing was changed")
    return None


@store_freeze.whole
def stage(t):
    """Stage what the worker resolved, after `refusal` had no reason. `whole`: a freeze refuses it before git acts. -> output lines."""
    wd = _worktree(t)
    if not wd or not os.path.lexists(os.path.join(wd, ".git")):
        return []
    try:
        with gitsafe.always():
            paths = sorted(unmerged(wd)) if worktree.merge_heads(wd) else []
            _stage(wd, paths)
    except (worktree.GitError, gitsafe.Unsafe) as e:
        raise OrchestratorError(f"refused: the resolved files of {t.id} could not be staged: {e}") from e
    if not paths:
        return []
    t.note(f"merge of main: staged as resolved: {_names(paths)}")
    return [f"staged as resolved: {_names(paths)}"]


# --- main into the worktree -----------------------------------------------------------------------------------------------------
def _refuse(t, d):
    """Raise when main cannot come in now. Under the start lock."""
    from . import orch_finish
    why, st = None, t.status()
    if d.get("mode") == "plan" or not d.get("worktree") or not d.get("base_branch"):
        why = f"task {t.id} has no worktree on a branch of its own"
    elif d.get("req"):
        why = f"task {t.id} is an Eureka task ({d['req']}): it is never merged"
    elif st in tasks.FINAL or st == "running":
        why = f"task {t.id} is {st}"
    elif st in ("queued", "waiting_req"):
        why = f"task {t.id} waits for its start ({st})"
    elif not os.path.isdir(d["workdir"]):
        why = f"its worktree {d['workdir']} is gone"
    elif busy := jobs.active_job_in(d["workdir"]):
        why = f"job {busy.id} is running in its worktree"
    else:
        queue = mergeq.read(mergeq.folder_of(d["repo"]))
        if any(e["task"] == t.id for e in list(queue["queue"]) + mergeq.in_batch(queue)):
            why = f"task {t.id} is in the merge queue (`ccbridge merge dequeue {t.id}`, or wait for its result)"
        elif (cur := worktree.current_branch(d["workdir"])) != d["branch"]:
            why = f"its worktree is on {cur or 'no branch'}, not on {d['branch']}"
        else:
            why = orch_finish.mast_refusal(t)
    if why:
        raise OrchestratorError(f"refused: {why}")


def _contains(wd, commit, main):
    return _git(["merge-base", "--is-ancestor", main, commit], wd, check=False).returncode == 0


def _ignored_in_the_way(t, wd, main):
    """The files that .gitignore names, so no commit holds them, and that git would replace without a word: main changed a file of that name
    since the task last had main (or a folder where the file is, or a file where its folder is). One with main's own bytes is no loss."""
    def names(args):
        return {os.fsdecode(x) for x in _git([*args, "-z"], wd).split(b"\0") if x}
    # the base the merge will have once the work, with a merge that is still staged, is committed
    base = _git(["merge-base", main, "HEAD", *worktree.merge_heads(wd)], wd).decode().strip()
    new = names(["diff", "--name-only", "--no-renames", "--diff-filter=d", base, main])
    if not new:
        return []
    ups, out = {f[:i] for f in new for i, c in enumerate(f) if c == "/"}, []
    linked = {os.path.normpath(x) for x in t.data.get("linked") or []}
    for f in sorted(names(["ls-files", "-o", "-i", "--exclude-standard"])):
        f = f.rstrip("/")
        if f in linked and os.path.islink(os.path.join(wd, f)):                 # ccbridge's own link, taken away before the merge
            continue
        if f in new:
            data = _content(wd, f)
            if data is None or data != _git(["cat-file", "blob", f"{main}:{f}"], wd):
                out.append(f)
        elif f in ups or any(f[:i] in new for i, c in enumerate(f) if c == "/"):
            out.append(f)
    return out


def _raw(wd, main):
    return gitsafe.left_raw(wd, main, "--cached", "HEAD") if worktree.merge_heads(wd) else ""


def _undo_half(t, wd, d, cfg, ident):
    """A merge that died before git wrote MERGE_HEAD: the worktree goes back to the commit it began on; whatever differs is kept."""
    from . import orch_finish
    rec, head = d.get(KEY) or {}, worktree.head(wd)
    if rec.get("step") != "merge" or rec.get("head") != head or rec.get("job") != _job(t) or worktree.merge_heads(wd):
        return []
    worktree.unlink_links(wd, d.get("linked"))
    skip = orch_finish.commit_exclude(wd, d, orch_finish.droppings_in(cfg, wd))
    tree = review_need.tree_of(wd, skip, wiring=())
    if tree == _git(["rev-parse", f"{head}^{{tree}}"], wd).decode().strip():
        return []
    new = [os.fsdecode(x) for x in _git(["diff", "--name-only", "--no-renames", "--diff-filter=A", "-z", head, tree], wd).split(b"\0") if x]
    kept = _git(["commit-tree", tree, "-p", head, "-m", f"{t.id}: left by a merge that was interrupted"], wd,
                worktree._identity_args(ident), env=worktree.author_env(ident.get("author"))).decode().strip()
    ref = f"refs/ccbridge/join/{t.id}"
    _git(["update-ref", ref, kept], wd)
    _git(["reset", "-q", "--hard", head], wd)
    for x in new:
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(wd, x))
    return [f"a merge begun earlier was interrupted: what it left is kept in {ref} ({kept[:10]}), the worktree is back at {head[:10]}"]


def _commit(t, wd, cfg, ident):
    """The worker's work, committed on its branch as a finish commits it. -> output lines."""
    from . import orch_finish
    try:
        s = ledger_state(cfg, t)
    except Exception:  # noqa: BLE001 - only the message's list of problems comes from it
        s = None
    trailers = orch_finish.dedupe_trailers([orch_finish.tilde(x) for x in cfg.get("commit_trailers") or []])
    out = orch_finish.teardown(cfg, t)
    worktree.unlink_links(wd, t.data.get("linked"))
    sha = orch_finish._commit(t, wd, orch_finish._default_message(t, s, trailers), ident, out,
                              "beacon wiring removed, linked files unlinked", cfg)
    return out + [f"committed the task's work as {sha[:10]} on {t.data['branch']}" if sha else "the task had nothing uncommitted"]


def _merge(t, cfg):
    """Everything git does. -> (output lines, {path: how it is in conflict} or None, the main commit)."""
    d = t.data_now
    _refuse(t, d)
    wd, name = d["workdir"], d["base_branch"]
    gitsafe.check(wd)
    main = mergeq_clones.main_of(d["repo"], name)
    ready = f"run its tests on it, then `ccbridge merge enqueue {t.id}`"
    ident = commit_author.identity(cfg, t)          # before anything is written: a store that is away changes nothing
    out = _undo_half(t, wd, d, cfg, ident)
    heads = worktree.merge_heads(wd)
    un, left, unseen = _look(t, wd, heads)
    if un and not heads:
        raise OrchestratorError(f"refused: {_names(un)} in {wd} are unmerged, but no merge is in progress there: look at `git status`")
    if left or unseen:
        return out + [f"a merge of {name} {heads[0][:10]} is in the worktree already, not resolved: {_names(left + unseen)}"], \
            {p: HOW.get(tuple(sorted(un[p])), "") for p in left + unseen}, heads[0]
    if un:
        _stage(wd, sorted(un))
        out.append(f"staged as resolved: {_names(un)}")
    if any(_contains(wd, h, main) for h in heads):
        return out + [f"{name} {main[:10]} is merged in the worktree already and staged: {ready}"], None, main
    if _contains(wd, "HEAD", main):
        return out + [f"{d['branch']} contains {name} {main[:10]} already: nothing to do"], None, main
    if lost := _ignored_in_the_way(t, wd, main):
        raise OrchestratorError("\n".join(out + [f"refused: .gitignore names {_names(lost)} in {wd}, so no commit holds it, and {name} "
                                                 f"{main[:10]} brings a file in its place: move it away, or delete it when nobody needs it, then "
                                                 f"`ccbridge task join-main {t.id}` again. Nothing was committed or merged"]))
    out += _commit(t, wd, cfg, ident)
    t.update(**{KEY: {"main": main, "step": "merge", "head": worktree.head(wd), "job": _job(t), "at": jobs.now_iso()}})
    p = _git(["merge", "--no-commit", "--no-ff", "-q", main], wd, (*PLAIN, *worktree._identity_args(ident)), check=False)
    un = unmerged(wd)
    if not worktree.merge_heads(wd) or (p.returncode and not un):
        t.update(**{KEY: None})
        worktree.link(d["repo"], wd, d.get("linked") or [])
        raise OperationFailed("\n".join(out + [f"{name} {main[:10]} was not merged, git says: "
                                               f"{(p.stderr or p.stdout).decode(errors='replace').strip()[-600:]}"]))
    seen = {f: _sign(wd, f) for f in un}
    t.update(lambda x: x[KEY].update(step="conflict" if un else "staged", seen=seen))
    worktree.link(d["repo"], wd, d.get("linked") or [])
    if un:
        return out + [f"merged {name} {main[:10]}, conflict in {_names(un)}"], {f: HOW.get(tuple(sorted(b)), "") for f, b in un.items()}, main
    return out + [f"merged {name} {main[:10]} without a conflict; the merge is staged: {ready}"], None, main


def _locked(t, cfg, done=lambda out, files, main: None):
    """`_merge` under the start lock, and `done` with its results: an import takes that lock before it freezes, so none begins between the merge and
    what the task says of it (`store_freeze.whole` here would wait for an import that waits for it). -> the three results and what it wrote raw (`_raw`)."""
    try:
        with resources.lock(), watch_round.anew(), gitsafe.always():
            out, files, main = _merge(t, cfg)
            raw = _raw(t.data["workdir"], main)
            out += [raw] if raw else []
            done(out, files, main)
            return out, files, main, raw
    except (worktree.GitError, review_need.GitError, gitsafe.Unsafe, subprocess.SubprocessError) as e:
        raise OperationFailed(f"main was not brought into {t.id}: {e}\nNothing is lost; run `ccbridge task join-main {t.id}` again "
                              "when that is repaired") from e


def note_of(t, files, main, raw=""):
    rows = "\n".join(f"- {review_steps._line(f, 300)}" + (f" ({how})" if how else "") for f, how in files.items())
    return (f"ccbridge has merged {t.data['base_branch']} ({main[:12]}) into this worktree. These files are in conflict:\n{rows}\n"
            "Resolve these files by editing them: both sides keep their meaning, and no conflict marker stays. A file without markers "
            "(deleted or renamed on one side, or not text): decide, then edit, keep or delete it; `git show :2:<file>` prints this task's "
            "version, `:3:` main's. Run no git command that writes (add, commit, merge, checkout, reset, stash): ccbridge stages what you "
            "resolved. Run the tests of these files." + (f"\nTests that read them may fail: {raw}." if raw else ""))


def _start(t, cfg, files, main, raw, note, window):
    """The worker on the files in conflict. -> output lines."""
    from . import orchestrator          # late: tests patch orchestrator.X
    text = note_of(t, files, main, raw) + (f"\n{note.strip()}" if (note or "").strip() else "")
    try:
        s, out = ledger_state(cfg, t), []
        if s is not None and not any(p["status"] in WORKER_OPEN for p in s["problems"]):       # else nothing is left for a worker
            title = f"Conflict with {t.data['base_branch']} {main[:10]} resolved in {_names(files)}"
            out = orchestrator.add_problem(cfg, t, title, "Main moved and conflicts with this task. Done when both sides' intent holds in these "
                                           "files, no conflict marker is left and their tests pass.", why="task join-main")[1]
        job, lines = orchestrator.continue_task(t, cfg, note=text, window=window)
    except Exception as e:
        raise OperationFailed(f"the merge with its conflicts is in {t.data['workdir']}, but the worker was not started: {e}\nThen run "
                              f"`ccbridge task join-main {t.id}` again") from e
    return out + lines + ([f"when it has resolved them, `ccbridge merge enqueue {t.id}` stages them"] if job else [])


def bring(t, cfg, note="", window=True):
    """`ccbridge task join-main TASK [--note TEXT]`. -> output lines."""
    from . import orch_merge
    refuse_inside_worker()
    orch_person.refuse(t)
    orch_merge.owners_only(t, "brings main into it")
    stopall.refuse()

    def done(out, files, main):
        t.note("join-main:\n" + "\n".join(out))
        t.log_decision("task join-main", t.id, f"main={main[:12]}; conflict in {_names(files) if files else 'nothing'}", "")
    out, files, main, raw = _locked(t, cfg, done)
    return out + (_start(t, cfg, files, main, raw, note, window) if files else [])


def for_back(t, cfg):
    """`next_back`, before it starts the worker again: with the box on, main comes in here. -> what the worker's note says of it."""
    if not box.on(cfg):
        return ""
    _out, files, main, raw = _locked(t, cfg)
    if files:
        return "\n" + note_of(t, files, main, raw)
    return (f"\nccbridge has merged {t.data['base_branch']} ({main[:12]}) into this worktree, without a conflict. "
            "Run no git command that writes." + (f" Tests that read them may fail: {raw}." if raw else ""))
