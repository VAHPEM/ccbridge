# -*- coding: utf-8 -*-
"""The `goal`, `req` and `eureka` commands through `cli.main`: argparse, printed lines, exit codes (0 / 1 / 2), and the
REQ rules (docs/design/EUREKA.md "Contracts"). Seams: `orch_reqs._open_pane` and `orch_reqs._analyze` are patched,
`eureka_pane` is a fake module: no board server, no pane, no real analysis. Hermetic: scratch CCBRIDGE_HOME."""
import json
import os
import subprocess
import sys
import types

import pytest

import ccbridge
from ccbridge import cli, eureka_store as store, orch_reqs, tasks
from test_eureka_store import BRIEF

RULE = {"primary": {"metric": "wall_s", "direction": "lower", "min_effect": "10%"},
        "guardrails": [{"metric": "fail_rate", "direction": "lower", "max_regression": 0.02}],
        "min_runs_per_arm": 3, "arms": ["base", "new"], "baseline_arm": "base", "confidence": 0.95, "seed": 7,
        "task_set": "smoke",
        "hypotheses": [{"id": "H1", "text": "new is faster", "kept": True, "why": "the profile shows it"}]}


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "a").write_text("1")
    _git(repo, "add", "a")
    _git(repo, "commit", "-qm", "one")
    first = _git(repo, "rev-parse", "HEAD")
    (repo / "a").write_text("2")
    _git(repo, "commit", "-qam", "two")
    calls = []
    monkeypatch.setattr(orch_reqs, "_open_pane", lambda cfg, r, owner=None: calls.append(r) or "Eureka pane of repo: running")
    analysis = {"suggested_verdict": "adopt", "primary": {"metric": "wall_s", "baseline": "base", "vs": {}},
                "guardrails": [], "min_runs_ok": True, "aa": False, "best_arm": "new", "reasons": ["ok"]}
    monkeypatch.setattr(orch_reqs, "_analyze", lambda rule, text: dict(analysis))
    return types.SimpleNamespace(repo=str(repo), real=os.path.realpath(repo), first=first,
                                 head=_git(repo, "rev-parse", "HEAD"), panes=calls, analysis=analysis, tmp=tmp_path)


def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, out, err


def _file(env, name, text):
    p = env.tmp / name
    p.write_text(text if isinstance(text, str) else json.dumps(text))
    return p


def _locked_goal(env, capsys):
    run(capsys, "goal", "new", "--repo", env.repo, "--title", "T")
    run(capsys, "goal", "brief", "G-1", "--file", _file(env, "brief.md", BRIEF))
    assert run(capsys, "goal", "lock", "G-1", "--approved-by", "ve", "--words", "ok", "--exit", "research")[0] == 0
    return "G-1"


def _task(env, **data):
    return tasks.new_task("factory task", repo=env.real, **data).id


def _experiment(env, capsys, question="Is new faster?"):
    t = _task(env)
    code, out, err = run(capsys, "req", "new", "--repo", env.repo, "--title", "t", "--kind", "experiment", "--question", question,
                         "--decision", "switch?", "--from-task", t, "--default", "keep current")
    assert code == 0, err
    return out.split()[0] if out.startswith("REQ-") else out.split()[1]


# --- goal ---------------------------------------------------------------------------------------
def test_goal_commands(env, capsys, monkeypatch):
    code, out, _ = run(capsys, "goal", "new", "--repo", env.repo, "--title", "Fewer stalls")
    assert code == 0 and out.startswith("goal G-1 created (drafting) · dir ")
    assert run(capsys, "goal", "new", "--repo", str(env.tmp / "none"), "--title", "x")[0] == 2
    code, out, _ = run(capsys, "goal", "note", "g-1", "--q", "Who?", "--a", "Ve")
    assert (code, out.strip()) == (0, "noted on G-1 (1 Q/A)")
    assert run(capsys, "goal", "note", "G-1", "--q", "Who?", "--a", " ")[0] == 2
    no_cov = BRIEF[:BRIEF.index("## Coverage")]
    code, out, _ = run(capsys, "goal", "brief", "G-1", "--file", _file(env, "b.md", no_cov))
    assert code == 0 and out.startswith("brief of G-1 replaced (sha256 ") and len(out.split("sha256 ")[1]) == 14
    code, _, err = run(capsys, "goal", "lock", "G-1", "--approved-by", "ve", "--words", "ok", "--exit", "research")
    assert code == 2 and "missing section: Coverage" in err
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(read=lambda: BRIEF))
    assert run(capsys, "goal", "brief", "G-1", "--file", "-")[0] == 0
    with pytest.raises(SystemExit) as e:
        cli.main(["goal", "lock", "G-1", "--approved-by", "claude", "--words", "ok", "--exit", "research"])
    assert e.value.code == 2
    code, out, _ = run(capsys, "goal", "lock", "G-1", "--approved-by", "ve", "--words", "chốt", "--exit", "research")
    assert code == 0 and out.startswith("G-1 locked · brief sha256 ") and len(out.split()[-1]) == 64
    assert run(capsys, "goal", "lock", "G-1", "--approved-by", "ve", "--words", "x", "--exit", "research")[0] == 2
    assert run(capsys, "goal", "brief", "G-1", "--file", _file(env, "c.md", BRIEF))[0] == 2
    assert run(capsys, "goal", "note", "G-1", "--q", "q", "--a", "a")[0] == 2
    code, out, _ = run(capsys, "goal", "show", "G-1")
    assert code == 0 and "G-1 locked" in out and "clarifications: 1 Q/A" in out and "REQs: none" in out
    code, out, _ = run(capsys, "goal", "show", "G-1", "--json")
    assert json.loads(out)["approval_words"] == "chốt"
    assert run(capsys, "goal", "show", "G-9")[0] == 2
    code, out, _ = run(capsys, "goal", "new", "--repo", env.repo, "--title", "Again", "--supersedes", "G-1")
    assert code == 0 and "G-1 superseded by G-2" in out
    assert run(capsys, "goal", "new", "--repo", env.repo, "--title", "x", "--supersedes", "G-1")[0] == 2
    assert run(capsys, "goal", "new", "--repo", env.repo, "--title", "x", "--supersedes", "G-77")[0] == 2
    code, out, _ = run(capsys, "goal", "list", "--repo", env.repo)
    assert out.splitlines() == ["G-1 superseded repo T".replace(" T", " Fewer stalls"), "G-2 drafting repo Again"]
    assert json.loads(run(capsys, "goal", "list", "--json")[1])[1]["id"] == "G-2"


