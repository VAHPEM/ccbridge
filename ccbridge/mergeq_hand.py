# -*- coding: utf-8 -*-
"""A person's half of a merge when the core has an account of its own (docs/design/STORE.md 3.2, "Repositories"; the core's half: `mergeq_bare`).

`hand` runs in `merge enqueue`, after every check of a finish: it makes the finish commit under the person's git name in their own home, and lays the
task's branch as a bundle into /srv/factory-in/ACCOUNT/, where that person writes and the core reads. `settle` runs in the person's own program: a task
that the core merged (`queue_merged` in its record) is closed here, where its worktree lies, and the clone's main is brought up to date.

The core's copies belong to another account. git reads such a repository only when it is told to, and only a settings file reaches the process at the
other end: `_asking` gives it one of our own for that one call."""
import contextlib
import os
import pwd
import sys
import threading
from pathlib import Path

from . import config, corehome, gitsafe, jobs, mergeq_bare, orch_base, orch_ident, repoid, store, tasks, worktree

COPIES = "/srv/factory/repos"
EVERY = 3.0                         # s between two looks at what was merged
_said = {}


def account():
    return pwd.getpwuid(os.getuid()).pw_name


def folder():
    return Path(mergeq_bare.IN) / account()


def copy_of(repo):
    """(the core's bare copy, its branch) for the clone `repo`; OrchestratorError: the core has none."""
    r = jobs.read_json(Path(COPIES) / "index.json", {}).get(repoid.key(repo))
    if not r or not factory_name(r.get("dir")):
        raise orch_base.OrchestratorError(f"refused: the core has no copy of {repoid.name(repo)}, so its queue cannot merge it: `ccbridge factory repo {repo}` "
                                          "hands one over; nothing was changed")
    return Path(COPIES) / r["dir"], r["branch"]


def has_copy(rid):
    return rid in jobs.read_json(Path(COPIES) / "index.json", {})


def factory_name(name):
    from . import factory_core
    return isinstance(name, str) and bool(factory_core.REPO.match(name))


@contextlib.contextmanager
def _asking():
    """The environment for a git that reads a copy of the core's."""
    p = config.home() / "run" / f"core-copies-{os.getpid()}-{threading.get_ident()}.gitconfig"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"[safe]\n\tdirectory = {COPIES}/*\n", encoding="utf-8")
    try:
        yield {**os.environ, "GIT_CONFIG_GLOBAL": str(p), "GIT_TERMINAL_PROMPT": "0"}
    finally:
        with contextlib.suppress(FileNotFoundError):
            p.unlink()


def fetch(repo):
    """The core's branch in the clone, as `refs/factory/main`. -> its commit"""
    copy, branch = copy_of(repo)
    with _asking() as env:
        p = gitsafe.run(["fetch", "-q", "--no-tags", "--no-write-fetch-head", str(copy), f"+refs/heads/{branch}:refs/factory/main"], repo, (), text=True, env=env)
    if p.returncode:
        raise worktree.GitError(f"the core's copy {copy} cannot be read: {(p.stderr or p.stdout).strip()[-300:]}")
    return worktree.git(["rev-parse", "refs/factory/main"], repo).stdout.strip()


def bundle(repo, head, dest, ref, base=None):
    """The commit `head` with what `base` lacks, as the file `dest` that the core's group may read: whole or not at all. `ref`: its name in there."""
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}")
    try:
        worktree.git(["update-ref", ref, head], repo)
        worktree.git(["bundle", "create", "-q", str(tmp), ref, *([f"^{base}"] if base else [])], repo)
        os.chmod(tmp, 0o640)
        os.replace(tmp, dest)
    finally:
        worktree.git(["update-ref", "-d", ref], repo, check=False)
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()


