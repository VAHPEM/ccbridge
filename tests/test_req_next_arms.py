# -*- coding: utf-8 -*-
"""A result's `next_arms` (validated, stored, `req show`) and the follow-up warning of an inconclusive REQ: in the
Factory's REQ item (`eureka_items`, tick / watch / board) and in a marked plan step's decision warnings; cleared by a
follow-up REQ or `req ack --none --no-follow-up WHY`; never shown once the chain used its follow-ups. Hermetic."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_eureka_cli import RULE, _file, _task, env, run  # noqa: E402,F401 - env is a fixture
from test_plan_decisions import DecisionsBase  # noqa: E402

from ccbridge import cli_watch, config, eureka_store as store, orch_decisions, orchestrator  # noqa: E402
from ccbridge import orch_board  # noqa: E402

ARMS = [{"name": "threshold", "value": 1.4, "why": "past the +10 target", "extra": "ignored"},
        {"name": "threshold-2", "value": 2.0}]


def _result(env, capsys, rj, q="Is new faster?", verdict="inconclusive"):
    """An experiment REQ through rule and analysis, then `req result --json` with `rj`. -> (REQ id, code, err)."""
    env.analysis["suggested_verdict"] = verdict
    t = _task(env)
    code, out, err = run(capsys, "req", "new", "--repo", env.repo, "--title", "t", "--kind", "experiment", "--question", q,
                         "--decision", "switch?", "--from-task", t, "--default", "keep")
    assert code == 0, err
    rid = out.split()[0]
    run(capsys, "req", "rule", rid, "--file", _file(env, "rule.json", json.dumps(RULE)))
    run(capsys, "eureka", "analyze", rid, "--runs", _file(env, "runs.jsonl", "{}\n"))
    code, _, err = run(capsys, "req", "result", rid, "--verdict", verdict, "--file", _file(env, "r.md", "noisy"),
                       "--json", _file(env, "r.json", json.dumps(rj)))
    return rid, code, err


def _warn(rid):
    items = [i for i in orchestrator.eureka_items(config.load(), "factory") if i["id"] == rid]
    return (items[0]["lines"].get("req:follow_up") if items else None)


def test_next_arms_stored_and_shown(env, capsys):
    rid, code, err = _result(env, capsys, {"verdict": "inconclusive", "next_arms": ARMS})
    assert code == 0, err
    d = store.read_req(rid)
    assert d["next_arms"] == [{"name": "threshold", "value": 1.4, "why": "past the +10 target"},
                              {"name": "threshold-2", "value": 2.0, "why": None}]
    assert json.loads((store.req_dir(rid) / "result.json").read_text())["next_arms"][0]["extra"] == "ignored"
    code, out, _ = run(capsys, "req", "show", rid)
    assert code == 0
    assert "next arm threshold = 1.4: past the +10 target" in out and "next arm threshold-2 = 2.0" in out
    assert json.loads(run(capsys, "req", "show", rid, "--json")[1])["next_arms"][1]["name"] == "threshold-2"


@pytest.mark.parametrize("arms", ["1.4", [{"value": 1}], [{"name": "  "}], [{"name": 3}], [3],
                                  [{"name": "t", "why": 7}]])
def test_bad_next_arms_refused(env, capsys, arms):
    rid, code, err = _result(env, capsys, {"next_arms": arms})
    assert code == 2 and "next_arms" in err
    assert store.read_req(rid)["state"] == "working" and not (store.req_dir(rid) / "result.md").exists()


def test_no_next_arms_key_no_warning(env, capsys):
    rid, code, err = _result(env, capsys, {"verdict": "inconclusive"})
    assert code == 0, err
    assert "next_arms" not in store.read_req(rid) and _warn(rid) is None


def test_warning_until_ack_records_a_reason(env, capsys):
    rid, code, err = _result(env, capsys, {"next_arms": ARMS})
    assert code == 0, err
    w = _warn(rid)
    assert w and w.startswith(f"{rid}: req_follow_up:") and "threshold=1.4, threshold-2=2.0" in w
    assert f"chain {rid} has 0 follow-up(s), limit 3" in w and f"ccbridge req new --follow-up {rid}" in w
    ack = ("req", "ack", rid, "--why", "keep the current threshold")
    code, _, err = run(capsys, *ack, "--none", "--no-follow-up", "short")
    assert code == 2 and "at least 8" in err and not store.read_req(rid).get("ack")
    code, _, err = run(capsys, *ack, "--task", _task(env), "--no-follow-up", "the target is out of reach")
    assert code == 2 and "--none" in err and not store.read_req(rid).get("ack")
    code, out, err = run(capsys, *ack, "--none", "--no-follow-up", "the target is out of reach")
    assert code == 0, err
    assert "no follow-up: the target is out of reach" in out
    assert store.read_req(rid)["ack"]["no_follow_up"] == "the target is out of reach" and _warn(rid) is None
    assert "no follow-up: the target is out of reach" in run(capsys, "req", "show", rid)[1]


def test_reason_added_to_an_ack_without_it_once(env, capsys):
    rid, code, err = _result(env, capsys, {"next_arms": ARMS})
    assert code == 0, err
    assert run(capsys, "req", "ack", rid, "--none", "--why", "keep the current threshold")[0] == 0
    assert _warn(rid)                                         # acked, no reason: still warned
    code, _, err = run(capsys, "req", "ack", rid, "--none", "--why", "x", "--no-follow-up", "nothing left to try")
    assert code == 0, err
    a = store.read_req(rid)["ack"]
    assert (a["why"], a["no_follow_up"]) == ("keep the current threshold", "nothing left to try") and _warn(rid) is None
    code, _, err = run(capsys, "req", "ack", rid, "--none", "--why", "x", "--no-follow-up", "nothing left, again")
    assert code == 2 and "already acked" in err


def test_follow_up_clears_and_a_canceled_one_brings_it_back(env, capsys):
    rid, code, err = _result(env, capsys, {"next_arms": ARMS})
    assert code == 0, err
    t = store.read_req(rid)["from_task"]
    code, out, err = run(capsys, "req", "new", "--repo", env.repo, "--title", "t", "--kind", "experiment", "--question", "Sweep?",
                         "--decision", "d", "--from-task", t, "--default", "keep", "--follow-up", rid)
    assert code == 0, err
    assert _warn(rid) is None
    assert run(capsys, "req", "cancel", out.split()[0], "--why", "asked the wrong way")[0] == 0
    assert _warn(rid)


def test_no_warning_once_the_chain_used_its_follow_ups(env, capsys):
    rid, code, err = _result(env, capsys, {"next_arms": ARMS})
    assert code == 0, err
    config.home().mkdir(parents=True, exist_ok=True)
    (config.home() / "config.json").write_text(json.dumps({"eureka_followups_max": 0}))
    assert _warn(rid) is None


def test_other_verdicts_never_warn(env, capsys):
    rid, code, err = _result(env, capsys, {"next_arms": ARMS}, verdict="adopt")
    assert code == 0, err
    assert store.read_req(rid)["next_arms"] and _warn(rid) is None


class TestPlanStep(DecisionsBase):
    def inconclusive(self, n):
        rid = self.req(n, state="completed")
        store.update_req(rid, lambda d: d.update(verdict="inconclusive", next_arms=[{"name": "t", "value": 1.6}]))
        return rid

    def test_plan_step_warning_tick_board_watch_then_cleared(self):
        rid = self.inconclusive(1)
        t, *_ = self.plan(f"- [ ] P1 measure the threshold\n  decision: {rid}\n")
        got = dict(orch_decisions.plan_warnings(t, [{"id": "P1", "title": "measure", "status": "todo"}]))
        key = f"decision:{t.id}:P1:req_follow_up"
        self.assertEqual(list(got), [key])
        self.assertIn(f"decision {t.id}: P1 is marked {rid}: req_follow_up: inconclusive, next arms t=1.6", got[key])
        out = self.tick_out()
        self.assertIn(f"{orch_board.named(t.id)}: 1 decision warning(s)", out)
        self.assertIn(f"P1 is marked {rid}: req_follow_up", out)
        self.assertIn(f"{orch_board.named(t.id)}: 1 decision warning(s)", self.ok("board"))
        lines = []
        cli_watch.watch(config.load(), rounds=2, window=False, out=lines.append, sleep=lambda s: None)
        self.assertEqual(len([ln for ln in lines if f"P1 is marked {rid}: req_follow_up" in ln]), 1, lines)
        self.ok("req", "ack", rid, "--none", "--why", "keep it as is", "--no-follow-up", "the guardrail broke at 1.4")
        self.assertEqual(orch_decisions.plan_warnings(t, [{"id": "P1", "title": "m", "status": "todo"}]), [])
        self.assertNotIn("decision warning", self.ok("board"))


@pytest.mark.parametrize("raw", ["Infinity", "NaN", "1e999"])
def test_bad_config_limit_never_breaks_the_warning(env, capsys, raw):
    """A broken eureka_followups_max falls back to the default in the warning path: tick / watch / board go on."""
    rid, code, err = _result(env, capsys, {"next_arms": ARMS})
    assert code == 0, err
    config.home().mkdir(parents=True, exist_ok=True)
    (config.home() / "config.json").write_text('{"eureka_followups_max": %s}' % raw)
    assert "limit 3 (eureka_followups_max)" in _warn(rid)


def test_no_follow_up_only_on_inconclusive_none_ack(env, capsys):
    """--no-follow-up: refused on a REQ whose verdict is not inconclusive and on a --task ack; req.json unchanged."""
    rid, code, err = _result(env, capsys, {"next_arms": ARMS}, verdict="adopt")
    assert code == 0, err
    before = store.read_req(rid)
    code, _, err = run(capsys, "req", "ack", rid, "--none", "--why", "not needed now", "--no-follow-up",
                       "nothing left to try")
    assert code == 2 and "inconclusive" in err and store.read_req(rid) == before
    rid, code, err = _result(env, capsys, {"next_arms": ARMS}, q="Second q?")
    assert code == 0, err
    assert run(capsys, "req", "ack", rid, "--task", _task(env), "--why", "the coach acts on it")[0] == 0
    before = store.read_req(rid)
    code, _, err = run(capsys, "req", "ack", rid, "--none", "--why", "x", "--no-follow-up", "nothing left to try")
    assert code == 2 and "--none ack" in err and store.read_req(rid) == before
    w = _warn(rid)                                             # acked to a task: only the follow-up is offered
    assert f"--follow-up {rid}" in w and "--no-follow-up" not in w