@pytest.mark.parametrize("cat", ["data", "integration"])
def test_goal_lock_refuses_missing_or_absent_coverage(env, capsys, cat):
    run(capsys, "goal", "new", "--repo", env.repo, "--title", "T")
    line = next(ln for ln in BRIEF.splitlines() if ln.startswith(f"- {cat}:"))
    for text, why in ((BRIEF.replace(line, f"- {cat}: Missing"), f"{cat} is Missing"),
                      (BRIEF.replace(line + "\n", ""), f"{cat} absent")):
        run(capsys, "goal", "brief", "G-1", "--file", _file(env, "b.md", text))
        code, _, err = run(capsys, "goal", "lock", "G-1", "--approved-by", "ve", "--words", "ok", "--exit", "research")
        assert code == 2 and why in err
    assert store.read_goal("G-1")["state"] == "drafting"


# --- req new ------------------------------------------------------------------------------------
def test_req_new_discovery_needs_a_locked_goal(env, capsys):
    base = ("req", "new", "--repo", env.repo, "--title", "t", "--kind", "discovery", "--question", "What?", "--decision", "build?")
    code, _, err = run(capsys, *base)
    assert code == 2 and "locked goal" in err
    run(capsys, "goal", "new", "--repo", env.repo, "--title", "T")
    assert run(capsys, *base, "--goal", "G-1")[0] == 2                     # drafting
    assert run(capsys, *base, "--goal", "G-5")[0] == 2                     # unknown
    run(capsys, "goal", "brief", "G-1", "--file", _file(env, "b.md", BRIEF))
    run(capsys, "goal", "lock", "G-1", "--approved-by", "ve", "--words", "ok", "--exit", "research")
    code, out, _ = run(capsys, *base, "--goal", "G-1")
    lines = out.splitlines()
    assert code == 0 and lines[:2] == ["REQ-1 created (submitted)", "Eureka pane of repo: running"]
    assert len(lines) == 3 and "REQ-1 has no plan in its name" in lines[2]
    d = store.read_req("REQ-1")
    assert (d["state"], d["goal"], d["base"], d["budget"]) == ("submitted", "G-1", env.head,
                                                               {"sessions": 6, "usd": 20.0})
    assert d["history"][0]["to"] == "submitted" and d["history"][0]["actor"] == "factory"
    assert env.panes == [env.real]
    assert "REQs: REQ-1" in run(capsys, "goal", "show", "G-1")[1]


def test_req_new_experiment_rules(env, capsys):
    t = _task(env)
    base = ("req", "new", "--repo", env.repo, "--title", "t", "--kind", "experiment", "--question", "Faster?", "--decision", "d")
    code, _, err = run(capsys, *base, "--from-task", t)
    assert code == 2 and "--default" in err
    assert run(capsys, *base, "--default", "keep")[0] == 2                 # no anchor
    assert run(capsys, *base, "--from-task", "nosuchtask", "--default", "keep")[0] == 2
    code, _, err = run(capsys, *base, "--from-task", t, "--default", "keep", "--base", "deadbeef")
    assert code == 2 and "not a commit" in err
    assert run(capsys, *base, "--from-task", t, "--default", "keep", "--budget-sessions", "0")[0] == 2
    assert run(capsys, *base, "--from-task", t, "--default", "keep", "--budget-usd", "-1")[0] == 2
    assert run(capsys, *base, "--from-task", t, "--default", "keep", "--blocks", "nosuch")[0] == 2
    assert run(capsys, "req", "new", "--repo", str(env.tmp), *base[4:], "--from-task", t, "--default", "k")[0] == 2
    assert store.all_reqs() == []
    code, out, _ = run(capsys, *base, "--from-task", t, "--default", "keep", "--base", env.first[:10],
                       "--budget-sessions", "2", "--budget-usd", "3.5", "--blocks", t)
    assert code == 0 and out.startswith("REQ-1 created (submitted)")
    d = store.read_req("REQ-1")
    assert (d["base"], d["budget"], d["from_task"], d["blocks"], d["default"]) == (
        env.first, {"sessions": 2, "usd": 3.5}, t, [t], "keep")


def test_req_new_duplicate_key_is_idempotent(env, capsys):
    t = _task(env)
    base = ("req", "new", "--repo", env.repo, "--title", "t", "--kind", "experiment", "--decision", "d", "--from-task", t,
            "--default", "keep")
    assert run(capsys, *base, "--question", "Is  new faster?")[0] == 0
    code, out, _ = run(capsys, *base, "--question", "is new   FASTER? ")
    assert code == 0 and out.splitlines() == ["existing REQ-1 (submitted)", "Eureka pane of repo: running"]
    assert [r["id"] for r in store.all_reqs()] == ["REQ-1"]
    assert env.panes == [env.real, env.real]                     # the pane is ensured each time (idempotent there)
    assert run(capsys, "req", "cancel", "REQ-1", "--why", "changed my mind")[0] == 0
    code, out, _ = run(capsys, *base, "--question", "Is new faster?")
    assert code == 0 and out.startswith("REQ-2 created")


def test_req_new_pane_warning_still_creates(env, capsys, monkeypatch):
    fake = types.ModuleType("ccbridge.eureka_pane")

    class PaneError(Exception):
        pass

    def ensure_open(cfg, repo, pid=7):
        raise PaneError("board server not reachable")
    fake.PaneError, fake.ensure_open = PaneError, ensure_open
    monkeypatch.setitem(sys.modules, "ccbridge.eureka_pane", fake)
    monkeypatch.setattr(ccbridge, "eureka_pane", fake, raising=False)
    monkeypatch.setattr(orch_reqs, "_open_pane", _REAL_OPEN_PANE)
    rid = _experiment(env, capsys)
    assert rid == "REQ-1"
    assert orch_reqs._open_pane({}, env.real).startswith("WARNING: no Eureka pane: board server not reachable (")


_REAL_OPEN_PANE = orch_reqs._open_pane


