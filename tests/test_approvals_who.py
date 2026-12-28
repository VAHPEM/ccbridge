# -*- coding: utf-8 -*-
"""Who can approve (docs/design/STORE.md 3.2, "Approvals"): the administrator's own window, and nobody else. Each refusal through its real way in: HTTP over the
board's socket, the store's door, the command line; each leaves the table as it was."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import door_case
import store_cluster
from board_http import BoardConnection, serve
from test_askq_ui import PANE, SHELL, N, sender
from ccbridge import (approvals, boardsock, config, orch_base, orch_ident, repoid, store, store_approvals, store_door_client, store_door_switch, store_paused, tasks, termauth,
                      webapproval)

ROOT = Path(__file__).resolve().parent.parent
HOST = "host:infra"


def git(repo, *args):
    p = subprocess.run(["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


def commit(repo, name, text):
    (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"change {name}")
    return git(repo, "rev-parse", "HEAD")


class World:
    """A board on this home's socket, a host's repository that waits, and the administrator's window: this process."""

    def __init__(self, tmp, mp, cleanup, version=None):
        self.home, self.mp = tmp / "ccb", mp
        self.db = store_cluster.Database(self.home, version=version)
        cleanup(self.db.drop if hasattr(self.db, "drop") else (lambda: None))
        self.repo = tmp / "infra"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.first = commit(self.repo, "net.conf", "port 1\n")
        config.save({"store": "on", "approvals_host": ["infra"]})
        repoid.meet(str(self.repo))
        (tmp / "runs").mkdir()
        serve(str(tmp / "runs"), cleanup)
        self.window = termauth.new_login(accounts=True, window=os.getpid())
        sender(mp)

    def ask(self, method="POST", path=webapproval.PATH, doc=None, login="", head=None):
        c = BoardConnection()
        try:
            h = {boardsock.LOGIN: login or self.window, **({} if doc is None else {"Content-Type": "application/json"}), **(head or {})}
            c.request(method, path, None if doc is None else json.dumps(doc), {k: v for k, v in h.items() if v is not None})
            r = c.getresponse()
            return r.status, json.loads(r.read())
        finally:
            c.close()

    def click(self, version=None, what=HOST, **kw):
        return self.ask(doc={"what": what, "version": version or self.first}, **kw)

    def rows(self):
        return self.db.admin("SELECT what, version, person FROM approvals")

    def refused(self, got, status, why):
        assert got[0] == status and why in got[1]["error"], got
        assert self.rows() == [] and self.db.admin("SELECT count(*) FROM events WHERE text LIKE 'approved %'")[0][0] == 0


@pytest.fixture
def world(tmp_path, monkeypatch, request):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    orch_ident.forget(), store_paused._known.clear()
    yield World(tmp_path, monkeypatch, request.addfinalizer)
    store.close()
    orch_ident.forget(), store_paused._known.clear()


# --- the one way in ------------------------------------------------------------------------------------------------------------
def test_approvals_who_the_administrators_window_approves_one_version(world):
    st, doc = world.ask("GET")
    assert st == 200 and doc["admin"] and [(r["what"], r["version"], r["files"]) for r in doc["rows"]] == [(HOST, world.first, ["net.conf"])]
    assert world.click() == (200, {"what": HOST, "version": world.first, "state": "approved"})
    assert world.rows() == [(HOST, world.first, "ve")]
    assert world.db.admin("SELECT kind, person FROM events WHERE text LIKE 'approved %'") == [("decision", "ve")]
    assert world.ask("GET")[1]["rows"] == [] and world.click()[0] == 409          # it waits no more
    second = commit(world.repo, "net.conf", "port 2\n")
    assert store_approvals.approved([(HOST, second)]) == set()                    # one more commit: no yes
    st, doc = world.ask("GET", f"{webapproval.PATH}?what={HOST}&version={second}")
    assert st == 200 and "-port 1" in doc["patch"] and "+port 2" in doc["patch"]


def test_approvals_who_a_version_that_is_not_on_the_list_any_more(world):
    second = commit(world.repo, "net.conf", "port 2\n")
    world.refused(world.click(world.first), 409, "the list changed")
    world.refused(world.click(second, what="host:other"), 409, "the list changed")
    world.refused(world.click(second[:12]), 400, "a whole commit")


