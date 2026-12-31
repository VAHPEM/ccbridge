# -*- coding: utf-8 -*-
"""`task new --kind` (`ccbridge/task_kinds.py`): the rule and the fields. The CLI side: `tests/test_eureka_tasks.py`, `tests/test_plan_steps_ties.py`."""
import argparse
import os
import sys
from unittest import mock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from ccbridge import orch_decisions, task_kinds  # noqa: E402
from ccbridge.orch_base import OrchestratorError  # noqa: E402


def ns(**kw):
    return argparse.Namespace(**dict({"kind": None, "no_req": None, "req": None, "after": None, "small": False}, **kw))


def test_missing_or_unknown_kind_lists_every_kind():
    for a in (ns(), ns(kind="other")):
        with pytest.raises(OrchestratorError) as e:
            task_kinds.asked(a)
        assert all(f"\n  {k}: " in str(e.value) for k in task_kinds.KINDS) and len(task_kinds.KINDS) <= 8


@pytest.mark.parametrize("kind", task_kinds.NEEDS_REQ)
def test_measuring_needs_a_req_or_a_reason(kind):
    for a in (ns(kind=kind), ns(kind=kind, after="REQ-1"), ns(kind=kind, no_req="short")):
        with pytest.raises(OrchestratorError):
            task_kinds.asked(a)
    assert task_kinds.asked(ns(kind=kind, req="REQ-1"))["kind"] == kind
    why = "Ve chose the value, this only confirms it"
    assert task_kinds.asked(ns(kind=kind, no_req=why)) == {"kind": kind, "no_req": why}
    with pytest.raises(OrchestratorError):
        task_kinds.asked(ns(kind="build", no_req=why))


def test_a_decided_step_settles_it():
    marks = {"P1": {"kind": "req"}, "P2": {"kind": "no_req"}, "P3": {"kind": "build"}}
    with mock.patch.object(orch_decisions, "read", return_value=marks):
        for s in ("P1", "P2"):
            assert task_kinds.asked(ns(kind="measure"), "plan", [s])["kind"] == "measure"
        for s in ("P3", "P4"):
            with pytest.raises(OrchestratorError):
                task_kinds.asked(ns(kind="measure"), "plan", [s])


def test_what_ccbridge_starts_itself_has_a_kind():
    f = task_kinds.fields
    assert [f(extra=x)["kind"] for x in ({"review_of": "t"}, {"token_audit": "k"}, {"small": {}, "node": "small"})][:2] == ["review", "docs"]
    assert f(req="REQ-1")["kind"] == "measure" and task_kinds.asked(ns(small=True))["kind"] == "fix"
    assert task_kinds.of({}) == "" and task_kinds.shown({}) is None


def test_words_only_give_a_line():
    assert len(task_kinds.hint("build", "Compare two caches", "- [ ] P1 x")) == 1
    assert not task_kinds.hint("build", "Add a cache", "- [ ] P1 x") and not task_kinds.hint("probe", "Measure it", "")
