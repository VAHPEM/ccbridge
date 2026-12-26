# -*- coding: utf-8 -*-
"""The setup of `ccbridge test` (testenv.py): which repository a tree belongs to, its `tests/container/env.json` checked key
by key, and what the image is built from (Dockerfile and `inputs`), all read from git's objects of one commit, never from
the disk. The commit is the main branch's, or with --env-from-tree the snapshot's."""
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile

from . import repoid, testenv_files as files

FOLDER = "tests/container"
ENV_JSON, DOCKERFILE = FOLDER + "/env.json", FOLDER + "/Dockerfile"
KEYS = ("command", "default", "inputs", "new", "memory", "cpus", "timeout")
ENV_MAX, INPUT_MAX = 64 * 1024, 512 * 1024 * 1024
USAGE, TIMEOUT, REFUSED = 2, 124, 125


class SetupError(Exception):
    """One line for the caller, and the exit code."""
    def __init__(self, text, code=REFUSED):
        super().__init__(" ".join(str(text).split()))
        self.code = code


def hush(stream):
    """A stream that cannot be written to becomes /dev/null, else Python's own flush at the end would make the exit code 120."""
    try:
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, stream.fileno())
        os.close(null)
    except (OSError, ValueError, AttributeError):           # no real file, or no stream at all
        pass


