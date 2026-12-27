# -*- coding: utf-8 -*-
"""The live board and an outage (docs/design/STORE.md 2.2 "live board", 3.1): `LISTEN`, a signal nobody heard, a connection that broke, a server
that is away: the last page with its time and the store's sentence, never an empty one."""
import contextlib
import json
import os
import pathlib
import re
import signal as signal_
import subprocess
import sys
import threading
import time
import urllib.parse
from unittest import mock

import pytest

import board_http
import store_both
import store_cluster
from test_store_pages_cost import PAGES, Asked, a_world, fill, world  # noqa: F401  (world: a fixture)

from ccbridge import (boardpages, boardpeople, boardrows, boardsock, config, graphserver, orch_ident, overview_feed, store, store_limit, store_live, store_spool, store_tasks, tasks, termauth, termpoll, termsess, watch_round, webapi,
                      store_freeze, webterm, webwriter)


def filled(w):
    db, runs = w
    fill(db, 60, 100)
    graph = pathlib.Path(runs) / "t0000" / "graph.json"
    graph.parent.mkdir()
    graph.write_text(json.dumps({"nodes": []}))
    return db, runs


@pytest.fixture
def board(world):  # noqa: F811
    return filled(world)


@pytest.fixture
def alone(tmp_path, monkeypatch):
    """`board` in a server of this test's own: what the test does to the whole server reaches no other test."""
    with store_cluster.private_server() as up, a_world(tmp_path, monkeypatch, up) as w:
        yield filled(w)


def get(page, runs):
    h = Asked("/api/" + page, runs)
    assert webapi.route(h, boardpeople.own())             # as the server does, also while the store is away
    return h


def signal(db, kind="milestone"):
    db.admin("INSERT INTO events (kind, from_role, actor, trust, text) VALUES (%s, 'ccbridge', 'x', 'ccbridge', 'x')", (kind,))


@pytest.fixture
def live(board):
    seen = []
    one = store_live.Live(seen.append)
    one.seen = seen
    with mock.patch.object(store_live, "GAP", 0.0):
        yield one
    one._close()


# --- LISTEN ------------------------------------------------------------------------------------------------------------
def test_store_pages_live_a_change_is_read_at_once(board, live):
    live.step(0)
    assert live.seen == [True]                              # the first connect: everything
    live.step(0.05)
    assert live.seen == [True], "nothing happened"
    timer = threading.Timer(0.2, signal, (board[0],))
    began = time.monotonic()
    timer.start()
    live.step(120)                                          # far away: only the signal ends the wait
    assert live.seen == [True, False] and time.monotonic() - began < 60
    signal(board[0])                                        # it came while this thread was at something else
    began = time.monotonic()
    live.step(120)
    assert live.seen == [True, False, False] and time.monotonic() - began < 60


def test_store_pages_live_a_burst_is_one_round(board, live):
    live.step(0)
    for _ in range(50):
        signal(board[0])
    live._conn.cursor().execute("SELECT 1")                 # with its answer the server hands over all 50: else one read may get a part
    live.step(1)
    live.step(0)
    assert live.seen == [True, False]


def test_store_pages_live_the_runs_page_is_built_at_once(board, live):
    live.step(0)
    with mock.patch.object(webwriter, "wake_all") as woken:
        live.step(0)
        assert not woken.called
        signal(board[0])
        live.step(120)                                      # the signal ends the wait
        assert woken.called


def test_store_pages_live_a_lost_signal_costs_30_s_and_no_row(board, live):
    db, _runs = board
    assert store_live.EVERY == 30.0
    live.changed = lambda everything: live._changed(everything) or live.seen.append(everything)
    live.step(0)
    top = config.home() / "public" / "task-t0001.json"
    was = json.loads(top.read_text())
    db.admin("UPDATE tasks SET doc = doc || '{\"title\": \"changed unheard\"}', title = 'changed unheard', version = version + 1 WHERE id = 't0001'")
    live._conn.poll()
    live._conn.notifies[:] = []                             # the signal is lost
    live.step(0)
    assert json.loads(top.read_text()) == was and live.seen == [True]
    live._whole -= store_live.EVERY                         # 30 s later
    live.step(0)
    assert live.seen == [True, True] and "changed unheard" in top.read_text()


