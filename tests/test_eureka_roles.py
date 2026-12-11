# -*- coding: utf-8 -*-
"""The role gate (`eureka_role`, docs/design/EUREKA.md "State machine", role table): both directions with a patched
`caller_role`, fail-closed for Eureka, own repo only, `--req` tasks only, the gate a no-op for Ve's shell / Cowork, and
`caller_role` from a fake pane dir (spec.json role + dir-name hash; `termsess.EUREKA_PANE` monkeypatched,
`raising=False`, until the pane task adds it). Arguments come from the real parser, so the command names the gate
sees are the ones `cli.main` gives it. Hermetic: scratch CCBRIDGE_HOME, no pane host, no board server."""
import os

import pytest

from ccbridge import cli, eureka_role, eureka_store as store, jobs, orch_base, orch_reqs, proctree, tasks, termsess
from ccbridge import webterm
from ccbridge.orch_base import OrchestratorError
from test_eureka_cli import _experiment, _git, env, run  # noqa: F401 - env is a fixture

assert env


def _args(*argv):
    return cli.build_parser().parse_args([str(a) for a in argv])


@pytest.fixture
def world(env, capsys, monkeypatch, tmp_path):
    """Two repos; an open REQ of each, a canceled one of the own repo; a `--req` task and a plain task."""
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    (other / "a").write_text("1")
    _git(other, "add", "a")
    _git(other, "commit", "-qm", "one")
    own_req = _experiment(env, capsys)
    closed = _experiment(env, capsys, "Another question?")
    assert run(capsys, "req", "cancel", closed, "--why", "not needed any more")[0] == 0
    t0 = tasks.new_task("other factory task", repo=os.path.realpath(other)).id
    code, out, err = run(capsys, "req", "new", "--repo", other, "--title", "t", "--kind", "experiment", "--question", "Other?",
                         "--decision", "d?", "--from-task", t0, "--default", "keep")
    assert code == 0, err
    other_req = out.split()[0]
    req_task = tasks.new_task("arm", repo=env.real, req=own_req).id
    plain = tasks.new_task("plain", repo=env.real).id
    other_task = tasks.new_task("arm of other", repo=os.path.realpath(other), req=other_req).id
    monkeypatch.setenv("CLAUDECODE", "1")
    env.__dict__.update(other=str(other), own_req=own_req, closed=closed, other_req=other_req, req_task=req_task,
                        plain=plain, other_task=other_task)
    return env


def _as(monkeypatch, role, repo=None, owner=None):
    monkeypatch.setattr(eureka_role, "caller_role", lambda snapshot=None: eureka_role.with_owner((role, repo), owner))


# --- no-op for Ve's shell / Cowork ---------------------------------------------------------------
def test_gate_is_a_noop_without_claudecode_or_tag(env, monkeypatch):
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv(proctree.TAG_VAR, raising=False)

    def boom(snapshot=None):
        raise AssertionError("caller_role must not run for Ve's shell")
    monkeypatch.setattr(eureka_role, "caller_role", boom)
    assert not eureka_role.active()
    assert eureka_role.gate(_args("req", "take", "REQ-1")) is None
    assert eureka_role.require("eureka", "req rule") is None
    monkeypatch.setenv(proctree.TAG_VAR, "job-x")
    assert eureka_role.active()
    monkeypatch.delenv(proctree.TAG_VAR)
    monkeypatch.setenv("CLAUDECODE", "1")
    assert eureka_role.active()


# --- Factory -------------------------------------------------------------------------------------
def test_gate_factory_refused_eureka_steps(world, monkeypatch):
    _as(monkeypatch, "factory")
    r = world.own_req
    for argv in (("req", "take", r), ("req", "ask", r, "--question", "q"), ("req", "rule", r, "--file", "x"),
                 ("req", "result", r, "--verdict", "adopt", "--file", "x"), ("req", "fail", r, "--why", "w"),
                 ("req", "reject", r, "--why", "w")):
        with pytest.raises(OrchestratorError, match="Eureka's own REQ step"):
            eureka_role.gate(_args(*argv))