def tell(text):
    """One text on stderr. It never fails: the exit code counts more than a line that nobody reads any more."""
    try:
        print(text, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        hush(sys.stderr)


def say(text):
    tell("ccbridge test: " + text)


# --- the repository and its setup ---------------------------------------------------------------------------------------
def run_git(where, *args, data=None, env=None):
    p = subprocess.run([*files.GIT, *args], cwd=str(where), env=env or files.git_env(), input=data, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=120)
    if p.returncode:
        raise SetupError(f"git {args[0]}: {p.stderr.decode('utf-8', 'replace').strip()[-300:]}", USAGE)
    return p.stdout


def _within(path, folder):
    """Is `path` the folder or below it? Both are real paths."""
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def locate(path=None):
    """-> (the tree's top folder, its main checkout). A task's worktree must still belong to that task's repository: its
    `.git` is a file the worker can write, and with it what git answers here (core.worktree). So the task is found by the
    folder that was asked for, not by git's answer, and that answer must be the task's worktree."""
    d = os.path.realpath(os.path.expanduser(path or os.getcwd()))
    if not os.path.isdir(d):
        raise SetupError(f"--repo {path}: no such folder", USAGE)
    try:
        top, common = os.fsdecode(run_git(d, "rev-parse", "--show-toplevel", "--git-common-dir")).splitlines()
    except (SetupError, ValueError):
        raise SetupError(f"{d} is not in a git working tree", USAGE) from None
    tree, common = os.path.realpath(top), os.path.realpath(os.path.join(d, common))
    if os.path.basename(common) != ".git":
        raise SetupError(f"{tree} has no main checkout (a bare repository or a submodule)", USAGE)
    from . import tasks
    for t in tasks.all_tasks():
        if not t.data.get("workdir") or not t.data.get("repo"):
            continue
        wd, repo = os.path.realpath(t.data["workdir"]), os.path.realpath(t.data["repo"])
        if wd == repo or not (_within(d, wd) or tree == wd):
            continue
        if repo != os.path.dirname(common):
            raise SetupError(f"refused: {wd} is a worktree of {repo}, but its .git names another repository")
        if tree != wd and _within(wd, tree):
            raise SetupError(f"refused: git takes {tree} for the working tree of {wd} (core.worktree)")
    if not _within(d, tree):
        raise SetupError(f"refused: git takes {tree} for the working tree of {d} (core.worktree)")
    return tree, os.path.dirname(common)


def main_commit(repo):
    """The hash of the main branch, by its full ref name: a tag of that name cannot win."""
    for name in ("main", "master"):
        p = subprocess.run([*files.GIT, "show-ref", "--verify", "--hash", f"refs/heads/{name}"], cwd=repo,
                           env=files.git_env(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
        if p.returncode == 0:
            return p.stdout.decode().strip()
    raise SetupError(f"{repo} has no branch main or master", USAGE)


def objects(repo, commit, paths):
    """{path: (mode, bytes)} of everything at `paths` (files, or folders whole) in the commit, from git's objects."""
    if not paths:
        return {}
    out, total = {}, 0
    rows = run_git(repo, "ls-tree", "-r", "-l", "-z", "--full-tree", commit, "--", *paths).split(b"\0")
    for row in filter(None, rows):
        meta, _, path = row.partition(b"\t")
        mode, kind, oid, size = meta.split()
        path = os.fsdecode(path)
        if kind != b"blob":
            raise SetupError(f"{files.shown(path)} is a submodule: the image cannot be built from it", USAGE)
        total += int(size)
        if total > INPUT_MAX:
            raise SetupError(f"the image's inputs are larger than {INPUT_MAX >> 20} MB", USAGE)
        out[path] = (mode.decode(), oid)
    raw, at = run_git(repo, "cat-file", "--batch", data=b"".join(oid + b"\n" for _, oid in out.values())), 0
    for path, (mode, _) in out.items():
        end = raw.index(b"\n", at)
        size = int(raw[at:end].split()[2])
        out[path] = (mode, raw[end + 1:end + 1 + size])
        at = end + 2 + size
    return out


def _pairs(rows):
    out = dict(rows)
    if len(out) != len(rows):
        raise ValueError("a key is there twice")
    return out


def parse(data, where):
    """env.json -> its values, every key checked: what it cannot say (a mount, a network, a user) is an unknown key."""
    def bad(why):
        return SetupError(f"{ENV_JSON} {where}: {why}", USAGE)

    def strings(key, default):
        v = got.get(key, default)
        if not isinstance(v, list) or not all(isinstance(x, str) and x and "\0" not in x for x in v):
            raise bad(f"{key} must be a list of strings")
        return v
    if data is None:
        raise SetupError(f"no {ENV_JSON} {where} (a regular file of at most {ENV_MAX >> 10} KB)", USAGE)
    try:
        got = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs)
    except (ValueError, RecursionError) as e:
        raise bad(f"not valid JSON ({e})") from None
    if not isinstance(got, dict):
        raise bad("must be an object")
    unknown = sorted(set(got) - set(KEYS))
    if unknown:
        raise bad(f"unknown key {files.shown(unknown[0])!r}; the keys are {', '.join(KEYS)}")
    out = {"command": strings("command", []), "default": strings("default", []), "new": strings("new", []),
           "inputs": [p.rstrip("/") for p in strings("inputs", [])]}
    if not out["command"]:
        raise bad("command is missing")
    for p in out["inputs"]:
        if any(x in ("", ".", "..") for x in p.split("/")):
            raise bad(f"inputs: {files.shown(p)!r} must be a path in the repository, without ..")
    for e in out["new"]:
        if not re.fullmatch(r"\.[A-Za-z0-9_.-]+", e) or files.secret("x" + e) or files.secret(e):
            raise bad(f"new: {files.shown(e)!r} must be an ending like .json, and never a secret's")
    memory, cpus, timeout = got.get("memory", "4g"), got.get("cpus", 4), got.get("timeout", 1800)
    if not isinstance(memory, str) or not re.fullmatch(r"[1-9][0-9]{0,6}[mg]", memory):
        raise bad("memory must be like 1500m or 4g")
    if isinstance(cpus, bool) or not isinstance(cpus, (int, float)) or not 0.1 <= cpus <= 1024:
        raise bad("cpus must be a number from 0.1")
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 86400:
        raise bad("timeout must be whole seconds, 1 to 86400")
    return dict(out, memory=memory, cpus=cpus, timeout=timeout)


class Setup:
    """env.json's values, and the image: its files and the hash of them. `main`: for a tree's setup, main's."""

    def __init__(self, repo, commit, where, main=None):
        got = objects(repo, commit, [ENV_JSON, DOCKERFILE])
        if main:
            _as_stored(got, main, repo)
        for path in (ENV_JSON, DOCKERFILE):
            if got.get(path, ("",))[0] not in ("100644", "100755"):
                raise SetupError(f"no {path} {where}", USAGE)
        self.env = parse(got[ENV_JSON][1], where)
        self.inputs = objects(repo, commit, self.env["inputs"])
        if main:
            _as_stored(self.inputs, main, repo)
        for p in self.env["inputs"]:
            if not any(f == p or f.startswith(p + "/") for f in self.inputs):
                raise SetupError(f"{ENV_JSON} {where}: inputs: there is no {files.shown(p)} there", USAGE)
        self.inputs[DOCKERFILE] = got[DOCKERFILE]
        self.all = dict(self.inputs, **{ENV_JSON: got[ENV_JSON]})
        h = hashlib.sha256()
        for path, (mode, data) in sorted(self.all.items()):
            h.update(b"%s %d %s\0" % (mode.encode(), len(data), os.fsencode(path)) + data)
        self.hash = h.hexdigest()[:20]

    def context(self, out):
        """The build's folder as a tar: the Dockerfile and the inputs, nothing else."""
        with tarfile.open(fileobj=out, mode="w") as tar:
            for path, (mode, data) in sorted(self.inputs.items()):
                info = tarfile.TarInfo(path)
                info.mode = 0o755 if mode == "100755" else 0o644
                if mode == "120000":
                    info.type, info.linkname = tarfile.SYMTYPE, os.fsdecode(data)
                    tar.addfile(info)
                else:
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))