def test_approvals_who_a_change_that_is_not_utf8_is_shown(world):
    (world.repo / "net.conf").write_bytes(b"# caf\xe9\nport 2\n")
    git(world.repo, "commit", "-qam", "latin-1")
    v = git(world.repo, "rev-parse", "HEAD")
    st, doc = world.ask("GET", f"{webapproval.PATH}?what={HOST}&version={v}")
    assert st == 200 and "+# caf\ufffd\n" in doc["patch"] and "+port 2" in doc["patch"]
    assert world.click(v)[0] == 200


def test_approvals_who_what_cannot_be_shown_cannot_be_approved(world):
    def broken(x, limit=None):
        raise ValueError("no diff")
    world.mp.setattr(approvals, "patch", broken)
    assert world.ask("GET", f"{webapproval.PATH}?what={HOST}&version={world.first}")[0] == 500
    world.refused(world.click(), 409, "cannot be shown")


# --- everybody else --------------------------------------------------------------------------------------------------------------
def test_approvals_who_not_a_login_without_the_mark(world):
    world.refused(world.click(login=termauth.new_login()), 403, "only the window that the administrator opened")
    world.refused(world.click(login=termauth.new_login(accounts=True)), 403, "only the window that the administrator opened")


def test_approvals_who_not_without_a_login(world):
    world.refused(world.click(head={boardsock.LOGIN: None}), 401, "locked")
    world.refused(world.click(login="0" * 64), 401, "locked")