def test_store_pages_live_a_reconnect_reads_the_list_again(board, live):
    db, _runs = board
    live.step(0)
    db.admin("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()")
    signal(db)                                              # nobody listens
    live.step(0.2)
    assert live._conn is None or live.seen[-1] is True
    live.step(0)
    assert live.seen == [True, True]


def test_store_pages_live_a_failed_round_is_done_again(board, live, capsys):
    calls = []

    def changed(everything):
        calls.append(everything)
        if len(calls) < 3:
            raise store.Down("away")
    live.changed = changed
    live.step(0)
    live.step(0)
    live.step(0)
    live.step(0)
    assert calls == [True] * 3 and live.rounds == 1
    assert capsys.readouterr().err.count("public/*.json") == 1        # one line per outage


def test_store_pages_live_no_busy_loop_without_a_server(board, capsys):
    one = store_live.Live(lambda _e: None)
    tries = []
    real = store.open_connection
    with store_both.down(str(config.home()), quick=False), mock.patch.object(store, "open_connection", lambda *a, **k: (tries.append(1), real(*a, **k))[1]):
        th = threading.Thread(target=one.run, daemon=True)
        cpu, began = time.process_time(), time.monotonic()
        th.start()
        time.sleep(2.5)
        cpu, took = time.process_time() - cpu, time.monotonic() - began
        assert 1 <= len(tries) <= took + 2, tries
        assert cpu < 1.0
    end = time.monotonic() + 10
    while not one.rounds and time.monotonic() < end:        # it comes back by itself
        time.sleep(0.05)
    assert one.rounds
    one.stop()
    th.join(10)
    assert not th.is_alive()
    assert capsys.readouterr().err.count("the live connection") == 1


def test_store_pages_live_takes_the_spool_in(board, live):
    with mock.patch.object(store_spool, "take", return_value={"later": None}) as take:
        live.step(0)
        live.step(0)
    assert take.call_count == 2


def test_store_pages_live_goes_on_while_the_state_is_frozen(board, capsys):
    """`store import --from` freezes a home whose store is on: pages and `public/` go on, the spool waits, one line in the log, no busy loop."""
    db, runs = board
    odd = store_spool.folder() / "odd name"
    odd.parent.mkdir(mode=0o700, exist_ok=True)
    odd.write_text("x")                                     # its refusal is a row: a write
    said = "SELECT count(*) FROM events WHERE text LIKE '%%odd name%%'"
    one, takes, real = store_live.Live(), [], store_spool.take
    with mock.patch.object(store_spool, "take", lambda: (takes.append(1), real())[1]):
        th = threading.Thread(target=one.run, daemon=True)
        with store_freeze.hold("ccbridge store import --from x") as h:
            th.start()
            end = time.monotonic() + 20
            while not one.rounds and time.monotonic() < end:
                time.sleep(0.05)
            assert one.rounds and (config.home() / "public" / "tasks.json").is_file()
            n, cpu, began = len(takes), time.process_time(), time.monotonic()
            time.sleep(2.5)
            assert len(takes) - n <= time.monotonic() - began + 2 and time.process_time() - cpu < 1.0
            assert get("runs.json", runs).code == 200 and th.is_alive() and db.admin(said) == [(0,)]
            err = capsys.readouterr().err
            assert err.count("store: ") == 1 and "store: the spool: StoreError: refused, nothing was written" in err
            h.lift()
        end = time.monotonic() + 20
        while db.admin(said) == [(0,)] and time.monotonic() < end:
            time.sleep(0.05)
    one.stop()
    th.join(10)
    assert db.admin(said) == [(1,)] and not th.is_alive()


