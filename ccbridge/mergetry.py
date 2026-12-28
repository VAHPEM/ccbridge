# -*- coding: utf-8 -*-
"""Would a task merge into its base branch now? Tried with `git merge-tree --write-tree` on a throwaway commit of what
`task finish` would commit: no worktree, no branch, index or HEAD is touched. Used by `merge enqueue` (`conflict`: says
a conflict at once) and by `tests/premerge.py` (`commit_of`, `attempt`).

`conflict` never refuses what the queue would merge: whatever cannot be judged (a git too old, a Mast task, a file whose
wiring only beacon's own teardown removes, another queued task that changes the same file) counts as no conflict.
It follows renames only where the queue does (`approvals.merge_args`)."""
import os
import shutil
import subprocess
import tempfile

from . import gitsafe, harness, mergeq_clones, orch_finish, review_need, tasks
from .review_need import _git
from .worktree import merge_heads

OURS = tuple(f for f in harness.WIRED_FILES if f != harness.RULES_FILE) + (harness.SETUP_RECORD,)
WHO = {f"GIT_{who}_{key}": val for who in ("AUTHOR", "COMMITTER")
       for key, val in (("NAME", "ccbridge"), ("EMAIL", "ccbridge@example.invalid"))}


class Unable(Exception):
    """The try itself could not run: no verdict."""


def attempt(repo, commit, base, pre=()):
    """Merge `commit` into `base` without touching anything; `pre`: options of git for it. -> (the result's tree, the files in conflict)."""
    try:
        p = gitsafe.run(["merge-tree", "--write-tree", "-z", "--name-only", "--no-messages", base, commit], repo, pre,
                        timeout=review_need.GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError, gitsafe.Unsafe) as e:
        raise Unable(f"git merge-tree did not run ({e})")
    out = [os.fsdecode(x) for x in p.stdout.split(b"\0") if x]
    if p.returncode == 0 and out:
        return out[0], []
    if p.returncode == 1 and len(out) > 1:
        return out[0], list(dict.fromkeys(out[1:]))
    err = " ".join((p.stderr or p.stdout).decode(errors="replace").split())[:200]
    raise Unable(f"git merge-tree --write-tree (git 2.38 or newer) gave no answer: exit {p.returncode} {err}")


def wired(wd, d):
    """Does finish's teardown take beacon's wiring out of `wd`? `d`: task.json, {} when unknown (then: is it there)."""
    return bool(d.get("wired") and not d.get("pre_wired")) if d else orch_finish.is_wired(wd)


def left_out(wd, d, cfg):
    """The paths in `wd` a finish commit leaves out: (those that stay as HEAD has them: `orch_finish.commit_exclude`,
    beacon's own files; the links finish deletes, also out of HEAD: `worktree.unlink_links`). Without a task.json the
    links are a guess, and one that is in HEAD may be the repository's own: it stays."""
    links = [x for x in (d.get("linked") if d else cfg.get("worktree_links")) or ()
             if os.path.islink(os.path.join(wd, x))]
    kept = [*orch_finish.commit_exclude(wd, d, orch_finish.droppings_in(cfg, wd)), *(OURS if wired(wd, d) else ())]
    return (kept, links) if d else (kept + links, [])


def _as_finish(wd, tree, paths, links):
    """`tree` without `links`, then with `paths` as HEAD has them (gone when it has none), staged or not: teardown and
    `commit_all` leave them so, in this order. Beacon's own files in a merge in progress: as the other side has them, a
    task has no change of its own there."""
    if not paths and not links:
        return tree
    other = merge_heads(wd)[:1]
    tmp = tempfile.mkdtemp(prefix="ccbtry.")
    try:
        idx = os.path.join(tmp, "index")
        _git(["read-tree", tree], wd, idx)
        if links:
            _git(["update-index", "--force-remove", "--", *links], wd, idx)
        for x in paths:
            _git(["reset", "-q", *(other if x in OURS else []), "--", x], wd, idx)
        return _git(["write-tree"], wd, idx).decode().strip()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def rules_text(wd):
    """CLAUDE.md without beacon's block: [the likely text, the others teardown might leave (blank lines at the end)];
    [] = no block, a link, or text after the block (nobody but teardown knows then what is left)."""
    path = os.path.join(wd, harness.RULES_FILE)
    if os.path.islink(path) or not os.path.isfile(path):
        return []
    with open(path, "rb") as fh:
        now = fh.read()
    new, found = harness.BLOCK.subn(b"", now)
    if not found or now[now.rfind(harness.END) + len(harness.END):].strip():
        return []
    bare = new.rstrip(b"\r\n")
    return list(dict.fromkeys([new, bare, bare + b"\n", bare + b"\n\n"]))


