# -*- coding: utf-8 -*-
"""Git helpers: worktrees for tasks that need isolation, and committing / merging a finished task."""
import os
import subprocess
from pathlib import Path

from . import gitsafe


class GitError(Exception):
    pass


def _run(args, cwd, identity=None, pre=(), **kw):
    """git with the box's guard (`gitsafe`): a tree that a worker wrote runs nothing here. `identity`: the committer, and the `author` if it has one;
    `pre`: more options before the command."""
    try:
        return gitsafe.run(args, cwd, (*_identity_args(identity), *pre), text=True, env=author_env((identity or {}).get("author")), **kw)
    except gitsafe.Unsafe as e:
        raise GitError(f"refused: {e}") from e


def git(args, cwd, check=True, identity=None, **kw):
    p = _run(args, cwd, identity, **kw)
    if check and p.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {(p.stderr or p.stdout).strip()[-800:]}")
    return p


def is_repo(path):
    p = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=str(path), capture_output=True, text=True)
    return p.returncode == 0 and p.stdout.strip() == "true"


def toplevel(path):
    return git(["rev-parse", "--show-toplevel"], path).stdout.strip()


def has_commits(path):
    return git(["rev-parse", "--verify", "-q", "HEAD"], path, check=False).returncode == 0


def status_lines(path, untracked=True):
    return _lines(git(_status_args(untracked), path))


def _status_args(untracked):
    return ["status", "--porcelain"] + ([] if untracked else ["--untracked-files=no"])


def _lines(p):
    return [ln for ln in p.stdout.splitlines() if ln.strip()]


def checkout_status(path, untracked=True):
    """`status_lines` of the main checkout, by a git with all of the person's own filters, else its files look changed: only
    the person and ccbridge's own merges (`filters=True`: the same filters) write there, never a worker of a task with a worktree. Hooks and
    fsmonitor are off."""
    p = subprocess.run(["git", *(gitsafe.OFF if gitsafe.on() else ()), *_status_args(untracked)], cwd=str(path), capture_output=True, text=True, timeout=300)
    if p.returncode != 0:
        raise GitError(f"git status: {(p.stderr or p.stdout).strip()[-800:]}")
    return _lines(p)


def untracked_backups(path):
    """Every untracked file under `path` named like a beacon backup (`*.beacon-bak*`), ignored ones included:
    `git status` does not show ignored files, but `git worktree remove` deletes them. -> relative paths."""
    out = set()
    for extra in ([], ["--ignored"]):
        p = git(["ls-files", "-z", "--others", "--exclude-standard", *extra], path, check=False)
        if p.returncode == 0:
            out.update(f for f in p.stdout.split("\0") if ".beacon-bak" in os.path.basename(f))
    return sorted(out)


def untracked_droppings(path, patterns):
    """The `patterns` (root-relative; "dir/" = a directory, else a file) present in `path` as untracked, not ignored
    paths: a file that git does not track, a directory that holds untracked files and no tracked one. A tracked
    file of the same name, or a directory with any tracked file, is not one. -> sorted patterns as given."""
    p = git(["ls-files", "-z", "--others", "--exclude-standard"], path, check=False)
    if p.returncode != 0:
        return []
    others = [f for f in p.stdout.split("\0") if f]
    out = []
    for pat in patterns or ():
        name = pat.strip().lstrip("/")
        if not name or name.startswith("..") or os.path.isabs(name):
            continue
        if name.endswith("/"):
            if name[:-1] in others:          # an untracked symlink (or file) of that name: one entry
                out.append(name[:-1])
            elif any(f.startswith(name) for f in others) and not git(["ls-files", "--", name], path).stdout.strip():
                out.append(name)
        elif name in others:
            out.append(name)
    return sorted(set(out))


def changed_paths(path):
    """Every path `git status` reports changed under `path` (tracked changes, deletions, untracked files one by one;
    ignored ones are never staged and not listed); a rename lists both sides. -> sorted relative paths."""
    fields = git(["status", "--porcelain", "-z", "--untracked-files=all"], path).stdout.split("\0")
    out, i = set(), 0
    while i < len(fields):
        f = fields[i]
        i += 1
        if len(f) < 4:
            continue
        out.add(f[3:])
        if "R" in f[:2] or "C" in f[:2]:     # -z: the rename's source follows as its own field
            if i < len(fields) and fields[i]:
                out.add(fields[i])
            i += 1
    return sorted(out)


def current_branch(path):
    p = git(["symbolic-ref", "--short", "-q", "HEAD"], path, check=False)
    return p.stdout.strip() if p.returncode == 0 else ""


def head(path):
    return git(["rev-parse", "HEAD"], path).stdout.strip()


def tracked(path, name):
    return bool(git(["ls-files", "--", name], path).stdout.strip())