def test_store_pages_live_writes_the_file_of_a_changed_task_only(board, live):
    live.changed = lambda everything: live._changed(everything) or live.seen.append(everything)
    live.step(0)
    top = config.home() / "public"
    was = {p.name: p.stat().st_mtime_ns for p in top.glob("task-*.json")}
    assert "task-t0001.json" in was
    time.sleep(0.02)
    tasks.Task(config.tasks_dir() / "t0001").update(title="New words")
    live.step(5)
    now = {p.name: p.stat().st_mtime_ns for p in top.glob("task-*.json")}
    assert [n for n in now if now[n] != was.get(n)] == ["task-t0001.json"] and "New words" in (top / "tasks.json").read_text()


def test_store_pages_live_a_task_finished_in_a_whole_round_gets_its_file(board, monkeypatch):
    """Its last change is in its file: when its end falls into the round of every 30 s, when no board server ran, and when the round failed."""
    monkeypatch.setattr(store_live, "GAP", 0.0)
    ended = "t0005", "t0009", "t0013"
    top = config.home() / "public"
    said = {i: (lambda i=i: json.loads((top / f"task-{i}.json").read_text())["head"].splitlines()[0]) for i in ended}
    one = store_live.Live()
    one.step(0)
    assert not [i for i in ended if " done " in said[i]()]
    tasks.Task(config.tasks_dir() / ended[0]).update(status="done")
    one._whole = -store_live.EVERY                          # this round is also the one of every 30 s
    one.step(1)
    assert " done " in said[ended[0]]()
    tasks.Task(config.tasks_dir() / ended[1]).update(status="done")
    one._whole = -store_live.EVERY
    with mock.patch.object(store_live.store_public, "_put", side_effect=OSError("disk full")):
        one.step(1)
    one.step(1)
    assert " done " in said[ended[1]]()
    one._close()
    tasks.Task(config.tasks_dir() / ended[2]).update(status="done")         # no board server runs
    was = {p.name: p.stat().st_mtime_ns for p in top.glob("task-*.json")}
    two = store_live.Live()
    two.step(0)
    two._close()
    assert " done " in said[ended[2]]()
    final = {f"task-{t.id}.json" for t in tasks.all_tasks() if t.status() in tasks.FINAL}
    now = {p.name: p.stat().st_mtime_ns for p in top.glob("task-*.json")}
    assert [n for n in final if now[n] != was[n]] == [f"task-{ended[2]}.json"], "the other ended ones stay as they are"


def test_store_pages_live_a_burst_does_not_build_without_pause():
    """20 signals a second: `runs.json` is built every `EVERY` s at most, and the last signal is in a build that began after it."""
    began, seen, now = [], [], [0]

    def build():
        began.append(time.monotonic())
        seen.append(now[0])
        return f"body {len(began)}"
    with mock.patch.object(webwriter, "ENABLED", True):
        w = webwriter.Writer(build)
        w.body()
        time.sleep(webwriter.EVERY + 0.1)                   # past the first period: a wake alone could start the next one at once
        for n in range(1, 41):
            now[0] = n
            w.wake()
            time.sleep(0.05)
        end = time.monotonic() + 30
        while seen[-1] != 40 and time.monotonic() < end:
            time.sleep(0.01)
        t = time.monotonic()
        w.stop()
    assert seen[-1] == 40 and time.monotonic() - t < 2
    gaps = [b - a for a, b in zip(began[1:], began[2:])]
    assert len(began) >= 5 and min(gaps) >= webwriter.EVERY - 0.02, gaps


def test_store_pages_live_off_there_is_no_thread(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"store": "off"}))
    text = pathlib.Path(graphserver.__file__).read_text(encoding="utf-8")
    assert re.search(r"if store\.enabled\(\):\n +from \. import store_live\n +store_live\.start\(\)", text)
    assert text.count("store_live.start()") == 1
    assert not store.enabled()