def _with_rules(wd, tree, text):
    """`tree` with CLAUDE.md = `text`; HEAD's own when only blank lines at its end differ, gone when it is empty and
    HEAD has none (beacon made it)."""
    entry = _git(["ls-tree", "-z", "HEAD", "--", harness.RULES_FILE], wd).split(b"\t", 1)[0].split()
    tmp = tempfile.mkdtemp(prefix="ccbtry.")
    try:
        idx = os.path.join(tmp, "index")
        _git(["read-tree", tree], wd, idx)
        if not entry and not text.strip():
            _git(["update-index", "--force-remove", "--", harness.RULES_FILE], wd, idx)
        else:
            mode, blob = "100644", None
            if entry and entry[0] != b"120000":
                mode, old = entry[0].decode(), entry[2].decode()
                blob = old if harness._same(_git(["cat-file", "blob", old], wd), text) else None
            blob = blob or _git(["hash-object", "-w", "--stdin", f"--path={harness.RULES_FILE}"], wd, data=text).decode().strip()
            _git(["update-index", "--add", "--cacheinfo", f"{mode},{blob},{harness.RULES_FILE}"], wd, idx)
        return _git(["write-tree"], wd, idx).decode().strip()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _commit(wd, tree):
    """A commit object of `tree` as `git commit` would make it on HEAD (a merge in progress: its parents too); HEAD
    itself when nothing changed and no merge is in progress."""
    if not merge_heads(wd) and _git(["rev-parse", "HEAD^{tree}"], wd).decode().strip() == tree:
        return _git(["rev-parse", "HEAD"], wd).decode().strip()
    parents = [x for c in ("HEAD", *merge_heads(wd)) for x in ("-p", c)]
    try:
        p = subprocess.run(["git", "commit-tree", tree, *parents, "-m", "try"], cwd=str(wd), env=dict(os.environ, **WHO),
                           capture_output=True, timeout=review_need.GIT_TIMEOUT)
    except subprocess.SubprocessError as e:
        raise Unable(f"git commit-tree did not run ({e})")
    if p.returncode != 0:
        raise Unable(f"git commit-tree: {p.stderr.decode(errors='replace').strip()[-200:]}")
    return p.stdout.decode().strip()


def commits_of(wd, d, cfg):
    """Throwaway commits of what finish would commit from the working tree `wd` (staged, changed and new files; the
    wiring left out): the likely one first, then those that differ in the blank lines beacon's block leaves."""
    kept, links = left_out(wd, d, cfg)
    tree = _as_finish(wd, review_need.tree_of(wd, kept + links, wiring=()), kept, links)
    texts = rules_text(wd) if wired(wd, d) else []
    trees = list(dict.fromkeys(_with_rules(wd, tree, x) for x in texts)) or [tree]
    return [_commit(wd, x) for x in trees]


def commit_of(wd, d, cfg):
    return commits_of(wd, d, cfg)[0]


def _unsure(wd, path, d):
    """A conflict in `path` says nothing: only teardown knows what it leaves of that file."""
    if not wired(wd, d):
        return False
    if harness.left_out(path):
        return True
    try:
        with open(os.path.join(wd, path), "rb") as fh:
            return harness.BEGIN in fh.read() and not (path == harness.RULES_FILE and rules_text(wd))
    except OSError:
        return False


def _touched(tid, cfg):
    """The files the queued task `tid` changes: its own merge may settle a conflict in them."""
    o = tasks.resolve(tid)
    repo = o.data["repo"]                                   # maybe another clone
    base = mergeq_clones.main_of(repo, o.data["base_branch"])
    commit = commit_of(o.data["workdir"], o.data, cfg)
    since = _git(["merge-base", base, commit], repo).decode().strip()
    return {os.fsdecode(x) for x in _git(["diff", "--name-only", "--no-renames", "-z", since, commit], repo).split(b"\0") if x}


def conflict(t, cfg, ahead=()):
    """(base commit, the files in conflict) when what finish would commit of task `t` surely does not merge into its
    base branch, the first clone's; None = it merges, or that is not sure. `ahead`: the tasks queued before it. Changes nothing, but fetches
    the first clone's main into another clone of it."""
    from . import approvals                                 # late: it reads the queue too
    d = t.data
    if orch_finish.has_mast(d):
        return None
    try:
        wd, repo = d["workdir"], d["repo"]
        base = mergeq_clones.main_of(repo, d["base_branch"])                 # what the queue tests it against
        files, pre = None, approvals.merge_args(cfg, repo)                   # as the queue merges it
        for commit in commits_of(wd, d, cfg):
            now = [f for f in attempt(repo, commit, base, pre)[1] if not _unsure(wd, f, d)]
            files = now if files is None else [f for f in files if f in now]
            if not files:
                return None
        for tid in ahead:
            changed = _touched(tid, cfg)
            files = [f for f in files if f not in changed]
        return (base, files) if files else None
    except Exception:  # noqa: BLE001 - no verdict: the queue decides, as it did before this try
        return None
