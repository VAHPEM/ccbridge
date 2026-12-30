# -*- coding: utf-8 -*-
"""Experiments (`ab.<name>`) and acknowledged leftovers (`stray_ack`) with config `store` on (docs/design/STORE.md 5, step 7b second half):
the tests of the files once more, and what only the store has."""
import os
from collections import Counter
from unittest import mock

import pytest

import store_both
import test_ab_experiment
import test_stray_noise
from ccbridge import ab_experiment, boardrows, jobstray, launchlog, orch_base, orch_ident, store, store_kv, tasks
from store_both import StoreOn

AB = {"name": "x-1", "arms": {"a": {}, "b": {}}, "block_size": 4}


class TestAbOn(StoreOn, test_ab_experiment.TestAbMulti):
    def write_cfg(self, **keys):
        super().write_cfg(**dict(keys, store="on"))


for _n in dir(TestAbOn):                        # they are about config.json alone, or look at a worker's own commands (`StoreOn` lets both through)
    if _n.startswith("test_") and any(x in _n for x in ("_config_", "_cli_", "_review_f01", "_review_f03")):
        setattr(TestAbOn, _n, None)


class TestStrayOn(test_stray_noise.TestStrayNoiseAck):
    test_stray_noise_ack_missing_and_corrupt_file = None        # below

    def setUp(self):
        super().setUp()
        orch_ident.forget()
        self.db = store_both.turn_on(self.tmp)
        self.addCleanup(self.db.drop)
        self.addCleanup(store.close)

    def test_stray_noise_ack_a_malformed_document_and_no_answer(self):
        self.assertEqual(jobstray.acks(), ({}, None))
        store_kv.change("stray_ack", lambda d: {"acked": "x"})
        self.assertIn("malformed", jobstray.acks()[1])
        self.assertEqual(self.cc("stray", "ack", "--all")[0], 0)
        self.assertIsNone(jobstray.summary())
        with store_both.down(self.tmp), mock.patch.object(boardrows, "away_jobs", frozenset):       # the jobs here are fakes, so whose they are is too
            acked, problem = jobstray.acks()                    # everything is warned about again: the safe side
            self.assertTrue(acked == {} and "the store is down" in problem)
            self.assertIn("3 process(es)", jobstray.summary())
            self.assertNotEqual(self.cc("stray", "ack", "21224")[0], 0)
        self.assertIsNone(jobstray.summary())                   # and still acknowledged

    def test_stray_noise_ack_keeps_command_lines_out_and_others_acks_in(self):
        real, late = jobstray.attribute, {"pid": 999, "start": "Fri Dec 11 23:59:59 2026", "cmd": None, "jobs": [], "attr": ["none"], "at": "2026-12-11T00:00:00"}

        def attribute(entries):                                 # somebody else marks one that started after our `ps`
            store_kv.change("stray_ack", lambda d: {"acked": [late]})
            return real(entries)
        with mock.patch.object(jobstray, "attribute", attribute):
            self.assertEqual(self.cc("stray", "ack", "21224")[0], 0)
        d = store_kv.read("stray_ack")
        self.assertEqual([r["pid"] for r in d["acked"]], [999, 21224])
        self.assertEqual([r["cmd"] for r in d["acked"]], [None, None])


@pytest.fixture
def on(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    orch_ident.forget()
    with store_both.setting("on", tmp_path / "ccb") as db:
        yield db
    orch_ident.forget()


def test_two_draws_at_once_never_take_the_same_place(on):
    got = store_both.side_by_side(*[lambda: [ab_experiment.draw(AB) for _ in range(10)] for _ in range(4)])
    assert Counter(x for g in got for x in g) == {"a": 20, "b": 20} and store_kv.read("ab.x-1")["remaining"] == []
    assert on.admin("SELECT version FROM kv WHERE key = 'ab.x-1'") == [(40,)]


def test_a_draw_goes_back_with_the_task_that_was_not_made(on):
    ab_experiment.draw(AB)
    before = store_kv.read("ab.x-1")
    with pytest.raises(ValueError):
        with tasks.together():
            ab_experiment.draw(AB)
            raise ValueError("no task")
    assert store_kv.read("ab.x-1") == before


def test_what_launchd_runs_is_not_in_the_row_and_no_look_writes_twice(on, tmp_path):
    item = {"kind": "launchd", "label": "org.x", "what": "launchd job org.x (/bin/x --token s3cret)", "why": launchlog.WHY}
    for _ in range(3):
        launchlog.save_notrec(tmp_path / "ccb", [item])
    assert on.admin("SELECT version FROM kv WHERE key = 'stopall.notrec'") == [(1,)]
    assert "s3cret" not in str(on.admin("SELECT doc::text FROM kv"))
    assert [(x["label"], x["what"]) for x in launchlog.notrec(tmp_path / "ccb")] == [("org.x", "launchd job org.x")]
    with store_both.down(tmp_path / "ccb"):
        launchlog.save_notrec(tmp_path / "ccb", [])                     # never keeps a Stop all from its work
        assert launchlog.notrec(tmp_path / "ccb") == []
    assert not os.path.exists(tmp_path / "ccb" / launchlog.NOTREC)