# --- an outage ---------------------------------------------------------------------------------------------------------
def test_store_pages_live_outage_every_page_is_the_last_one_marked_old(board):
    _db, runs = board
    pages = PAGES + ("runs-delta.json?since=",)
    webwriter.stop_all()
    good = {p: get(p, runs) for p in pages}
    assert {(h.code, h.sent.get(boardpages.STATE)) for h in good.values()} == {(200, "ok")}
    webwriter.stop_all()
    with store_both.down(str(config.home()), quick=False):
        for p in pages:
            began = time.monotonic()
            h = get(p, runs)
            assert time.monotonic() - began < 2, "the page waits for a server that is away"
            assert h.code == 200 and "store is down" in urllib.parse.unquote(h.sent[boardpages.STATE]), p
            assert abs(float(h.sent[boardpages.AS_OF]) - time.time()) < 60
            old, new = json.loads(good[p].body), json.loads(h.body)
            for d in (old, new):
                d.pop("generated", None)
                for r in d.get("runs") or () if p.startswith("runs") else ():
                    r.pop("duration_s", None)               # by the clock: a page asked for after it may have built a newer runs.json
            assert new == old, p
    webwriter.stop_all()
    for p in pages:                                         # and back, without a restart
        h = get(p, runs)
        assert (h.code, h.sent[boardpages.STATE]) == (200, "ok") and boardpages.AS_OF not in h.sent


@contextlib.contextmanager
def frozen(db):
    """The server of this test alone (`alone`) answers nothing: its processes are stopped, its socket still takes connections."""
    if not db.up["private"]:
        raise AssertionError("this server is the whole run's: every other test would wait. Take the fixture `alone`")
    head = db.up["server"]

    def kids():
        got = subprocess.run(["ps", "-o", "pid=", "--ppid", str(head)], capture_output=True, text=True, check=True)
        return [int(x) for x in got.stdout.split()]
    below = []
    try:
        os.kill(head, signal_.SIGSTOP)
        below = kids()
        for p in below:
            os.kill(p, signal_.SIGSTOP)
        yield
    finally:
        for p in (*below, head):
            with contextlib.suppress(ProcessLookupError):
                os.kill(p, signal_.SIGCONT)


def test_store_pages_live_outage_frozen_refuses_the_shared_server(board):
    db, _runs = board
    with mock.patch.object(os, "kill") as kill, pytest.raises(AssertionError, match="the whole run's"):
        with frozen(db):
            pass
    assert not kill.called


def test_store_pages_live_outage_a_frozen_server_of_its_own_is_gone_after_a_failure():
    """The test fails, and its process may even die before it lets the server go on: no process and no folder stays, and the run's server answers."""
    shared = store_cluster.server()
    with pytest.raises(ZeroDivisionError):
        with store_cluster.private_server() as up:
            assert up["dir"] != shared["dir"] and up["server"] != shared["server"]
            os.kill(up["server"], signal_.SIGSTOP)
            1 / 0
    assert not os.path.exists(up["dir"]) and not store_cluster._stat(up["server"])
    code = ("import os, signal, sys\nsys.path.insert(0, sys.argv[1])\nimport store_cluster as s\nup = s.server(private=True)\n"
            "print(up['dir'], up['server'], up['keeper'], flush=True)\nos.kill(up['server'], signal.SIGSTOP)\nos.kill(os.getpid(), signal.SIGKILL)\n")
    p = subprocess.run([sys.executable, "-c", code, os.path.dirname(os.path.abspath(__file__))], env=dict(os.environ, PYTHONPATH=store_cluster.ROOT),
                       capture_output=True, text=True, timeout=90)
    d, pg, keeper = p.stdout.split()
    end = time.monotonic() + 30
    while os.path.exists(d) or store_cluster._stat(int(pg)) or store_cluster._stat(int(keeper)):
        assert time.monotonic() < end, "it stays behind"
        time.sleep(0.05)
    assert store_cluster._stat(shared["server"])