def test_gate_factory_allowed(world, monkeypatch):
    _as(monkeypatch, "factory")
    r, t = world.own_req, world.plain
    for argv in (("goal", "new", "--repo", world.repo, "--title", "x"), ("goal", "note", "G-1", "--q", "q", "--a", "a"),
                 ("goal", "brief", "G-1", "--file", "f"), ("goal", "lock", "G-1", "--approved-by", "ve", "--words", "w", "--exit", "build"),
                 ("goal", "show", "G-1"), ("goal", "list"),
                 ("req", "new", "--repo", world.repo, "--title", "t", "--kind", "discovery", "--question", "q", "--decision", "d",
                  "--goal", "G-1"),
                 ("req", "reply", r, "--answer", "a"), ("req", "cancel", r, "--why", "w"),
                 ("req", "ack", r, "--none", "--why", "w"), ("req", "observe", r, "--metric", "m", "--value", "1"),
                 ("req", "list"), ("req", "show", r), ("eureka", "open", "--repo", world.repo),
                 ("eureka", "close", "--repo", world.repo), ("eureka", "analyze", r, "--runs", "-"),
                 ("task", "new", "--repo", world.repo, "--spec", "s", "--checklist", "c"),
                 ("task", "continue", t), ("task", "finish", t), ("task", "finish", world.req_task, "--no-commit"),
                 ("answer", world.req_task, "1", "x", "--why", "w"), ("board",),
                 ("cleanup",)):
        assert eureka_role.gate(_args(*argv)) is None, argv


def test_gate_factory_req_task_finishes_only_no_commit(world, monkeypatch):
    _as(monkeypatch, "factory")
    with pytest.raises(OrchestratorError, match="only with --no-commit"):
        eureka_role.gate(_args("task", "finish", world.req_task))


# --- Eureka --------------------------------------------------------------------------------------
def test_gate_eureka_allowed_on_own_repo(world, monkeypatch):
    _as(monkeypatch, "eureka", world.real)
    r, t = world.own_req, world.req_task
    for argv in (("req", "take", r), ("req", "ask", r, "--question", "q"), ("req", "rule", r, "--file", "x"),
                 ("req", "result", r, "--verdict", "adopt", "--file", "x"), ("req", "fail", r, "--why", "w"),
                 ("req", "reject", r, "--why", "w"), ("req", "cancel", r, "--why", "w"), ("req", "list"),
                 ("req", "show", r), ("eureka", "analyze", r, "--runs", "-"), ("goal", "show", "G-1"),
                 ("goal", "list"),
                 ("task", "new", "--repo", world.repo, "--spec", "s", "--checklist", "c", "--req", r),
                 ("task", "continue", t), ("task", "finish", t, "--no-commit"), ("task", "abandon", t, "--why", "w"),
                 ("task", "note", t, "x"), ("task", "hold", t, "mac-desktop"), ("task", "show", t), ("task", "list"),
                 ("answer", t, "1", "x", "--why", "w"), ("verify", t, "P1", "--accept", "--why", "w"),
                 ("accept", t, "P2", "--why", "w"), ("reject", t, "P2", "--why", "w"),
                 ("pick", t, "P1.S1", "--why", "w"), ("reopen", t, "P1", "--why", "w"),
                 ("lead", t, "P1", "idea", "--why", "w"), ("problem", "add", t, "x", "--rationale", "r", "--why", "w"),
                 ("problem", "set-verify", t, "P1", "true", "--why", "w"), ("questions", t), ("problems", t),
                 ("watch",), ("board",), ("status",)):
        assert eureka_role.gate(_args(*argv)) is None, argv


def test_gate_eureka_refused_factory_commands(world, monkeypatch):
    _as(monkeypatch, "eureka", world.real)
    r = world.own_req
    for argv in (("req", "new", "--repo", world.repo, "--title", "t", "--kind", "discovery", "--question", "q", "--decision", "d",
                  "--goal", "G-1"),
                 ("req", "reply", r, "--answer", "a"), ("req", "ack", r, "--none", "--why", "w"),
                 ("req", "observe", r, "--metric", "m", "--value", "1"),
                 ("goal", "new", "--repo", world.repo, "--title", "x"), ("goal", "note", "G-1", "--q", "q", "--a", "a"),
                 ("goal", "brief", "G-1", "--file", "f"), ("goal", "lock", "G-1", "--approved-by", "ve", "--words", "w", "--exit", "build"),
                 ("eureka", "open", "--repo", world.repo), ("eureka", "close", "--repo", world.repo),
                 ("task", "new", "--repo", world.repo, "--spec", "s", "--checklist", "c"),
                 ("task", "new", "--repo", world.repo, "--spec", "s", "--checklist", "c", "--after", r),
                 ("plan", "new", "--title", "p"),
                 ("repo", "list"), ("refresh-frozen",), ("cleanup",), ("stray", "ack", "1", "2"),
                 ("autostart", "install"), ("term", "logout"), ("doctor",)):
        try:
            a = _args(*argv)
        except SystemExit:
            pytest.fail(f"argv does not parse: {argv}")
        with pytest.raises(OrchestratorError, match="refused"):
            eureka_role.gate(a)


