# -*- coding: utf-8 -*-
"""eureka_store (ids, flocks, atomic writes, TRANSITIONS, history, find_by_key, resolve) and the goal functions of
orch_goals (brief_problems, note / brief / lock, read-only locked files, supersedes). Hermetic: scratch CCBRIDGE_HOME."""
import json
import os
import stat
import subprocess
import threading

import pytest

from ccbridge import eureka_store as store, orch_goals
from ccbridge.orch_base import OrchestratorError

STATES = ("submitted", "working", "input_required", "completed", "failed", "canceled", "rejected")
# the design's table (docs/design/EUREKA.md "State machine"), written out independently of TRANSITIONS
LEGAL = {("submitted", "working"), ("working", "input_required"), ("input_required", "working"),
         ("submitted", "completed"), ("working", "completed"), ("input_required", "completed"),
         ("submitted", "failed"), ("working", "failed"), ("input_required", "failed"),
         ("submitted", "canceled"), ("working", "canceled"), ("input_required", "canceled"),
         ("submitted", "rejected")}

BRIEF = """# Goal

## Problem
Workers stall on long contexts.

## Users
Ve.

## Success criteria
Fewer stalls.

## Scope
ccbridge only.

## Constraints
stdlib only.

## Budget
6 sessions.

## Risks and open assumptions
Measurements are noisy.

## Coverage
- functional scope: Clear
- data: Partial (only beacon runs)
- interaction and UX: Clear
- non-functional: Clear
- integration: Partial
- success measurement: Clear

## Exit
research
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    return h


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    return str(r)


def _req(rid, state="submitted", key="k"):
    doc = {"id": rid, "key": key, "state": state, "repo": "/x", "history": []}
    with store.reqs_lock():
        store.create_req(doc)
    return doc


# --- ids ----------------------------------------------------------------------------------------
def test_ids_monotonic_across_concurrent_next_id(home):
    out, errs = [], []

    def work():
        try:
            for _ in range(10):
                out.append(store.next_id("req"))
        except Exception as e:  # noqa: BLE001
            errs.append(e)
    ts = [threading.Thread(target=work) for _ in range(12)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errs
    assert sorted(int(x.split("-")[1]) for x in out) == list(range(1, 121))
    assert store.next_id("goal") == "G-1"          # one counter per kind
    assert json.loads((home / "eureka" / "ids.json").read_text()) == {"req": 120, "goal": 1}


def test_ids_never_reused_when_ids_json_is_lost(home):
    _req("REQ-7")
    (home / "eureka" / "ids.json").unlink(missing_ok=True)
    assert store.next_id("req") == "REQ-8"


def test_root_is_0700_and_refuses_the_forbidden_home(home, monkeypatch):
    r = store.root()
    assert stat.S_IMODE(os.stat(r).st_mode) == 0o700
    monkeypatch.setenv(store.FORBID_VAR, str(home))
    with pytest.raises(OrchestratorError, match="never uses the real home"):
        store.root()


def test_resolve_forms(home):
    _req("REQ-3")
    for ref in ("REQ-3", "req-3", "3", " 3 "):
        assert store.resolve_req(ref) == "REQ-3"
    for ref in ("REQ-4", "x", "", None, "REQ-03x", "G-3"):
        with pytest.raises(LookupError):
            store.resolve_req(ref)


# --- atomic writes ------------------------------------------------------------------------------
def test_write_file_is_atomic(home, monkeypatch):
    p = store.root() / "f.txt"
    store.write_file(p, "one")
    assert p.read_text() == "one" and stat.S_IMODE(os.stat(p).st_mode) == 0o600

    def boom(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(store.os, "replace", boom)
    with pytest.raises(OSError):
        store.write_file(p, "two")
    assert p.read_text() == "one"                       # the old content stays whole
    assert [x.name for x in p.parent.iterdir() if ".tmp" in x.name] == []    # no temp left behind


def test_append_line_appends_under_the_lock(home):
    _req("REQ-1")
    p = store.req_dir("REQ-1") / "observations.jsonl"
    ts = [threading.Thread(target=store.append_line, args=(p, f'{{"n": {i}}}')) for i in range(20)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    lines = p.read_text().splitlines()
    assert sorted(json.loads(x)["n"] for x in lines) == list(range(20))


def test_update_req_refusal_writes_nothing(home):
    _req("REQ-1")
    before = (store.req_dir("REQ-1") / "req.json").read_text()

    def refuse(d):
        d["state"] = "x"
        raise OrchestratorError("no")
    with pytest.raises(OrchestratorError):
        store.update_req("REQ-1", refuse)
    assert (store.req_dir("REQ-1") / "req.json").read_text() == before


# --- transitions --------------------------------------------------------------------------------
@pytest.mark.parametrize("frm", STATES)
@pytest.mark.parametrize("to", STATES)
def test_every_transition(home, frm, to):
    _req("REQ-1", state=frm)
    if (frm, to) in LEGAL:
        d = store.transition("REQ-1", to, "eureka", "because")
        assert d["state"] == to
        h = d["history"][-1]
        assert (h["from"], h["to"], h["actor"], h["why"]) == (frm, to, "eureka", "because") and h["at"]
        assert store.read_req("REQ-1")["state"] == to
    else:
        before = (store.req_dir("REQ-1") / "req.json").read_text()
        with pytest.raises(OrchestratorError, match="not allowed"):
            store.transition("REQ-1", to, "factory", "x")
        assert (store.req_dir("REQ-1") / "req.json").read_text() == before


def test_transitions_table_matches_the_design():
    got = {(f, t) for f, tos in store.TRANSITIONS.items() for t in tos}
    assert got == LEGAL
    assert set(store.TERMINAL) & set(store.TRANSITIONS) == set()        # terminal states are final


def test_history_accumulates_and_fields_are_set(home):
    _req("REQ-1")
    store.transition("REQ-1", "working", "eureka", "take")
    store.transition("REQ-1", "input_required", "eureka", "ask")
    d = store.transition("REQ-1", "working", "factory", "reply")
    d = store.transition("REQ-1", "completed", "eureka", "done", verdict="adopt")
    assert [(h["from"], h["to"], h["actor"]) for h in d["history"]] == [
        ("submitted", "working", "eureka"), ("working", "input_required", "eureka"),
        ("input_required", "working", "factory"), ("working", "completed", "eureka")]
    assert d["verdict"] == "adopt" and d["updated"]
    with pytest.raises(ValueError):
        store.transition("REQ-1", "working", "human")


def test_find_by_key_ignores_canceled(home):
    _req("REQ-1", state="canceled", key="same")
    with store.reqs_lock():
        assert store.find_by_key("same") is None
    _req("REQ-2", state="completed", key="same")
    with store.reqs_lock():
        assert store.find_by_key("same")["id"] == "REQ-2"
        assert store.find_by_key("other") is None


# --- goals --------------------------------------------------------------------------------------
def test_brief_problems_lockable():
    assert orch_goals.brief_problems(BRIEF) == []


@pytest.mark.parametrize("section", orch_goals.BRIEF_SECTIONS)
def test_brief_problems_each_missing_section(section):
    lines, skip = [], False
    for ln in BRIEF.splitlines():
        if ln.startswith("## "):
            skip = ln[3:] == section
        if not skip:
            lines.append(ln)
    probs = orch_goals.brief_problems("\n".join(lines))
    assert f"missing section: {section}" in probs


def test_brief_problems_empty_section():
    assert "empty section: Users" in orch_goals.brief_problems(BRIEF.replace("Ve.\n", ""))


@pytest.mark.parametrize("cat", orch_goals.COVERAGE)
def test_brief_problems_coverage_missing_or_absent(cat):
    line = next(ln for ln in BRIEF.splitlines() if ln.startswith(f"- {cat}:"))
    missing = BRIEF.replace(line, f"- {cat}: Missing")
    assert orch_goals.brief_problems(missing) == [f"Coverage: {cat} is Missing"]
    absent = BRIEF.replace(line + "\n", "")
    assert orch_goals.brief_problems(absent) == [f"Coverage: {cat} absent"]
    nolevel = BRIEF.replace(line, f"- {cat}: we will see")
    assert orch_goals.brief_problems(nolevel)[0].startswith(f"Coverage: {cat} has no level")


def test_brief_problems_table_form_and_no_prefix_match():
    table = BRIEF.replace("- data: Partial (only beacon runs)", "| data | Clear |")
    assert orch_goals.brief_problems(table) == []
    wrong = BRIEF.replace("- data: Partial (only beacon runs)", "- database: Clear")
    assert orch_goals.brief_problems(wrong) == ["Coverage: data absent"]


def test_goal_note_brief_lock_and_read_only(home, repo):
    g, lines = orch_goals.goal_new({}, repo, "Less stalls")
    gid = g["id"]
    assert g["state"] == "drafting" and g["repo"] == os.path.realpath(repo)
    assert lines[0] == f"goal {gid} created (drafting) · dir {store.goal_dir(gid)}"
    assert orch_goals.goal_note(gid, "Who?", "  Ve, verbatim\n  two lines ") == 1
    assert orch_goals.goal_note(gid, "What?", "fewer stalls") == 2
    clar = (store.goal_dir(gid) / "clarifications.md").read_text()
    assert "**A (Ve, verbatim):**   Ve, verbatim\n  two lines \n" in clar
    with pytest.raises(OrchestratorError, match="not empty"):
        orch_goals.goal_note(gid, "Q", "   ")
    orch_goals.goal_brief(gid, BRIEF.replace("- data: Partial (only beacon runs)", "- data: Missing"))
    with pytest.raises(OrchestratorError, match="data is Missing"):
        orch_goals.goal_lock(gid, "ve", "ok", exit="research")
    assert store.read_goal(gid)["state"] == "drafting"
    sha = orch_goals.goal_brief(gid, BRIEF)
    with pytest.raises(OrchestratorError, match="only Ve"):
        orch_goals.goal_lock(gid, "claude", "ok", exit="research")
    d = orch_goals.goal_lock(gid, "ve", "chốt", exit="research")
    assert d["state"] == "locked" and d["brief_sha256"] == sha and d["approval_words"] == "chốt" and d["locked_at"]
    for name in ("brief.md", "clarifications.md"):
        assert stat.S_IMODE(os.stat(store.goal_dir(gid) / name).st_mode) == 0o444
    with pytest.raises(OrchestratorError, match="already locked"):
        orch_goals.goal_lock(gid, "ve", "again", exit="research")
    with pytest.raises(OrchestratorError, match="locked"):
        orch_goals.goal_note(gid, "Q", "A")
    with pytest.raises(OrchestratorError, match="locked"):
        orch_goals.goal_brief(gid, "new")
    assert (store.goal_dir(gid) / "brief.md").read_text() == BRIEF


def test_goal_supersedes_other_repo_refused(home, repo, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    g1 = orch_goals.goal_new({}, repo, "one")[0]["id"]
    n = len(store.all_goals())
    with pytest.raises(OrchestratorError, match="a goal of .* not of"):
        orch_goals.goal_new({}, str(other), "elsewhere", supersedes=g1)
    assert store.read_goal(g1)["state"] == "drafting" and len(store.all_goals()) == n   # nothing written


def test_goal_lock_without_brief_or_notes(home, repo):
    gid = orch_goals.goal_new({}, repo, "T")[0]["id"]
    with pytest.raises(OrchestratorError, match="no brief"):
        orch_goals.goal_lock(gid, "ve", "ok", exit="research")
    orch_goals.goal_brief(gid, BRIEF)
    orch_goals.goal_lock(gid, "ve", "ok", exit="research")                      # clarifications.md created empty, read-only
    assert stat.S_IMODE(os.stat(store.goal_dir(gid) / "clarifications.md").st_mode) == 0o444


def test_goal_supersedes(home, repo):
    g1 = orch_goals.goal_new({}, repo, "one")[0]["id"]
    g2, lines = orch_goals.goal_new({}, repo, "two", supersedes=g1)
    assert g2["supersedes"] == g1 and f"{g1} superseded by {g2['id']}" in lines
    old = store.read_goal(g1)
    assert old["state"] == "superseded" and old["superseded_by"] == g2["id"]
    with pytest.raises(OrchestratorError, match="already superseded"):
        orch_goals.goal_new({}, repo, "three", supersedes=g1)
    with pytest.raises(LookupError):
        orch_goals.goal_new({}, repo, "four", supersedes="G-99")
    with pytest.raises(OrchestratorError, match="drafting"):
        orch_goals.goal_note(g1, "q", "a")


def test_goal_new_refuses_bad_repo_and_empty_title(home, tmp_path, repo):
    with pytest.raises(OrchestratorError, match="not a git repository"):
        orch_goals.goal_new({}, str(tmp_path / "nope"), "t")
    with pytest.raises(OrchestratorError, match="title"):
        orch_goals.goal_new({}, repo, "   ")


def test_goal_show_and_list(home, repo, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    g1 = orch_goals.goal_new({}, repo, "one")[0]["id"]
    g2 = orch_goals.goal_new({}, str(other), "two")[0]["id"]
    orch_goals.goal_note(g1, "q", "a")
    with store.reqs_lock():
        store.create_req({"id": "REQ-1", "goal": g1, "state": "submitted"})
    s = orch_goals.goal_show(g1.lower())
    assert s["id"] == g1 and s["clarifications"] == 1 and s["reqs"] == ["REQ-1"] and s["brief_path"] is None
    assert [g["id"] for g in orch_goals.goal_list()] == [g1, g2]
    assert [g["id"] for g in orch_goals.goal_list(repo)] == [g1]


# --- Round 2: the goal's exit (research | build) ---------------------------------------------------
BUILD = BRIEF.replace("## Exit\nresearch\n", "## Exit\nbuild\n")


def test_brief_subheadings_fill_section():
    sub = BRIEF.replace("## Scope\nccbridge only.\n", "## Scope\n### In scope\n- the build cache\n### Out of scope\n- CI\n")
    assert sub != BRIEF and orch_goals.brief_problems(sub, "research") == []
    assert orch_goals._sections(sub)["in scope"].strip() == "- the build cache"
    only_heads = BRIEF.replace("## Scope\nccbridge only.\n", "## Scope\n### In scope\n### Out of scope\n")
    assert "empty section: Scope" in orch_goals.brief_problems(only_heads)        # headings alone are no content
    ended = BRIEF.replace("## Scope\nccbridge only.\n", "## Scope\n## Scope notes\nccbridge only.\n")
    assert "empty section: Scope" in orch_goals.brief_problems(ended)             # a same-level heading ends it
    cov = BRIEF.replace("## Coverage\n", "## Coverage\n### Levels\n")
    assert not [p for p in orch_goals.brief_problems(cov) if p.startswith("Coverage")]


def test_goal_exit_section_required_and_named():
    assert "missing section: Exit" in orch_goals.brief_problems(BRIEF[:BRIEF.index("## Exit")])
    assert "empty section: Exit" in orch_goals.brief_problems(BRIEF.replace("## Exit\nresearch\n", "## Exit\n\n"))
    assert orch_goals.brief_exit(BRIEF) == "research" and orch_goals.brief_exit(BUILD) == "build"
    both = BRIEF.replace("## Exit\nresearch\n", "## Exit\nresearch or build\n")
    assert orch_goals.brief_exit(both) is None
    assert any(p.startswith("Exit: name exactly one") for p in orch_goals.brief_problems(both))
    other = BRIEF.replace("## Exit\nresearch\n", "## Exit\nship it\n")
    assert any(p.startswith("Exit: name exactly one") for p in orch_goals.brief_problems(other))
    assert "Exit: the brief says research, the lock says build" in orch_goals.brief_problems(BRIEF, "build")
    assert orch_goals.brief_problems(BRIEF, "research") == []


@pytest.mark.parametrize("line,ok", [
    ("p95 latency SHALL be < 2 s", True), ("It SHALL serve at least 3 repos", True),
    ("Stalls SHALL drop by 20%", True), ("A resume SHALL be done within five minutes", True),
    ("It SHALL see ≤ one failure a week", True), ("The bridge SHALL pass `make check`", True),
    ("A stalled worker SHALL be resumed (tests/test_resume.py passes)", True), ("Errors SHALL be >= zero", True),
    ("The bridge SHALL resume a stalled worker.", False), ("p95 latency < 2 s", False), ("at least 3 repos", False),
    ("Fewer stalls.", False), ("it shall feel faster", False), ("Phase 2 done", False), ("users like it", False),
    # F03: possessive 's is no unit, an arrow no comparison, a number without SHALL no requirement
    ("Version 2 is Ve's favourite", False), ("Login -> page 2 looks good", False), ("Phase 1 is Ve's call", False),
    ("Ve's pick SHALL win", False), ("Login SHALL lead -> home", False), ("Login SHALL lead => home", False)])
def test_goal_exit_build_testable_line(line, ok):
    assert orch_goals.testable(line) is ok
    brief = BUILD.replace("## Success criteria\nFewer stalls.\n", f"## Success criteria\n{line}\n")
    probs = orch_goals.brief_problems(brief, "build")
    assert (probs == []) is ok, probs
    assert orch_goals.brief_problems(brief.replace("## Exit\nbuild\n", "## Exit\nresearch\n"), "research") == []


def test_goal_exit_lock_records_exit(home, repo):
    gid = orch_goals.goal_new({}, repo, "T")[0]["id"]
    assert store.read_goal(gid)["exit"] is None
    orch_goals.goal_brief(gid, BUILD)
    for bad in (None, "", "ship"):
        with pytest.raises(OrchestratorError, match="--exit"):
            orch_goals.goal_lock(gid, "ve", "ok", exit=bad)
    with pytest.raises(OrchestratorError, match="testable line"):
        orch_goals.goal_lock(gid, "ve", "ok", exit="build")
    with pytest.raises(OrchestratorError, match="the brief says build, the lock says research"):
        orch_goals.goal_lock(gid, "ve", "ok", exit="research")
    assert store.read_goal(gid)["state"] == "drafting"
    orch_goals.goal_brief(gid, BUILD.replace("Fewer stalls.", "Stalls SHALL be resumed within 60 s."))
    d = orch_goals.goal_lock(gid, "ve", "ok", exit="build")
    assert (d["state"], d["exit"]) == ("locked", "build") and store.read_goal(gid)["exit"] == "build"


# --- Round 2: rule.json method / max_runs_per_arm / looks / hypotheses (pure check_rule) -----------
RULE2 = {"primary": {"metric": "wall_s", "direction": "lower", "min_effect": "10%"}, "guardrails": [],
         "min_runs_per_arm": 3, "arms": ["base", "new"], "baseline_arm": "base", "seed": 7, "task_set": "smoke",
         "hypotheses": [{"id": "H1", "text": "new is faster", "kept": True, "why": "profile"}]}


def test_rule_method_default_and_values():
    assert store.check_rule(RULE2) == [] and store.rule_defaults(RULE2)["method"] == "stats"
    assert store.check_rule(dict(RULE2, method="stats")) == []
    assert "method must be stats or judgment" in store.check_rule(dict(RULE2, method="vibes"))
    # judgment (two prototypes shown to Ve): the stats keys are optional, checked only when present
    judged = {"method": "judgment", "arms": ["proto-a", "proto-b"], "baseline_arm": "proto-a",
              "hypotheses": RULE2["hypotheses"]}
    assert store.check_rule(judged) == []
    assert any("min_runs_per_arm" in p for p in store.check_rule(dict(judged, min_runs_per_arm=1)))
    assert any("primary" in p for p in store.check_rule(dict(judged, primary={"metric": "m"})))
    stats = {k: v for k, v in RULE2.items() if k not in ("primary", "seed", "task_set", "min_runs_per_arm")}
    probs = store.check_rule(stats)
    for key in ("primary", "seed", "task_set", "min_runs_per_arm"):
        assert any(key in p for p in probs), (key, probs)


@pytest.mark.parametrize("extra, why", [
    ({"max_runs_per_arm": 2}, "max_runs_per_arm must be an integer >= min_runs_per_arm (3)"),
    ({"max_runs_per_arm": True}, "max_runs_per_arm"), ({"max_runs_per_arm": 6, "looks": [3, 5]},
                                                       "the last look must be max_runs_per_arm (6)"),
    ({"max_runs_per_arm": 6, "looks": [4, 4, 6]}, "strictly ascending"),
    ({"max_runs_per_arm": 6, "looks": [5, 4, 6]}, "strictly ascending"),
    ({"max_runs_per_arm": 6, "looks": [2, 6]}, "[3, 6]"), ({"max_runs_per_arm": 6, "looks": [3, 7]}, "[3, 6]"),
    ({"max_runs_per_arm": 6, "looks": []}, "non-empty list"), ({"looks": ["3"]}, "non-empty list"),
    ({"looks": [3.0]}, "non-empty list"), ({"looks": 3}, "non-empty list")])
def test_rule_looks_refusals(extra, why):
    probs = store.check_rule(dict(RULE2, **extra))
    assert any(why in p for p in probs), probs


def test_rule_looks_defaults_and_valid():
    d = store.rule_defaults(RULE2)
    assert (d["max_runs_per_arm"], d["looks"]) == (3, [3])
    d = store.rule_defaults(dict(RULE2, max_runs_per_arm=9))
    assert d["looks"] == [9]
    for extra in ({"max_runs_per_arm": 3}, {"max_runs_per_arm": 9, "looks": [3, 6, 9]}, {"looks": [3]},
                  {"max_runs_per_arm": 9, "looks": [9]}):
        assert store.check_rule(dict(RULE2, **extra)) == [], extra


@pytest.mark.parametrize("hyps, why", [
    (None, "non-empty list"), ([], "non-empty list"), ("H1", "non-empty list"), ([1], "must be an object"),
    ([{"id": "H1", "text": "t", "kept": True}], "exactly the keys"),
    ([{"id": "H1", "text": "t", "kept": True, "why": "w", "x": 1}], "exactly the keys"),
    ([{"id": "", "text": "t", "kept": True, "why": "w"}], ".id must be a unique name"),
    ([{"id": "H1", "text": "t", "kept": True, "why": "w"}, {"id": "H1", "text": "u", "kept": False, "why": "w"}],
     "hypotheses[1].id must be a unique name"),
    ([{"id": "H1", "text": " ", "kept": True, "why": "w"}], ".text must be a text"),
    ([{"id": "H1", "text": "t", "kept": "yes", "why": "w"}], ".kept must be true or false"),
    ([{"id": "H1", "text": "t", "kept": True, "why": None}], ".why must be a text"),
    ([{"id": "H1", "text": "t", "kept": False, "why": "too costly"}], "at least one must be kept")])
def test_rule_hypotheses_refusals(hyps, why):
    rule = dict(RULE2, hypotheses=hyps) if hyps is not None else {k: v for k, v in RULE2.items() if k != "hypotheses"}
    probs = store.check_rule(rule)
    assert any(why in p for p in probs), probs


def test_rule_hypotheses_kept_and_dropped():
    hyps = [{"id": "H1", "text": "cache", "kept": True, "why": "cheap"},
            {"id": "H2", "text": "rewrite", "kept": False, "why": "too costly for 6 sessions"}]
    assert store.check_rule(dict(RULE2, hypotheses=hyps)) == []


# --- Round 2: ideas parked for later (store) ----------------------------------------------------
def test_eureka_idea_ids_and_files(home, repo):
    from ccbridge import orch_ideas
    assert store.next_id("goal") == "G-1"                                   # each kind its own counter
    a = orch_ideas.idea_park(str(repo), "  try a cache  ")
    b = orch_ideas.idea_park(str(repo), "second")
    assert (a["id"], b["id"]) == ("I-1", "I-2") and store.resolve_idea("2") == "I-2"
    assert set(a) == {"id", "repo", "from_task", "text", "state", "created", "created_ts", "updated", "req", "why"}
    assert (a["text"], a["state"], a["req"], a["why"], a["from_task"]) == ("try a cache", "parked", None, None, None)
    assert store.read_idea("I-1") == a and stat.S_IMODE(os.stat(store.idea_dir("I-1")).st_mode) == 0o700
    # a lost ids.json never reuses an idea id
    (store.root() / "ids.json").unlink()
    assert store.next_id("idea") == "I-3"
    with pytest.raises(LookupError):
        store.resolve_idea("I-9")
    with pytest.raises(LookupError):
        store.resolve_idea("REQ-1")


# --- config defaults ------------------------------------------------------------------------------
def test_config_eureka_budget_defaults_and_validation(home):
    import json as _json
    from ccbridge import config
    cfg = config.load()
    assert (cfg["eureka_budget_sessions"], cfg["eureka_budget_usd"]) == (6, 20.0)
    home.mkdir(parents=True, exist_ok=True)
    for good, want in (({"eureka_budget_sessions": 3.0, "eureka_budget_usd": "7.5"}, (3, 7.5)),
                       ({"eureka_budget_sessions": 10, "eureka_budget_usd": 1}, (10, 1.0))):
        (home / "config.json").write_text(_json.dumps(good))
        cfg = config.load()
        assert (cfg["eureka_budget_sessions"], cfg["eureka_budget_usd"]) == want
        assert isinstance(cfg["eureka_budget_sessions"], int) and isinstance(cfg["eureka_budget_usd"], float)
    for bad in ({"eureka_budget_sessions": 0}, {"eureka_budget_sessions": 2.5}, {"eureka_budget_sessions": True},
                {"eureka_budget_sessions": "six"}, {"eureka_budget_usd": 0}, {"eureka_budget_usd": -1},
                {"eureka_budget_usd": "inf"}, {"eureka_budget_usd": "nan"}, {"eureka_budget_usd": None}):
        (home / "config.json").write_text(_json.dumps(bad))
        with pytest.raises(SystemExit, match="eureka_budget"):
            config.load()