# --- transitions --------------------------------------------------------------------------------
def test_req_new_fast_takes_steps_away(env, capsys):
    base = ("req", "new", "--repo", env.repo, "--title", "t", "--question", "How fast?", "--decision", "d")
    assert run(capsys, *base)[0] == 2                                       # without --fast: --kind as before
    assert run(capsys, *base, "--fast", "--kind", "discovery")[0] == 2 and store.all_reqs() == []
    code, out, err = run(capsys, *base, "--fast")
    assert code == 0 and out.startswith("REQ-1 created (submitted)"), err
    d = store.read_req("REQ-1")
    assert (d["fast"], d["kind"], d["budget"]) == (True, "experiment", {"sessions": 2, "usd": 5.0})
    assert run(capsys, *base, "--fast")[1].startswith("existing REQ-1")
    assert "(fast)" in run(capsys, "req", "show", "REQ-1")[1]
    run(capsys, "req", "take", "REQ-1")
    code, _, err = run(capsys, "req", "rule", "REQ-1", "--file", _file(env, "rule.json", RULE))
    assert code == 2 and "fast request" in err
    short = "It takes 3 s.\n\n- **Measured:** wall time, 3.1 s\nOn: commit abc, one machine\nRuns: 5\n"
    give = lambda verdict, text: run(capsys, "req", "result", "REQ-1", "--verdict", verdict, "--file", _file(env, "r.md", text))  # noqa: E731
    code, _, err = give("adopt", short + "Unknown:\n")
    assert code == 2 and "Unknown" in err and "Measured" not in err
    code, _, err = give("inconclusive", short + "Unknown: under load\n")
    assert code == 2 and "Next request" in err and store.read_req("REQ-1")["state"] == "working"
    code, _, err = give("inconclusive", short + "Unknown: under load\nNext request: how fast under load, 1 to 8 jobs?\n")
    assert code == 0, err
    assert store.read_req("REQ-1")["verdict"] == "inconclusive"
    code, out, err = run(capsys, *base, "--kind", "experiment", "--from-task", _task(env), "--default", "keep")
    assert code == 0 and out.startswith("REQ-2 created"), err               # the normal request of the same question


def test_req_new_fast_refuses_a_large_budget(env, capsys):
    base = ("req", "new", "--repo", env.repo, "--title", "t", "--question", "Which of 5?", "--decision", "d", "--fast")
    for extra in (("--budget-sessions", "60", "--budget-usd", "500"), ("--budget-sessions", "3"), ("--budget-usd", "5.01")):
        code, _, err = run(capsys, *base, *extra)
        assert code == 2 and "at most 2 sessions and 5.0 USD" in err and "without --fast" in err
    assert run(capsys, *base, "--budget-usd", "nan")[0] == 2
    assert store.all_reqs() == [] and env.panes == []
    code, _, err = run(capsys, *base, "--budget-sessions", "2", "--budget-usd", "5")       # the limit itself
    assert code == 0, err
    assert store.read_req("REQ-1")["budget"] == {"sessions": 2, "usd": 5.0}


def test_req_new_fast_keeps_an_open_normal_req(env, capsys):
    rid = _experiment(env, capsys)
    ask = ("req", "new", "--repo", env.repo, "--title", "t", "--decision", "d", "--fast", "--question")
    for extra in ((), ("--from-task", _task(env)), ("--base", env.head)):   # the anchor of the normal one does not matter
        code, out, err = run(capsys, *ask, "is NEW  faster?", *extra)
        assert code == 0 and out.startswith(f"existing {rid} (submitted"), err
    assert [r["id"] for r in store.all_reqs()] == [rid]
    assert run(capsys, *ask, "Is new faster?", "--base", env.first)[1].startswith("REQ-2 created")   # asked of another commit
    assert run(capsys, *ask, "Is old faster?")[1].startswith("REQ-3 created")
    assert run(capsys, "req", "cancel", rid, "--why", "changed my mind")[0] == 0
    assert run(capsys, *ask, "Is new faster?")[1].startswith("REQ-4 created")                # no normal one is open


def test_req_transitions_through_the_cli(env, capsys):
    rid = _experiment(env, capsys)
    assert run(capsys, "req", "reply", rid, "--answer", "x")[0] == 2           # submitted: nothing asked
    assert run(capsys, "req", "take", rid)[1].strip() == f"{rid} working"
    assert run(capsys, "req", "take", rid)[0] == 2
    assert run(capsys, "req", "reject", rid, "--why", "unanswerable")[0] == 2  # only from submitted
    assert run(capsys, "req", "ask", rid, "--question", "Which task set?")[1].strip() == f"{rid} input_required"
    assert run(capsys, "req", "take", rid)[0] == 2                          # take only from submitted
    assert run(capsys, "req", "reply", rid, "--answer", "smoke")[1].strip() == f"{rid} working"
    d = store.read_req(rid)
    assert d["input"][0]["question"] == "Which task set?" and d["input"][0]["answer"] == "smoke"
    assert run(capsys, "req", "fail", rid, "--why", "no data")[1].strip() == f"{rid} failed"
    assert run(capsys, "req", "cancel", rid, "--why", "late")[0] == 2           # terminal is final
    assert [h["actor"] for h in store.read_req(rid)["history"]] == ["factory", "eureka", "eureka", "factory",
                                                                     "eureka"]
    rid2 = _experiment(env, capsys, "Second?")
    assert run(capsys, "req", "reject", rid2, "--why", "unanswerable")[1].strip() == f"{rid2} rejected"
    assert run(capsys, "req", "take", "REQ-99")[0] == 2


# --- rule ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("bad, why", [
    ({"arms": ["a"]}, "arms"), ({"arms": ["a", "a"]}, "arms"), ({"baseline_arm": "x"}, "baseline_arm"),
    ({"min_runs_per_arm": 1}, "min_runs_per_arm"), ({"min_runs_per_arm": True}, "min_runs_per_arm"),
    ({"confidence": 1}, "confidence"), ({"seed": "7"}, "seed"), ({"task_set": ""}, "task_set"),
    ({"primary": {"metric": "m", "direction": "up", "min_effect": 1}}, "direction"),
    ({"primary": {"metric": "m", "direction": "lower", "min_effect": "ten%"}}, "min_effect"),
    ({"guardrails": [{"metric": "g", "direction": "lower"}]}, "max_regression"),
    ({"extra": 1}, "unknown key extra")])
def test_req_rule_schema_refusals(env, capsys, bad, why):
    rid = _experiment(env, capsys)
    code, _, err = run(capsys, "req", "rule", rid, "--file", _file(env, "rule.json", dict(RULE, **bad)))
    assert code == 2 and why in err
    assert store.read_req(rid)["rule_sha256"] is None


