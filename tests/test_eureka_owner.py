# -*- coding: utf-8 -*-
"""A REQ's owner (G-13 design "Owner", `ccbridge/eureka_owner.py`): `req new` writes the caller's orchestrator identity
(`<repo>/p<N>` for a pane, `app:<name>` for `--owner` / `--as`, null otherwise) once; `--owner` under a pane is refused;
transitions never change it; old REQs read null; `req list --mine`; the board's REQ rows carry it. Hermetic: scratch
CCBRIDGE_HOME (`test_eureka_cli.env`), the pane host lookup patched as `test_orch_identity` does."""
import json
import os

import pytest

from ccbridge import eureka_store as store, jobs, orch_base, orch_ident, orch_reqs, proctree, termsess, webeureka, webterm
from ccbridge.orch_base import OrchestratorError
from test_eureka_cli import env, run, _task  # noqa: F401 - the fixture

WORKER_VARS = ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV)


@pytest.fixture
def home(env, monkeypatch):
    for v in WORKER_VARS:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)   # this suite may run under a job
    monkeypatch.setattr(orch_reqs, "_open_pane", lambda cfg, r, owner=None: env.panes.append((r, owner)) or "pane")
    orch_ident.forget()
    yield env
    orch_ident.forget()


def _pane(monkeypatch, repo, pane, tag="host-tag"):
    """A live pane host of `repo`'s pane `pane` that is our ancestor (as test_orch_identity._pane)."""
    d = termsess.pane_path(webterm.repo_key(str(repo)), pane)
    d.mkdir(parents=True, exist_ok=True)
    jobs.write_json(d / "state.json", {"state": "running", "repo": os.path.realpath(repo), "tag": tag})
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {4242: (d, tag, "start")})
    monkeypatch.setattr(orch_base, "pane_host_ancestor", lambda snapshot=None: tag)
    orch_ident.forget()


def _new(capsys, env, *extra, question="Is new faster?", task=None):
    orch_ident.forget()
    t = task or _task(env)
    code, out, err = run(capsys, "req", "new", "--repo", env.repo, "--title", "t", "--kind", "experiment",
                         "--question", question, "--decision", "switch?", "--from-task", t, "--default", "keep",
                         *extra)
    rid = out.split()[1] if out.startswith("existing") else (out.split()[0] if code == 0 else None)
    return code, rid, out, err


def _owner(rid):
    return store.read_req(rid).get("owner", "MISSING")


def test_pane_caller_owns_its_req(home, monkeypatch, capsys):
    _pane(monkeypatch, home.repo, 2)
    code, rid, _out, err = _new(capsys, home)
    assert code == 0, err
    assert _owner(rid) == f"{os.path.basename(home.real)}/p2"


def test_owner_flag_outside_a_pane_is_an_app_name(home, capsys):
    code, rid, _out, err = _new(capsys, home, "--owner", "bob")
    assert code == 0, err
    assert _owner(rid) == "app:bob" and home.panes[-1] == (home.real, "app:bob")   # passed on (unused until W2-T5)
    code, rid2, _out, err = _new(capsys, home, "--owner", "app:carol", question="Other?")
    assert code == 0, err
    assert _owner(rid2) == "app:carol"
    assert run(capsys, "req", "new", "--repo", home.repo, "--title", "t", "--kind", "experiment", "--question", "q", "--decision",
               "d", "--from-task", _task(home), "--default", "k", "--owner", "Bad_Name")[0] == 2


def test_same_name_twice_same_owner(home, capsys):
    t = _task(home)
    _c, r1, _o, _e = _new(capsys, home, "--owner", "bob", question="First?", task=t)
    _c, r2, _o, _e = _new(capsys, home, "--owner", "bob", question="Second?", task=t)
    assert r1 != r2 and _owner(r1) == _owner(r2) == "app:bob"
    code, r3, out, _e = _new(capsys, home, "--owner", "dave", question="First?", task=t)
    assert code == 0 and r3 == r1 and "owner app:bob" in out      # dedup key without owner: the first owner keeps it
    assert _owner(r1) == "app:bob"


def test_no_owner_outside_a_pane_is_null(home, capsys):
    code, rid, _out, err = _new(capsys, home)
    assert code == 0, err
    assert _owner(rid) is None


def test_global_as_is_the_same_owner(home, capsys):
    orch_ident.forget()
    code, out, err = run(capsys, "--as", "app:bob", "req", "new", "--repo", home.repo, "--title", "t", "--kind", "experiment",
                         "--question", "Q?", "--decision", "d", "--from-task", _task(home), "--default", "k")
    assert code == 0, err
    assert _owner(out.split()[0]) == "app:bob"


