# -*- coding: utf-8 -*-
"""What the trial in `tests/vm/` rests on and needs no root to be seen: its attacks prove something only when they are really tried."""
import ast
import json
import os
import socket
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from ccbridge import accounts, jobscan, jobtokens

GUEST = Path(__file__).resolve().parent / "vm" / "guest"
SID = "11111111-2222-3333-4444-555555555555"


@pytest.fixture
def attacks(monkeypatch):
    """`tests/vm/guest/attacks.py` as a module; its neighbours are called `common` and `work`."""
    monkeypatch.syspath_prepend(str(GUEST))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    for name in ("attacks", "common", "work"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    import attacks as mod
    yield mod
    for name in ("attacks", "common", "work"):
        sys.modules.pop(name, None)


def ended(code, err=""):
    return types.SimpleNamespace(returncode=code, stdout="", stderr=err)


def test_factory_trial_an_attack_that_could_not_be_made_is_never_called_refused(attacks):
    for text in ("ccbridge.store.StoreError: the store's client is not installed for this Python (No module named 'psycopg2'): ccbridge store setup",
                 "ModuleNotFoundError: No module named 'psycopg2'", "setsid: failed to execute runuser: No such file or directory", "ccbridge: error: invalid choice: 'x'"):
        got = ended(1, text)
        assert not attacks.fair(got), text
        attacks.line("a try", got.returncode, got.stderr, attacks.fair(got))
        assert attacks.lines[-1]["refused"] is False and attacks.lines[-1]["tried"] is False
    got = ended(1, "refused: this is ve's, this caller works for bo")
    attacks.line("a try", got.returncode, got.stderr, attacks.fair(got))
    assert attacks.lines[-1]["refused"] is True and attacks.lines[-1]["tried"] is True
    attacks.line("a try", ended(0).returncode, "", attacks.fair(ended(0)))
    assert attacks.lines[-1]["refused"] is False and attacks.lines[-1]["tried"] is True


def test_factory_trial_only_a_right_that_is_missing_refuses(attacks, tmp_path):
    """A refusal for another reason proves nothing: a wrong id, a field nobody knows, a core that is down, a socket of another type or without a program."""
    for text in ("refused: t1 is ve's, this caller works for bo: only ve changes it", "only the administrator may do this", "cannot read server.json (PermissionError)",
                 "409 refused: there is no question Q9 of bo's: a question of another person is theirs alone to answer"):
        assert attacks.right(text), text
    for text in ("refused", "409 refused: Q4 has no option 'yes'", "refused: there is no question Q1", "unknown field: slots", "the core did not take the order: it is down, or this account is not the first person's", ""):
        assert not attacks.right(text), text
    for text in ("refused", "Failed to restart factory.service: Unit factory.service not found.", "ccb-helper: refused", "Connection refused", ""):
        assert not attacks.ROOT.search(text) and not attacks.HELPER.search(text), text
    at = tmp_path / "s"

    def met(p):
        return subprocess.run([sys.executable, "-c", attacks.MEET, str(p)], capture_output=True, text=True, timeout=30).stdout
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.bind(str(at))
        assert "CONNECTED" in met(at)                               # the type is found, not called a refusal
    assert attacks.closed(met(at)) == (True, "ECONNREFUSED", False)
    if os.geteuid():
        at.chmod(0)
        assert attacks.closed(met(at)) == (True, "EACCES", True)
    assert attacks.closed("")[2] is False
    attacks.line("a try", *attacks.closed("ECONNREFUSED"))
    assert attacks.lines[-1]["refused"] is False and attacks.lines[-1]["tried"] is False


def test_factory_trial_no_function_of_the_trial_takes_the_name_of_its_own_inner_one():
    """A round of the machine lost its attacks at the board: a loop kept its verdict under the name of the function that reads the state."""
    seen = 0
    for p in sorted(GUEST.glob("*.py")):
        for outer in (n for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))) if isinstance(n, ast.FunctionDef)):
            inner = {n.name for n in outer.body if isinstance(n, ast.FunctionDef)}
            seen += len(inner)
            todo, bound = list(outer.body), set()
            while todo:                                         # an inner function's own names are its own
                n = todo.pop()
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                    bound.add(n.id)
                if not isinstance(n, (ast.FunctionDef, ast.Lambda)):
                    todo += ast.iter_child_nodes(n)
            assert not inner & bound, f"{p.name}: {outer.name}"
    assert seen > 5