def test_req_rule_locks_once(env, capsys):
    rid = _experiment(env, capsys)
    assert run(capsys, "req", "rule", rid, "--file", _file(env, "r.json", "{not json"))[0] == 2
    text = json.dumps(RULE)
    code, out, _ = run(capsys, "req", "rule", rid, "--file", _file(env, "rule.json", text))
    assert code == 0 and out.strip() == f"rule of {rid} locked (sha256 {store.sha256_text(text)})"
    d = store.read_req(rid)
    assert d["state"] == "working" and d["history"][-1]["why"] == "rule locked"     # rule implies take
    assert store.on() or oct(os.stat(store.req_dir(rid) / "rule.json").st_mode & 0o777) == "0o444"
    code, _, err = run(capsys, "req", "rule", rid, "--file", _file(env, "rule.json", text))
    assert code == 2 and "already locked" in err
    run(capsys, "req", "cancel", rid, "--why", "stop it")
    rid3 = _experiment(env, capsys, "third")
    run(capsys, "req", "cancel", rid3, "--why", "stop it")
    assert run(capsys, "req", "rule", rid3, "--file", _file(env, "rule.json", text))[0] == 2      # not open


def _discovery(env, capsys):
    if not (store.root() / "goals" / "G-1").exists():
        _locked_goal(env, capsys)
    code, out, _ = run(capsys, "req", "new", "--repo", env.repo, "--title", "t", "--kind", "discovery", "--question",
                       "What to build?", "--goal", "G-1", "--decision", "d")
    return out.split()[0] if out.startswith("REQ-") else out.split()[1]


# --- analyze and result -------------------------------------------------------------------------
def _ruled(env, capsys):
    rid = _experiment(env, capsys)
    run(capsys, "req", "rule", rid, "--file", _file(env, "rule.json", json.dumps(RULE)))
    return rid


def test_eureka_analyze(env, capsys, monkeypatch):
    rid = _experiment(env, capsys)
    runs = _file(env, "runs.jsonl", '{"arm": "base", "task": "t", "run": 1, "metrics": {"wall_s": 1}}\n')
    code, _, err = run(capsys, "eureka", "analyze", rid, "--runs", runs)
    assert code == 2 and "no locked rule" in err
    run(capsys, "req", "rule", rid, "--file", _file(env, "rule.json", json.dumps(RULE)))

    def malformed(rule, text):
        raise ValueError("line 2: not JSON")
    monkeypatch.setattr(orch_reqs, "_analyze", malformed)
    code, _, err = run(capsys, "eureka", "analyze", rid, "--runs", runs)
    assert code == 2 and "line 2" in err and store.text(rid, "analysis.json") is None
    monkeypatch.setattr(orch_reqs, "_analyze", lambda rule, text: dict(env.analysis, seen=rule))
    code, out, _ = run(capsys, "eureka", "analyze", rid, "--runs", runs)
    assert code == 0 and out.splitlines()[-1] == "suggested_verdict: adopt"
    a = json.loads(store.text(rid, "analysis.json"))
    d = store.read_req(rid)
    assert a["rule_sha256"] == d["rule_sha256"] and a["seen"] == RULE
    assert a["runs_sha256"] == store.sha256_text(runs.read_text())
    assert d["analysis_sha256"] == store.sha256_text(store.text(rid, "analysis.json").decode())
    assert json.loads(run(capsys, "eureka", "analyze", rid, "--runs", runs, "--json")[1])["best_arm"] == "new"


def test_req_result_refusals_and_override(env, capsys):
    md = _file(env, "result.md", "new is faster")
    rid = _experiment(env, capsys)
    res = ("req", "result", rid, "--file", md, "--verdict")
    code, _, err = run(capsys, *res, "adopt")
    assert code == 2 and "no locked rule" in err
    run(capsys, "req", "rule", rid, "--file", _file(env, "rule.json", json.dumps(RULE)))
    code, _, err = run(capsys, *res, "adopt")
    assert code == 2 and "no analysis" in err
    runs = _file(env, "runs.jsonl", "{}\n")
    run(capsys, "eureka", "analyze", rid, "--runs", runs)
    # an analysis made against another rule (sha recorded consistently, so only the rule sha differs)
    good = store.text(rid, "analysis.json").decode()
    other = json.dumps(dict(json.loads(good), rule_sha256="0" * 64))
    store.update_req(rid, lambda d: (store.put_text(rid, "analysis.json", other), d.update(analysis_sha256=store.sha256_text(other))))
    code, _, err = run(capsys, *res, "adopt")
    assert code == 2 and "another rule" in err
    run(capsys, "eureka", "analyze", rid, "--runs", runs)
    store.update_req(rid, lambda d: store.put_text(rid, "analysis.json", good.replace("adopt", "reject")))      # edited behind the store's back
    assert "does not match" in run(capsys, *res, "reject")[2]
    run(capsys, "eureka", "analyze", rid, "--runs", runs)
    code, _, err = run(capsys, *res, "reject")
    assert code == 2 and "suggests adopt" in err
    assert run(capsys, *res, "reject", "--override")[0] == 2                 # --override without --why
    assert run(capsys, *res, "reject", "--why", "long enough reason")[0] == 2  # --why without --override
    code, _, err = run(capsys, *res, "reject", "--override", "--why", "short")
    assert code == 2 and "at least" in err
    assert store.read_req(rid)["state"] == "working" and store.text(rid, "result.md") is None
    rj = _file(env, "result.json", {"verdict": "reject", "summary": "s", "predictions": []})
    code, out, _ = run(capsys, *res, "reject", "--override", "--why", "guardrail noise seen", "--json", rj)
    assert code == 0 and out.strip() == f"{rid} completed verdict reject (override)"
    d = store.read_req(rid)
    assert d["override"] == {"why": "guardrail noise seen", "suggested": "adopt"} and d["verdict"] == "reject"
    assert store.text(rid, "result.md") == b"new is faster"
    assert json.loads(store.text(rid, "result.json"))["verdict"] == "reject"
    assert run(capsys, *res, "reject")[0] == 2                                # completed is final


def test_req_result_matching_verdict_and_discovery(env, capsys):
    md = _file(env, "result.md", "spec")
    rid = _ruled(env, capsys)
    run(capsys, "eureka", "analyze", rid, "--runs", _file(env, "runs.jsonl", "{}\n"))
    bad_json = _file(env, "result.json", {"verdict": "reject"})
    assert run(capsys, "req", "result", rid, "--verdict", "adopt", "--file", md, "--json", bad_json)[0] == 2
    code, out, _ = run(capsys, "req", "result", rid, "--verdict", "adopt", "--file", md)
    assert code == 0 and out.strip() == f"{rid} completed verdict adopt" and store.read_req(rid)["override"] is None
    disc = _discovery(env, capsys)
    code, out, _ = run(capsys, "req", "result", disc, "--verdict", "adopt", "--file", md)
    assert code == 0 and store.read_req(disc)["state"] == "completed"


