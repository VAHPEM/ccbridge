# -*- coding: utf-8 -*-
"""`task finish --no-commit --in COMMIT`: the task's content came to the base branch inside another commit. The commit
is checked before anything is touched and kept in task.json (`merged_in`), from which Home reads its words."""
import subprocess

from . import worktree


def find(t, ref):
    """-> ({"commit": full id, "title": its subject}, None), or (None, why `ref` is refused). (None, None) without
    a `ref`. It must be a commit on the task's base branch."""
    if ref is None:
        return None, None
    repo, base = t.data.get("repo"), t.data.get("base_branch")
    if not base:
        return None, f"task {t.id} has no base branch to look for the commit on"
    try:
        p = worktree.git(["rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}"], repo, check=False)
        sha = p.stdout.strip()
        if p.returncode != 0 or not sha:
            return None, f"`{ref}` names no commit in {repo}"
        p = worktree.git(["merge-base", "--is-ancestor", sha, f"refs/heads/{base}"], repo, check=False)
        if p.returncode != 0:
            return None, f"commit {sha[:10]} is not on the base branch {base}"
        title = worktree.git(["log", "-1", "--format=%s", sha], repo).stdout.strip()
    except (worktree.GitError, subprocess.TimeoutExpired, OSError) as e:
        return None, f"the commit could not be checked: {e}"
    return {"commit": sha, "title": title}, None


def refusal(t, commit, ref):
    """For `finish_checks`: None, or why `--in` refuses this finish."""
    if ref is None:
        return None
    if commit:
        return "--in goes only with --no-commit. Nothing was changed"
    why = find(t, ref)[1]
    return f"--in: {why}. Nothing was changed" if why else None


def lines(res):
    """The finish output's line about it."""
    m = res.get("merged_in")
    return [f"its content is in {m['commit'][:10]}: {m['title']}"] if m else []
