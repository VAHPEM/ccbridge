# -*- coding: utf-8 -*-
"""`ccbridge approval list | show | check` as a real process (docs/design/STORE.md 3.2, "Approvals, as built"): it only looks. `check` says yes (exit 0) for one row
alone; no row is exit 1; whatever cannot be told is exit 2."""
import json
import os
import subprocess
import sys

import pytest

import store_cluster
from test_approvals_who import HOST, ROOT, World, commit, world  # noqa: F401 - the fixture
from ccbridge import approvals, cli_parser, config


def run(w, *args, **env):
    e = w.db.env(**env)
    p = subprocess.run([sys.executable, "-m", "ccbridge", "approval", *args], capture_output=True, text=True, timeout=60, env=e, stdin=subprocess.DEVNULL)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def test_approvals_command_check_only_this_very_commit(world):  # noqa: F811
    code, out, _ = run(world, "check", HOST, world.first)
    assert code == 1 and out.startswith("not approved: ") and len(out.splitlines()) == 1
    assert world.click()[0] == 200
    code, out, _ = run(world, "check", HOST, world.first)
    assert code == 0 and out == f"{HOST} at {world.first} is approved"
    second = commit(world.repo, "net.conf", "port 2\n")
    for what, version in ((HOST, second), ("host:other", world.first), ("merge:infra", world.first), (HOST, world.first[:12]), (HOST, world.first.upper() + "0"), (HOST, "main"), (HOST, "")):
        code, out, _ = run(world, "check", what, version)
        assert code == 1 and out.startswith("not approved: ") and len(out.splitlines()) == 1, (what, version, out)


def test_approvals_command_check_what_cannot_be_told_is_2(world):  # noqa: F811
    assert world.click()[0] == 200
    cfg = config.load()
    config.save({"store": "off", "approvals_host": ["infra"]})
    code, out, err = run(world, "check", HOST, world.first)
    assert (code, out) == (2, "") and "the store" in err and len(err.splitlines()) == 1
    config.save({"store": "on", "approvals_host": ["infra"]})
    assert run(world, "check", HOST, world.first)[0] == 0
    (world.home / "config.json").write_text("{ broken")
    assert run(world, "check", HOST, world.first)[0] not in (0, 1)
    assert cfg["store"] == "on"
    assert run(world, "check", HOST)[0] == 2 and run(world, "check")[0] == 2          # a forgotten argument is no yes


def test_approvals_command_check_a_store_that_is_away_is_2(world):  # noqa: F811
    assert world.click()[0] == 200
    world.db.drop()
    code, out, err = run(world, "check", HOST, world.first)
    assert (code, out) == (2, "") and "cannot be told" in err, err


def test_approvals_command_an_older_store_says_so(tmp_path, monkeypatch, request):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    w = World(tmp_path, monkeypatch, request.addfinalizer, version=5)
    code, out, err = run(w, "check", HOST, w.first)
    assert (code, out) == (2, "") and "approvals need version 6 of the store and it has 5" in err


def test_approvals_command_a_closed_pipe_changes_no_answer(world):  # noqa: F811
    e = world.db.env()
    r, wr = os.pipe()
    os.close(r)
    p = subprocess.run([sys.executable, "-m", "ccbridge", "approval", "check", HOST, world.first], stdout=wr, stderr=subprocess.DEVNULL, env=e, timeout=60)
    os.close(wr)
    assert p.returncode not in (0, 2)


def test_approvals_command_lists_and_shows(world):  # noqa: F811
    code, out, _ = run(world, "list")
    assert code == 0 and out == f"waits: {HOST}  {world.first}  change net.conf"
    code, out, _ = run(world, "show", HOST, "--patch")
    assert code == 0 and "risk files: net.conf" in out and "+port 1" in out
    assert world.rows() == []                           # looking approves nothing
    world.click()
    code, out, _ = run(world, "list")
    assert code == 0 and out.startswith(f"{HOST}  {world.first}  approved by ve at ")
    second = commit(world.repo, "net.conf", "port 2\n")
    d = json.loads(run(world, "list", "--json")[1])
    assert [x["version"] for x in d["waiting"]] == [second] and [x["version"] for x in d["approved"]] == [world.first]
    assert "at" not in d["waiting"][0]
    code, out, _ = run(world, "show", HOST, world.first)
    assert code == 0 and "approved by ve" in out and "waits" not in out
    assert "not approved, and it does not wait" in run(world, "show", "host:other")[1]


def test_approvals_command_shows_all_of_a_change_that_the_window_cuts(world):  # noqa: F811
    v = commit(world.repo, "big.txt", ("y" * 79 + "\n") * (approvals.PATCH_MAX // 80 + 1000) + "the last line\n")
    x = approvals.item(HOST, v)
    assert approvals.patch(x)[1] and "the last line" not in approvals.patch(x)[0]
    code, out, _ = run(world, "show", HOST, "--patch")
    assert code == 0 and "+the last line" in out


def test_approvals_command_has_no_way_to_approve(world):  # noqa: F811
    sub = next(a for a in cli_parser.build_parser()._actions if isinstance(a.choices, dict))
    mine = next(a for a in sub.choices["approval"]._actions if isinstance(a.choices, dict))
    assert set(mine.choices) == {"list", "show", "check"}
    for words in (("approve", HOST, world.first), ("add", HOST, world.first), ("check", HOST, world.first, "--approve"), ("show", HOST, world.first, "--yes"), ("list", "--approve")):
        assert run(world, *words, CCBRIDGE_APPROVE="1", CCBRIDGE_APPROVED_BY="ve")[0] == 2
    assert run(world, "check", HOST, world.first, CCBRIDGE_APPROVE="1", CCBRIDGE_APPROVED_BY="ve")[0] == 1
    assert world.rows() == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