def test_discovery_rule_locks_and_gates_result(env, capsys):
    md = _file(env, "result.md", "spec")
    disc = _discovery(env, capsys)
    text = json.dumps(RULE)
    code, out, err = run(capsys, "req", "rule", disc, "--file", _file(env, "rule.json", text))   # C2: allowed now
    assert code == 0, err
    assert store.read_req(disc)["rule_sha256"] == store.sha256_text(text) and store.read_req(disc)["state"] == "working"
    code, _, err = run(capsys, "req", "result", disc, "--verdict", "adopt", "--file", md)
    assert code == 2 and "no analysis" in err                                  # a stats rule: the same checks
    env.analysis["suggested_verdict"] = "reject"
    run(capsys, "eureka", "analyze", disc, "--runs", _file(env, "runs.jsonl", "{}\n"))
    code, _, err = run(capsys, "req", "result", disc, "--verdict", "adopt", "--file", md)
    assert code == 2 and "suggests reject" in err
    code, out, err = run(capsys, "req", "result", disc, "--verdict", "reject", "--file", md)
    assert code == 0, err
    assert store.read_req(disc)["verdict"] == "reject"


def test_discovery_rule_judgment_needs_evidence(env, capsys):
    md = _file(env, "result.md", "spec")
    disc = _discovery(env, capsys)
    rule = dict(RULE, method="judgment")
    assert run(capsys, "req", "rule", disc, "--file", _file(env, "rule.json", json.dumps(rule)))[0] == 0
    code, _, err = run(capsys, "req", "result", disc, "--verdict", "adopt", "--file", md)
    assert code == 2 and "--evidence" in err
    ev = _file(env, "judgment.md", "two prototypes shown to Ve; he chose B")
    code, _, err = run(capsys, "req", "result", disc, "--verdict", "adopt", "--file", md, "--evidence", ev)
    assert code == 0, err
    assert (store.req_dir(disc) / "evidence" / "judgment.md").read_text() == "two prototypes shown to Ve; he chose B"


def test_inconclusive_after_continue(env, capsys):
    md = _file(env, "result.md", "stopped on budget")
    env.analysis["suggested_verdict"] = "continue"
    rid = _ruled(env, capsys)
    run(capsys, "eureka", "analyze", rid, "--runs", _file(env, "runs.jsonl", "{}\n"))
    for v in ("adopt", "reject"):                                              # adopt / reject need the analysis
        code, _, err = run(capsys, "req", "result", rid, "--verdict", v, "--file", md)
        assert code == 2 and "says continue" in err
    code, out, err = run(capsys, "req", "result", rid, "--verdict", "inconclusive", "--file", md)
    assert code == 0, err
    d = store.read_req(rid)
    assert (d["state"], d["verdict"], d["override"]) == ("completed", "inconclusive", None)
    env.analysis["suggested_verdict"] = "inconclusive"                        # inconclusive suggested: as before
    rid2 = _ruled(env, capsys)
    run(capsys, "eureka", "analyze", rid2, "--runs", _file(env, "runs.jsonl", "{}\n"))
    assert run(capsys, "req", "result", rid2, "--verdict", "adopt", "--file", md)[0] == 2
    assert run(capsys, "req", "result", rid2, "--verdict", "inconclusive", "--file", md)[0] == 0


# --- ack, observe, list, show -------------------------------------------------------------------
def test_req_ack_once(env, capsys):
    rid = _experiment(env, capsys)
    t = _task(env)
    eur = _task(env, req=rid)
    assert run(capsys, "req", "ack", rid, "--task", t, "--why", "go")[0] == 2           # not terminal
    with pytest.raises(SystemExit):
        cli.main(["req", "ack", rid, "--why", "x"])                                        # --task or --none required
    capsys.readouterr()
    run(capsys, "req", "cancel", rid, "--why", "not needed")
    code, _, err = run(capsys, "req", "ack", rid, "--task", eur, "--why", "go")
    assert code == 2 and "Eureka task" in err
    code, out, _ = run(capsys, "req", "ack", rid, "--task", t, "--why", "acting on it")
    assert code == 0 and out.strip() == f"{rid} acked: task {t}: acting on it"
    ack = store.read_req(rid)["ack"]
    code, _, err = run(capsys, "req", "ack", rid, "--none", "--why", "again")
    assert code == 2 and f"already acked {ack['at']}: task {t}: acting on it" in err
    assert store.read_req(rid)["ack"] == ack
    assert f"req ack {rid}" in tasks.resolve(t).read("decisions.md")
    rid2 = _experiment(env, capsys, "other")
    run(capsys, "req", "fail", rid2, "--why", "x")
    assert run(capsys, "req", "ack", rid2, "--none", "--why", "nothing to do")[1].strip() == f"{rid2} acked: none: " \
                                                                                              "nothing to do"
    assert store.read_req(rid2)["ack"]["none"] is True


def test_req_observe(env, capsys):
    rid = _ruled(env, capsys)
    obs = ("req", "observe", rid, "--metric", "wall_s", "--value", "12.5")
    code, _, err = run(capsys, *obs)
    assert code == 2 and "completed" in err
    run(capsys, "eureka", "analyze", rid, "--runs", _file(env, "runs.jsonl", "{}\n"))
    run(capsys, "req", "result", rid, "--verdict", "adopt", "--file", _file(env, "r.md", "x"))
    t = _task(env)
    assert run(capsys, *obs, "--task", t)[0] == 0
    assert run(capsys, *obs[:-1], "nan")[0] == 2
    lines = store.shown_text(rid, "observations.jsonl").splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["value"] == 12.5 and json.loads(lines[0])["task"] == t