def test_gate_eureka_is_fail_closed_for_unknown_commands(world, monkeypatch):
    _as(monkeypatch, "eureka", world.real)
    import argparse
    # `problem set-verify`'s positional CMD used to overwrite the top-level dest and hide the command's name
    a = _args("problem", "set-verify", world.req_task, "P1", "true", "--why", "w")
    assert eureka_role.command(a) == "problem set-verify" and a.cmd == "true"
    with pytest.raises(OrchestratorError, match="not for the Eureka pane"):
        eureka_role.gate(argparse.Namespace(command="some-new-command"))
    with pytest.raises(OrchestratorError, match="not for the Eureka pane"):
        eureka_role.gate(argparse.Namespace(command="task", task_cmd="brand-new"))


def test_gate_eureka_other_repo_refused(world, monkeypatch):
    _as(monkeypatch, "eureka", world.real)
    for argv in (("req", "take", world.other_req), ("req", "cancel", world.other_req, "--why", "w"),
                 ("eureka", "analyze", world.other_req, "--runs", "-"),
                 ("task", "continue", world.other_task), ("answer", world.other_task, "1", "x", "--why", "w")):
        with pytest.raises(OrchestratorError, match="another repo"):
            eureka_role.gate(_args(*argv))
    with pytest.raises(OrchestratorError, match="its own repo only"):
        eureka_role.gate(_args("task", "new", "--repo", world.other, "--spec", "s", "--checklist", "c",
                               "--req", world.own_req))
    with pytest.raises(OrchestratorError, match="another repo"):
        eureka_role.gate(_args("task", "new", "--repo", world.repo, "--spec", "s", "--checklist", "c",
                               "--req", world.other_req))


def test_gate_eureka_non_req_task_and_closed_req_refused(world, monkeypatch):
    _as(monkeypatch, "eureka", world.real)
    for argv in (("task", "continue", world.plain), ("task", "abandon", world.plain, "--why", "w"),
                 ("verify", world.plain, "P1", "--accept", "--why", "w"),
                 ("problem", "add", world.plain, "x", "--rationale", "r", "--why", "w")):
        with pytest.raises(OrchestratorError, match="not an Eureka task"):
            eureka_role.gate(_args(*argv))
    with pytest.raises(OrchestratorError, match="only with --no-commit"):
        eureka_role.gate(_args("task", "finish", world.req_task))
    with pytest.raises(OrchestratorError, match="needs an open REQ"):
        eureka_role.gate(_args("task", "new", "--repo", world.repo, "--spec", "s", "--checklist", "c",
                               "--req", world.closed))


def test_gate_through_cli_main_changes_nothing(world, monkeypatch, capsys):
    _as(monkeypatch, "factory")
    before = store.read_req(world.own_req)
    code, _, err = run(capsys, "req", "take", world.own_req)
    assert code == 2 and "Eureka's own REQ step" in err
    assert store.read_req(world.own_req) == before
    _as(monkeypatch, "eureka", world.real)
    n = len(list((store.root() / "reqs").glob("REQ-*")))
    code, _, err = run(capsys, "req", "new", "--repo", world.repo, "--title", "t", "--kind", "experiment", "--question", "New?",
                       "--decision", "d", "--from-task", world.plain, "--default", "keep")
    assert code == 2 and "not for the Eureka pane" in err
    assert len(list((store.root() / "reqs").glob("REQ-*"))) == n


def test_require_inside_handlers(world, monkeypatch):
    _as(monkeypatch, "factory")
    with pytest.raises(OrchestratorError, match="for the Eureka pane only"):
        eureka_role.require("eureka", "req rule")
    assert eureka_role.require("factory", "req ack") is None
    _as(monkeypatch, "eureka", world.real)
    with pytest.raises(OrchestratorError, match="for the Factory only"):
        eureka_role.require("factory", "req ack")
    # the handler itself refuses (defence in depth) even when called past the gate
    with pytest.raises(OrchestratorError, match="for the Factory only"):
        orch_reqs.req_ack(world.closed, None, why="nothing to do here")


# --- caller_role from a fake pane dir ------------------------------------------------------------
def _pane(repo, pane, spec, name="spec.json"):
    d = termsess.pane_path(webterm.repo_key(repo), pane)
    d.mkdir(parents=True, exist_ok=True)
    if spec is not None:
        jobs.write_json(d / name, spec)
    return d