def test_approvals_who_not_a_copied_login(world):
    """The window's own login, in another process of the same account that is under no pane."""
    code = ("import json, sys; sys.path.insert(0, sys.argv[1])\nfrom ccbridge import boardsock\n"
            "st, _, body = boardsock.request('POST', sys.argv[2], headers={'Content-Type': 'application/json'}, body=sys.argv[3].encode(), login=sys.argv[4])\nprint(json.dumps([st, json.loads(body)]))")
    from ccbridge import webask
    world.mp.setattr(webask, "refusal", lambda pid: None)            # nothing above it is a worker's
    p = subprocess.run([sys.executable, "-c", code, str(ROOT), webapproval.PATH, json.dumps({"what": HOST, "version": world.first}), world.window], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    world.refused(tuple(json.loads(p.stdout)), 403, "a copied login")
    assert world.click()[0] == 200                                   # the same login in its own window


def test_approvals_who_not_the_login_of_a_window_that_is_gone(world):
    dead = subprocess.Popen(["true"])
    dead.wait()
    assert termauth.may_approve(termauth.new_login(accounts=True, window=dead.pid), dead.pid) is False
    doc = json.loads((world.home / "term" / "logins.json").read_text())
    for rec in doc.values():
        if "window" in rec:
            rec["window"][1] -= 1                                    # its number went to another process
    (world.home / "term" / "logins.json").write_text(json.dumps(doc))
    world.refused(world.click(), 403, "a copied login")


@pytest.mark.parametrize("above, why", [(PANE, "under a pane"), ({**SHELL, N + 60: (N + 50, N + 60, "claude --resume x")}, "under Claude Code"),
                                        ({**SHELL, N + 60: (N + 40, N + 60, "/usr/bin/python3 -m ccbridge _runner /x/jobs/j1")}, "under a job")], ids=["pane", "worker", "job"])
def test_approvals_who_not_a_process_under_a(world, above, why):
    sender(world.mp, above)
    world.refused(world.click(), 403, why)


def test_approvals_who_not_a_worker_by_its_environment(world):
    sender(world.mp, env={os.getpid(): [b"CLAUDECODE=1"]})
    world.refused(world.click(), 403, "a worker's or a pane's process")


def test_approvals_who_not_a_window_opened_from_a_pane(world, monkeypatch):
    """Its login is made with the real `mint`, by a process that a pane started (`is_ve` false)."""
    from ccbridge import deskapp, orchestrator
    monkeypatch.setattr(orchestrator, "refuse_inside_worker", lambda: None)
    monkeypatch.setenv(deskapp.NOT_VE, "1")
    assert deskapp.is_ve() is False
    login = deskapp.mint(None, deskapp.is_ve())
    assert termauth.still_valid(login)
    world.refused(world.click(login=login), 403, "not one from a pane")


def test_approvals_who_the_real_window_gets_the_mark(world, monkeypatch):
    from ccbridge import cli_account, deskapp, orchestrator
    monkeypatch.setattr(orchestrator, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr(cli_account, "_is_ve", lambda: True)
    monkeypatch.delenv(deskapp.NOT_VE, raising=False)
    login = deskapp.mint(None, deskapp.is_ve())
    assert termauth.may_approve(login, os.getpid()) and not termauth.may_approve(login, 1)
    assert world.click(login=login)[0] == 200


def test_approvals_who_not_the_client_of_another_machine(world):
    """`ccbridge app dial` sends the other machine's requests with a login of its own (`boarddial`)."""
    from ccbridge import boarddial
    src = Path(boarddial.__file__).read_text()
    assert "new_login(ttl=" in src and "window=" not in src.split("new_login(", 1)[1].split(")", 1)[0]
    world.refused(world.click(login=termauth.new_login(ttl=600)), 403, "another machine")


def test_approvals_who_not_another_person(world, monkeypatch):
    door_case.second(world.db)
    monkeypatch.setattr(boardsock, "person", lambda uid: "bo")
    world.refused(world.click(), 403, "only the administrator approves")
    st, doc = world.ask("GET")
    assert st == 200 and doc["admin"] is False and [set(r) for r in doc["rows"]] == [{"kind", "what", "task", "whose", "repo"}]
    assert world.ask("GET", f"{webapproval.PATH}?what={HOST}&version={world.first}")[0] == 403


def test_approvals_who_not_a_paused_administrator(world):
    world.db.admin("UPDATE people SET state = 'paused' WHERE id = 've'")
    st, doc = world.click()
    assert st in (403, 409) and "paused" in doc["error"], doc
    assert world.rows() == []


def test_approvals_who_not_another_page_and_not_a_form(world):
    world.refused(world.click(head={"Origin": "https://example.invalid"}), 403, "another page")
    world.refused(world.ask(doc={"what": HOST, "version": world.first}, head={"Content-Type": "text/plain"}), 400, "a JSON body")
    for q in ("", f"?what={HOST}&version={world.first}"):
        assert world.ask("GET", webapproval.PATH + q)[0] == 200 and world.rows() == []        # looking is no click


def test_approvals_who_never_through_the_door(world):
    """No listed function writes one, and the door's own role has no right on the table."""
    from ccbridge import store_door_list
    assert set(store_door_list.CALLS["store_approvals"]) == {"there", "of", "recent"}
    with door_case.opened(world.home):
        store_door_client.drop()
        with pytest.raises(store.StoreError):
            store_door_client.call("store_approvals.put", "change", (HOST, world.first, "ve"), {})
        with pytest.raises(store.StoreError), store.writer("ve").transaction() as tx:
            tx.run("INSERT INTO approvals (what, version, person) VALUES (%(w)s, %(v)s, 've')", {"w": HOST, "v": world.first})
    import psycopg2
    from ccbridge import store_door_rights, store_tasks
    with store_door_switch.core_thread(), pytest.raises((store.StoreError, psycopg2.Error), match="permission|refused|denied"):
        with store_tasks.transaction() as tx:
            store_door_rights.enter(tx, "ve")
            tx.run("INSERT INTO approvals (what, version, person) VALUES (%(w)s, %(v)s, 've')", {"w": HOST, "v": world.first})
    assert world.rows() == []


def test_approvals_who_not_a_command_or_another_process(world):
    """The code itself, called in a process that is not the running board."""
    code = ("import sys; sys.path.insert(0, sys.argv[1])\nfrom ccbridge import orch_base, store_approvals\norch_base.refuse_inside_worker = lambda: None\n"
            "store_approvals.put(sys.argv[2], sys.argv[3], 've')")
    p = subprocess.run([sys.executable, "-c", code, str(ROOT), HOST, world.first], capture_output=True, text=True, timeout=60)
    assert p.returncode != 0 and "only the running board writes an approval" in p.stderr and world.rows() == []


def test_approvals_who_a_store_of_version_5_says_so(tmp_path, monkeypatch, request):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    orch_ident.forget()
    old = World(tmp_path, monkeypatch, request.addfinalizer, version=5)
    st, doc = old.click()
    assert st == 409 and "approvals need version 6 of the store and it has 5" in doc["error"]
    assert "version 6" in old.ask("GET")[1]["error"]
    store.close()
    orch_ident.forget()