def test_store_pages_live_outage_a_server_that_answers_nothing(alone, monkeypatch):
    """The connection stays open and no answer comes: each page is the last one marked old, within its limit, `runs.json` of the writer too; then
    all goes on by itself."""
    db, runs = alone
    monkeypatch.setattr(store_limit, "LIMIT", 2.0)
    monkeypatch.setitem(store_limit._quiet, "until", 0.0)
    pages = "runs.json", "home.json", "eureka.json", "map.json?range=7d"
    with mock.patch.object(webwriter, "ENABLED", True):
        assert {get(p, runs).sent[boardpages.STATE] for p in pages} == {"ok"}
        was = webterm.repos(runs)
        with frozen(db):
            began, first = time.monotonic(), None
            while first is None and time.monotonic() - began < 15:             # the writer's body: "ok" until its build gave up
                h = get("runs.json", runs)
                first = time.monotonic() - began if h.sent[boardpages.STATE] != "ok" else None
                time.sleep(0.1)
            assert first is not None and first < webwriter.CALM + 2 * store_limit.LIMIT + 2, first
            for p in pages:
                began = time.monotonic()
                h = get(p, runs)
                assert time.monotonic() - began < 2 * store_limit.LIMIT + 2, p
                assert h.code == 200 and "store is down" in urllib.parse.unquote(h.sent[boardpages.STATE]) and boardpages.AS_OF in h.sent, p
            began = time.monotonic()
            assert webterm.repos(runs) == was and time.monotonic() - began < 2 * store_limit.LIMIT + 2
        end = time.monotonic() + 15
        while {get(p, runs).sent[boardpages.STATE] for p in pages} != {"ok"}:
            assert time.monotonic() < end, "the pages do not come back"
            time.sleep(0.2)


def test_store_pages_live_outage_a_locked_table_and_no_question_left_behind(board, monkeypatch):
    db, runs = board
    monkeypatch.setattr(store_limit, "LIMIT", 1.0)
    monkeypatch.setitem(store_limit._quiet, "until", 0.0)
    webwriter.stop_all()
    boardpages.forget()                                     # connections made with this limit
    assert get("home.json", runs).sent[boardpages.STATE] == "ok"
    c = store.client().connect(host=db.up["run"], user="postgres", dbname=db.name)
    try:
        c.cursor().execute("LOCK TABLE tasks IN ACCESS EXCLUSIVE MODE")          # as a migration does
        for _ in range(3):
            began = time.monotonic()
            h = get("home.json", runs)
            assert h.code == 200 and h.sent[boardpages.STATE] != "ok" and time.monotonic() - began < 4
        end = time.monotonic() + store_limit.LIMIT + store_limit.BEHIND + 3
        while db.admin("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'") != [(0,)]:
            assert time.monotonic() < end, "a question stays behind in the server"
            time.sleep(0.1)
    finally:
        c.close()
    assert get("home.json", runs).sent[boardpages.STATE] == "ok"


def test_store_pages_live_outage_a_locked_table_is_down_and_the_next_page_is_quick(board, monkeypatch):
    """The real limits, the server's own `lock_timeout` (5 s in deploy/postgres/postgresql.conf) too: the page's limit ends first, so the bar says that the
    store is down, and the next pages wait a second."""
    db, runs = board
    monkeypatch.setitem(store_limit._quiet, "until", 0.0)
    db.admin(f"ALTER DATABASE {db.name} SET lock_timeout = '5s'")
    webwriter.stop_all()
    boardpages.forget()
    with mock.patch.object(webwriter, "ENABLED", False):
        assert get("home.json", runs).sent[boardpages.STATE] == "ok"
        c = store.client().connect(host=db.up["run"], user="postgres", dbname=db.name)
        try:
            c.cursor().execute("LOCK TABLE tasks IN ACCESS EXCLUSIVE MODE")
            took = []
            for _ in range(3):
                began = time.monotonic()
                h = get("home.json", runs)
                took.append(time.monotonic() - began)
                assert h.code == 200 and "store is down (no answer in" in urllib.parse.unquote(h.sent[boardpages.STATE]) and boardpages.AS_OF in h.sent
            assert took[0] < store_limit.LIMIT + 2 and max(took[1:]) < 3, took
        finally:
            c.close()
        assert get("home.json", runs).sent[boardpages.STATE] == "ok"