def _hosts(monkeypatch, entries, tag="host-tag"):
    monkeypatch.setattr(orch_base, "_known_pane_hosts",
                        lambda: {100 + i: (d, t, "start") for i, (d, t) in enumerate(entries)})
    monkeypatch.setattr(orch_base, "pane_host_ancestor", lambda snapshot=None: tag)


def test_caller_role_from_fake_pane_dir(env, monkeypatch):
    monkeypatch.setattr(termsess, "EUREKA_PANE", 7, raising=False)
    d = _pane(env.repo, 7, {"role": "eureka", "repo": env.repo})
    _hosts(monkeypatch, [(d, "host-tag")])
    assert eureka_role.caller_role() == ("eureka", env.real)


def test_caller_role_factory_cases(env, monkeypatch, tmp_path):
    """G-13 W2-T4 changed the ambiguity rule: a host in >= 2 dirs, or in a dir that cannot be told (records naming
    another repo than its hash, a corrupt record), is no longer the Factory but `eureka?` (a Eureka owning nothing):
    a copied state.json used to turn a Eureka into the Factory (more rights); now it loses them."""
    monkeypatch.setattr(termsess, "EUREKA_PANE", 7, raising=False)
    good = _pane(env.repo, 7, {"role": "eureka", "repo": env.repo})
    # no pane host among the ancestors (Ve's shell, Cowork, a worker)
    _hosts(monkeypatch, [(good, "host-tag")], tag=None)
    assert eureka_role.caller_role() == ("factory", None)
    # a Claude pane (1-6) whose spec.json was given the role key: the dir name is not pane 7's
    forged = _pane(env.repo, 3, {"role": "eureka", "repo": env.repo})
    _hosts(monkeypatch, [(forged, "host-tag")])
    assert eureka_role.caller_role() == ("factory", None)
    # the role key naming another repo than the dir's hash
    other = tmp_path / "elsewhere"
    other.mkdir()
    jobs.write_json(good / "spec.json", {"role": "eureka", "repo": str(other)})
    _hosts(monkeypatch, [(good, "host-tag")])
    assert eureka_role.caller_role() == ("eureka?", None)
    # two pane dirs claiming the same host tag: ambiguous
    jobs.write_json(good / "spec.json", {"role": "eureka", "repo": env.repo})
    _hosts(monkeypatch, [(good, "host-tag"), (forged, "host-tag")])
    assert eureka_role.caller_role() == ("eureka?", None)
    # the tag matches no known host
    _hosts(monkeypatch, [(good, "other-tag")])
    assert eureka_role.caller_role() == ("factory", None)
    # a corrupt spec.json
    (good / "spec.json").write_text("[1, 2]")
    _hosts(monkeypatch, [(good, "host-tag")])
    assert eureka_role.caller_role() == ("eureka?", None)


def test_caller_role_follows_termsess_eureka_pane(env, monkeypatch):
    monkeypatch.setattr(termsess, "EUREKA_PANE", 5, raising=False)
    d7 = _pane(env.repo, 7, {"role": "eureka", "repo": env.repo})
    _hosts(monkeypatch, [(d7, "host-tag")])
    assert eureka_role.caller_role() == ("factory", None)
    d5 = _pane(env.repo, 5, {"role": "eureka", "repo": env.repo})
    _hosts(monkeypatch, [(d5, "host-tag")])
    assert eureka_role.caller_role() == ("eureka", env.real)


# --- C1: role.json in the pane dir, fail-closed for a pane-7 dir ---------------------------------
def test_caller_role_record_role_json(env, monkeypatch):
    monkeypatch.setattr(termsess, "EUREKA_PANE", 7, raising=False)
    d = _pane(env.repo, 7, {"role": "eureka", "repo": env.real}, "role.json")
    assert not (d / "spec.json").exists()                  # the PTY host deleted it once read
    _hosts(monkeypatch, [(d, "host-tag")])
    assert eureka_role.caller_role() == ("eureka", env.real)


def test_caller_role_record_fail_closed_pane7(env, monkeypatch):
    monkeypatch.setattr(termsess, "EUREKA_PANE", 7, raising=False)
    d = _pane(env.repo, 7, {"state": "running", "repo": env.real}, "state.json")   # no role.json at all
    _hosts(monkeypatch, [(d, "host-tag")])
    assert eureka_role.caller_role() == ("eureka", env.real)
    (d / "role.json").write_text("{not json")                                      # unreadable role.json
    assert eureka_role.caller_role() == ("eureka", env.real)
    jobs.write_json(d / "role.json", {"role": "factory", "repo": env.real})        # another role in a pane-7 dir
    assert eureka_role.caller_role() == ("eureka", env.real)


