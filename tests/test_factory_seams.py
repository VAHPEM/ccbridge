# -*- coding: utf-8 -*-
"""The seams between the core's account and a person's (docs/design/STORE.md 5.1), as far as one account can show them: which account must hold which
socket, who the core lets in, where the sockets lie and with which rights, and the spool that a person's program hands in through the door.
A second account is a user id that `corehome.uid_of` or `boardsock.peer`, replaced here, names; two real ones are in `tests/vm/`."""
import json
import os
import pwd
import stat
from pathlib import Path

import pytest

from ccbridge import boardpeople, boardsock, config, corehome, factory_core, orch_ident, store, store_door_client, store_spoolhand, term_server
from test_store_door import door                                                # noqa: F401
from test_store_door_runner_end import ends, files, once
from test_store_door_runner_rights import clean, job, runs  # noqa: F401 - `clean`: a fixture that every test gets

ME, OTHER = os.getuid(), 4_000_000_001
MINE = pwd.getpwuid(ME).pw_name


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    (tmp_path / "ccb").mkdir(mode=0o700)
    real = corehome.uid_of
    monkeypatch.setattr(corehome, "uid_of", lambda name: OTHER if name == "factory" else real(name))
    return tmp_path


def switch(tmp, core):
    d = {"store": "on", "door": "on", "core": core, "core_run": str(tmp / "run")}
    (config.home() / "config.json").write_text(json.dumps(d))
    (tmp / "run").mkdir(exist_ok=True, mode=0o750)
    (tmp / "run-people" / MINE).mkdir(parents=True, exist_ok=True, mode=0o710)


# --- who is who ----------------------------------------------------------------------------------------------------------
def test_factory_seams_one_account_is_as_it_was(home):
    assert not corehome.is_core() and not corehome.is_person() and corehome.owner("door") == ME
    assert boardsock.path("door") == config.home() / "run" / "door.sock" and boardsock.path("term") == config.home() / "run" / "term.sock"
    assert term_server.caller(OTHER) is None


def test_factory_seams_a_person_finds_the_sockets_outside_the_home(home):
    switch(home, "factory")
    assert corehome.is_person() and not corehome.is_core()
    assert boardsock.path("door") == home / "run" / "door.sock" and boardsock.path("board") == home / "run" / "board.sock"
    assert boardsock.path("term") == home / "run-people" / MINE / "term.sock"
    assert (corehome.owner("door"), corehome.owner("board"), corehome.owner("term")) == (OTHER, OTHER, ME)
    assert corehome.owner(corehome.terminal(MINE)) == ME


def test_factory_seams_an_account_that_is_gone_owns_nothing(home):
    switch(home, "nobodyhasthisname")
    assert corehome.owner("door") == corehome.NOBODY and not corehome.is_core()


@pytest.mark.parametrize("cfg, why", [({"core": "factory"}, "core needs store=on"), ({"core": "no such/name"}, "core must be"), ({"core_run": "run"}, "core_run must be")])
def test_factory_seams_a_config_that_can_not_be(home, cfg, why):
    (config.home() / "config.json").write_text(json.dumps(cfg))
    with pytest.raises(SystemExit, match=why):
        config.load()


def test_factory_seams_a_config_nobody_can_read_keeps_the_core(home):
    switch(home, "factory")
    assert corehome.is_person()
    (config.home() / "config.json").write_text("{")
    assert corehome.is_person()


# --- the sockets ---------------------------------------------------------------------------------------------------------
def test_factory_seams_the_cores_sockets_are_for_the_group(home):
    switch(home, MINE)
    s = boardsock.listen("board")
    try:
        boardsock.write_record("c", "board")
        at = home / "run"
        assert stat.S_IMODE(os.stat(at / "board.sock").st_mode) == 0o660 and stat.S_IMODE(os.stat(at / "board.json").st_mode) == 0o640
        assert stat.S_IMODE(os.stat(at / "board.lock").st_mode) == 0o600 and stat.S_IMODE(os.stat(at).st_mode) == 0o750
        assert boardsock.state()["pid"] == os.getpid()
    finally:
        s.close()


