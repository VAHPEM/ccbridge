# -*- coding: utf-8 -*-
"""`ccbridge store off` (docs/design/STORE.md 4, the way back): the six steps on a full made-up home."""
import hashlib

from ccbridge import cli, config, logs, orch_comm, store, store_freeze, store_load, tasks
from store_home import AT, R, T
from store_off_case import again, back, db, files, give_key, home, load, on, replaced, spool  # noqa: F401 - three are fixtures


def test_the_files_come_back_and_nothing_is_deleted(home, on):
    copy, = home.glob("before-store-*")
    was_copy = {str(p.relative_to(copy)): (p.read_bytes() if p.is_file() else None, p.stat().st_mode, p.stat().st_mtime_ns) for p in copy.rglob("*")}
    other = {p: (home / p).read_bytes() for p in ("term/pane1/env.txt", "jobs/j1/stream.jsonl", "tasks/%s/handoff-1.sh" % T, "worktrees/w/any.py")}
    back()
    assert not store.enabled() and store_freeze.marker() is None
    now, aside = files(home), home / replaced(home)[0]
    assert replaced(home) == [aside.name] and not aside.name.endswith(".new")
    moved = files(aside)
    for p, raw in on.was.items():                               # each original: still in its place, or whole beside
        assert now.get(p) == raw or moved.get(p) == raw, p
    assert set(on.was) - set(now) == {"mergeq/alpha/suite.json"} and not set(now) - set(on.was)
    halves = {f"{n}-private-{store_load.WHO}.json" for n in ("pause", "stopall")}       # what the brake kept beside the rows
    moved = {p: b for p, b in moved.items() if p not in halves}
    assert not list(home.glob("*-private-*"))
    assert set(moved) <= set(on.was) and {str(p.relative_to(aside)) for p in aside.rglob("*") if p.is_file()} - halves == set(moved)
    assert {str(p.relative_to(copy)): (p.read_bytes() if p.is_file() else None, p.stat().st_mode, p.stat().st_mtime_ns) for p in copy.rglob("*")} == was_copy
    assert {p: (home / p).read_bytes() for p in other} == other
    assert on.admin("SELECT count(*) FROM events WHERE kind = 'system' AND ref LIKE 'store-off:%'")[0][0] == 1
    assert (home / "eureka/goals/G-1/brief.md").stat().st_mode & 0o222 == 0


def test_imports_has_what_changed_means_now(home, on):
    back()
    rows = on.admin("SELECT DISTINCT ON (path) path, sha256, bytes, target FROM imports WHERE source = 'home' ORDER BY path, rev DESC")
    now = files(home)
    assert {r[0]: r[1] for r in rows if r[1]} == {p: hashlib.sha256(b).hexdigest() for p, b in now.items()}
    assert {r[0]: r[2] for r in rows if r[1]} == {p: len(b) for p, b in now.items()}
    assert [r[0] for r in rows if r[3] == "gone"] == ["mergeq/alpha/suite.json"]


def test_what_was_done_in_the_store_is_in_the_files(home, on, monkeypatch):
    a = on.repos["a"]
    t = tasks.Task(config.home() / "tasks" / T)
    t.update(title="Renamed in the store")
    t.append("decisions.md", f"## {AT} · said · here\nwhy\n")
    t.write("checklist.md", "- [ ] new\n")
    tasks.store_plans().hide(tasks.Task(config.home() / "tasks" / R), "forgotten")
    logs.write("A line of the store", repo=a, kind="milestone", by="orchestrator")
    logs.write("A merge nobody reads in files", repo=a, kind="merge", by="orchestrator")
    orch_comm.append("app:x", ["all"], "from the store")
    give_key(on)
    spool()
    back()
    d = load(home, f"tasks/{T}/task.json")
    assert d["title"] == "Renamed in the store" and tasks.Task(config.home() / "tasks" / T).data == d
    assert (home / f"tasks/{T}/decisions.md").read_text().endswith(f"## {AT} · said · here\nwhy\n")
    assert (home / f"tasks/{T}/checklist.md").read_text() == "- [ ] new\n"
    assert not (home / f"tasks/{R}/task.json").exists() and (home / replaced(home)[0] / f"tasks/{R}/task.json").exists()
    text = "".join(p.read_text() for p in (home / "logs").rglob("*.jsonl"))
    assert text.count("A line of the store") == 1 and "nobody reads" not in text
    assert (home / "orch/messages.jsonl").read_text().count("from the store") == 1
    j = load(home, "jobs/j2/meta.json")
    assert j["status"] == "done" and load(home, "jobs/j2/result.json") == {"result": "late"} and not list((home / "spool").iterdir())


def test_a_reader_goes_on_where_it_was(home, on):
    """`pane 1` had read m3, not m4. It reads all in the store, then one more comes; `app:y` never read."""
    got = [m["id"] for m in orch_comm.inbox("pane 1")]
    m = orch_comm.append("app:x", ["all"], "one more")
    back()
    assert [x["id"] for x in orch_comm.inbox("pane 1")] == [m["id"]] and m["id"] not in got
    assert orch_comm.inbox("pane 1") == []


def test_a_second_store_off_on_one_day_overwrites_nothing(home, on):
    back()
    again()
    tasks.Task(config.home() / "tasks" / T).update(title="Second")
    first = {p: b for p, b in files(home / replaced(home)[0]).items()}
    copies = {p.name: files(p) for p in home.glob("before-store-*")}
    back()
    names = replaced(home)
    assert len(names) == 2 and files(home / names[0]) == first and load(home, f"tasks/{T}/task.json")["title"] == "Second"
    assert load(home / names[1], f"tasks/{T}/task.json")["title"] != "Second"
    assert {p.name: files(p) for p in home.glob("before-store-*")} == copies


def test_store_off_when_it_is_off_changes_nothing(home, on):
    back()
    was = files(home), replaced(home)
    assert "off already" in back()[0] and (files(home), replaced(home)) == was


def test_the_command(home, on, capsys):
    assert cli.main(["store", "off"]) == 0
    assert "the store is off" in capsys.readouterr().out and not store.enabled()