def test_req_list_and_show(env, capsys):
    rid = _experiment(env, capsys)
    rid2 = _experiment(env, capsys, "second")
    run(capsys, "req", "cancel", rid2, "--why", "not needed")
    out = run(capsys, "req", "list")[1].splitlines()
    assert out[0].startswith(f"{rid} submitted experiment repo \"Is new faster?\"")
    assert out[1].endswith("(ack pending)")
    assert run(capsys, "req", "list", "--open")[1].splitlines() == out[:1]
    assert run(capsys, "req", "list", "--repo", str(env.tmp))[1].strip() == "no REQs"
    assert len(json.loads(run(capsys, "req", "list", "--json")[1])) == 2
    code, out, _ = run(capsys, "req", "show", rid)
    assert code == 0 and f"{rid} submitted · experiment · {env.real}" in out and ("files: req.json" in out or store.on())
    assert json.loads(run(capsys, "req", "show", rid, "--json")[1])["key"] == store.read_req(rid)["key"]
    assert run(capsys, "req", "show", "REQ-42")[0] == 2


# --- eureka open / close ------------------------------------------------------------------------
@pytest.fixture
def pane(monkeypatch):
    fake = types.ModuleType("ccbridge.eureka_pane")

    class PaneError(Exception):
        pass
    fake.PaneError, fake.calls, fake.fail = PaneError, [], None

    def ensure_open(cfg, repo, pid=7):
        fake.calls.append(("open", repo))
        if fake.fail:
            raise PaneError(fake.fail)
        return "running"

    def close(cfg, repo, pid=7):
        fake.calls.append(("close", repo))
        return "closed"
    fake.ensure_open, fake.close, fake.mine = ensure_open, close, lambda r, pid=None: True
    monkeypatch.setitem(sys.modules, "ccbridge.eureka_pane", fake)
    monkeypatch.setattr(ccbridge, "eureka_pane", fake, raising=False)
    return fake


def test_eureka_open_close(env, capsys, pane):
    code, out, _ = run(capsys, "eureka", "open", "--repo", env.repo)
    assert (code, out.strip()) == (0, "Eureka pane of repo: running")
    pane.fail = "board server not reachable"
    code, _, err = run(capsys, "eureka", "open", "--repo", env.repo)
    assert code == 1 and "board server not reachable" in err
    assert run(capsys, "eureka", "open", "--repo", str(env.tmp / "nope"))[0] == 2
    rid = _experiment(env, capsys)
    code, _, err = run(capsys, "eureka", "close", "--repo", env.repo)
    assert code == 2 and rid in err and ("close", env.real) not in pane.calls
    code, out, _ = run(capsys, "eureka", "close", "--repo", env.repo, "--force")
    assert (code, out.strip()) == (0, "Eureka pane of repo: closed")
    run(capsys, "req", "cancel", rid, "--why", "not needed")
    assert run(capsys, "eureka", "close", "--repo", env.repo)[0] == 0


# --- Round 2: goal exit ---------------------------------------------------------------------------
def test_goal_exit_cli_required_and_discovery_needs_research(env, capsys):
    from test_eureka_store import BUILD
    run(capsys, "goal", "new", "--repo", env.repo, "--title", "T")
    good = BUILD.replace("Fewer stalls.", "Stalls SHALL be resumed within 60 s.")
    run(capsys, "goal", "brief", "G-1", "--file", _file(env, "b.md", good))
    with pytest.raises(SystemExit) as e:                                       # --exit required
        cli.main(["goal", "lock", "G-1", "--approved-by", "ve", "--words", "ok"])
    assert e.value.code == 2
    with pytest.raises(SystemExit):
        cli.main(["goal", "lock", "G-1", "--approved-by", "ve", "--words", "ok", "--exit", "maybe"])
    capsys.readouterr()
    code, _, err = run(capsys, "goal", "lock", "G-1", "--approved-by", "ve", "--words", "ok", "--exit", "research")
    assert code == 2 and "the brief says build" in err
    code, out, _ = run(capsys, "goal", "lock", "G-1", "--approved-by", "ve", "--words", "ok", "--exit", "build")
    assert code == 0 and out.startswith("G-1 locked · brief sha256 ")
    assert "exit build" in run(capsys, "goal", "show", "G-1")[1]
    assert json.loads(run(capsys, "goal", "show", "G-1", "--json")[1])["exit"] == "build"
    code, _, err = run(capsys, "req", "new", "--repo", env.repo, "--title", "t", "--kind", "discovery", "--question", "What?",
                       "--decision", "d?", "--goal", "G-1")
    assert code == 2 and "--exit research" in err
    assert store.all_reqs() == [] and env.panes == []


# --- Round 2: rule method judgment / stats 'continue' -----------------------------------------------
JUDGED = {"method": "judgment", "arms": ["proto-a", "proto-b"], "baseline_arm": "proto-a",
          "hypotheses": [{"id": "H1", "text": "Ve prefers the denser board", "kept": True, "why": "his words"}]}


def test_rule_method_through_req_rule(env, capsys):
    rid = _experiment(env, capsys)
    code, _, err = run(capsys, "req", "rule", rid, "--file", _file(env, "r.json", dict(JUDGED, method="vote")))
    assert code == 2 and "method must be stats or judgment" in err
    code, _, err = run(capsys, "req", "rule", rid, "--file", _file(env, "r.json", dict(RULE, looks=[3, 2])))
    assert code == 2 and "looks" in err
    no_h = {k: v for k, v in RULE.items() if k != "hypotheses"}
    code, _, err = run(capsys, "req", "rule", rid, "--file", _file(env, "r.json", no_h))
    assert code == 2 and "hypotheses" in err
    assert store.read_req(rid)["rule_sha256"] is None
    assert run(capsys, "req", "rule", rid, "--file", _file(env, "r.json", JUDGED))[0] == 0


def test_judgment_result_needs_evidence_and_verdict_is_free(env, capsys, monkeypatch):
    def no_analysis(rule, text):
        raise AssertionError("a judged REQ is not analysed")
    monkeypatch.setattr(orch_reqs, "_analyze", no_analysis)
    rid = _experiment(env, capsys)
    run(capsys, "req", "rule", rid, "--file", _file(env, "r.json", JUDGED))
    md = _file(env, "result.md", "proto-b chosen")
    res = ("req", "result", rid, "--file", md, "--verdict", "reject")
    code, _, err = run(capsys, *res)
    assert code == 2 and "--evidence FILE" in err
    empty = _file(env, "empty.md", "  \n")
    assert run(capsys, *res, "--evidence", empty)[0] == 2
    assert store.read_req(rid)["state"] == "working"
    ev = _file(env, "judgment.md", "shown: proto-a, proto-b on the board\njudge: Ve\nchoice: proto-a (keep)\n")
    code, out, err = run(capsys, *res, "--evidence", ev)                   # no analysis, any verdict, no override
    assert code == 0, err
    assert out.strip() == f"{rid} completed verdict reject"
    path = store.req_dir(rid) / "evidence" / "judgment.md"
    assert path.read_text() == ev.read_text()
    d = store.read_req(rid)
    assert d["judgment_sha256"] == store.sha256_text(ev.read_text()) and d.get("override") is None


