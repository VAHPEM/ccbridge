#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""The check before the merge queue: does this work merge into main, and do the guard tests pass on the merge result?

    python3 tests/premerge.py                        the working state of the tree you are in, onto its base branch
    python3 tests/premerge.py --commit C --onto B    the same for two commits

The working state is what `task finish` would commit: uncommitted and new files count, beacon's wiring does not, a merge
of main that is staged is understood. The merge is made by `git merge-tree`; its result goes into a temporary folder and
the guard tests run there, at the same time (`tests/run_parallel.py`): the merge queue's own short list, config
`merge_shortlist`, by `mergeq_patch.shortlist` (its default as the merge result has it). Your files, index, branches and
HEAD stay as they are, also after Ctrl-C.
The whole suite is not run: the queue does that.

Exit 0: merges, and the guards pass. 1: a conflict, a conflict marker left in a file, or a red guard (named). 2: it
could not judge (no base branch, a git without `merge-tree --write-tree`, no guard ran, a full disk); that is never green."""
import argparse
import collections
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE, os.path.join(HERE, "tools")]

import filemap_split  # noqa: E402
import run_parallel  # noqa: E402
from ccbridge import config, mergeq, mergeq_guards, mergeq_patch, mergetry, siblings, tasks, worktree  # noqa: E402

SUMMARY = re.compile(r"^(\d+) passed.* wall \(\d+ units\)$", re.M)
FULL = ("No space left on device", "Disk quota exceeded")
MARK = "CCBRIDGE_PREMERGE"          # the run's folder, in the environment of all it starts (`run_parallel.sweep`)
MARKER = r"^(<{7}|>{7}) "           # a line of an unresolved conflict
UNIT_LIMIT = 300                    # seconds for one unit of guards
SHOWN = 60                          # lines of the failures that are printed


class Stop(Exception):
    """The run ends here: exit code, text."""


class Interrupted(BaseException):
    """A signal. Not an Exception: nothing on the way may take it for a failure of its own."""


def on_signal(signum, frame):
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, signal.SIG_IGN)        # the clean-up is not interrupted
    raise Interrupted(signum)


def git(args, cwd, env=None, data=None):
    p = subprocess.run(["git", *args], cwd=cwd, env=env, input=data, capture_output=True, timeout=300)
    if p.returncode != 0:
        raise mergetry.Unable(f"git {' '.join(args[:2])}: {p.stderr.decode(errors='replace').strip()[-300:]}")
    return os.fsdecode(p.stdout).strip()


def settings():
    try:
        return config.load()
    except (Exception, SystemExit) as e:  # noqa: BLE001 - an unreadable config file: the default list still guards
        print(f"premerge: config not readable, defaults used ({' '.join(str(e).split())[:200]})", file=sys.stderr)
        return dict(config.DEFAULTS)


def dossier(root):
    """The document of the task whose worktree `root` is; {} when this is none or it cannot be read."""
    try:
        d = tasks.Task(config.tasks_dir() / os.path.basename(root)).data
        return d if isinstance(d, dict) and os.path.realpath(d.get("workdir") or "") == root else {}
    except (Exception, SystemExit):  # noqa: BLE001 - no such task, no config, a store that is away or not for us
        return {}


def commit_id(root, name):
    for ref in (f"refs/heads/{name}", name):
        p = subprocess.run(["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], cwd=root, capture_output=True)
        if p.returncode == 0:
            return p.stdout.decode().strip()
    raise Stop(2, f"cannot judge: no branch or commit {name} here")


def scratch_objects(root, tmp):
    """What git writes from here on (throwaway commits, the merge result) goes into `tmp`, not into the repository."""
    real = os.path.realpath(os.path.join(root, git(["rev-parse", "--git-path", "objects"], root)))
    own = os.path.join(tmp, "objects")
    os.mkdir(own)
    old = os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES")
    os.environ.update(GIT_OBJECT_DIRECTORY=own, GIT_ALTERNATE_OBJECT_DIRECTORIES=os.pathsep.join(filter(None, (real, old))))
    return [own, real]


def open_conflicts(root):
    """Files of a merge in progress that still hold conflict markers: finish would commit them as they are."""
    p = subprocess.run(["git", "ls-files", "-u", "-z"], cwd=root, capture_output=True, timeout=300)
    out = []
    for f in dict.fromkeys(os.fsdecode(x.split(b"\t", 1)[1]) for x in p.stdout.split(b"\0") if b"\t" in x):
        try:
            with open(os.path.join(root, f), "rb") as fh:
                if re.search(MARKER.encode(), fh.read(), re.M):
                    out.append(f)
        except OSError:
            pass
    return out


def markers(spec, root):
    """The conflict marker lines of a file in a tree (`TREE:path`), counted."""
    p = subprocess.run(["git", "cat-file", "blob", spec], cwd=root, capture_output=True, timeout=300)
    if p.returncode != 0:
        raise mergetry.Unable(f"git cat-file: {p.stderr.decode(errors='replace').strip()[-300:]}")
    return collections.Counter(ln for ln in p.stdout.split(b"\n") if re.match(MARKER.encode(), ln))


def added_markers(base, tree, root):
    """Files of the merge result with a conflict marker line that `base` does not have there: staged as if resolved."""
    names = git(["diff", "--name-status", "-z", "-M", "--diff-filter=AMR", "--no-ext-diff", "--no-textconv", "--text",
                 "--ignore-submodules=all", f"-G{MARKER}", base, tree], root).split("\0")
    out = []
    while len(names) > 1:
        kind, old = names.pop(0), names.pop(0)
        new = names.pop(0) if kind.startswith("R") else old
        if markers(f"{tree}:{new}", root) - (collections.Counter() if kind == "A" else markers(f"{base}:{old}", root)):
            out.append(new)
    return out


def table_rows(root, rev):
    """The rows of the old file map table (docs/ARCHITECTURE.md) at `rev`; [] without one, or one that cannot be read."""
    p = subprocess.run(["git", "show", f"{rev}:{filemap_split.ARCH}"], cwd=root, capture_output=True, timeout=300)
    try:
        return filemap_split.rows(p.stdout.decode(errors="replace")) if p.returncode == 0 else []
    except filemap_split.Stop:
        return []


def old_file_map(root, commit, base, name):
    """What to do when this work still writes into the file map's old table, which `base` moved to docs/map/."""
    mine = table_rows(root, commit)
    if not mine or table_rows(root, base) or not git(["ls-tree", base, filemap_split.MAPDIR], root):
        return
    if mine == table_rows(root, git(["merge-base", commit, base], root)):
        return                              # the table as this work found it: the merge takes `base`'s side
    raise Stop(1, f"the file map moved to {filemap_split.MAPDIR}/<area>.md on {name}, and this work still writes into the old "
                  f"table of {filemap_split.ARCH}. Move it: `git merge --no-commit --no-ff {name}` (in the box: the "
                  f"orchestrator does it, `ccbridge task join-main`), then `python3 tests/tools/filemap_split.py --carry "
                  f"{name}`, resolve what else conflicts, stage the files, then run this again")


