# -*- coding: utf-8 -*-
"""`mergeq_run.Run._together` (the merge queue's order-dependence check): only ids in the batch's tree are
repeated with the changed test files; a plugin's absolute ids outside the tree decide nothing. No real suite:
`mp.run_suite` and `mp.changed_tests` are stubbed."""
import pytest

from ccbridge import mergeq_patch as mp, mergeq_run

CORE = "tests/test_core.py::test_x"
CHANGED = ["tests/test_changed.py"]


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    r = object.__new__(mergeq_run.Run)
    r.wt, r.dir, r.id, r.n, r.order_dep = tmp_path / "wt", tmp_path, "b1", 1, None
    r.notes = []
    r.note = r.notes.append
    r.calls = []
    monkeypatch.setattr(mp, "changed_tests", lambda wt, base, head: list(CHANGED))
    return r


def _suite(r, result):
    def suite(cmd, wt, out, limit, ids):
        r.calls.append(list(ids))
        return result
    return suite


def test_only_plugin_ids_no_run(run, monkeypatch):
    plugin = "/outside/plugin/tests/test_p.py::test_p"
    monkeypatch.setattr(mp, "run_suite", _suite(run, (True, [])))
    assert run._together("cmd", 60.0, [plugin], "base", "head") is True
    assert run.calls == []


def test_plugin_and_core_run_gets_only_core_ids(run, monkeypatch):
    plugin = "/outside/plugin/tests/test_p.py::test_p"
    monkeypatch.setattr(mp, "run_suite", _suite(run, (True, [])))
    assert run._together("cmd", 60.0, [plugin, CORE], "base", "head") is True
    assert run.calls == [[*CHANGED, CORE]]       # path order: test_changed.py before test_core.py


def test_core_id_fails_again_is_order_dependent(run, monkeypatch):
    plugin = "/outside/plugin/tests/test_p.py::test_p"
    monkeypatch.setattr(mp, "run_suite", _suite(run, (False, [CORE, plugin])))
    assert run._together("cmd", 60.0, [plugin, CORE], "base", "head") is False
    assert CORE in run.order_dep
    assert plugin not in run.order_dep
    assert run.calls == [[*CHANGED, CORE]]


def test_no_changed_test_file_no_run(run, monkeypatch):
    monkeypatch.setattr(mp, "changed_tests", lambda wt, base, head: [])
    monkeypatch.setattr(mp, "run_suite", _suite(run, (True, [])))
    assert run._together("cmd", 60.0, [CORE], "base", "head") is True
    assert run.calls == []