def test_judgment_result_evidence_refused_for_stats_and_discovery(env, capsys):
    rid = _ruled(env, capsys)
    run(capsys, "eureka", "analyze", rid, "--runs", _file(env, "runs.jsonl", "{}\n"))
    ev = _file(env, "judgment.md", "judge: Ve")
    code, _, err = run(capsys, "req", "result", rid, "--verdict", "adopt", "--file", _file(env, "r.md", "x"),
                       "--evidence", ev)
    assert code == 2 and "method judgment" in err
    assert not (store.req_dir(rid) / "evidence" / "judgment.md").exists()


def test_judgment_result_stats_continue_needs_override(env, capsys):
    env.analysis["suggested_verdict"] = "continue"
    rid = _ruled(env, capsys)
    run(capsys, "eureka", "analyze", rid, "--runs", _file(env, "runs.jsonl", "{}\n"))
    md = _file(env, "result.md", "stopped early")
    for verdict in ("adopt", "reject"):              # C2: inconclusive needs no override (test_inconclusive_after_...)
        code, _, err = run(capsys, "req", "result", rid, "--verdict", verdict, "--file", md)
        assert code == 2 and "says continue" in err
    assert store.read_req(rid)["state"] == "working"
    code, out, _ = run(capsys, "req", "result", rid, "--verdict", "inconclusive", "--file", md, "--override",
                       "--why", "budget ran out before the next look")
    assert code == 0 and out.strip() == f"{rid} completed verdict inconclusive (override)"
    assert store.read_req(rid)["override"]["suggested"] == "continue"


# --- Round 2: ideas parked for later (CLI) --------------------------------------------------------
def test_eureka_idea_commands(env, capsys):
    t = _task(env)
    code, out, err = run(capsys, "idea", "park", "--repo", env.repo, "--from-task", t, "--text", "cache the ledger")
    assert code == 0 and out.strip() == f"I-1 parked (from task {t})", err
    assert run(capsys, "idea", "park", "--repo", env.repo, "--text", "   ")[0] == 2
    assert run(capsys, "idea", "park", "--repo", str(env.tmp / "none"), "--text", "x")[0] == 2
    assert run(capsys, "idea", "park", "--repo", env.repo, "--from-task", "nosuchtask", "--text", "x")[0] == 2
    assert run(capsys, "idea", "park", "--repo", env.repo, "--text", "rewrite the board")[1].strip() == "I-2 parked"
    assert run(capsys, "idea", "park", "--repo", env.repo, "--text", "third")[0] == 0
    d = json.loads(run(capsys, "idea", "show", "I-1", "--json")[1])
    assert (d["from_task"], d["repo"], d["state"], d["text"]) == (t, env.real, "parked", "cache the ledger")
    assert "cache the ledger" in run(capsys, "idea", "show", "1")[1]
    assert run(capsys, "idea", "show", "I-9")[0] == 2
    # promote: records the REQ (same repo), once
    rid = _experiment(env, capsys)
    assert run(capsys, "idea", "promote", "I-1", "--req", "REQ-77")[0] == 2
    code, out, _ = run(capsys, "idea", "promote", "I-1", "--req", rid)
    assert code == 0 and out.strip() == f"I-1 promoted -> {rid}"
    code, _, err = run(capsys, "idea", "promote", "I-1", "--req", rid)
    assert code == 2 and "already promoted" in err
    # drop: why >= MIN_REASON, parked only
    assert run(capsys, "idea", "drop", "I-2", "--why", "meh")[0] == 2
    assert run(capsys, "idea", "drop", "I-2", "--why", "superseded by the new board plan")[1].strip() == "I-2 dropped"
    code, _, err = run(capsys, "idea", "drop", "I-1", "--why", "too late for this one")
    assert code == 2 and "already promoted" in err
    d1, d2 = store.read_idea("I-1"), store.read_idea("I-2")
    assert (d1["state"], d1["req"], d2["state"], d2["why"]) == ("promoted", rid, "dropped",
                                                                "superseded by the new board plan")
    assert d2["updated"] >= d2["created"]
    # list
    out = run(capsys, "idea", "list")[1].splitlines()
    assert [ln.split()[:2] for ln in out] == [["I-1", "promoted"], ["I-2", "dropped"], ["I-3", "parked"]]
    assert [x["id"] for x in json.loads(run(capsys, "idea", "list", "--open", "--json")[1])] == ["I-3"]
    assert run(capsys, "idea", "list", "--repo", str(env.tmp))[1].strip() == "no ideas"
    assert len(json.loads(run(capsys, "idea", "list", "--repo", env.repo, "--json")[1])) == 3