def hand(t, cfg, message=None, trailers=None):
    """Prepare `t` as the queue's runner does it with one account, and hand its branch over. -> what its entry says more."""
    from . import commit_author, orchestrator
    d = t.data
    if commit_author.of(t) is None:
        raise orch_base.OrchestratorError(f"refused: nobody's git name and address are on record for {t.id}, so its merge would have no author: {mergeq_bare.NAME}")
    base = fetch(d["repo"])
    lines, res = orchestrator.finish_prepare(t, cfg, commit=True, message=message, trailers=trailers, queued=True)
    head = worktree.git(["rev-parse", "--verify", f"refs/heads/{d['branch']}^{{commit}}"], d["repo"]).stdout.strip()
    commit = res["commit"] or d.get("queue_commit")
    t.update(queue_commit=commit, queue_merged=None)
    if worktree.git(["merge-base", "--is-ancestor", head, base], d["repo"], check=False).returncode == 0:
        raise orch_base.OrchestratorError(f"refused: the branch of {t.id} holds nothing that main has not: nothing to merge")
    bundle(d["repo"], head, folder() / f"{t.id}.bundle", mergeq_bare.HAND + t.id, base)
    t.note("merge queue: prepared and handed over: " + " | ".join(lines))
    return {"head": head, "commit": commit, "msg": orchestrator.merge_message(t, res["trailers"])}


def follow(repo, branch):
    """The clone's own `branch` on the core's, when nothing of ours is in the way; what stays as it is says why. -> a line or """""
    head = fetch(repo)
    if worktree.current_branch(repo) == branch:
        p = worktree.git(["merge", "--ff-only", "-q", head], repo, check=False)
        return "" if p.returncode == 0 else f"{repo}: {branch} was not brought up to date: {' '.join(p.stderr.split())[-200:]}"
    p = worktree.git(["fetch", "-q", ".", f"refs/factory/main:refs/heads/{branch}"], repo, check=False)
    return "" if p.returncode == 0 else f"{repo}: {branch} was not brought up to date: {' '.join(p.stderr.split())[-200:]}"


def close(t, cfg):
    """`t` was merged by the core: its worktree goes and it is done. The worktree stays when it changed since it was handed over."""
    from . import mergeq_clones, orchestrator
    d, m = t.data, t.data["queue_merged"]
    lines = ["merge queue: " + str(m.get("line"))]
    if note := follow(d["repo"], d["base_branch"]):
        lines.append(note)
    late = ["changes made after it was queued"] if os.path.isdir(d.get("workdir") or "") and mergeq_clones.changed(d) else []
    orchestrator.finish_close(t, cfg, lines, {"commit": m.get("commit"), "merged": True, "late": lambda _d: late}, queued=True)
    with contextlib.suppress(FileNotFoundError):
        (folder() / f"{t.id}.bundle").unlink()


def settle():
    """Close what the core merged of ours. -> how many"""
    n, me = 0, orch_ident.person()
    for t in tasks.all_tasks():
        d = t.data
        if not d.get("queue_merged") or d.get("status") in tasks.FINAL or orch_ident.person_of(d.get("owner") or "") != me:
            continue
        try:
            close(t, config.load())
            n += 1
        except store.Down:
            raise
        except (Exception, SystemExit) as e:  # noqa: BLE001 - this task only; it is tried again
            if _said.get(t.id) != str(e):
                _said[t.id] = str(e)
                print(f"merged, but not closed yet: {t.id}: {e}"[:400], file=sys.stderr, flush=True)
    return n


def _round(done):
    away = False
    while not done.wait(EVERY):
        if not corehome.is_person():
            continue
        try:
            settle()
            away = False
        except (Exception, SystemExit) as e:  # noqa: BLE001 - the thread goes on
            if not away:
                print(f"merged tasks: {type(e).__name__}: {' '.join(str(e).split())[:300]}", file=sys.stderr, flush=True)
            away = True


def start(done):
    """The thread of `person_runner`; it ends when `done` is set."""
    threading.Thread(target=_round, args=(done,), name="merged", daemon=True).start()