def _as_stored(mine, main, stage):
    """The snapshot's `git add` converts line ends by the tree's attributes. A file whose bytes are main's all the same is
    main's object: git keeps one that was stored with CRLF, too."""
    for path, entry in main.all.items():
        if path in mine and mine[path] != entry and files.look(stage, path, len(entry[1])) == entry:
            mine[path] = entry


def _unconverted(stage, path, got, entry):
    """What `git add` would store for `got`, a file of the tree that the snapshot left out: main's `entry` when git's own
    conversion (line ends, ident, encoding), by the snapshot's attributes, leads to it; else `got` as it is."""
    if got is None or got == entry or got[0] != entry[0] or got[0] == "120000":
        return got
    env = files.snapshot_env()
    mine = run_git(stage, "hash-object", "--stdin", f"--path={path}", data=got[1], env=env)
    return entry if mine == run_git(stage, "hash-object", "--stdin", "--no-filters", data=entry[1], env=env) else got


def differs(main, stage, commit, tree, left):
    """Does the tree hold another setup or other inputs than main's? Its snapshot `stage` is compared, and in the tree
    itself what the snapshot leaves out for its name; `left`: [(path, why)] of all that it left out."""
    mine = objects(stage, commit, [ENV_JSON, DOCKERFILE] + main.env["inputs"])
    _as_stored(mine, main, stage)
    for path, entry in main.all.items():
        if files.secret(path, tracked=True):        # a checkout can make it longer: CRLF twice, `$Id$` twelve times
            mine[path] = _unconverted(stage, path, files.look(tree, path, 16 * len(entry[1]) + 1024), entry)
    return mine != main.all or any(p not in main.all and _within(p, i) for p, _ in left for i in main.env["inputs"])


# --- doctor -------------------------------------------------------------------------------------------------------------
def doctor_rows(cfg, row):
    from . import termrepos, testenv
    names = cfg["test_env"]
    if not names:
        return row("INFO", "test containers", "off (config test_env names no repository)")
    if not sys.platform.startswith("linux"):
        return row("INFO", "test containers", "only on Linux")
    why = testenv.docker_problem()
    row("WARN" if why else "OK", "test containers", why or "docker answers")
    known = termrepos.known_paths()
    for name in names:
        repos = [p for p in sorted(known) if name in (repoid.name(p), repoid.key(p)) and os.path.isdir(p) and not repoid.further(p)]
        if not repos:
            row("WARN", f"test containers, {name}", "no known repository of that name")
        for repo in repos:
            try:
                Setup(repo, main_commit(repo), "on main")
                row("OK", f"test containers, {name}", "its setup is on main")
            except (SetupError, OSError, subprocess.SubprocessError) as e:
                row("WARN", f"test containers, {name}", str(e))
    if cfg.get("box") != "on":
        row("INFO", "test containers", "a worker can still call Docker itself while config `box` is off")