def test_caller_role_record_forged_elsewhere(env, monkeypatch, tmp_path):
    monkeypatch.setattr(termsess, "EUREKA_PANE", 7, raising=False)
    d3 = _pane(env.repo, 3, {"role": "eureka", "repo": env.real}, "role.json")     # role.json in a Claude pane's dir
    _hosts(monkeypatch, [(d3, "host-tag")])
    assert eureka_role.caller_role() == ("factory", None)
    assert not eureka_role.eureka_alive()                                          # provably pane 3: no snapshot
    other = tmp_path / "elsewhere"
    other.mkdir()
    d7 = _pane(env.repo, 7, {"role": "eureka", "repo": str(other)}, "role.json")   # names another repo than its hash
    _hosts(monkeypatch, [(d7, "host-tag")])
    assert eureka_role.caller_role() == ("eureka?", None)                    # cannot be told: owns nothing
    assert eureka_role.eureka_alive()                                              # cannot be told: checked


# --- F01: unsetting CLAUDECODE / the kill tag does not lift Eureka's limits ----------------------
def test_gate_eureka_without_env_vars(world, monkeypatch):
    monkeypatch.setattr(termsess, "EUREKA_PANE", 7, raising=False)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv(proctree.TAG_VAR, raising=False)
    assert not eureka_role.active()
    d = _pane(world.repo, 7, {"role": "eureka", "repo": world.real}, "role.json")
    _hosts(monkeypatch, [(d, "host-tag")])                 # this process descends from the Eureka host
    for argv in (("idea", "park", "--repo", world.repo, "--text", "x"), ("req", "ack", world.closed, "--none", "--why", "nothing to do here"),
                 ("goal", "new", "--repo", world.repo, "--title", "t"), ("task", "finish", world.req_task)):
        with pytest.raises(OrchestratorError, match="refused"):
            eureka_role.gate(_args(*argv))
    with pytest.raises(OrchestratorError, match="for the Factory only"):
        eureka_role.require("factory", "req ack")
    assert eureka_role.gate(_args("req", "take", world.own_req)) is None
    assert eureka_role.require("eureka", "req rule") is None
    # Ve's shell while that Eureka pane runs: not under its host -> unaffected (no Factory-side refusals either)
    _hosts(monkeypatch, [(d, "host-tag")], tag=None)
    assert eureka_role.gate(_args("req", "take", world.own_req)) is None
    assert eureka_role.require("eureka", "req rule") is None


def test_gate_no_snapshot_without_eureka_host(env, monkeypatch):
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv(proctree.TAG_VAR, raising=False)
    monkeypatch.setattr(termsess, "EUREKA_PANE", 7, raising=False)
    d1 = _pane(env.repo, 1, {"state": "running", "repo": env.real}, "state.json")
    _hosts(monkeypatch, [(d1, "host-tag")])

    def boom(snapshot=None):
        raise AssertionError("no process snapshot while no Eureka pane runs")
    monkeypatch.setattr(orch_base, "pane_host_ancestor", boom)
    assert eureka_role.gate(_args("idea", "park", "--repo", env.repo, "--text", "x")) is None


# --- Round 2: ideas are the Factory's -------------------------------------------------------------
def test_eureka_idea_gate(world, monkeypatch, capsys):
    argvs = (("idea", "park", "--repo", world.repo, "--text", "x"), ("idea", "list"), ("idea", "show", "I-1"),
             ("idea", "promote", "I-1", "--req", world.own_req), ("idea", "drop", "I-1", "--why", "long enough"))
    _as(monkeypatch, "factory")
    for argv in argvs:
        assert eureka_role.gate(_args(*argv)) is None, argv
    _as(monkeypatch, "eureka", world.real)
    for argv in argvs:
        a = _args(*argv)
        assert eureka_role.command(a) == f"idea {argv[1]}"
        with pytest.raises(OrchestratorError, match="not for the Eureka pane"):
            eureka_role.gate(a)
    code, _, err = run(capsys, "idea", "park", "--repo", world.repo, "--text", "from Eureka")
    assert code == 2 and not (store.root() / "ideas").exists()


# --- G-13 W2-T4: one Eureka per owner ------------------------------------------------------------
ALICE, BOB = "app:alice", "app:bob"