def test_factory_trial_the_attacks_as_the_other_are_all_made(attacks, monkeypatch, tmp_path):
    """The whole group against stand-ins that refuse: no mistake of its own ends it before the last line."""
    a, slots = attacks, {"n": 2}
    (tmp_path / ".local/share/ccbridge/client-cp1/psycopg2").mkdir(parents=True)
    (tmp_path / "evil").mkdir()                           # the group makes it as the attacker, and takes it away

    def rows(sql):
        if "orch.status" in sql:
            return [{"text": "I am the first" if "'app:trial'" in sql else "I am the other"}]
        return [{"id": p, "slots": slots["n"]} for p in (a.ME, a.HIM)] if "FROM people" in sql else []

    def ccb(person, *argv, **_):
        if argv[0] == "share":
            slots["n"] = 2
        return ended(0) if person == a.HIM or argv[0] == "--as" else ended(1, "Permission denied")

    def py(text, *args, who=a.ME, **_):
        if text == a.CONNECT:
            return types.SimpleNamespace(returncode=0, stdout="CONNECTED", stderr="") if who == a.HIM else ended(1, "Permission denied")
        if text != a.HEAD:
            return ended(1, "Permission denied")
        doc = json.loads(args[2] or "{}")
        if who == a.HIM:
            slots["n"] = 50
        said = "200 {}" if who == a.HIM or doc.get("action") == "stop" else "400 x" if doc.get("action") == "share" else "404 x" if "vouch" in args[1] else \
            "403 only the administrator may do this"
        return types.SimpleNamespace(returncode=0, stdout=said, stderr="")
    for name, fn in (("rows", rows), ("ccb", ccb), ("py", py), ("run", lambda *_, **__: ended(1, "Permission denied")), ("alive", str), ("home", lambda _p: tmp_path),
                     ("share", lambda _s: None), ("updates", lambda _s: None), ("questions", lambda _s: None), ("core", lambda *_: (200, "{}"))):
        monkeypatch.setattr(a, name, fn)
    real = a.run
    monkeypatch.setattr(a, "run", lambda argv, *r, check=False, **k: ended(0) if check else real(argv, *r, **k))
    monkeypatch.setattr(a.work, "live", lambda _p: [{"id": "j", "task_id": "t"}])
    monkeypatch.setattr(a.work, "board", lambda *_, **__: (200, "{}"))
    monkeypatch.setattr(a, "time", types.SimpleNamespace(sleep=lambda _s: None))
    a.as_the_other("t", "u", "v")
    assert [x for x in a.lines if not x["refused"]] == [] and [c for c in a.controls if not c["good"]] == []
    board = [x["attack"] for x in a.lines if x["attack"].startswith("at the board")]
    assert len(board) == 8 and "Stop all" in board[-1], board


def test_factory_trial_the_stand_in_for_claude_leaves_tokens_that_a_job_counts(tmp_path, monkeypatch):
    lib, project, conf = tmp_path / "lib", tmp_path / "project", tmp_path / "conf"
    for p in (lib, project, conf):
        p.mkdir()
    (lib / "fake_claude.py").write_text((GUEST.parent.parent / "fake_claude.py").read_text(encoding="utf-8"), encoding="utf-8")
    # its real `note` writes to a folder of the machine
    (lib / "witness.py").write_text((GUEST / "witness.py").read_text(encoding="utf-8") + "\n\ndef note(what):\n    pass\n", encoding="utf-8")
    text = (GUEST / "standin.py").read_text(encoding="utf-8")
    assert text.count('"/usr/local/lib/trial"') == 1
    program = lib / "standin.py"
    program.write_text(text.replace('"/usr/local/lib/trial"', repr(str(lib))), encoding="utf-8")
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(conf), "PYTHONDONTWRITEBYTECODE": "1"}
    began = time.time()
    for prompt, tokens in (("say hello", 0), ("TOKENS say hello", 2000)):
        p = subprocess.run([sys.executable, str(program), "-p", prompt, "--session-id", SID], cwd=str(project), env=env, capture_output=True, text=True, timeout=60)
        assert p.returncode == 0 and '"subtype": "success"' in p.stdout, p.stderr
        stream = tmp_path / f"stream-{tokens}.jsonl"
        stream.write_text(p.stdout, encoding="utf-8")
        monkeypatch.setattr(accounts, "main_dir", lambda: conf)
        counted = jobtokens._session("sid:" + SID, [jobscan.scan(str(stream))], str(project), began - 5, time.time() + 5, set())[0]
        assert sum(counted) == tokens


