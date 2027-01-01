# -*- coding: utf-8 -*-
"""Python 3.12 is the oldest version: under an older one every start ends with one plain line, and no text or guard speaks of
an older one as if it could run ccbridge."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ccbridge import OLDEST_PYTHON

ROOT = Path(__file__).resolve().parent.parent
OLD = [p for p in map(shutil.which, ("python3.9", "python3.10", "python3.11")) if p]
OLDER = re.compile(r"(?i)python ?(?:>=|≥)? ?3\.(?:9|10|11)\b(?!\.\d)|\b3\.(?:9|10|11)(?: compat| grammar|\+| ignores|:)"
                   r"|version_info\s*(?:<|>=)\s*\(3, ?(?:9|10|11)\)|feature_version=\(3, ?(?:9|10|11)\)|builds of 3\.")
# what may name an older version, and why
ALLOWED = {"docs/LESSONS.md": "history", "tests/test_python_floor.py": "this test",
           "tests/test_log_kind_lint.py": "made-up log lines: a version number is no internal id"}
ALLOWED_UNDER = ("docs/design/", "client/", "ccbridge/web/vendor/", "tests/tools/model_bakeoff/tasks")      # dated or foreign
SKIP_DIRS = {".git", "node_modules", "target", "__pycache__", ".pytest_cache"}


def start(python, *args, code=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.run([python, *(["-c", code] if code else args)], env=env, cwd="/", capture_output=True, text=True, timeout=60)


def one_line(p, version):
    assert p.returncode == 1 and p.stdout == "", p
    assert re.fullmatch(rf"ccbridge needs Python 3\.12 or newer, and \S+ is Python {re.escape(version)}\.\n", p.stderr), p.stderr


@pytest.mark.parametrize("version", ["3.9", "3.11"])
@pytest.mark.parametrize("module", ["ccbridge", "ccbridge.graphserver", "ccbridge.ptyhost"])
def test_python_floor_a_start_says_the_version_it_needs(module, version):
    major, minor = version.split(".")
    one_line(start(sys.executable, code=f"import runpy, sys; sys.version_info = ({major}, {minor}, 7, 'final', 0); "
                                        f"runpy.run_module({module!r}, run_name='__main__')"), version)


@pytest.mark.skipif(not OLD, reason="no older Python on this machine")
def test_python_floor_on_a_real_older_python():
    for python in OLD:
        version = Path(python).name.removeprefix("python")
        one_line(start(python, "-m", "ccbridge", "--version"), version)
        env = dict(os.environ, CCBRIDGE_PYTHON=python)
        one_line(subprocess.run([str(ROOT / "bin" / "ccbridge"), "--version"], env=env, capture_output=True, text=True, timeout=60), version)


def test_python_floor_this_python_starts():
    p = start(sys.executable, "-m", "ccbridge", "--version")
    assert p.returncode == 0 and p.stderr == "", p


def test_python_floor_the_package_says_the_same():
    assert OLDEST_PYTHON == (3, 12)
    assert 'requires-python = ">=3.12"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


def test_python_floor_no_text_or_guard_names_an_older_one():
    bad = []
    for d, subs, names in os.walk(ROOT):
        subs[:] = [s for s in subs if s not in SKIP_DIRS]
        for n in names:
            p = Path(d, n)
            f = p.relative_to(ROOT).as_posix()
            if n == ".git" or n.endswith(("-bak", ".pyc")) or not p.is_file() or f in ALLOWED or f.startswith(ALLOWED_UNDER):
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            bad += [f"{f}:{i}" for i, line in enumerate(text.splitlines(), 1) if OLDER.search(line)]
    assert bad == [], "say what holds under Python 3.12, or name the file in ALLOWED with its reason"


def test_python_floor_every_exception_is_still_needed():
    assert [f for f in ALLOWED if not OLDER.search((ROOT / f).read_text(encoding="utf-8"))] == []