def test_owner_under_a_pane_refused(home, monkeypatch, capsys):
    _pane(monkeypatch, home.repo, 3)
    code, rid, _out, err = _new(capsys, home, "--owner", "bob")
    assert code == 2 and rid is None
    assert "owner comes from the pane" in err
    assert store.all_reqs() == []


def test_transition_refuses_owner_change(home, capsys):
    _c, rid, _o, _e = _new(capsys, home, "--owner", "bob")
    with pytest.raises(OrchestratorError, match="owner"):
        store.transition(rid, "working", "eureka", "take", owner="app:mallory")
    assert _owner(rid) == "app:bob" and store.read_req(rid)["state"] == "submitted"


def test_old_req_without_key_reads_null(home, capsys):
    _c, rid, _o, _e = _new(capsys, home, "--owner", "bob")
    store.update_req(rid, lambda d: d.pop("owner"))
    from ccbridge import eureka_owner          # here, not at the top: on main each test fails on its own
    r = store.read_req(rid)
    assert "owner" not in r and eureka_owner.owner_of(r) is None
    assert eureka_owner.owner_of({"owner": ""}) is None and eureka_owner.of_owner(None) == 7
    assert eureka_owner.of_owner("app:bob") == "e:app:bob"


def test_req_list_mine(home, capsys):
    _c, r1, _o, _e = _new(capsys, home, "--owner", "bob", question="Bob's?")
    _c, r2, _o, _e = _new(capsys, home, "--owner", "carol", question="Carol's?")
    _c, r3, _o, _e = _new(capsys, home, question="Shared?")
    orch_ident.forget()
    code, out, _err = run(capsys, "--as", "app:bob", "req", "list", "--mine", "--json")
    assert code == 0 and [r["id"] for r in json.loads(out)] == [r1]
    orch_ident.forget()
    code, out, _err = run(capsys, "req", "list", "--mine", "--json")
    assert code == 0 and json.loads(out) == []                     # no identity: owns nothing
    orch_ident.forget()
    code, out, _err = run(capsys, "req", "list", "--json")
    assert {r["id"] for r in json.loads(out)} == {r1, r2, r3}


def test_eureka_open_close_restart_take_owner(home, capsys, monkeypatch):
    from ccbridge import orchestrator
    seen = []
    for name in ("eureka_open", "eureka_close", "eureka_restart"):
        monkeypatch.setattr(orchestrator, name, lambda cfg, repo, *a, _n=name, **kw: seen.append((_n, kw)) or "ok")
    assert run(capsys, "eureka", "open", "--repo", home.repo, "--owner", "bob")[0] == 0
    assert run(capsys, "eureka", "restart", "--repo", home.repo, "--shared")[0] == 0
    assert run(capsys, "eureka", "close", "--repo", home.repo, "--owner", "app:bob")[0] == 0
    assert [kw.get("owner") for _n, kw in seen] == ["app:bob", None, "app:bob"]
    with pytest.raises(SystemExit):
        run(capsys, "eureka", "open", "--repo", home.repo, "--owner", "bob", "--shared")
    assert run(capsys, "eureka", "open", "--repo", home.repo, "--owner", "Not An Owner")[0] == 2
    assert len(seen) == 3


def test_webeureka_row_has_owner(home, capsys):
    _c, r1, _o, _e = _new(capsys, home, "--owner", "bob")
    _c, r2, _o, _e = _new(capsys, home, question="Shared?")
    store.update_req(r2, lambda d: d.pop("owner"))                  # an old REQ
    rows = {r["id"]: r for r in webeureka.eureka_doc(None)["reqs"]}
    assert rows[r1]["owner"] == "app:bob"
    assert "owner" in rows[r2] and rows[r2]["owner"] is None


@pytest.mark.parametrize("me", ["c#tools/p2", "c\x01x/p3", "repo/eureka", "repo/p2", "app:ve"])
def test_owner_for_new_maps_through_of_owner(home, monkeypatch, me):
    """Every owner `req new` writes maps to an Eureka pane id (one owner grammar, review t1211-025053 F1); an
    identity `of_owner` refuses (a '#' or control char in the repo folder, a Eureka pane) writes None (shared)."""
    from ccbridge import eureka_ids, eureka_owner
    monkeypatch.setattr(orch_ident, "whoami", lambda *a, **k: (me, "/x", "app" if me.startswith("app:") else "pane"))
    owner = eureka_owner.owner_for_new()
    if owner is None:
        assert not eureka_ids.valid_owner(me)
    else:
        assert owner == me and eureka_owner.of_owner(owner) == "e:" + me
