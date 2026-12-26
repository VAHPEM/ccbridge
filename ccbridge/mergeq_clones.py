# -*- coding: utf-8 -*-
"""One merge queue for several clones of a repository in one account (docs/ARCHITECTURE.md "Repositories and their clones"): the queue works
in the repository's first clone (`repoid.main`), whose main is the one every task is tested against. A task of another clone has its branch
there: `head` fetches its commits, `follow` brings the other clones' main along after the fast-forward, before the tasks are closed.
Also: whether a task's branch and worktree are still as they were tested (`late`)."""
import hashlib
import os

from . import mergeq, repoid, worktree


def first(repo):
    """The folder the queue works in for a task of `repo`; `repo` as it is written when it is the first or only clone."""
    return repoid.main(repo) if repo and repoid.further(repo) else repo


def _fetch(into, source, ref):
    """The commits of the branch `ref` of the clone `source`, without a branch or a tag of their own in `into`."""
    worktree.git(["fetch", "-q", "--no-tags", "--no-recurse-submodules", os.path.realpath(source), ref], into)


def main_of(repo, branch):
    """The commit of `branch` every task of the repository is tested against, the first clone's, there in the clone `repo` too."""
    from . import mergeq_patch
    home = first(repo)
    if home != repo:
        _fetch(repo, home, f"refs/heads/{branch}")
    return mergeq_patch.rev(home, f"refs/heads/{branch}")


def head(repo, d):
    """The commit of the branch of the task `d` (task.json), there in the clone `repo` too."""
    from . import mergeq_patch
    commit = mergeq_patch.rev(d["repo"], d["branch"])
    if os.path.realpath(d["repo"]) != os.path.realpath(repo):
        _fetch(repo, d["repo"], f"refs/heads/{d['branch']}")
    return commit


def follow(name, bid, ff):
    """Fast-forward the branch of `ff` (the queue's record) in every other clone of its repository. A clone whose files are changed or
    whose branch has commits of its own stays as it is, and events.log says so; never raises."""
    try:
        others = [p for p in repoid.clones(ff["repo"]) if p != os.path.realpath(ff["repo"])]
    except Exception as e:  # noqa: BLE001 - main holds the tested tree: the tasks are closed all the same
        mergeq.log_quiet(name, f"{bid}: the other clones were not looked for: {e}")
        return
    for clone in others:
        try:
            branch = ff["branch"]
            _fetch(clone, ff["repo"], f"refs/heads/{branch}")
            if worktree.current_branch(clone) == branch:
                ok, why = worktree.can_merge(clone, branch)
                p = worktree.git(["merge", "--ff-only", "--no-overwrite-ignore", "-q", ff["head"]], clone, check=False,
                                 filters=True) if ok else None
            else:                                           # not checked out: git refuses what is no fast-forward
                why, p = "", worktree.git(["fetch", "-q", "--no-tags", os.path.realpath(ff["repo"]), f"refs/heads/{branch}:refs/heads/{branch}"],
                                          clone, check=False)
            if p is None or p.returncode != 0:
                why = why or " ".join((p.stderr or p.stdout or "git refused").split())[-300:]
                mergeq.log_quiet(name, f"{bid}: {branch} of the clone {clone} is not brought along: {why}")
        except Exception as e:  # noqa: BLE001
            mergeq.log_quiet(name, f"{bid}: the clone {clone} is not brought along: {e}")


# --- a task's worktree, as it was tested -------------------------------------------------------------------------------
def changed(d):
    return worktree.git(["status", "--porcelain", "-uall"], d["workdir"]).stdout


def mark(status):
    return hashlib.sha256(status.encode("utf-8", "replace")).hexdigest() if status else ""


def late(ff, d):
    """For `finish_close`, right before it removes the worktree of the task `d` (task.json): what was done there after the test, while the
    runner waited for the store. That is on no main: the worktree stays."""
    was = (ff.get("was") or {}).get(d["id"])
    if not was or not os.path.isdir(d["workdir"]):
        return []
    try:
        same = [head(ff["repo"], d), mark(changed(d))] == list(was)
    except Exception as ex:  # noqa: BLE001 - not known: kept
        return [f"perhaps work newer than the tested commit ({ex})"]
    return [] if same else ["work newer than the tested commit"]
