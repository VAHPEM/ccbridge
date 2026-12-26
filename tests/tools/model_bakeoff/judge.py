"""The judge: which tests pass in a tree, seen from outside the model's reach. The finished commit's test files are laid
over a copy of the tree the model left, so nothing it wrote there counts for or against it."""
import io
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tarfile
import xml.etree.ElementTree as ET

try:
    from . import sandbox
except ImportError:
    import sandbox

sys.path.append(str(pathlib.Path(__file__).resolve().parents[2]))
import tmp_owner  # noqa: E402

SIBLINGS = os.path.expanduser(os.environ.get("BAKEOFF_REPOS", "~/software-factory"))
VENVS = os.path.expanduser(os.environ.get("BAKEOFF_VENVS", "~/venvs"))
VENV_OF = {"labhand": "lab", "mast": "mast"}        # others: suite


def venv_of(repo):
    return os.path.join(VENVS, VENV_OF.get(repo, "suite"))


def git(repo, *a, raw=False):
    p = subprocess.run(["git", "-C", os.path.join(SIBLINGS, repo), *a], capture_output=True, check=True)
    return p.stdout if raw else p.stdout.decode("utf-8", "replace")


def is_test(path):
    parts = path.split("/")
    return "tests" in parts[:-1] or "test" in parts[:-1] or parts[-1].startswith("test_") \
        or parts[-1] in ("conftest.py", "pytest.ini")


def export(repo, commit, dest, only=None):
    """The files of `commit` (or `only` these) into dest: plain files, no history."""
    dest = pathlib.Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    data = git(repo, "archive", "--format=tar", commit, *(["--", *only] if only else []), raw=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        t.extractall(dest, filter="tar")


def test_paths(repo, commit):
    return [f for f in git(repo, "ls-tree", "-r", "--name-only", commit).splitlines() if is_test(f)]


def lay_tests(repo, commit, tree):
    """Every test file of `tree` replaced by those of `commit`."""
    tree = pathlib.Path(tree)
    for d, dirs, files in os.walk(tree, topdown=True):
        rel = os.path.relpath(d, tree)
        dirs[:] = [x for x in dirs if x != ".git"]
        for f in files:
            p = os.path.normpath(os.path.join(rel, f))
            if is_test(p):
                os.unlink(tree / p)
        for x in list(dirs):
            if os.path.islink(os.path.join(d, x)) and x in ("tests", "test"):
                os.unlink(os.path.join(d, x))
    export(repo, commit, tree, test_paths(repo, commit))


def init_git(tree):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    who = ["-c", "user.name=Dev", "-c", "user.email=dev@example.invalid", "-c", "commit.gpgsign=false"]
    for a in (["init", "-q", "-b", "main"], ["add", "-A", "-f"], ["commit", "-q", "-m", "start"]):
        subprocess.run(["git", *who, *a], cwd=tree, env=env, check=True, capture_output=True)


def room(prefix):
    """A temporary folder; what a killed judge left goes first (a tree has about 1,000 entries)."""
    tmp_owner.sweep()
    return pathlib.Path(tmp_owner.folder(prefix))


def run_tests(repo, tree, files, timeout=600, log=None):
    """-> {test id: "pass" | "fail" | "skip"}; {} when pytest never reported. `tree` is used up."""
    out = room("bakeoff-judge-")
    try:
        cmd = ["/venv/bin/python3", "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-ra",
               "--junitxml=/out/r.xml", "-o", "junit_family=xunit1", *files]
        env = {"PYTHONPATH": f"{sandbox.WORK}/{repo}"}
        with open(log or out / "log", "wb") as f:
            code, _ = sandbox.run(sandbox.argv(cmd, [(tree, f"{sandbox.WORK}/{repo}"), (out, "/out")],
                                               venv=venv_of(repo), env=env, cwd=f"{sandbox.WORK}/{repo}"), timeout, f)
        try:
            root = ET.parse(out / "r.xml").getroot()
        except (OSError, ET.ParseError):
            return {}
        res = {}
        for c in root.iter("testcase"):
            tid = f"{c.get('classname')}::{c.get('name')}"
            kinds = {x.tag for x in c}
            state = "fail" if kinds & {"failure", "error"} else "skip" if "skipped" in kinds else "pass"
            res[tid] = state if res.get(tid) in (None, "pass") else res[tid]     # a subtest's failure stays
        return res
    finally:
        tmp_owner.remove(str(out))


def not_copied(folder, names):
    """For copytree: git's folder, caches, and what is no file, folder or link (a pipe or socket a test left)."""
    def plain(name):
        mode = os.lstat(os.path.join(folder, name)).st_mode
        return stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)
    return {n for n in names if n in (".git", "__pycache__") or not plain(n)}


def tests_on(repo, tests_of, files, base=None, tree=None, timeout=600, log=None):
    """The tests of commit `tests_of` on the code of commit `base` or of the folder `tree` (copied)."""
    top = room("bakeoff-tree-")
    try:
        t = top / repo
        if tree:
            shutil.copytree(tree, t, symlinks=True, ignore=not_copied)
        else:
            export(repo, base, t)
        lay_tests(repo, tests_of, t)
        init_git(t)
        return run_tests(repo, t, files, timeout, log)
    finally:
        tmp_owner.remove(str(top))


def file_of(test_id, files):
    """The test file a test id came from: `tests.a.test_b.Class::name` -> `tests/a/test_b.py`."""
    name = test_id.split("::")[0] + "."
    return next((f for f in files if name.startswith(f[:-3].replace("/", ".") + ".")), None)


def judge(task, tree, log=None):
    """-> {solved, hidden_passed, hidden, broken: [...], wrong: [...]} for the tree a model left. What did not pass gets
    a second try (only its files): a test that stumbles once on a busy machine is not the model's failure."""
    def go(files):
        return tests_on(task["repo"], task["commit"], files, tree=tree, log=log)
    got = go(task["files"])
    bad = {t for t in task["hidden"] + task["keep"] if got.get(t) != "pass"}
    again = sorted({f for t in bad if (f := file_of(t, task["files"]))})
    if again:
        second = go(again)
        got.update({t: "pass" for t in bad if second.get(t) == "pass"})
    wrong = [t for t in task["hidden"] if got.get(t) != "pass"]
    broken = [t for t in task["keep"] if got.get(t) != "pass"]
    return {"solved": not wrong and not broken, "hidden": len(task["hidden"]),
            "hidden_passed": len(task["hidden"]) - len(wrong), "wrong": wrong[:20], "broken": broken[:20],
            "ran": len(got)}
