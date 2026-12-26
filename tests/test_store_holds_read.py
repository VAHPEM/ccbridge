# -*- coding: utf-8 -*-
"""Who holds what, as people and workers read it (docs/design/STORE.md 2.2, 3.1; step 6c): `resources`, the board, the watch's lines and heads-ups say with
config `store` on (rows of `holds`) what they say with files; with amounts they say how much. And the copy of `resources` for the box."""
import os
import re
import subprocess
import sys
import time

import store_both
import test_arbiter_slots_holds
import test_resources
from box_world import real_box, world                                          # noqa: F401 - world: a fixture
from ccbridge import cli_pause, config, jobs, orch_aware, orch_base, orch_board, orch_headsup, resources, store_public, store_tasks, tasks, watch_round
from test_store_holds_claim import CARDS, setup, start
from test_store_holds_start import clean, task                                  # noqa: F401 - `clean` is a fixture
from test_store_public import boxed, new, said
from test_store_public import on as public_on                                   # noqa: F401 - a fixture
from test_store_tasks_core import on                                            # noqa: F401 - a fixture


def plain(text, *ids):
    """Without what differs from run to run: ids, times, paths."""
    for i, x in enumerate(ids):
        text = text.replace(x, f"ID{i}")
    return re.sub(r"20\d\d-\d\d-\d\d[T ]\d\d:\d\d:\d\d\S*|\d\d:\d\d(:\d\d)?|\d+ ?(s|min)\b", "WHEN", text)


def scene(tmp_path):
    """One job holds the card, one the lab; one task waits for both, one behind it. -> all that is said about it."""
    now = time.time()
    a, b = task(tmp_path, "one", "card", owner="proj/p1"), task(tmp_path, "two", "kali", "utm", owner="proj/p2")
    js = []
    for t in (a, b):
        me = os.getpid()
        j = jobs.new_job(t.data["title"], "beacon", cwd=t.data["workdir"], task=t.id, holds=t.data["holds"], starter_pid=me, starter_start=jobs.proc_start(me))
        t.add_job(j)
        t.update(status="active")
        js.append(j)
    c, d = task(tmp_path, "three", "card", "utm", at=now - 300, owner="proj/p3"), task(tmp_path, "four", "utm", "mac-desktop", at=now - 200, owner="proj/p1")
    ids = [x.id for x in (a, b, c, d, *js)]
    held = resources.holders()
    board = orch_board.board(config.load())[0]
    out = {"report": resources.report(), "board": sorted(plain(ln, *ids) for ln in board.splitlines() if "holds" in ln or "waiting" in ln),
           "pause": cli_pause.count_text(), "held": repr(sorted((r, [t for _, t in js]) for r, js in held.items())),
           "blocked": repr([resources.blockers(t.id, t.data["holds"], held) for t in (c, d)]),
           "aware": repr([(e["identity"], e["holds"], e["waits_for"]) for e in sorted(orch_aware.gather(), key=lambda e: e["identity"])])}
    assert out["report"].count("\n  held by") == 3 and out["report"].count("waiting:") == 4 and "2 running jobs" in out["pause"]
    return {k: plain(v, *ids) if isinstance(v, str) else v for k, v in out.items()}


def test_store_holds_read_rows_say_what_files_say(tmp_path, monkeypatch):
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda *a, **k: None)
    got = {}
    for param in ("files", "rows"):
        home = tmp_path / param / "home"
        home.mkdir(parents=True)
        monkeypatch.setenv("CCBRIDGE_HOME", str(home))
        with store_both.setting(param, str(home)):
            assert tasks.on() == (param == "rows")
            got[param] = scene(tmp_path / param / "work")
    for k, was in got["files"].items():
        assert got["rows"][k] == was, k


class TestStoreHoldsRead(store_both.StoreOn, test_resources.TestResourceCli):
    """`task hold`, `resources`, `board` as they were, with real commands."""


class TestStoreHoldsReadOrder(store_both.StoreOn, test_arbiter_slots_holds.TestArbiterHolds):
    """The arbiter's order for holds, with real commands."""


for _c in (TestStoreHoldsRead, TestStoreHoldsReadOrder):        # the step's check finds them by this name
    for _n in [n for n in dir(_c) if n.startswith("test_") and getattr(_c, n)]:
        setattr(_c, "test_store_holds_read" + _n[4:], getattr(_c, _n))
        setattr(_c, _n, None)


