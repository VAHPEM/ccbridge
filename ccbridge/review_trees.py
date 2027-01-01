# -*- coding: utf-8 -*-
"""The worktree and branch of a finished review go away. `closed` (the end of `task finish`, the merge queue, `task abandon`) takes those of the
task that ended; `ccbridge cleanup --worktrees` lists what is left from before (`listing`), with `--apply` it takes them (`take`).
When: the review AND the task it reviewed are final. Until then the task runs, waits or is parked, and a `--since-review` round or a second
`review apply` may still come. What a reader needs later is in the task's dossier, `reviews/<review>/` (`keep`).
`stays` says why one stays; no answer (git, the processes) is a reason too. Only `<worktrees_dir>/<review id>`, the path in the review's own
record, is ever taken, and no link is followed. Steps of `take`: the record says `tree_going`, the folder is renamed to `.going-<review id>` beside
it, git forgets it, the branch goes, the renamed folder is deleted. A run that was cut off anywhere is finished by the next. No start lock; one
flock per tree (`tree.lock` in the review's dossier), so two runs never take the same one. Standard library only."""
import contextlib
import fcntl
import filecmp
import os
import shutil
import stat
import subprocess

from . import config, harness, jobs, jobstray, proctree, review_snap, tasks, worktree

# ignored by the repository AND named so: made again by a tool. Any other ignored file is a new file and keeps the tree
CACHES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", ".venv", "venv", "node_modules", "target", "build",
          "dist", ".gradle", ".next", ".cache", ".DS_Store"}
SCRATCH = ("tree", "pre")       # in review/: the reviewer's copy of the tree; a name of the dossier's own (`orch_review._copy`)
ERRORS = (worktree.GitError, OSError, subprocess.SubprocessError)


def root(cfg):
    return os.path.realpath(config.expand(cfg["worktrees_dir"]))


def going(cfg, rev):
    return os.path.join(root(cfg), f".going-{rev.id}")


def folder(cfg, rev):
    """The review's worktree as its record names it. ValueError: not a path that may be taken."""
    d, want = rev.data, os.path.join(root(cfg), rev.id)
    wd = d.get("workdir") or ""
    if not d.get("review_of") or not d.get("worktree"):
        raise ValueError("it is no review's worktree")
    if not wd or os.path.join(os.path.realpath(os.path.dirname(wd)), os.path.basename(wd)) != want:
        raise ValueError("its record names a folder that is not ccbridge's worktree of this review")
    if os.path.islink(want):
        raise ValueError("the folder is a link")
    if d.get("branch") != f"ccbridge/{rev.id}":
        raise ValueError("its record names a branch that is not this review's")
    return want


def _open(rev, everyone):
    """Why the review or the task it reviewed is not over, or ""."""
    if (st := rev.status()) not in tasks.FINAL:
        return f"the review is {st}"
    impl = next((t for t in everyone if t.id == rev.data["review_of"]), None)
    if impl is None:
        return f"the task it reviewed ({rev.data['review_of']}) has no record: nowhere to keep its findings"
    if (st := impl.status()) not in tasks.FINAL:
        return f"the task it reviewed ({impl.id}) is {st}"
    return ""


def _within(p, top):
    return p == top or p.startswith(top + os.sep)


def used_by(top):
    """The pid of a process whose folder or (Linux) program or open file is in `top`, 0 when none; OSError when nobody can tell."""
    found = jobstray.cwds()
    if not found:
        raise OSError("cannot see which processes use it")
    for pid, cwd in found.items():
        if _within(cwd, top):
            return pid
        with contextlib.suppress(OSError):
            if _within(os.readlink(f"{proctree.PROC}/{pid}/exe"), top):
                return pid
        with contextlib.suppress(OSError):
            for fd in os.listdir(f"{proctree.PROC}/{pid}/fd"):
                with contextlib.suppress(OSError):
                    if _within(os.readlink(f"{proctree.PROC}/{pid}/fd/{fd}"), top):
                        return pid
    return 0


def _git(args, cwd):
    return worktree.git(args, cwd).stdout


def _names(args, cwd):
    return [n for n in _git(args, cwd).split("\0") if n]


def _tip(wd):
    """The commit the worktree stands on; with its branch gone the last one its own log names."""
    p = worktree.git(["rev-parse", "--verify", "-q", "HEAD^{commit}"], wd, check=False)
    if p.returncode == 0:
        return p.stdout.strip()
    log = os.path.join(wd, _git(["rev-parse", "--git-path", "logs/HEAD"], wd).rstrip("\n"))
    with open(log, encoding="utf-8", errors="replace") as fh:
        return fh.read().splitlines()[-1].split()[1]


def own_commits(repo, branch, tip=""):
    """How many commits of the review's branch and of `tip` are on no other branch."""
    revs = [f"refs/heads/{branch}"] if worktree.has_branch(repo, branch) else []
    revs += [tip] if tip else []
    return int(_git(["rev-list", "--count", *revs, "--not", f"--exclude={branch}", "--branches", "--remotes"], repo)) if revs else 0


