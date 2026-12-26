# -*- coding: utf-8 -*-
"""What only a Mac runs is in `ccbridge/macos/`, `tests/macos/`, `docs/macos/`: Linux loads none of the code, a default
pytest run and a default `rg` pass the folders by, and naming a folder reaches it."""
import os
import shutil
import site
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAP = 450
linux_only = pytest.mark.skipif(sys.platform == "darwin", reason="a Mac loads and runs the folder")

LOADED = """
import sys, threading
import ccbridge.cli, ccbridge.boardserver, ccbridge.graphserver, ccbridge.runner, ccbridge.stopall, ccbridge.mergeq, ccbridge.reqbg_proc
from ccbridge import termnotify, view
class R:
    def round(self): pass
termnotify.start_loop(60, notifier=R(), idle=R(), overview=R(), closed=R(), plans=R()).set()
view.open_window(None)
print(sorted(m for m in sys.modules if m.startswith("ccbridge.macos")))
"""


def run(argv, tmp_path, **env):
    env = dict(os.environ, HOME=str(tmp_path), CCBRIDGE_HOME=str(tmp_path / "home"), PYTHONPATH=ROOT,
               PYTHONDONTWRITEBYTECODE="1", **env)
    return subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)


@linux_only
def test_macos_folder_linux_loads_none_of_it(tmp_path):
    """The command line, the board server with its notification rounds, a runner, Stop all, the merge queue."""
    p = run([sys.executable, "-c", LOADED], tmp_path)
    assert (p.returncode, p.stdout.strip()) == (0, "[]"), p.stderr


@linux_only
@pytest.mark.parametrize("args,there", [
    (["tests", f"--ignore-glob={ROOT}/tests/test_[!p]*"], False), (["tests/macos"], True), (["tests/macos/test_keepawake.py"], True)])
def test_macos_folder_is_collected_only_when_named(tmp_path, args, there):
    p = run([sys.executable, "-m", "pytest", "-q", "--collect-only", "-p", "no:cacheprovider", *args], tmp_path,
            PYTHONUSERBASE=site.getuserbase())              # pytest may be installed for the user, whose HOME is not this one
    assert p.returncode == 0 and "::" in p.stdout, p.stdout[-2000:] + p.stderr[-2000:]
    assert ("macos/test_keepawake.py" in p.stdout) is there, p.stdout[-2000:] + p.stderr[-2000:]


def test_macos_folder_rg_skips_it_unless_named(tmp_path):
    rg = shutil.which("rg")
    if not rg:
        pytest.skip("no rg")
    if not os.path.exists(os.path.join(ROOT, ".ignore")):
        pytest.skip("a copy without .ignore")
    assert "macos/" not in run([rg, "--files"], tmp_path).stdout
    for d in ("ccbridge", "tests", "docs"):
        assert run([rg, "--files", f"{d}/macos"], tmp_path).stdout.strip(), d


def test_macos_folder_modules_within_the_line_cap():
    d = os.path.join(ROOT, "ccbridge", "macos")
    lines = {}
    for f in os.listdir(d):
        if f.endswith(".py"):
            with open(os.path.join(d, f), encoding="utf-8") as fh:
                lines[f] = len(fh.readlines())
    assert lines and {f: n for f, n in lines.items() if n > CAP} == {}


def test_macos_folder_moved_list_is_true():
    with open(os.path.join(ROOT, "docs", "macos", "MOVED.txt"), encoding="utf-8") as fh:
        moves = [ln.split() for ln in fh if ln.strip()]
    assert moves
    for old, new in moves:
        assert not os.path.exists(os.path.join(ROOT, old)) and os.path.isfile(os.path.join(ROOT, new)), (old, new)
