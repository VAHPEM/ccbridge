# -*- coding: utf-8 -*-
"""`ccbridge store off` (docs/design/STORE.md 4): a kill at every step leaves the marker and a state the same command finishes; from the freeze on nobody else
writes to the tables."""
import os
import subprocess
import sys

import pytest

import detach
from ccbridge import config, jobs, store, store_freeze, store_off, store_spool, tasks
from store_home import R, T
from store_off_case import again, back, db, files, give_key, home, load, on, replaced, spool  # noqa: F401 - three are fixtures

CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "store_off_child.py")
KILLED = 128 + 9            # as `detach` says it
BEFORE = ("quiet", "spool", "export", "written", "proved", "swap", "moved away", "swapped", "switch", "said")
AFTER = ("off", "done")


def child(on, step, n=1, what="off"):
    return subprocess.run([*detach.PREFIX, sys.executable, CHILD, step, str(n), what], env=on.env(), capture_output=True, text=True, timeout=120)


def work(home, on):
    """What the store alone knows: it must be in the files at the end."""
    tasks.Task(config.home() / "tasks" / T).update(title="Only in the store")
    tasks.store_plans().hide(tasks.Task(config.home() / "tasks" / R), "forgotten")
    give_key(on)
    spool()
    store.close()


def finished(home, on, was):
    """Whole, once, and no content of an original lost."""
    assert store_freeze.marker() is None and not store.enabled() and not os.listdir(store_spool.folder())
    now = files(home)
    aside = [files(home / d) for d in replaced(home)]
    assert not [d for d in replaced(home) if d.endswith(".new")]
    for p, raw in was.items():
        assert raw in [x.get(p) for x in [now] + aside], p
    assert load(home, f"tasks/{T}/task.json")["title"] == "Only in the store" and not (home / f"tasks/{R}/task.json").exists()
    assert load(home, "jobs/j2/result.json") == {"result": "late"} and load(home, "jobs/j2/meta.json")["status"] == "done"
    assert on.admin("SELECT count(*) FROM events WHERE kind = 'system' AND ref LIKE 'store-off:%'")[0][0] == 1
    rows = on.admin("SELECT DISTINCT ON (path) path, sha256 FROM imports WHERE source = 'home' ORDER BY path, rev DESC")
    assert {p for p, sha in rows if sha} == set(now)
    assert not list(home.glob("*-private*.json"))


@pytest.mark.parametrize("step", BEFORE + AFTER)
def test_a_kill_at_every_step_is_finished_by_the_same_command(home, on, step):
    work(home, on)
    was = files(home)
    p = child(on, step)
    assert p.returncode == KILLED, p.stdout + p.stderr
    assert store_freeze.marker()["why"] == store_off.WHY and store.enabled() == (step not in AFTER)
    with pytest.raises(store.StoreError, match="store off` has frozen") as e:
        jobs.write_json(config.home() / "x.json", {})
    assert "--abort" not in str(e.value)
    p = child(on, "")
    assert p.returncode == 0, p.stdout + p.stderr
    finished(home, on, was)
    tasks._switch["sig"] = None
    again()
    assert tasks.Task(config.home() / "tasks" / T).data["title"] == "Only in the store"


@pytest.mark.parametrize("step", ("moved away", "swapped"))
def test_kills_in_the_middle_of_the_swap(home, on, step):
    """Three kills, each at another file: what is in its place already stays there."""
    work(home, on)
    was = files(home)
    for n in (2, 3, 1):
        assert child(on, step, n).returncode == KILLED
    assert child(on, "").returncode == 0
    finished(home, on, was)
    moved = [p for d in replaced(home) for p in files(home / d)]
    assert len(moved) == len(set(moved))                        # a file that was swapped is known by its content: not moved a second time


def test_an_end_that_comes_after_a_kill_behind_the_switch(home, on):
    """`config store=off` is saved, the marker is there: the runner's end lies in the spool, the store takes it and the files are made anew."""
    give_key(on)
    store.close()
    assert child(on, "off").returncode == KILLED
    assert load(home, "jobs/j2/meta.json")["status"] != "done"
    spool()
    p = child(on, "")
    assert p.returncode == 0, p.stdout + p.stderr
    assert load(home, "jobs/j2/meta.json")["status"] == "done" and load(home, "jobs/j2/result.json") == {"result": "late"}
    assert not os.listdir(store_spool.folder()) and not store.enabled() and store_freeze.marker() is None


def test_nobody_else_writes_to_the_tables_from_the_freeze_on(home, on, monkeypatch):
    """One that began before the freeze and holds an open connection, a command, and a transaction under way, which is waited for."""
    code = ("import sys\nfrom ccbridge import store\nw = store.writer('ccbridge')\n"
            "with w.transaction() as tx:\n    tx.one('SELECT 1')\nprint('open', flush=True)\n"
            "for line in sys.stdin:\n"
            "    try:\n"
            "        with w.transaction() as tx:\n            tx.event('system', 'ccbridge', 'a stranger', ref='stranger')\n        print('wrote', flush=True)\n"
            "    except store.StoreError as e:\n        print('refused' if 'frozen' in str(e) else e, flush=True)\n")
    p = subprocess.Popen([*detach.PREFIX, sys.executable, "-c", code],
                         env=on.env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    said = []

    def at(step):
        p.stdin.write("go\n")
        p.stdin.flush()
        said.append((step, p.stdout.readline().strip()))
        with pytest.raises(store.StoreError):                   # another thread of this very process is a stranger too
            _elsewhere(lambda: store.writer("ccbridge").change("tasks", T, None, lambda tx, row: {"title": "x"}))
    try:
        assert p.stdout.readline().strip() == "open"
        monkeypatch.setattr(store_off, "_at", at)
        back()
    finally:
        p.stdin.close()
        p.wait(20)
    assert {s for s, _ in said} == {*BEFORE, *AFTER} and {x for _, x in said} == {"refused"}, said
    assert on.admin("SELECT count(*) FROM events WHERE ref = 'stranger'")[0][0] == 0


def _elsewhere(fn):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(fn).result()