def _beacons(wd, tip, name):
    """Is the change of `name` beacon's alone: its own file, its block in the rules file, a backup of what git has?"""
    def committed(f):
        p = worktree.git(["show", f"{tip}:{f}"], wd, check=False)
        return p.stdout.encode("utf-8", "surrogateescape") if p.returncode == 0 else b""
    path = os.path.join(wd, name)
    if ".beacon-bak" in os.path.basename(name) or name == harness.RULES_FILE:
        if os.path.islink(path) or not os.path.isfile(path):
            return False
        with open(path, "rb") as fh:
            now = fh.read()
        return harness._same(harness.BLOCK.sub(b"", now), committed(name.split(".beacon-bak")[0]))
    return harness.left_out(name)


def changed(wd, tip, linked=()):
    """The changed or new files that are not ccbridge's or beacon's; `review/` is `unkept`'s."""
    names = set(_names(["diff", "--name-only", "--no-renames", "-z", tip], wd))
    names |= set(_names(["diff", "--cached", "--name-only", "--no-renames", "-z", tip], wd))
    names |= set(_names(["ls-files", "-z", "--others", "--exclude-standard"], wd))
    for n in _names(["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"], wd):
        if not CACHES & set(n.split("/")) and not n.endswith(".pyc"):
            names.add(n)
    links = set(worktree.made_links(wd, linked))
    return sorted(n for n in names if n.rstrip("/") not in links and not _within(n.rstrip("/"), "review") and not _beacons(wd, tip, n))


def _files(src):
    """Every file and link in review/ but the scratch, relative; no socket, FIFO or device. A `build/` there is the reviewer's, not a cache."""
    for at, dirs, names in os.walk(src):
        links = [d for d in dirs if os.path.islink(os.path.join(at, d))]
        dirs[:] = [d for d in dirs if d not in links and not (at == src and d == "tree")]
        left = review_snap.special(at, names)
        for n in sorted(set(names) - set(left)) + links:
            yield os.path.relpath(os.path.join(at, n), src)


def _equal(a, b):
    if os.path.islink(a) or os.path.islink(b):
        return os.path.islink(a) and os.path.islink(b) and os.readlink(a) == os.readlink(b)
    return os.path.isfile(b) and filecmp.cmp(a, b, shallow=False)


def unkept(wd, dest):
    """-> (files of review/ the dossier lacks, files it has with other content or may not take)."""
    src, lacks, other = os.path.join(wd, "review"), [], []
    if os.path.islink(src) or not os.path.isdir(src):
        return lacks, ["review"] if os.path.lexists(src) else other
    for n in _files(src):
        if n.split(os.sep)[0] in SCRATCH or os.path.lexists(os.path.join(dest, n)):
            if not _equal(os.path.join(src, n), os.path.join(dest, n)):
                other.append(os.path.join("review", n))
        else:
            lacks.append(n)
    return lacks, other


def keep(wd, dest):
    """What the dossier lacks of review/ is copied, never over a file; `findings.json`, the mark of a whole copy, last."""
    for n in sorted(unkept(wd, dest)[0], key=lambda n: (n == "findings.json", n)):
        to = os.path.join(dest, n)
        os.makedirs(os.path.dirname(to), mode=0o700, exist_ok=True)
        shutil.copy2(os.path.join(wd, "review", n), to + ".part", follow_symlinks=False)
        os.replace(to + ".part", to)


def _dossier(rev):
    return str(tasks.Task(config.tasks_dir() / rev.data["review_of"]).p("reviews") / rev.id)


def _some(names):
    return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")


def _locked(repo, wd):
    for part in _git(["worktree", "list", "--porcelain"], repo).split("\n\n"):
        lines = part.splitlines()
        if lines and os.path.realpath(lines[0][9:]) == wd and any(x.split(" ")[0] == "locked" for x in lines):
            return True
    return False


def stays(cfg, rev, everyone):
    """Why the review's worktree stays, or "". Changes nothing."""
    try:
        wd = folder(cfg, rev)
        if why := _open(rev, everyone):
            return why
        d = rev.data
        for t in everyone:
            if t.id != rev.id and os.path.realpath(t.data.get("workdir") or "/") == wd and t.status() not in tasks.FINAL:
                return f"the task {t.id} works in it"
        tip = ""
        if os.path.isdir(wd):
            if pid := used_by(wd):
                return f"the process {pid} uses it"
            if not os.path.isfile(os.path.join(wd, ".git")):
                return "the folder is no git worktree any more"
            if _locked(d["repo"], wd):
                return "git has it locked"
            tip = _tip(wd)
            if names := changed(wd, tip, d.get("linked")) + unkept(wd, _dossier(rev))[1]:
                return f"files that are nowhere else: {_some(names)}"
        elif os.path.lexists(wd):
            return "there is no folder at its path, but something else"
        if n := own_commits(d["repo"], d["branch"], tip):
            return f"{n} commit(s) that are on no other branch"
    except ValueError as e:
        return str(e)
    except ERRORS as e:
        return f"it could not be checked: {' '.join(str(e).split())[:200]}"
    return ""


