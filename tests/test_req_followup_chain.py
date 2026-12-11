# -*- coding: utf-8 -*-
"""REQ chains (`orch_reqchain`): up to `eureka_followups_max` (default 3) follow-ups per chain open without Ve's words,
the next is refused naming the chain, its count and the limit; canceled ones do not count; a budget above the config
default still needs Ve's words. Through `cli.main`, hermetic (the `env` fixture of test_eureka_cli)."""
import json

import pytest

from ccbridge import cli, config, eureka_store as store, orch_reqchain
from test_eureka_cli import _inconclusive, env, run  # noqa: F401 - env is a fixture


def _follow(env, capsys, prev, q, *extra):
    t = store.read_req(prev)["from_task"]
    return run(capsys, "req", "new", "--repo", env.repo, "--title", "t", "--kind", "experiment", "--question", q, "--decision", "d?",
               "--from-task", t, "--default", "keep", "--follow-up", prev, *extra)


def _chain_of(env, capsys, n):
    """A root and n follow-ups in a line, each finished inconclusive. -> [root, f1, ..., fn]."""
    ids = [_inconclusive(env, capsys)[0]]
    for _ in range(n):
        ids.append(_inconclusive(env, capsys, ("--follow-up", ids[-1]))[0])
    return ids


def test_default_limit_is_three():
    assert config.DEFAULTS["eureka_followups_max"] == 3
    assert orch_reqchain.followups_max({}) == 3


def test_three_follow_ups_in_a_line_open_the_fourth_is_refused(env, capsys):
    ids = _chain_of(env, capsys, 3)                     # root + 3 follow-ups, none with Ve's words
    assert all(store.read_req(i)["approval"] is None for i in ids)
    assert [store.read_req(i)["follow_up_of"] for i in ids] == [None] + ids[:-1]
    n = len(store.all_reqs())
    code, _, err = _follow(env, capsys, ids[-1], "A fourth one?")
    assert code == 2 and len(store.all_reqs()) == n
    assert f"chain {ids[0]} has 3 follow-up(s) ({', '.join(ids[1:])}), limit 3 (eureka_followups_max)" in err
    assert "--approved-by ve --words" in err
    code, out, err = _follow(env, capsys, ids[-1], "A fourth one?", "--approved-by", "ve", "--words", "go on, last")
    assert code == 0, err
    d = store.read_req(out.split()[0])
    assert d["approval"]["words"] == "go on, last" and d["approval"]["for"][0].startswith(f"chain {ids[0]} has 3")


def test_chain_counts_from_any_member_and_skips_canceled(env, capsys):
    root, f1 = _chain_of(env, capsys, 1)
    code, out, err = _follow(env, capsys, root, "A sibling?")           # sibling of f1: same chain
    assert code == 0, err
    sib = out.split()[0]
    assert orch_reqchain.chain(sib, store.all_reqs()) == (root, sorted([f1, sib], key=lambda i: int(i[4:])))
    assert run(capsys, "req", "cancel", sib, "--why", "asked the wrong way")[0] == 0
    assert orch_reqchain.chain(f1, store.all_reqs()) == (root, [f1])
    code, out, err = _follow(env, capsys, f1, "Second?")
    assert code == 0, err
    code, out, err = _follow(env, capsys, root, "Third?")
    assert code == 0, err
    code, _, err = _follow(env, capsys, f1, "Fourth?")
    assert code == 2 and f"chain {root} has 3 follow-up(s)" in err


def test_config_limit_applies(env, capsys, monkeypatch):
    home = config.home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({"eureka_followups_max": 1}))
    root, f1 = _chain_of(env, capsys, 1)
    code, _, err = _follow(env, capsys, f1, "Second?")
    assert code == 2 and f"chain {root} has 1 follow-up(s) ({f1}), limit 1" in err
    (home / "config.json").write_text(json.dumps({"eureka_followups_max": -1}))
    code, _, err = _follow(env, capsys, f1, "Second?")
    assert code == 2 and "eureka_followups_max must be a whole number >= 0" in err


def test_budget_above_default_still_needs_ve_inside_the_limit(env, capsys):
    root = _inconclusive(env, capsys)[0]
    code, _, err = _follow(env, capsys, root, "Bigger?", "--budget-sessions", "7")
    assert code == 2 and "the budget is above the config default" in err and "chain" not in err
    code, out, err = _follow(env, capsys, root, "Bigger?", "--budget-sessions", "7", "--approved-by", "ve",
                             "--words", "ok")
    assert code == 0, err
    assert store.read_req(out.split()[0])["approval"]["for"] == ["the budget is above the config default"]


def test_req_new_help_names_the_chain_limit(capsys):
    with pytest.raises(SystemExit):
        cli.main(["req", "new", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "eureka_followups_max (3) follow-ups" in text and "canceled ones not counted" in text


@pytest.mark.parametrize("raw", ["Infinity", "-Infinity", "NaN", "1e999", "2.5", "true"])
def test_config_limit_infinity_refused(env, capsys, raw):
    """json.load reads Infinity / NaN / 1e999: refused like any bad value, never an OverflowError traceback."""
    home = config.home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text('{"eureka_followups_max": %s}' % raw)
    with pytest.raises(orch_reqchain.OrchestratorError):
        orch_reqchain.followups_max(config.load())
    root = _inconclusive(env, capsys)[0]
    code, _, err = _follow(env, capsys, root, "Next?")
    assert code == 2 and "eureka_followups_max must be a whole number >= 0" in err and "Traceback" not in err