def _owned(env, capsys, question, owner):
    """A submitted REQ of the env repo whose owner is `owner` (None = shared), written as `req new` writes it."""
    t = tasks.new_task("from", repo=env.real).id
    code, out, err = run(capsys, "req", "new", "--repo", env.repo, "--title", "t", "--kind", "experiment", "--question", question,
                         "--decision", "d?", "--from-task", t, "--default", "keep")
    assert code == 0, err
    rid = out.split()[0] if out.startswith("REQ-") else out.split()[1]
    d = store.read_req(rid)
    d["owner"] = owner
    jobs.write_json(store.req_dir(rid) / "req.json", d)
    return rid


@pytest.fixture
def owners(env, capsys, monkeypatch):
    """alice's REQ (older), bob's REQ, a shared REQ, and a `--req` task of each; then the gate is active."""
    a, b, s = (_owned(env, capsys, q, o) for q, o in (("Alice?", ALICE), ("Bob?", BOB), ("Shared?", None)))
    ta, tb = (tasks.new_task("arm", repo=env.real, req=r).id for r in (a, b))
    monkeypatch.setenv("CLAUDECODE", "1")
    env.__dict__.update(a=a, b=b, s=s, ta=ta, tb=tb)
    return env


def _cli_as(monkeypatch, repo, owner):
    """`run` (cli.main) as that owner's Eureka: ancestry decides, not CLAUDECODE (unset: no worker refusal)."""
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.setattr(eureka_role, "eureka_alive", lambda: True)
    _as(monkeypatch, "eureka", repo, owner)


def _owner_pane(repo, owner, doc_owner=None):
    """An owner Eureka's pane dir (named by (repo key, e:<owner>)) holding the role.json termsess.start writes."""
    return _pane(repo, "e:" + owner, {"role": "eureka", "repo": os.path.realpath(repo),
                                      "owner": doc_owner or owner}, "role.json")


def test_owner_eureka_lists_and_takes_only_own(owners, monkeypatch, capsys):
    _cli_as(monkeypatch, owners.real, ALICE)
    for argv in (("req", "list"), ("req", "show", owners.b), ("task", "list")):
        assert eureka_role.gate(_args(*argv)) is None, argv
    only = orch_reqs_tasks().req_task_filter(owners.real, ALICE)
    assert only(tasks.resolve(owners.ta)) and not only(tasks.resolve(owners.tb))
    for rid in (owners.b, owners.s):
        code, _, err = run(capsys, "req", "take", rid)
        assert code == 2 and "belongs to" in err and store.read_req(rid)["state"] == "submitted"
    code, _, err = run(capsys, "req", "take", owners.a)
    assert code == 0, err
    assert store.read_req(owners.a)["state"] == "working"


def orch_reqs_tasks():
    from ccbridge import orch_reqtasks
    return orch_reqtasks


def test_owner_eureka_refused_other_owners_req_result_rule_and_tasks(owners, monkeypatch):
    _as(monkeypatch, "eureka", owners.real, ALICE)
    b, tb = owners.b, owners.tb
    for argv in (("req", "result", b, "--verdict", "adopt", "--file", "x"), ("req", "rule", b, "--file", "x"),
                 ("req", "ask", b, "--question", "q"), ("req", "fail", b, "--why", "w"),
                 ("req", "reject", b, "--why", "w"), ("req", "cancel", b, "--why", "w"),
                 ("eureka", "analyze", b, "--runs", "-"),
                 ("task", "new", "--repo", owners.repo, "--spec", "s", "--checklist", "c", "--req", b),
                 ("task", "continue", tb), ("task", "finish", tb, "--no-commit"), ("task", "note", tb, "x"),
                 ("answer", tb, "1", "x", "--why", "w"), ("verify", tb, "P1", "--accept", "--why", "w"),
                 ("problem", "add", tb, "x", "--rationale", "r", "--why", "w")):
        with pytest.raises(OrchestratorError, match=f"belongs to owner {BOB}; the Eureka of owner {ALICE}"):
            eureka_role.gate(_args(*argv))
    # the handlers repeat the check (defence in depth), past the gate
    with pytest.raises(OrchestratorError, match="belongs to owner"):
        orch_reqs.req_rule(b, '{"metric": "m"}')
    with pytest.raises(OrchestratorError, match="belongs to owner"):
        orch_reqs.req_result(b, "adopt", "# r")
    with pytest.raises(OrchestratorError, match="belongs to owner"):
        orch_reqs.req_take(b)
    assert store.read_req(b)["state"] == "submitted"
    assert eureka_role.gate(_args("task", "continue", owners.ta)) is None