def test_factory_seams_a_socket_of_the_wrong_account_is_not_believed(home):
    """Somebody listens where the core or a person's terminal server should: nothing is sent."""
    switch(home, MINE)
    s = boardsock.listen("board")
    try:
        boardsock.write_record("c", "board")
        switch(home, "factory")                                                 # from now on the core is another account; we still listen
        with pytest.raises(boardsock.NotOwn, match="another account"):
            boardsock.connect(1.0)
        with pytest.raises(store.Down, match="another account holds its socket"):
            (home / "run" / "door.sock").symlink_to("board.sock")
            store_door_client._connect(0.0)
    finally:
        s.close()


def test_factory_seams_a_terminal_server_believes_the_core_alone(home, monkeypatch):
    switch(home, "factory")
    monkeypatch.setattr(boardpeople, "own", lambda: "ve")
    assert term_server.caller(OTHER) == "ve" and term_server.caller(ME) is None and term_server.caller(OTHER + 1) is None


# --- the core knows its people -------------------------------------------------------------------------------------------
def test_factory_seams_the_core_takes_the_person_from_the_account(home, monkeypatch):
    monkeypatch.setattr(corehome, "is_core", lambda: True)
    monkeypatch.setattr(boardpeople, "accounts", lambda: {"ve": MINE, "bo": "bo-account"})
    names = {ME: MINE, OTHER: "bo-account"}
    real = pwd.getpwuid

    def of(uid):
        return type("P", (), {"pw_name": names[uid]}) if uid in names else real(uid)
    with monkeypatch.context() as m:
        m.setattr(pwd, "getpwuid", of)
        assert [boardsock.person(u) for u in (ME, OTHER, 0, 4_000_000_009)] == ["ve", "bo", None, None]
    assert boardpeople.own() == orch_ident.UNKNOWN
    assert boardpeople.terminals() == {"ve": Path("/run/factory-people") / MINE / "term.sock", "bo": Path("/run/factory-people/bo-account/term.sock")}
    assert not boardpeople.is_here("ve")


def test_factory_seams_the_list_of_people_outlives_the_store(door, monkeypatch):                     # noqa: F811
    monkeypatch.setattr(corehome, "is_core", lambda: True)
    door.admin("UPDATE people SET account = %s WHERE id = 've'", (MINE,))

    def anew():
        boardpeople._rows.update(until=0.0)
    from ccbridge import store_door_switch
    with store_door_switch.core_thread():
        anew()
        assert boardpeople.of_account(ME) == "ve"
        monkeypatch.setattr(store, "reader", lambda *a, **k: (_ for _ in ()).throw(store.Down("away")))
        anew()
        assert boardpeople.of_account(ME) == "ve"
        boardpeople._rows.update(until=0.0, rows=None, home=None)               # a core that starts while the store is away
        assert boardpeople.of_account(ME) == "ve"
        (config.home() / "run" / "people.json").unlink()
        boardpeople._rows.update(until=0.0, rows=None, home=None)
        assert boardpeople.of_account(ME) is None


# --- the spool -----------------------------------------------------------------------------------------------------------
def left(tmp_path, monkeypatch):
    """A job whose runner is gone and could not reach the core: its end is a file."""
    from ccbridge import store_door, store_jobrun
    j = job(tmp_path)
    runs(j)
    with monkeypatch.context() as m:
        m.setattr(store_jobrun, "RETRY", 0.0)
        m.setattr(store_door_client, "WAIT", 0.3)
        m.setattr(store_door, "NAME", "nobody-listens")
        store_door_client.drop()
        ends(j)
    store_door_client.drop()
    store_door_client._runner.clear()                       # from here on this process is a person's program, no runner
    assert files()
    return j


def test_factory_seams_the_spool_goes_through_the_door_once(door, tmp_path, monkeypatch):           # noqa: F811
    j = left(tmp_path, monkeypatch)
    d = config.home() / "spool"
    kept = {x: (d / x).read_bytes() for x in files()}
    assert store_spoolhand.send() == len(kept)
    once(door, j)
    for x, data in kept.items():                                                # the answer was lost: the same files again
        (d / x).write_bytes(data)
    assert store_spoolhand.send() == len(kept)
    once(door, j)


