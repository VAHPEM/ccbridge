# -*- coding: utf-8 -*-
"""`STORE_TESTS_DOOR=1` (`door_case`): the callers' store tests run through the store's door, and the setting cannot fall back to the direct way
unseen: a caller's test file that has a database and sends nothing to the door fails the run."""
import ast
import os
import pathlib
import subprocess
import sys

import door_case

TESTS = pathlib.Path(__file__).resolve().parent
ONE = "tests/test_store_kv.py"
PLUGIN = """import contextlib, door_case
@contextlib.contextmanager
def nothing(home):
    yield
door_case.everywhere = nothing
door_case.set_door = lambda home, value: None
"""


def run(tmp_path, *args):
    env = dict(os.environ, STORE_TESTS_DOOR="1", PYTHONPATH=os.pathsep.join([str(tmp_path), str(TESTS), str(TESTS.parent)]))
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args, ONE, "-k", "between_change_and_change"],
                       cwd=TESTS.parent, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=300)
    return p.returncode, p.stdout


def test_store_door_flows_a_callers_file_goes_through(tmp_path):
    code, out = run(tmp_path)
    assert code == 0 and "1 passed" in out, out


def test_store_door_flows_a_file_that_goes_round_the_door_fails_the_run(tmp_path):
    (tmp_path / "goes_round.py").write_text(PLUGIN, encoding="utf-8")
    code, out = run(tmp_path, "-p", "goes_round")
    assert "1 passed" in out and code == 1 and "ERROR test_store_kv" in out and "nothing went through the door" in out, out


def test_store_door_flows_what_stays_direct_is_there_and_has_a_reason():
    there = {p.stem: p for p in TESTS.glob("test_*.py")}
    assert not set(door_case.CORE_FILES) - set(there)
    names = {n.name for p in there.values() for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))) if isinstance(n, ast.FunctionDef)}
    names |= {f"test_store_jobs_recover_{n[5:]}" for n in names}       # that file takes over the tests of others under names of its own
    assert not set(door_case.NOT_THROUGH_THE_DOOR) - names
    assert all(len(why) > 20 for why in (*door_case.CORE_FILES.values(), *door_case.NOT_THROUGH_THE_DOOR.values()))