def test_store_pages_live_outage_the_panes_stay_with_a_silent_server(alone, monkeypatch, tmp_path):
    """The Terminal's lists are processes: with a server that answers nothing they come within one limit, however many panes, and names come back."""
    db, runs = alone
    monkeypatch.setattr(store_limit, "LIMIT", 2.0)
    monkeypatch.setitem(store_limit._quiet, "until", 0.0)
    repo = tmp_path / "repo1"
    repo.mkdir()
    db.admin("UPDATE tasks SET doc = doc || jsonb_build_object('repo', %s::text), version = version + 1", (str(repo),))

    def rows():
        return webterm.repos(runs)
    key = rows()[0]["key"]
    for n in (1, 2, 3):
        d = termsess.pane_path(key, n)
        d.mkdir(parents=True)
        (d / "state.json").write_text(json.dumps({"state": "stopped", "repo": str(repo), "pane": n}))

    def ask():
        st, doc = termpoll.answer(key, False, rows)
        return st, [p["pane"] for p in doc["panes"]], termpoll.answer(None, True, rows)[0], len(boardpages.run(rows, None, boardpages.PANES, False))
    was = ask()
    assert was[:3] == (200, [1, 2, 3], 200) and was[3]
    with frozen(db):
        for most in (store_limit.LIMIT + 2 * store_limit.AGAIN, 3 * store_limit.AGAIN):          # three lists: the first waits longest
            got, began = [], time.monotonic()
            th = threading.Thread(target=lambda: got.append(ask()), daemon=True)
            th.start()
            th.join(most + 3)
            assert got == [was], (time.monotonic() - began, got)
    th.join(30)
    assert ask() == was


def test_store_pages_live_a_list_and_the_pages_in_it_share_one_limit():
    with watch_round.listing():
        watch_round.waited(3)
        with contextlib.suppress(ValueError), watch_round.page(True):         # `termwait.waiting_events`
            assert watch_round.hurried() and watch_round.waited(1) == 4
            raise ValueError
        with watch_round.fresh(), watch_round.page():
            assert watch_round.waited() == 4
        assert watch_round.hurried() and watch_round.waited() == 4
    assert not watch_round.hurried()
    with watch_round.page():
        watch_round.waited(2)
        with watch_round.listing():
            assert watch_round.waited() == 2
        assert watch_round.hurried()
    with watch_round.page():
        assert watch_round.waited() == 0
    with watch_round.listing():
        assert watch_round.waited() == 0


def test_store_pages_live_a_command_has_no_limit(board, monkeypatch):
    """The limit is the pages' alone, also in the process where one was made: a command, a writer waits as long as it takes."""
    _db, runs = board
    monkeypatch.setattr(store_limit, "LIMIT", 0.3)
    get("home.json", runs)
    began = time.monotonic()
    assert store_tasks.rows("SELECT 1 AS x FROM pg_sleep(0.8)") == [{"x": 1}]
    with store.reader() as r:
        assert r.one("SELECT 2 AS x FROM pg_sleep(0.8)") == {"x": 2}
    assert time.monotonic() - began >= 1.6


def test_store_pages_live_outage_a_page_never_seen_says_so_and_is_not_empty(board):
    _db, runs = board
    webwriter.stop_all()
    with store_both.down(str(config.home())):
        for p in PAGES:
            h = get(p, runs)
            assert h.code == 503 and "store is down" in json.loads(h.body)["error"] and "runs" not in json.loads(h.body), p
            assert "store is down" in urllib.parse.unquote(h.sent[boardpages.STATE])


def still(doc):
    """The document without what goes by the clock: a page is built more than once here, maybe in two different seconds."""
    doc.pop("generated", None)
    for r in doc.get("runs") or ():
        r.pop("duration_s", None)
    return doc