def test_factory_seams_a_spool_file_nobody_signed_stays(door, tmp_path, monkeypatch, capsys):       # noqa: F811
    j = left(tmp_path, monkeypatch)
    d = config.home() / "spool"
    for x in files():
        doc = json.loads((d / x).read_text())
        (d / x).write_text(json.dumps(dict(doc, body=doc["body"].replace('"done"', '"failed"'))))
    before = files()
    assert store_spoolhand.send() == 0 and store_spoolhand.send() == 0
    assert files() == before and door.admin("SELECT ended FROM jobs WHERE id = %s", (j.id,)) == [(None,)]
    assert capsys.readouterr().err.count("wrong signature") == 1


def test_factory_seams_nobody_hands_in_another_persons_end(door, tmp_path, monkeypatch):            # noqa: F811
    import door_case
    j = left(tmp_path, monkeypatch)
    door_case.second(door)
    before = files()
    monkeypatch.setattr(pwd, "getpwuid", lambda uid, real=pwd.getpwuid: type("P", (), {"pw_name": "bo"}) if uid == OTHER else real(uid))
    with door_case.calls_as(OTHER):
        orch_ident.forget()
        store_door_client.drop()
        assert store_spoolhand.send() == 0
    orch_ident.forget()
    assert files() == before and door.admin("SELECT ended FROM jobs WHERE id = %s", (j.id,)) == [(None,)]


def test_factory_seams_the_core_away_keeps_the_spool(door, tmp_path, monkeypatch):                  # noqa: F811
    from ccbridge import store_door
    left(tmp_path, monkeypatch)
    before = files()
    monkeypatch.setattr(store_door, "NAME", "nobody-listens")
    monkeypatch.setattr(store_door_client, "WAIT", 0.2)
    store_door_client.drop()
    with pytest.raises(store.Down):
        store_spoolhand.send()
    assert files() == before


# --- what a worker in the box reads -----------------------------------------------------------------------------------------
class Rounds:
    """The event `done`: set after `n` rounds."""
    def __init__(self, n):
        self.n = n

    def wait(self, _s):
        self.n -= 1
        return self.n < 0


def test_factory_seams_the_persons_program_writes_what_their_boxed_workers_read(home, monkeypatch):
    from ccbridge import store_board, store_live, store_public
    switch(home, "factory")
    states = [{"a": 1, "b": 1}, {"a": 1, "b": 1}, {"a": 1, "b": 2}]
    wrote = []
    monkeypatch.setattr(store_board, "revisions", lambda: states.pop(0))
    monkeypatch.setattr(store_public, "behind", lambda revs: {"a"})
    monkeypatch.setattr(store_public, "write", lambda changed, also, revs: wrote.append((changed, set(also))))
    store_public.keep(Rounds(3))
    assert wrote == [(None, {"a"}), ({"b"}, set())]             # all of it first, nothing without a change, then the changed one alone
    states[:], wrote[:] = [{"a": 1}], []
    monkeypatch.setattr(corehome, "is_core", lambda: True)
    store_live.Live()._changed(True)                            # the core writes none into its own home
    assert not wrote and len(states) == 1
    monkeypatch.setattr(corehome, "is_person", lambda: False)
    store_public.keep(Rounds(1))                                # one account: the board's server does it, as before
    assert not wrote and len(states) == 1


def test_factory_seams_a_file_for_others_is_never_met_unreadable(tmp_path, monkeypatch):
    p, seen, real = tmp_path / "index.json", [], os.replace

    def replace(a, b):
        if Path(b) == p:
            seen.append(stat.S_IMODE(os.stat(a).st_mode))
        real(a, b)
    monkeypatch.setattr(os, "replace", replace)
    old = os.umask(0o077)
    try:
        corehome.write_open(p, {"a": 1})
    finally:
        os.umask(old)
    assert seen == [0o644] and json.loads(p.read_text()) == {"a": 1} and [x.name for x in tmp_path.iterdir()] == ["index.json"]