def has_branch(repo, branch):
    return git(["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], repo, check=False).returncode == 0


def create(repo, wt_path, branch, links, base=None, made=None):
    """`git worktree add -b branch wt_path <base or HEAD>`, then symlink the untracked `links` that exist in the
    main checkout (secrets, virtualenvs). -> (base_branch, base_commit, linked names); with `base` (a commit,
    `task new --base`) base_commit is that commit. `made`: a list that gets the branch and the worktree's
    path, each when this call made it, also when git fails after that (a `post-checkout` hook), so an undo (`drop`) takes back
    those and never an older one: the path was free before (nothing there, no worktree registered) and has a worktree now."""
    base_branch, base_commit = current_branch(repo), head(repo)
    if base:
        base_commit = git(["rev-parse", "--verify", "-q", f"{base}^{{commit}}"], repo).stdout.strip()
    Path(wt_path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    older = made is None or has_branch(repo, branch)
    free = made is not None and not os.path.lexists(wt_path) and not _registered(repo, wt_path)
    try:
        git(["worktree", "add", "-b", branch, str(wt_path), base_commit if base else "HEAD"], repo)
    finally:
        if not older and has_branch(repo, branch):
            made.append(branch)
        if free and _registered(repo, wt_path):
            made.append(str(wt_path))
    return base_branch, base_commit, link(repo, wt_path, links)


def link(repo, wt_path, names):
    """Symlink each untracked `names` entry of the main checkout into the worktree (skips what is missing,
    tracked, or already there). -> the names linked now."""
    linked = []
    for name in names:
        src, dst = os.path.join(repo, name), os.path.join(wt_path, name)
        if os.path.lexists(src) and not os.path.lexists(dst) and not tracked(repo, name):
            os.symlink(src, dst)
            linked.append(name)
    return linked


def would_link(repo, commit, names):
    """The `names` (normalized) that `link` would symlink into a worktree still to be made at `commit`: there in the
    checkout, untracked, not in the commit, their folder in it (a symlink needs its parent)."""
    def held(name):
        return git(["cat-file", "-e", f"{commit}:{name}"], repo, check=False).returncode == 0
    out = []
    for name in map(os.path.normpath, names):
        up = os.path.dirname(name)
        if (not os.path.isabs(name) and os.path.lexists(os.path.join(repo, name)) and not held(name)
                and not tracked(repo, name) and (not up or held(up))):
            out.append(name)
    return out


def made_links(wt_path, linked):
    """The `linked` names (ccbridge's own links) that are still links in `wt_path`: not a task's change. A file or folder
    put in a link's place is. -> normalized, the spelling git gives (`./.venv` may be configured)."""
    return [x for x in map(os.path.normpath, linked or ()) if os.path.islink(os.path.join(wt_path, x))]


def unlink_links(wt_path, linked):
    for name in linked or []:
        p = os.path.join(wt_path, name)
        if os.path.islink(p):
            os.unlink(p)


def merge_heads(path):
    """The commits a merge in progress in `path` brings in; [] without one."""
    p = os.path.join(path, git(["rev-parse", "--git-path", "MERGE_HEAD"], path).stdout.rstrip("\n"))
    if not os.path.isfile(p):
        return []
    with open(p, encoding="ascii") as fh:
        return fh.read().split()


def commit_all(path, message, identity=None, exclude=(), main=""):
    """Stage everything (respecting .gitignore) but `exclude` (paths relative to `path`, left unstaged) and
    commit. A merge in progress is committed also when it changes no file: its second parent is the point. `main`: whose
    `.gitattributes` say which files go through a filter (`gitsafe.changed_raw`). -> sha, or None when nothing changed."""
    guarded = gitsafe.on()
    if guarded:
        try:
            gitsafe.check(path)
        except gitsafe.Unsafe as e:
            raise GitError(f"refused: {e}") from e
    git(["add", "-A"], path)
    for x in exclude or ():
        git(["reset", "-q", "--", x], path, check=False)
    raw = gitsafe.changed_raw(path, main or "HEAD", ["HEAD", *merge_heads(path)]) if guarded and has_commits(path) else {}
    if raw:                                     # unstaged: else a later `add` with the filter on takes the raw entry for right
        git(["--literal-pathspecs", "reset", "-q", "--", *raw], path, check=False)
        raise GitError(f"refused: {', '.join(f'{n} (filter {f})' for n, f in list(raw.items())[:5])}: changed, or not to be told from a "
                       "changed file, and this git filter does not run on a worker's files, so the commit would hold them raw. Way out: add "
                       "the filter to `trusted_filters` (`ccbridge config`) if its program does not come from the repository")
    if git(["diff", "--cached", "--quiet"], path, check=False).returncode == 0 and not merge_heads(path):
        return None
    p = _run(["commit", "-q", "-F", "-"], path, identity, input=message)
    if p.returncode != 0:
        raise GitError(f"git commit: {(p.stderr or p.stdout).strip()[-800:]}")
    return head(path)


def _identity_args(identity):
    out = []
    if (identity or {}).get("name"):
        out += ["-c", f"user.name={identity['name']}"]
    if (identity or {}).get("email"):
        out += ["-c", f"user.email={identity['email']}"]
    return out


def author_env(author):
    """The environment of a git that commits as `author` {"name", "email"}, its committer as ever; None (inherited) without one.
    Not an argument: those are shown by `ps` and in git's errors."""
    return dict(os.environ, GIT_AUTHOR_NAME=author["name"], GIT_AUTHOR_EMAIL=author["email"]) if author else None


def can_merge(repo, base_branch):
    """The checkout is on `base_branch` with no tracked changes. -> (ok, why not)."""
    cur = current_branch(repo)
    if cur != base_branch:
        return False, f"the checkout is on {cur or 'a detached HEAD'}, not {base_branch}"
    dirty = checkout_status(repo, untracked=False)
    if dirty:
        return False, f"the checkout has {len(dirty)} uncommitted change(s): " + "; ".join(dirty[:5])
    return True, ""


def merge_into(repo, branch, base_branch, message, identity=None, pre=()):
    """Merge `branch` into the main checkout, which must be on `base_branch` with no tracked changes.
    Fast-forward when possible, else a merge commit; a conflict is aborted; `pre`: `approvals.merge_args`. -> (ok, detail)."""
    ok, why = can_merge(repo, base_branch)
    if not ok:
        return False, why
    if git(["merge", "--ff-only", "-q", branch], repo, check=False, filters=True).returncode == 0:
        return True, f"fast-forwarded {base_branch} to {branch}"
    p = git(["merge", "--no-ff", "-q", "-m", message, branch], repo, check=False, identity=identity, pre=pre, filters=True)
    if p.returncode != 0:
        git(["merge", "--abort"], repo, check=False, filters=True)
        return False, "merge conflict, aborted: " + (p.stdout + p.stderr).strip()[-800:]
    return True, f"merged {branch} into {base_branch} (merge commit)"


def remove(repo, wt_path, branch):
    out = []
    if os.path.exists(wt_path):
        git(["worktree", "remove", "--force", str(wt_path)], repo)
        out.append(f"removed worktree {wt_path}")
    if git(["branch", "-d", branch], repo, check=False).returncode == 0:
        out.append(f"deleted branch {branch}")
    return out


def drop(repo, wt_path, branch, made):
    """Take back what a `create` reported in `made`: the worktree at `wt_path`, the branch. Anything else there (an older worktree, also one
    on a branch of this name whose ref is gone; a folder: git made the branch, then found the path taken) stays.
    Never raises for git's refusal: it runs while the real error is on its way."""
    if str(wt_path) in made:
        git(["worktree", "remove", "--force", str(wt_path)], repo, check=False)
    # -d refuses a base that is not merged; -D one an older worktree is on: its ref was gone before, so it goes again
    if branch in made and git(["branch", "-D", branch], repo, check=False).returncode != 0:
        git(["update-ref", "-d", f"refs/heads/{branch}"], repo, check=False)


def _registered(repo, wt_path):
    """Whether `repo` has a worktree at `wt_path`, also one whose folder is gone."""
    want = os.path.realpath(wt_path)
    return any(line.startswith("worktree ") and os.path.realpath(line[9:]) == want
               for line in git(["worktree", "list", "--porcelain"], repo, check=False).stdout.splitlines())


def own_commits(repo, branch, base):
    """Commits on `branch` not reachable from `base` (the commit the worktree started from). -> int, or None
    when it cannot be told (then the caller keeps the branch)."""
    if not base:
        return None
    p = git(["rev-list", "--count", f"{base}..{branch}"], repo, check=False)
    try:
        return int(p.stdout.strip()) if p.returncode == 0 else None
    except ValueError:
        return None


def own_head(repo, branch, base):
    """The newest commit of `branch` when it has commits of its own (`own_commits`), else None."""
    return git(["rev-parse", "--verify", f"refs/heads/{branch}"], repo).stdout.strip() if own_commits(repo, branch, base) else None


def remove_clean(repo, wt_path, branch):
    """Remove a worktree that holds nothing uncommitted and delete its branch. `git worktree remove` without
    --force re-checks that it is clean (refuses on any tracked or untracked change), so work that appeared
    since the caller looked is never lost. -> output lines, or None when git refused (both kept)."""
    if git(["worktree", "remove", str(wt_path)], repo, check=False).returncode != 0:
        return None
    out = [f"removed worktree {wt_path}"]
    # The caller checked the branch has no commits of its own: its tip is already in the base commit.
    if git(["branch", "-D", branch], repo, check=False).returncode == 0:
        out.append(f"deleted branch {branch}")
    else:
        out.append(f"branch {branch} kept (git refused to delete it)")
    return out