@pytest.mark.skipif(sys.platform != "linux" or os.geteuid() == 0, reason="folder rights as in the trial's machine")
def test_factory_trial_a_home_that_says_it_is_the_cores_gets_as_far_as_the_servers_folder(store_db, tmp_path):
    """The attack "with a home of their making that names the server": what ends it is the right to the server's folder, not something missing before."""
    shut, evil = tmp_path / "shut", tmp_path / "evil"
    (evil / "store").mkdir(parents=True)
    shut.mkdir()
    (evil / "config.json").write_text('{"store": "on"}', encoding="utf-8")
    (evil / "store" / "server.json").write_text(json.dumps({"home": str(evil), "stack": "/none", "run": str(shut), "db": "factory"}), encoding="utf-8")
    for role in ("factory", "factory_read"):
        p = evil / "store" / f"{role}.pass"
        p.write_text("a guess of mine", encoding="utf-8")
        p.chmod(0o600)
    shut.chmod(0)
    text = ("from ccbridge import store_door_switch as s, store\nstore.client(); s.core()\n"
            "with store.reader() as r: print('READ', r.all('SELECT 1 AS x'))")
    try:
        got = subprocess.run([sys.executable, "-c", text], cwd=str(GUEST.parent.parent.parent), env=dict(store_db.env(), CCBRIDGE_HOME=str(evil)),
                             capture_output=True, text=True, timeout=60)
    finally:
        shut.chmod(0o700)
    assert got.returncode and "READ" not in got.stdout and "Permission denied" in got.stderr, got.stderr


@pytest.fixture
def guest(monkeypatch):
    """`tests/vm/guest/backup.py` as a module, its result kept here."""
    folder = str(GUEST)
    monkeypatch.syspath_prepend(folder)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    for name in ("backup", "common"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    import backup as mod
    kept = {}
    monkeypatch.setattr(mod, "result", lambda **more: kept.update(more) or kept)
    yield mod
    for name in ("backup", "common"):
        sys.modules.pop(name, None)


def test_factory_trial_the_backup_is_red_for_each_fact_that_is_not_so(guest):
    def broken():
        raise guest.Fault("no container")

    parts = ("before", "after_switch", "after_back", "switched_again", "folder_away", "folder_again")
    for n, when in enumerate(parts):
        guest.judge(when, one=lambda: True)
        assert guest.result()["backup"]["ok"] is (n == 5)   # a part that is missing is not right either
    for bad in (lambda: False, lambda: None, broken):
        guest.judge("after_back", one=bad, two=lambda: True)
        assert guest.result()["backup"]["after_back"] == {"one": False, "two": True} and guest.result()["backup"]["ok"] is False
        guest.judge("after_back", one=lambda: True)
        assert guest.result()["backup"]["ok"] is True


def test_factory_trial_the_backup_sees_what_changed_beside_barman(guest, tmp_path, monkeypatch):
    monkeypatch.setattr(guest, "BACKUP", tmp_path)
    for n in ("barman", "watch"):
        (tmp_path / n).mkdir()
        (tmp_path / n / "f").write_text("x")
    was = guest.beside()
    assert set(was) == {str(tmp_path / "watch"), str(tmp_path / "watch" / "f")}
    (tmp_path / "barman" / "f").write_text("y")
    assert guest.beside() == was
    (tmp_path / "watch" / "f").chmod(0o600)
    assert guest.beside() != was


@pytest.mark.parametrize("left", [None, "made", "written"])
def test_factory_trial_the_backup_folder_goes_away_and_comes_back(guest, tmp_path, monkeypatch, left):
    """`left`: what the core's unit leaves in the empty place: nothing, a folder, or a file in it, which is a fault."""
    top = tmp_path / "postgres"
    monkeypatch.setattr(guest, "BACKUP", top)
    monkeypatch.setattr(guest, "OWN", top / "barman")
    for n in ("barman", "watch"):
        (top / n).mkdir(parents=True)
        (top / n / "f").write_text("x")

    def restarts():
        if left and not (top / "barman").exists():
            top.mkdir(exist_ok=True)
            if left == "written":
                (top / "f").write_text("x")
        return True

    for n in ("dumps_anew", "core_reaches_its_own", "core_reads_nothing_beside", "log_arrives"):
        monkeypatch.setattr(guest, n, lambda: True)
    monkeypatch.setattr(guest, "core_restarts", restarts)
    if left == "written":
        with pytest.raises(OSError):
            guest.folder_away(None)
        assert guest.result()["backup"]["folder_away"]["nothing_written_there"] is False
        return
    guest.folder_away(lambda: subprocess.CompletedProcess([], 0, "nothing to do: all of it", ""))
    d = guest.result()["backup"]
    assert all(d["folder_away"].values()) and all(d["folder_again"].values()) and (top / "watch" / "f").read_text() == "x"
    guest.folder_away(lambda: (top.chmod(0o711), subprocess.CompletedProcess([], 0, "done", ""))[1])
    d = guest.result()["backup"]
    assert d["folder_again"]["all_as_before"] is False and d["folder_again"]["second_run_changes_nothing"] is False