def test_factory_seams_the_cores_own_table_is_read_by_the_core_alone(home):
    """It has folders of the people's homes and the addresses that are pushed to; the list for everybody has neither."""
    top = config.home()
    (top / "repos").mkdir()
    old = os.umask(0o022)                                       # as `switch.sh` fills the core's folder
    try:
        factory_core.write_table({"k": {"dir": "x.git", "branch": "main", "origin": "ssh://host/x", "path": "/home/somebody/x"}}, {})
    finally:
        os.umask(old)
    mine, open_to_all = top / "copies.json", top / "repos" / "index.json"
    assert [stat.S_IMODE(p.stat().st_mode) for p in (mine, open_to_all)] == [0o600, 0o644]
    assert "somebody" not in open_to_all.read_text() and "ssh:" not in open_to_all.read_text()
    assert factory_core.mergeq_table()["k"]["path"] == "/home/somebody/x"


# --- a folder that only its owner can look into ------------------------------------------------------------------------------
def test_factory_seams_the_core_makes_no_repository_of_a_folder_it_cannot_see(door, tmp_path):     # noqa: F811
    """It would become a second repository of the same project: the clone's `origin` cannot be read by the core."""
    from ccbridge import store_door_switch, store_repos, store_tasks
    closed = tmp_path / "closed"
    (closed / "clone" / ".git").mkdir(parents=True)
    closed.chmod(0)
    try:
        with pytest.raises(store.StoreError, match="repo add"), store_door_switch.core_thread(), store_tasks.transaction() as tx:
            store_repos.meet_in(tx, str(closed / "clone"))
    finally:
        closed.chmod(0o700)
    with store_door_switch.core_thread(), store_tasks.transaction() as tx:
        assert store_repos.meet_in(tx, str(closed / "clone"))


def test_factory_seams_the_persons_process_has_the_folder_written_down_first(home, monkeypatch):
    from ccbridge import eureka_store, logs, repoid, store_intake, tasks
    order = []
    monkeypatch.setattr(repoid, "meet", lambda p: order.append(("met", p)))
    said = {"repo": "/a/clone"}
    assert corehome.told(said) is said and order == []          # one account: the store sees the folder itself
    monkeypatch.setattr(corehome, "is_person", lambda: True)
    st = type("Store", (), {"new_task": lambda *a: order.append("task"), "create": lambda *a: order.append(a[1])})()
    monkeypatch.setattr(tasks, "on", lambda: True)
    monkeypatch.setattr(tasks, "_store", lambda: st)
    monkeypatch.setattr(eureka_store, "_st", lambda: st)
    monkeypatch.setattr(logs, "stored", lambda cfg: True)
    monkeypatch.setattr(logs, "resolve_repo", lambda p: p)
    monkeypatch.setattr(store_intake, "line", lambda *a, **k: order.append("line"))
    tasks.new_task("t", draft=True, repo="/a/clone", owner="ve")
    logs.write("m", repo="/a/clone", by="ve")
    assert order == [("met", "/a/clone"), "task", ("met", "/a/clone"), "line"]
    corehome.told({"repo": None})
    assert len(order) == 4


def test_factory_seams_a_version_that_runs_is_no_repository_of_its_own(door, tmp_path, monkeypatch):     # noqa: F811
    from ccbridge import mergeq_bare, repoid, store_door_switch, store_repos, store_tasks
    app = tmp_path / "app"
    for n in ("ccbridge-aaaa", "ccbridge-bbbb", "other"):
        (app / n / ".git").mkdir(parents=True)
    monkeypatch.setattr(config, "repo_root", lambda: app / "ccbridge-aaaa")
    (tmp_path / "checkout").mkdir()
    with store_door_switch.core_thread():
        own = repoid.meet(str(tmp_path / "checkout"))
        monkeypatch.setattr(mergeq_bare, "table", lambda: {own: {"dir": "ccbridge.git"}})
        assert not corehome.program(app / "ccbridge-aaaa")                  # one account: a checkout like any other
        monkeypatch.setattr(corehome, "account", lambda: "factory")
        monkeypatch.setattr(repoid, "meet", lambda p: pytest.fail("it was met"))
        assert corehome.told(str(app / "ccbridge-bbbb")) and not corehome.program(app / "other")
        with store_tasks.transaction() as tx:
            assert [store_repos.meet_in(tx, str(app / n)) for n in ("ccbridge-aaaa", "ccbridge-bbbb")] == [own, own]