def test_shared_eureka_refused_owned_req(owners, monkeypatch):
    _as(monkeypatch, "eureka", owners.real, None)
    for argv in (("req", "take", owners.a), ("req", "result", owners.b, "--verdict", "adopt", "--file", "x"),
                 ("task", "continue", owners.ta)):
        with pytest.raises(OrchestratorError, match="the Eureka of no owner \\(shared\\) may not"):
            eureka_role.gate(_args(*argv))
    assert eureka_role.gate(_args("req", "take", owners.s)) is None
    only = orch_reqs_tasks().req_task_filter(owners.real, None)
    assert not only(tasks.resolve(owners.ta)) and not only(tasks.resolve(owners.tb))


def test_owner_from_dir_name_not_env(owners, monkeypatch):
    d = _owner_pane(owners.repo, ALICE)
    _hosts(monkeypatch, [(d, "host-tag")])
    for k, v in (("CCBRIDGE_TERM_PANE", f"x:eureka:{BOB}"), ("CCBRIDGE_ORCH", BOB)):
        monkeypatch.setenv(k, v)
    assert eureka_role.caller_role_owner() == ("eureka", owners.real, ALICE)
    assert eureka_role.caller_role().owner == ALICE
    assert eureka_role.gate(_args("req", "take", owners.a)) is None
    with pytest.raises(OrchestratorError, match="belongs to owner"):
        eureka_role.gate(_args("req", "take", owners.b))
    # the shared pane's dir (7) whose role.json claims alice: the dir name says shared
    d7 = _pane(owners.repo, 7, {"role": "eureka", "repo": owners.real, "owner": ALICE}, "role.json")
    _hosts(monkeypatch, [(d7, "host-tag")])
    assert eureka_role.caller_role_owner() == ("eureka", owners.real, None)


def test_forged_owner_role_json_owns_nothing(owners, monkeypatch):
    d = _owner_pane(owners.repo, ALICE, doc_owner=BOB)       # alice's dir, its role.json rewritten to bob
    _hosts(monkeypatch, [(d, "host-tag")])
    assert eureka_role.caller_role() == ("eureka?", None)
    for rid in (owners.a, owners.b, owners.s):
        with pytest.raises(OrchestratorError, match="owns nothing"):
            eureka_role.gate(_args("req", "take", rid))
    for argv in (("orch", "msg", "x", "hi"), ("task", "continue", owners.ta), ("req", "ack", owners.a, "--none",
                                                                                 "--why", "nothing to do here")):
        with pytest.raises(OrchestratorError, match="refused"):
            eureka_role.gate(_args(*argv))
    with pytest.raises(OrchestratorError, match="owns nothing|for the Eureka pane only"):
        orch_reqs.req_take(owners.a)
    for argv in (("req", "list"), ("req", "show", owners.a), ("log", "x")):
        assert eureka_role.gate(_args(*argv)) is None, argv


def test_two_dirs_one_host_fails_closed(owners, monkeypatch):
    da, db = _owner_pane(owners.repo, ALICE), _owner_pane(owners.repo, BOB)
    _hosts(monkeypatch, [(da, "host-tag"), (db, "host-tag")])     # a copied state.json: one host in two dirs
    assert eureka_role.caller_role() == ("eureka?", None)
    for rid in (owners.a, owners.b):
        with pytest.raises(OrchestratorError, match="owns nothing"):
            eureka_role.gate(_args("req", "take", rid))
    with pytest.raises(OrchestratorError, match="for the Eureka pane only"):
        eureka_role.require("eureka", "req rule", owners.a)
    with pytest.raises(OrchestratorError, match="for the Factory only"):
        eureka_role.require("factory", "req ack")
    assert eureka_role.gate(_args("req", "list")) is None


def test_eureka_cannot_ack_or_reply_for_its_owner(owners, monkeypatch, capsys):
    _as(monkeypatch, "eureka", owners.real, ALICE)
    a = owners.a
    for argv in (("req", "ack", a, "--none", "--why", "nothing to do here"), ("req", "reply", a, "--answer", "x"),
                 ("req", "observe", a, "--metric", "m", "--value", "1"),
                 ("req", "new", "--repo", owners.repo, "--title", "t", "--kind", "discovery", "--question", "q", "--decision", "d",
                  "--goal", "G-1")):
        with pytest.raises(OrchestratorError, match="not for the Eureka pane"):
            eureka_role.gate(_args(*argv))
    with pytest.raises(OrchestratorError, match="for the Factory only"):
        orch_reqs.req_ack(a, None, why="nothing to do here")