def test_eureka_idea_promote_other_repo_refused(env, capsys, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    run(capsys, "idea", "park", "--repo", str(other), "--text", "elsewhere")
    rid = _experiment(env, capsys)
    code, _, err = run(capsys, "idea", "promote", "I-1", "--req", rid)
    assert code == 2 and "an idea of" in err and store.read_idea("I-1")["state"] == "parked"


# --- Round 2: follow-up REQ limit ---------------------------------------------------------------
def _inconclusive(env, capsys, extra=()):
    """A finished experiment REQ with verdict inconclusive; extra: more `req new` args (a follow-up's)."""
    env.analysis["suggested_verdict"] = "inconclusive"
    t = _task(env)
    code, out, err = run(capsys, "req", "new", "--repo", env.repo, "--title", "t", "--kind", "experiment", "--question",
                         f"Is new faster? ({len(extra)})", "--decision", "switch?", "--from-task", t, "--default",
                         "keep", *extra)
    assert code == 0, err
    rid = out.split()[0]
    run(capsys, "req", "rule", rid, "--file", _file(env, "rule.json", json.dumps(RULE)))
    run(capsys, "eureka", "analyze", rid, "--runs", _file(env, "runs.jsonl", "{}\n"))
    assert run(capsys, "req", "result", rid, "--verdict", "inconclusive", "--file", _file(env, "r.md", "noisy"))[0] == 0
    return rid, t


def test_follow_up_req_records_and_needs_inconclusive(env, capsys):
    rid, t = _inconclusive(env, capsys)
    new = ("req", "new", "--repo", env.repo, "--title", "t", "--kind", "experiment", "--question", "Is new faster?", "--decision",
           "switch?", "--from-task", t, "--default", "keep")
    code, _, err = run(capsys, *new, "--follow-up", "REQ-99")
    assert code == 2
    open_req = _experiment(env, capsys, "Still open?")
    code, _, err = run(capsys, *new, "--follow-up", open_req)                   # not terminal
    assert code == 2 and "inconclusive" in err
    adopted = _ruled(env, capsys)
    env.analysis["suggested_verdict"] = "adopt"
    run(capsys, "eureka", "analyze", adopted, "--runs", _file(env, "runs.jsonl", "{}\n"))
    run(capsys, "req", "result", adopted, "--verdict", "adopt", "--file", _file(env, "r.md", "x"))
    code, _, err = run(capsys, *new, "--follow-up", adopted)                    # terminal, verdict adopt
    assert code == 2 and "verdict adopt" in err
    n = len(store.all_reqs())
    code, out, err = run(capsys, *new, "--follow-up", rid)                      # same question: a new REQ, not rid
    assert code == 0, err
    fid = out.split()[0]
    assert fid != rid and len(store.all_reqs()) == n + 1
    d = store.read_req(fid)
    assert (d["follow_up_of"], d["approval"]) == (rid, None)
    assert store.read_req(rid)["follow_up_of"] is None
    code, out, _ = run(capsys, *new, "--follow-up", rid)                        # idempotent like any req new
    assert code == 0 and out.startswith(f"existing {fid}")
    code, _, err = run(capsys, *new, "--approved-by", "ve", "--words", "ok")     # approval without --follow-up
    assert code == 2 and "--follow-up" in err


def test_follow_up_of_a_follow_up_opens_within_the_chain_limit(env, capsys):
    """A follow-up of a follow-up no longer needs Ve's words by itself (chain limit: tests/test_req_followup_chain)."""
    rid, t = _inconclusive(env, capsys)
    fid, _ = _inconclusive(env, capsys, ("--follow-up", rid))
    code, out, err = run(capsys, "req", "new", "--repo", env.repo, "--title", "t", "--kind", "experiment", "--question", "Third?",
                         "--decision", "d?", "--from-task", t, "--default", "keep", "--follow-up", fid)
    assert code == 0, err
    d = store.read_req(out.split()[0])
    assert (d["follow_up_of"], d["approval"]) == (fid, None)


def test_follow_up_req_budget_above_default_needs_ve(env, capsys):
    rid, t = _inconclusive(env, capsys)
    new = ("req", "new", "--repo", env.repo, "--title", "t", "--kind", "experiment", "--question", "Bigger?", "--decision", "d?",
           "--from-task", t, "--default", "keep", "--follow-up", rid)
    for extra in (("--budget-sessions", "7"), ("--budget-usd", "20.5")):
        code, _, err = run(capsys, *new, *extra)
        assert code == 2 and "above the config default" in err
    code, out, err = run(capsys, *new, "--budget-sessions", "6", "--budget-usd", "20")     # the default itself
    assert code == 0, err
    code, out, err = run(capsys, "req", "new", "--repo", env.repo, "--title", "t", "--kind", "experiment", "--question", "Biggest?",
                         "--decision", "d?", "--from-task", t, "--default", "keep", "--follow-up", rid,
                         "--budget-sessions", "12", "--approved-by", "ve", "--words", "worth it")
    assert code == 0, err
    d = store.read_req(out.split()[0])
    assert d["budget"]["sessions"] == 12 and d["approval"]["for"][0] == "the budget is above the config default"


def test_follow_up_req_siblings_count_in_the_chain(env, capsys):
    """A second follow-up of one REQ is no longer refused on its own: siblings count inside the chain's limit."""
    rid, t = _inconclusive(env, capsys)

    def new(q, *extra):
        return run(capsys, "req", "new", "--repo", env.repo, "--title", "t", "--kind", "experiment", "--question", q, "--decision",
                   "d?", "--from-task", t, "--default", "keep", "--follow-up", rid, *extra)
    ids = []
    for q in ("Retry one?", "Retry two?", "Retry three?"):
        code, out, err = new(q)
        assert code == 0, err
        ids.append(out.split()[0])
    n = len(store.all_reqs())
    code, _, err = new("Retry one?", "--base", "HEAD")                       # same key: still the first
    assert code == 0 and len(store.all_reqs()) == n
    code, _, err = new("Retry four?")
    assert code == 2 and f"chain {rid} has 3 follow-up(s) ({', '.join(ids)}), limit 3" in err
    assert run(capsys, "req", "cancel", ids[0], "--why", "asked the wrong way")[0] == 0
    code, out, err = new("Retry four?")                                       # a canceled one does not count
    assert code == 0, err


def test_follow_up_req_other_repo_refused(env, capsys, tmp_path):
    rid, _t = _inconclusive(env, capsys)
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    (other / "a").write_text("1")
    _git(other, "add", "a")
    _git(other, "commit", "-qm", "one")
    t2 = tasks.new_task("t", repo=os.path.realpath(other)).id
    code, _, err = run(capsys, "req", "new", "--repo", other, "--title", "t", "--kind", "experiment", "--question", "q",
                       "--decision", "d", "--from-task", t2, "--default", "keep", "--follow-up", rid)
    assert code == 2 and "not of" in err


def test_req_cancel_actor_from_ancestry_not_env(env, capsys, monkeypatch):
    """An Eureka caller (decided by ancestry) without CLAUDECODE in its environment: the history actor is "eureka"."""
    from ccbridge import eureka_role
    rid = _experiment(env, capsys)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.setattr(eureka_role, "eureka_alive", lambda: True)
    monkeypatch.setattr(eureka_role, "caller_role", lambda snapshot=None: ("eureka", env.real))
    code, _, err = run(capsys, "req", "cancel", rid, "--why", "not answerable")
    assert code == 0, err
    assert store.read_req(rid)["history"][-1]["actor"] == "eureka"


def test_req_cancel_actor_factory_without_eureka_pane(env, capsys, monkeypatch):
    monkeypatch.delenv("CLAUDECODE", raising=False)
    rid = _experiment(env, capsys)
    assert run(capsys, "req", "cancel", rid, "--why", "not needed")[0] == 0
    assert store.read_req(rid)["history"][-1]["actor"] == "factory"