def left(cfg, rev):
    """Is anything of the review's worktree still there: the folder, the renamed one, the branch?"""
    d = rev.data
    if not d.get("review_of") or not d.get("worktree"):
        return False
    if any(os.path.lexists(p) for p in (d.get("workdir") or going(cfg, rev), going(cfg, rev))):
        return True
    return not d.get("tree_gone") and os.path.isdir(d.get("repo") or "") and worktree.has_branch(d["repo"], d.get("branch") or "-")


@contextlib.contextmanager
def _alone(rev):
    """-> False when another run has this tree now."""
    os.makedirs(rev.dir, exist_ok=True)
    fd = os.open(str(rev.p("tree.lock")), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def _delete(path):
    def again(fn, p, _err):             # a folder without the write bit (a module cache)
        up = os.path.dirname(p)
        if _within(up, path) and not os.path.islink(up):
            os.chmod(up, stat.S_IRWXU)
        if not os.path.islink(p) and os.path.isdir(p):
            os.chmod(p, stat.S_IRWXU)
            shutil.rmtree(p)
        else:
            os.unlink(p)
    if os.path.islink(path):
        raise OSError(f"{path} is a link")
    if os.path.isdir(path):
        shutil.rmtree(path, onerror=again)


def take(cfg, rev, everyone):
    """The review's worktree and branch go. -> (gone?, one sentence)."""
    try:
        with _alone(rev) as mine:
            if not mine:
                return False, "another run removes it now"
            if not left(cfg, rev):
                return True, "it is gone already"
            if why := stays(cfg, rev, everyone):
                return False, why
            d, wd, aside = rev.data, folder(cfg, rev), going(cfg, rev)
            if os.path.isdir(wd):
                keep(wd, _dossier(rev))
                if names := sum(unkept(wd, _dossier(rev)), []):
                    return False, f"files that are nowhere else: {_some(names)}"
                _delete(aside)          # what a run that was cut off left; its folder had passed the same checks
                rev.update(tree_going=aside)
                os.rename(wd, aside)
            if worktree._registered(d["repo"], wd):
                _git(["worktree", "remove", "--force", wd], d["repo"])        # the folder is not there: git's own entry alone
            if worktree.has_branch(d["repo"], d["branch"]):
                _git(["branch", "-D", d["branch"]], d["repo"])
            if rev.data.get("tree_going") == aside:
                _delete(aside)
            rev.update(tree_going=None, tree_waits=None, tree_gone=jobs.now_iso())
            return True, "worktree and branch removed, its review folder is in the dossier"
    except (ValueError, *ERRORS) as e:
        return False, f"not removed: {' '.join(str(e).split())[:200]}"


def closed(cfg, t):
    """The end of a task: the worktrees of its reviews (its own, when it is one), and any an earlier end had to leave to a process or was cut off
    at. -> output lines; never raises: the task is over whatever happens here."""
    out = []
    try:
        everyone = tasks.all_tasks()
        for rev in everyone:
            d = rev.data
            if not d.get("review_of") or t.id not in (rev.id, d["review_of"]) and not (d.get("tree_going") or d.get("tree_waits")):
                continue
            if _open(rev, everyone) or not left(cfg, rev):
                continue
            gone, said = take(cfg, rev, everyone)
            if not gone and not d.get("tree_waits"):
                rev.update(tree_waits=True)
            if gone or not d.get("tree_waits"):
                out.append(f"review {rev.id}: {said}" if gone else f"review {rev.id}: its worktree stays: {said}")
    except Exception as e:  # noqa: BLE001 - see above
        out.append(f"review worktrees not looked at: {type(e).__name__}: {' '.join(str(e).split())[:200]}")
    return out


def size(path):
    """Bytes on disk below `path`; no link is followed."""
    n = 0
    for at, dirs, names in os.walk(path):
        for x in dirs + names:
            with contextlib.suppress(OSError):
                n += os.lstat(os.path.join(at, x)).st_blocks * 512
    return n


def listing(cfg, apply=False):
    """`ccbridge cleanup --worktrees`: a line per review worktree that is still there, then the sum. A generator: hundreds take minutes."""
    everyone, go, stay, total = tasks.all_tasks(), 0, 0, 0
    for rev in everyone:
        if not left(cfg, rev):
            continue
        n = max(size(p) for p in (rev.data.get("workdir") or "", going(cfg, rev)))
        if apply:
            gone, why = take(cfg, rev, everyone)
        else:
            why = stays(cfg, rev, everyone)
            gone = not why
        go, stay, total = go + gone, stay + (not gone), total + (n if gone else 0)
        word = "stays" if not gone else "removed" if apply else "would go"
        yield f"{word}: {rev.id} ({n / 1e6:.1f} MB)" + ("" if gone else f": {why}")
    yield (f"{go} worktree(s) of finished reviews {'removed' if apply else 'can go'} ({total / 1e9:.2f} GB), {stay} stay"
           + ("" if apply or not go else "; `ccbridge cleanup --worktrees --apply` removes them"))