def own_list(cfg, tree):
    """`cfg` with the guard list of the merge result: main may have got a guard since this tree began. A list that the
    config file sets wins; a result without `mergeq_guards.py` is judged by this tree's list."""
    try:
        if "merge_shortlist" in config._file():
            return cfg
    except SystemExit:                  # not readable: `settings` said so
        pass
    if not os.path.isfile(os.path.join(tree, "ccbridge", "mergeq_guards.py")):
        return cfg
    code = ("import json, sys; sys.path.insert(0, sys.argv[1]); from ccbridge import mergeq_guards; "
            "print(json.dumps(mergeq_guards.GUARDS))")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    p = subprocess.run([sys.executable, "-c", code, tree], cwd=tree, env=dict(env, PYTHONDONTWRITEBYTECODE="1"),
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    try:
        return dict(cfg, merge_shortlist=json.loads(p.stdout))
    except ValueError:
        why = p.stderr.decode(errors="replace").strip()[-300:]
        raise Stop(2, f"cannot judge: the merge result's ccbridge/mergeq_guards.py gives no list of guards: {why}")


def lay_out(tree, tmp, objects):
    """The merge result as a checkout of its own (its own small repository: tests ask git for the tracked files)."""
    dst = os.path.join(tmp, "tree")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    os.mkdir(dst)
    git(["init", "-q", dst], tmp, env)
    with open(os.path.join(dst, ".git", "objects", "info", "alternates"), "w", encoding="utf-8") as fh:
        fh.write("".join(o + "\n" for o in objects))
    git(["read-tree", tree], dst, env)
    git(["checkout-index", "-a", "-f"], dst, env)
    head = git(["commit-tree", tree, "-m", "merge result"], dst, dict(env, **mergetry.WHO))
    git(["update-ref", "HEAD", head], dst, env)
    git(["update-index", "-q", "--refresh"], dst, env)
    return dst


def job_count():
    try:
        n = int(os.environ.get("CCBRIDGE_SUITE_JOBS") or 0)
    except ValueError:
        n = 0
    return n if n > 0 else max(1, min(16, (os.cpu_count() or 2) // 2))       # as tests/run_suite.sh


def run_guards(ids, tree, root, tmp, procs, suite_cmd, jobs=0, tag=""):
    """The guard tests of the tree and of the plugin checkouts, side by side in shared slots. -> their outputs."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({MARK: tmp, "PYTHONDONTWRITEBYTECODE": "1"})
    near = {}
    for name, (var, _) in mergeq_guards.PLUGINS.items():     # the tree in the temporary folder has no checkout beside it
        near[name] = mergeq_guards.checkout(name, tree, suite_cmd, plugin_env(root))
        if near[name]:
            env[var] = near[name]
    parts = [(tree, [i for i in ids if not os.path.isabs(i)], [])]
    for d in filter(None, near.values()):
        parts.append((d, [i[len(d) + 1:] for i in ids if i.startswith(d + os.sep)], ["--absolute"]))
    pool, start = os.path.join(tmp, f"pool{tag}"), len(procs)
    os.mkdir(pool)
    outs = []
    for n, (cwd, mine, more) in enumerate(parts):
        if not mine:
            continue
        outs.append(os.path.join(tmp, f"out{n}{tag}"))
        with open(outs[-1], "wb") as fh:
            procs.append(subprocess.Popen(
                [sys.executable, os.path.join(HERE, "run_parallel.py"), "-j", str(jobs or job_count()), "--pool", pool, "--root", cwd,
                 "--times", os.path.join(tmp, f"times{n}{tag}"), "--unit-timeout", str(UNIT_LIMIT), *more, *mine],
                cwd=cwd, env=dict(env, CCBRIDGE_SRC=tree) if more else env, stdin=subprocess.DEVNULL, stdout=fh,
                stderr=subprocess.STDOUT))
    texts = []
    for p, path in zip(procs[start:], outs):
        p.wait()
        with open(path, encoding="utf-8", errors="replace") as fh:
            texts.append((p.returncode, fh.read()))
    return texts


def plugin_env(root):
    """The environment, with the plugin checkouts beside the main checkout of `root` where no variable names one."""
    env, main = dict(os.environ), siblings.main_checkout(root)
    for name, (var, _) in mergeq_guards.PLUGINS.items():
        beside = os.path.join(os.path.dirname(main), name) if main else ""
        if not env.get(var) and os.path.isdir(beside):
            env[var] = beside
    return env


def end_all(procs, tmp):
    """After a signal: each run_parallel.py ends its run and removes its folder; what is left then is killed."""
    for p in procs:
        if p.poll() is None:
            p.terminate()
    until = time.monotonic() + 20
    for p in procs:
        try:
            p.wait(timeout=max(0.1, until - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
    run_parallel.sweep(tmp)
    for p in procs:
        p.wait()


def verdict(texts, seconds, onto):
    """-> the green line; Stop for red, or when nothing can be said."""
    text = "\n".join(t for _, t in texts)
    tail = "\n".join(text.strip().splitlines()[-15:])
    if any(rc for rc, _ in texts):
        if any(x in text for x in FULL):
            raise Stop(2, f"cannot judge: the disk of the temporary folder is full (TMPDIR names another)\n{tail}")
        red = list(dict.fromkeys(mergeq_patch.FAIL_RE.findall(text)))
        if not red:
            raise Stop(2, f"cannot judge: the guard tests ended without a failing test's name\n{tail}")
        shown = [ln[:300] for ln in text.splitlines() if ln.startswith(("===", "  E  ", "  AssertionError", "E  "))][:SHOWN]
        raise Stop(1, "\n".join([*shown, f"{len(red)} guard test(s) red on the merge result with {onto}:",
                                 *(f"  {i}" for i in red), "fix what they name, then run this again"]))
    counts = [SUMMARY.findall(t) for _, t in texts]
    ran = sum(int(c[-1]) for c in counts if c)
    if not ran or not all(counts):
        raise Stop(2, f"cannot judge: no guard test ran\n{tail}")
    return f"green: merges, {ran} guard tests passed in {seconds:.0f} s on the merge result with {onto}"


def check(a, tmp, procs):
    t0 = time.monotonic()
    p = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True)
    if p.returncode != 0:
        raise Stop(2, "cannot judge: not in a git checkout")
    root = os.path.realpath(os.fsdecode(p.stdout).rstrip("\n"))
    cfg, d = settings(), {} if a.commit else dossier(root)
    name = a.onto or d.get("base_branch") or "main"
    base = commit_id(root, name)
    onto = f"{name} {base[:10]}" if not base.startswith(name) else base[:10]
    commit = commit_id(root, a.commit) if a.commit else None
    if not commit and (left := open_conflicts(root)):
        raise Stop(1, f"conflict markers of a merge in progress are left in {', '.join(left)}: resolve them, stage the files")
    objects = scratch_objects(root, tmp)
    commit = commit or mergetry.commit_of(root, d, cfg)
    tree, files = mergetry.attempt(root, commit, base)
    old_file_map(root, commit, base, name)
    if files:
        raise Stop(1, f"conflict with {onto} in: {', '.join(files)}\nrun `git merge --no-commit --no-ff {name}`, resolve, "
                      "leave it staged, then run this again (in the box: the orchestrator does it, `ccbridge task join-main`)")
    if left := added_markers(base, tree, root):
        raise Stop(1, f"conflict markers are left in {', '.join(left)}: resolve them, stage the files, then run this again")
    out = lay_out(tree, tmp, objects)
    cmd = mergeq.suite_command(cfg, siblings.main_checkout(root) or root)
    ids = mergeq_patch.shortlist(own_list(cfg, out), out, cmd, plugin_env(root))
    if not ids:
        raise Stop(2, "cannot judge: the merge result has none of the guard tests of `merge_shortlist`")
    texts = run_guards(ids, out, root, tmp, procs, cmd)
    try:
        return verdict(texts, time.monotonic() - t0, onto)
    except Stop as e:           # named red: those tests once more, alone (load can fail a guard that starts a server)
        if e.args[0] != 1 or not all(SUMMARY.search(t) for _, t in texts):
            raise
    red = list(dict.fromkeys(mergeq_patch.FAIL_RE.findall("\n".join(t for _, t in texts))))
    again = run_guards(red, out, root, tmp, procs, cmd, jobs=1, tag="-again")
    verdict(again, 0, onto)     # red again, or no verdict: that is the answer
    passed = sum(int(SUMMARY.findall(t)[-1]) for _, t in texts + again)
    return (f"green: merges, {passed} guard tests passed in {time.monotonic() - t0:.0f} s on the merge result with {onto}; "
            f"{len(red)} red under load passed alone: {', '.join(red)}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="premerge.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--commit", help="judge this commit instead of the working state")
    ap.add_argument("--onto", help="the branch or commit it goes onto (default: the task's base branch, else main)")
    a = ap.parse_args(argv)
    for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX"):        # run from a git hook or alias
        os.environ.pop(var, None)
    tmp, procs, code, text = None, [], 2, ""
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        if s != signal.SIGHUP or signal.getsignal(s) != signal.SIG_IGN:             # `nohup` keeps it ignored
            signal.signal(s, on_signal)
    try:
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="ccbpm-"))
        code, text = 0, check(a, tmp, procs)
    except Stop as e:
        code, text = e.args
    except Interrupted as e:
        end_all(procs, tmp or "\0")
        code, text = 128 + e.args[0], "stopped: no verdict"
    except (mergetry.Unable, worktree.GitError, OSError, subprocess.SubprocessError) as e:
        code, text = 2, f"cannot judge: {' '.join(str(e).split())[:400]}"
    finally:
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, signal.SIG_IGN)        # nor is this clean-up, at a normal end
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    print(f"premerge: {text}", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