def test_store_pages_live_outage_in_the_middle_of_a_page_leaves_no_half_page(board):
    """The server goes away after some of a page's questions: whichever answer is the first to fail, also inside code that takes an error for
    "nothing there", the page is the old one."""
    _db, runs = board
    for page in ("runs.json", "home.json", "plans.json", "eureka.json", "map.json?range=7d"):
        webwriter.stop_all()
        get(page, runs)
        asked, real = [], store_tasks.rows
        with mock.patch.object(store_tasks, "rows", lambda *a, **k: (asked.append(1), real(*a, **k))[1]):
            webwriter.stop_all()
            good = still(json.loads(get(page, runs).body))          # the last one built is the one kept: the map's span moves each minute
        assert asked and good, page
        for at in range(len(asked)):
            n = []

            def rows(*a, **k):
                n.append(1)
                if len(n) > at:
                    raise boardrows.watch_round.noted(store.Down("the store is down (test)"))
                return real(*a, **k)
            webwriter.stop_all()
            with mock.patch.object(store_tasks, "rows", rows):
                h = get(page, runs)
            assert h.code == 200 and h.sent[boardpages.STATE] != "ok", (page, at)
            got = still(json.loads(h.body))
            assert got == good, (page, at)


def test_store_pages_live_outage_the_lists_say_it_and_the_terminal_stays(board):
    db, runs = board
    db.admin("UPDATE tasks SET doc = doc || jsonb_build_object('repo', %s::text), version = version + 1", (runs,))       # one that is there
    was = webterm.repos(runs)
    assert was
    with store_both.down(str(config.home())), mock.patch.object(store, "WAIT", 0.2):
        with pytest.raises(store.StoreError, match="store is down"):
            overview_feed.build(now=time.time())
        assert webterm.repos(runs) == was
        assert termpoll.answer(None, True, lambda: webterm.repos(runs))[0] == 200


def test_store_pages_live_outage_both_servers_mark_their_last_page(board, request):
    """The board's own page and the lists of the terminal server behind it, asked over the board's socket: the mark comes through the forwarder."""
    db, runs = board
    db.admin("UPDATE tasks SET doc = doc || jsonb_build_object('repo', %s::text), version = version + 1", (runs,))       # one that is there
    board_http.serve(runs, request.addfinalizer)
    login = termauth.new_login()

    def ask(path):
        began = time.monotonic()
        st, headers, body = boardsock.request("GET", path, login=login, timeout=20)
        assert time.monotonic() - began < 5, path
        return st, {k.lower(): v for k, v in dict(headers).items()}, json.loads(body)
    mark, as_of = boardpages.STATE.lower(), boardpages.AS_OF.lower()
    pages = ("/api/plans.json", "/api/term/repos", "/api/term/eurekas")
    good = {p: ask(p) for p in pages}
    assert good["/api/term/repos"][2]["repos"] and {(st, h[mark]) for st, h, _ in good.values()} == {(200, "ok")}
    with store_both.down(str(config.home()), quick=False):
        for p in pages:
            st, h, doc = ask(p)
            assert st == 200 and "store is down" in urllib.parse.unquote(h[mark]) and abs(float(h[as_of]) - time.time()) < 60, p
            assert {k: v for k, v in doc.items() if k != "generated"} == {k: v for k, v in good[p][2].items() if k != "generated"}, p
        boardpages.forget()                                 # a server that never had a list says so, and never shows an empty one
        for p in pages:
            st, h, doc = ask(p)
            assert (st, doc.get("store")) == (503, "down") and mark in h, p
    for p in pages:
        st, h, _ = ask(p)
        assert (st, h[mark]) == (200, "ok") and as_of not in h, p


def test_store_pages_live_outage_an_old_page_is_sent_whole(board):
    """No 304 for a page that is marked old: the browser would not see the mark."""
    _db, runs = board
    webwriter.stop_all()
    tag = get("plans.json", runs).sent["ETag"]
    h = Asked("/api/plans.json", runs)
    h.headers = {"If-None-Match": tag}
    webapi.route(h, orch_ident.person())
    assert h.code == 304
    with store_both.down(str(config.home())):
        h = Asked("/api/plans.json", runs)
        h.headers = {"If-None-Match": tag}
        webapi.route(h, orch_ident.person())
        assert h.code == 200 and h.body and h.sent["Cache-Control"] == "no-store"
