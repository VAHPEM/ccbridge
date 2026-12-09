# -*- coding: utf-8 -*-
"""Token audit step 3: the audited repo's own docs tests, and the CLAUDE.md size limit they enforce.

A bounded text scan of `tests/` and `test/` (the repo's code is never imported or run). A docs test is a Python test
file that reads a touched file from the repo's root: the file's name in a string on a line that also uses a root
variable (one set from `__file__`, or ROOT / REPO_ROOT ...), `__file__` itself, or a `read*("`, `open("`, `Path("`
call. A test that only writes its own `README.md` fixture in a temporary directory is no docs test. Only files in
HEAD count (the follow-up's worktree has no others)."""
import os
import re
import shlex
import subprocess

MAX_FILES, MAX_BYTES, MAX_ENTRIES = 2000, 512 * 1024, 20000
TEST_DIRS = ("tests", "test")
TEST_NAME = re.compile(r"^(?:test_[\w.-]*|[\w.-]*_test)\.py$")
SAFE_PATH = re.compile(r"^[\w.][\w./-]*$")           # the path goes into a shell command
ROOTS = ("ROOT", "REPO_ROOT", "ROOT_DIR", "REPO_DIR", "PROJECT_ROOT")
ASSIGN = re.compile(r"^[ \t]*([A-Za-z_]\w*)[ \t]*=(?!=)(.*)$", re.M)
CALL = re.compile(r"""(?:\b_?read\w*|\bopen|\bPath)\(\s*[rf]?["']""")
LIMIT = re.compile(r"^[ \t]*([A-Z][A-Z0-9_]*)[ \t]*(?::[ \t]*int[ \t]*)?=[ \t]*"
                   r"(\d[\d_]*(?:[ \t]*\*[ \t]*\d[\d_]*)*)[ \t]*(?:#.*)?$", re.M)
LIMIT_NAME = re.compile(r"LIMIT|MAX|BUDGET|CAP(?:_|$)")


def _tracked(repo):
    """The files of HEAD under the test dirs, or None when `repo` is no git repo with a commit."""
    try:
        p = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *TEST_DIRS],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return set(p.stdout.decode("utf-8", "replace").split("\0")) if p.returncode == 0 else None


def _test_files(repo):
    """[(relative path, text)] of the test files, bounded; symlinks are not followed."""
    tracked, out, seen = _tracked(repo), [], 0
    for top in TEST_DIRS:
        base = os.path.join(repo, top)
        if os.path.islink(base):
            continue
        for d, dirs, files in os.walk(base):
            dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in ("node_modules", "__pycache__"))
            seen += len(files) + len(dirs)
            if seen > MAX_ENTRIES:
                return out
            for name in sorted(files):
                p = os.path.join(d, name)
                rel = os.path.relpath(p, repo)
                if (not TEST_NAME.match(name) or not SAFE_PATH.match(rel) or os.path.islink(p)
                        or not os.path.isfile(p) or (tracked is not None and rel not in tracked)):
                    continue
                try:
                    with open(p, encoding="utf-8", errors="replace") as f:
                        out.append((rel, f.read(MAX_BYTES)))
                except OSError:
                    continue
                if len(out) >= MAX_FILES:
                    return out
    return out


def _patterns(path):
    """Regexes that name the touched file `path` inside a test: its file name; for docs/ and rules files also
    their directory (tests often glob it)."""
    path = path[2:] if path.startswith("./") else path
    pats = [r"""["'/]""" + re.escape(os.path.basename(path)) + r"""["']"""]
    if path.startswith("docs/"):
        pats.append(r"""["']docs["'/]""")
    if path.startswith(".claude/rules/"):
        pats += [r"\.claude/rules", r"""\.claude["'].*["']rules["']"""]
    return [re.compile(p) for p in pats]


def _rooted(text):
    """A regex for "this line reads from the repo's root"."""
    names = set(ROOTS)
    assigns = ASSIGN.findall(text)
    for _ in range(3):                               # ROOT = f(__file__); DOCS = ROOT / "docs"; ...
        ref = re.compile(r"\b(?:__file__|" + "|".join(sorted(names)) + r")\b")
        names.update(n for n, value in assigns if ref.search(value))
    return re.compile(r"\b(?:__file__|" + "|".join(sorted(names)) + r")\b")


def _reads(text, pats):
    rooted = _rooted(text)
    return any(any(p.search(ln) for p in pats) and (rooted.search(ln) or CALL.search(ln))
               for ln in text.splitlines() if not ln.lstrip().startswith("#"))


def _pytest(repo, texts):
    """pytest when the repo is set up for it or a docs test is not plain unittest (unittest would run 0 of its
    tests and pass)."""
    if any(os.path.isfile(os.path.join(repo, n)) for n in
           ("pytest.ini", "conftest.py", "tests/conftest.py", "test/conftest.py")):
        return True
    for name, mark in (("pyproject.toml", "[tool.pytest"), ("setup.cfg", "[tool:pytest]"), ("tox.ini", "[pytest]")):
        try:
            with open(os.path.join(repo, name), encoding="utf-8", errors="replace") as f:
                if mark in f.read(MAX_BYTES):
                    return True
        except OSError:
            pass
    return any("TestCase" not in t or re.search(r"^(?:async )?def test|^(?:import|from) pytest", t, re.M)
               for t in texts)


def _limits(tests):
    """[(name, value, unit, test file)]: size constants of the tests that read CLAUDE.md; when one of those has
    "claude" in its own name, only such files count (another docs test's limit is about another file)."""
    pats, found = _patterns("CLAUDE.md"), []
    readers = [(rel, text) for rel, text in tests if _reads(text, pats)]
    readers = [r for r in readers if "claude" in os.path.basename(r[0]).lower()] or readers
    for rel, text in readers:
        for name, expr in LIMIT.findall(text):
            used = re.search(rf"(?:assert\w*(?:Less|Greater)\w*\(.*\b{name}\b|[<>]=?[ \t]*{name}\b|\b{name}[ \t]*[<>])",
                             text)
            if not LIMIT_NAME.search(name) or not used:
                continue
            value = 1
            for part in expr.split("*"):
                value *= int(part.strip().replace("_", "") or 0)
            unit = ("lines" if "LINE" in name else "KB" if "KB" in name and value < 1024
                    else "bytes" if value >= 1024 or "BYTE" in name else "")
            found.append((name, value, unit, rel))
    return found[:4]


def find(repo, files):
    """{"tests": [paths], "command": "<verify>" or "", "limit": "<sentence>" or ""} for the touched `files`.
    Never raises on an unreadable repo."""
    tests = _test_files(repo)
    pats = [p for f in files if f for p in _patterns(f)]
    hits = [(rel, text) for rel, text in tests if pats and _reads(text, pats)]
    paths = [rel for rel, _ in hits]
    command = ""
    if paths:
        runner = ("python3 -m pytest -q -p no:cacheprovider" if _pytest(repo, [t for _, t in hits])
                  else "python3 -m unittest")
        command = f"{runner} {' '.join(shlex.quote(p) for p in paths)}"
    limits = ", ".join(f"{value} {unit}".rstrip() + f" (`{name}` in {rel})" for name, value, unit, rel in
                       _limits(tests))
    limit = (f"The repo's tests limit CLAUDE.md to {limits}: keep every change within it (the test says what it "
             "counts)." if limits else "")
    return {"tests": paths, "command": command, "limit": limit}