def test_take_refused_while_owner_has_working_req(owners, monkeypatch, capsys):
    monkeypatch.delenv("CLAUDECODE")
    a2 = _owned(owners, capsys, "Alice again?", ALICE)              # filed by the Factory, after alice's first
    _cli_as(monkeypatch, owners.real, ALICE)
    assert run(capsys, "req", "take", owners.a)[0] == 0
    code, _, err = run(capsys, "req", "take", a2)
    assert code == 2 and f"refused: work {owners.a} first (oldest first, one at a time)" in err
    assert store.read_req(a2)["state"] == "submitted"
    with pytest.raises(OrchestratorError, match=f"work {owners.a} first"):
        eureka_role.gate(_args("task", "new", "--repo", owners.repo, "--spec", "s", "--checklist", "c", "--req", a2))
    with pytest.raises(OrchestratorError, match=f"work {owners.a} first"):
        orch_reqs.req_take(a2)
    assert eureka_role.gate(_args("req", "reject", a2, "--why", "not mine to answer")) is None
    assert eureka_role.gate(_args("task", "new", "--repo", owners.repo, "--spec", "s", "--checklist", "c",
                                  "--req", owners.a)) is None          # more tasks of the REQ it works: fine
    _as(monkeypatch, "eureka", owners.real, BOB)                     # bob's Eureka is not held up by alice's work
    assert eureka_role.gate(_args("req", "take", owners.b)) is None


def test_take_refused_when_older_submitted_req_of_owner(owners, monkeypatch, capsys):
    monkeypatch.delenv("CLAUDECODE")
    a2 = _owned(owners, capsys, "Alice again?", ALICE)              # filed by the Factory, after alice's first
    _cli_as(monkeypatch, owners.real, ALICE)
    for argv in (("req", "take", a2), ("req", "rule", a2, "--file", "x"),
                 ("task", "new", "--repo", owners.repo, "--spec", "s", "--checklist", "c", "--req", a2)):
        with pytest.raises(OrchestratorError, match=f"refused: work {owners.a} first"):
            eureka_role.gate(_args(*argv))
    assert eureka_role.gate(_args("req", "reject", a2, "--why", "out of scope")) is None
    code, _, err = run(capsys, "req", "reject", a2, "--why", "out of scope for now")
    assert code == 0, err
    assert run(capsys, "req", "take", owners.a)[0] == 0


def test_knows_owners_flag_set():
    from ccbridge import eureka_ids, eureka_owner
    assert eureka_role.KNOWS_OWNERS is True and eureka_ids.gate_ready()
    assert eureka_owner.of_owner is eureka_ids.of_owner


def test_board_hides_owned_req_items_only_while_owner_eureka_lives(owners, monkeypatch):
    from ccbridge import orch_board, orch_reqtasks
    monkeypatch.setattr(orch_reqtasks, "nopane_reqs", lambda: set())
    states = {owners.a: "submitted", owners.b: "working", owners.s: "submitted"}
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    assert orch_board._eurekas(states) == set()               # no Eureka alive: the Factory sees every REQ's items
    d = _owner_pane(owners.repo, ALICE)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {100: (d, "t", "s")})
    assert orch_board._eurekas(states) == {owners.a}          # alice's Eureka is not the shared one, nor bob's


def test_board_shared_req_items_need_shared_eureka(owners, monkeypatch):
    from ccbridge import orch_board, orch_reqtasks
    monkeypatch.setattr(orch_reqtasks, "nopane_reqs", lambda: set())
    states = {owners.a: "submitted", owners.b: "working", owners.s: "submitted"}
    d7 = _pane(owners.repo, 7, {"role": "eureka", "repo": owners.real}, "role.json")
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {100: (d7, "t", "s")})
    assert orch_board._eurekas(states) == {owners.s}          # the shared Eureka works only owner-null REQs
    da = _owner_pane(owners.repo, ALICE)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {100: (d7, "t", "s"), 101: (da, "t", "s")})
    assert orch_board._eurekas(states) == {owners.a, owners.s}



def test_watch_eureka_sees_only_its_owners_reqs(owners, monkeypatch):
    from unittest import mock
    from ccbridge import cli_watch, config, orchestrator

    def lines(caller):
        out = []
        with mock.patch.object(orchestrator, "eureka_caller", return_value=caller):
            cli_watch.watch(config.load(), rounds=1, interval=0, window=False, out=out.append, sleep=lambda s: None)
        return [ln.split(":")[0].split()[-1] for ln in out if "req_new" in ln]
    assert lines(eureka_role.with_owner(("eureka", owners.real), ALICE)) == [owners.a]
    assert lines(("eureka", owners.real)) == [owners.s]                # a plain tuple: the shared Eureka
    assert lines(eureka_role.with_owner(("eureka?", None), None)) == []
