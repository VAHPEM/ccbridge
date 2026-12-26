# -*- coding: utf-8 -*-
"""`task hold TASK --clear --no-lab` (`orch_labback`) with the files and with the store's rows: what it writes, that a refusal inside
the task's lock leaves nothing behind, and that a task that gave the lab back starts beside one that holds all of it."""
import pytest

from ccbridge import orch_base, orch_labback, resources, tasks
from test_store_holds_lab import both, names_held, run                          # noqa: F401 - `both` is a fixture
from test_store_holds_start import clean, task                                  # noqa: F401 - `clean` is a fixture
from test_store_tasks_core import on                                            # noqa: F401 - a fixture

LAB = ("kali", "ubuntu-desktop", "windows-desktop")


@pytest.fixture(autouse=True)
def outside(monkeypatch):
    monkeypatch.setattr(orch_labback, "refuse_inside_worker", lambda *a, **k: None)


def test_store_lab_giveback_written_and_free_to_start(both, tmp_path):
    one, two = task(tmp_path, "one", *LAB), task(tmp_path, "two", *LAB)
    for t in (one, two):
        t.update(allow_labhand=True, wired=True, mast_auto={"on": False, "reasons": ["--allow-labhand (x)"], "opt_out": "a reason"})
    assert run(one) and not run(two)
    with pytest.raises(orch_base.OrchestratorError, match="is running"):
        orch_labback.give_back_lab(one, clear=True, why="over")
    assert one.data["allow_labhand"] is True
    orch_labback.give_back_lab(two, clear=True, why="over")
    d = tasks.resolve(two.id).data
    assert (d["allow_labhand"], d["had_labhand"], d["holds"], d["rewire"]) == (False, True, [], True)
    assert d["mast_auto"]["reasons"] == [] and d["mast_auto"]["given_back"] == ["--allow-labhand (x)"]
    text = two.read("decisions.md")
    assert "lab access given back; holds: (none) (was kali, ubuntu-desktop, windows-desktop)" in text and "Why: over" in text
    assert run(two) and set(names_held()) >= set(LAB) and two.id not in sum(names_held().values(), [])


def test_store_lab_giveback_refused_inside_the_lock_leaves_nothing(both, tmp_path, monkeypatch):
    """Mast comes between the first look and the write."""
    t = task(tmp_path, "one", *LAB)
    t.update(allow_labhand=True)
    real = orch_labback._refusal
    looks = iter(["", "it works behind Mast"])
    monkeypatch.setattr(orch_labback, "_refusal", lambda tid, d: next(looks) or real(tid, d))
    before = t.data
    with pytest.raises(orch_base.OrchestratorError, match="behind Mast"):
        orch_labback.give_back_lab(t, clear=True, why="over")
    assert t.data == before and "given back" not in t.read("decisions.md")
    assert resources.claims(t.data) == list(LAB)