# --- with amounts ----------------------------------------------------------------------------------------------------------
def test_store_holds_read_how_much_is_free_and_who_has_it(on, tmp_path):        # noqa: F811
    setup(CARDS)
    a = start("a", "card0=20000")
    t = task(tmp_path, "one", "card=17000", at=time.time() - 60)
    text = resources.report()
    assert "card0  4000 of 24000 MiB free, one of card" in text and "card1  16000 of 16000 MiB free, one of card" in text
    assert re.search(rf"held by \(no task\) · job {a.id} · 20000 MiB · starting", text)
    assert "card  any of card0, card1" in text and f"waiting: {t.id}" in text and "waiting for card (held by no task" in text
    row = [ln for ln in orch_board.board(config.load())[0].splitlines() if "waiting for card" in ln]
    assert row and a.id in row[0]
    small = task(tmp_path, "two", "card=1000", at=time.time() - 30)              # there is room beside: nothing to wait for
    assert resources.blockers(small.id, ["card"]) == [] and f"waiting: {small.id}" in resources.report()


def test_store_holds_read_a_heads_up_only_for_what_has_no_room(on, tmp_path, monkeypatch):      # noqa: F811
    setup(CARDS)
    holder = task(tmp_path, "holder", "card0=20000", owner="repo/p2")
    me = os.getpid()
    jobs.new_job("h", "beacon", cwd="/w/h", task=holder.id, holds=["card0"], hold_amounts={"card0": 20000}, starter_pid=me, starter_start=jobs.proc_start(me))
    holder.update(status="active")
    fits, waits = (task(tmp_path, n, h, at=time.time() - 60, owner="repo/p1") for n, h in (("fits", "card=1000"), ("waits", "card=17000")))
    told = []
    monkeypatch.setattr(orch_headsup.Round, "_hold", lambda self, w, a, r, j, h, *more: told.append((w, r, h)))
    monkeypatch.setattr(orch_headsup, "addressable", lambda who: who)
    orch_headsup.step(config.load())
    assert told == [(waits.id, "card", holder.id)] and fits.id not in str(told)


# --- the copy for the box --------------------------------------------------------------------------------------------------
@real_box
def test_store_holds_read_the_box_says_what_the_command_says_outside(public_on, capsys):        # noqa: F811
    new(public_on, "t-own")
    got, out, err = boxed(public_on, "resources")
    assert (got, out) == (0, "which resources are held is not known (in the box: the board server has written no public/resources.json yet)\nclient: False\n"), err
    setup({"card0": CARDS["card0"]})
    start("a", "card0=5000", "kali")
    store_public.write()
    want = said(capsys, "resources")
    got, out, err = boxed(public_on, "resources")
    first, _, rest = out.partition("\n")
    assert (got, err) == (want[0], "") and first.startswith("(a copy the board server wrote ") and rest == want[1] + "client: False\n"
    assert "19000 of 24000 MiB free" in rest and "copy" not in want[1]


# --- what it costs -----------------------------------------------------------------------------------------------------------
def test_store_holds_read_a_board_asks_the_same_with_more_holders(on, tmp_path, monkeypatch):    # noqa: F811
    """One look for who holds what, whatever the number of jobs and of waiting tasks."""
    asked, real = [], store_tasks.rows
    monkeypatch.setattr(store_tasks, "rows", lambda *a, **k: asked.append(a[0]) or real(*a, **k))
    counts = []
    for n in (2, 8):
        for i in range(n):
            start(f"j{n}-{i}", f"r{n}-{i}")
            task(tmp_path, f"t{n}-{i}", f"r{n}-{i}", at=time.time())
        asked.clear()
        with watch_round.one():
            orch_board.board(config.load())
        counts.append(sum("FROM holds" in q for q in asked))
    assert counts[0] == counts[1] > 0


def test_store_holds_read_store_off_loads_no_part_of_the_store_for_holds(tmp_path):
    code = ("import sys\nfrom ccbridge import cli\ncli.main(['resources'])\n"
            "print(sorted({'ccbridge.store_holds', 'ccbridge.store_jobs', 'ccbridge.store_jobstart', 'psycopg2'} & set(sys.modules)))")
    p = subprocess.run([sys.executable, "-c", code], cwd=store_both.store_cluster.ROOT, env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
                       "CCBRIDGE_HOME": str(tmp_path / "h")}, capture_output=True, text=True)
    assert p.stdout == "no resource is held or waited for\n[]\n", p.stderr
