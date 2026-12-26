# -*- coding: utf-8 -*-
"""Hidden tasks and private repositories, the update to a version with a new schema, the import's own files, and whose a
`repo rename` is and what its undo puts back (docs/design/STORE.md 1, 2, 4, 5.1), against the suite's own PostgreSQL."""
import fnmatch
import os
import re
import subprocess
import time
from pathlib import Path

import pytest

import store_cluster
from ccbridge import logs, orch_ident, orchestrator, store, store_people, termrepos
from test_store_people import TASK, lose_answer, prepare, refused, run, two  # noqa: F401 - `two` is a fixture

HIDE = "UPDATE tasks SET hidden_at = now(), hidden_why = 'start undone' WHERE id = 't'"
SHOW = "UPDATE tasks SET hidden_at = NULL, hidden_why = NULL WHERE id = 't'"


def doc():
    with open(os.path.join(store_cluster.ROOT, "docs", "design", "STORE.md"), encoding="utf-8") as fh:
        return fh.read()


# --- hidden tasks ------------------------------------------------------------------------------------------------------
def test_store_open_a_hidden_task_keeps_no_repository_shared(two):  # noqa: F811
    two.repo("r"), two.task("t", "bo", repo="k-r")
    refused(two, "Bo has open work in r", store_people.private_repo, "/r", "ve")
    two.run(HIDE)
    two.run("UPDATE repos SET person = 've'")                                           # the trigger alone
    two.run("UPDATE repos SET person = NULL")
    assert two.do(store_people.private_repo, "/r", "ve") is True                        # and the command's own look
    two.do(store_people.move_repo, "/r", "/r2", "ve")
    assert two.all("SELECT path, person FROM repos") == [("/r2", "ve")]


@pytest.mark.parametrize("closed, opened", [(HIDE, SHOW), ("UPDATE tasks SET ended = now()", "UPDATE tasks SET ended = NULL")])
def test_store_open_no_task_comes_back_into_anothers_private_repository(two, closed, opened):  # noqa: F811
    two.repo("r"), two.task("t", "bo", repo="k-r")
    two.run(closed)
    two.do(store_people.private_repo, "/r", "ve")
    refused(two, "repository k-r is private to ve: share it first", lambda tx: tx.run(opened))
    two.do(store_people.share_repo, "/r", "ve")
    two.run(opened)
    refused(two, "Bo has open work in r", store_people.private_repo, "/r", "ve")


def test_store_open_a_hidden_task_does_not_keep_a_plan(two):  # noqa: F811
    two.repo("r", "ve"), two.task("p", kind="plan"), two.task("t", repo="k-r", plan="p")
    refused(two, "r is private to Ve", store_people.give, "p", "bo", "ve")
    two.run(HIDE)
    assert two.do(store_people.give, "p", "bo", "ve") is True
    refused(two, "repository k-r is private to ve", lambda tx: tx.run(SHOW))


def test_store_open_nothing_starts_for_a_hidden_task(two):  # noqa: F811
    two.repo("r"), two.task("t", "bo", repo="k-r"), two.task("u", "bo", repo="k-r")
    two.job("j", "t", "bo"), two.job("k", "u", "bo"), two.job("alone", None, "bo")      # queued before the task was hidden
    two.run(HIDE)
    refused(two, r"t is hidden \(start undone\): no job starts for it", store_people.check_start, "bo", "t")
    assert not two.do(store_people.claim, "j", "bo")
    assert two.do(store_people.check_start, "bo", "u") and two.do(store_people.claim, "k", "bo")
    two.run(SHOW)
    assert two.do(store_people.check_start, "bo", "t") and two.do(store_people.claim, "j", "bo")
    two.run("UPDATE people SET slots = 3 WHERE id = 'bo'")
    assert two.do(store_people.claim, "alone", "bo")                                    # a job of no task


# --- the update --------------------------------------------------------------------------------------------------------
def test_store_open_an_update_migrates_before_it_reads(store_db, tmp_path):
    for have in (store.LATEST - 1, store.LATEST + 1):                                   # why the order matters
        with pytest.raises(store.StoreError):
            store.check_version(have)
    text = doc()
    part = text[text.index("**Updates:**"):text.index("## 6. Engine")]
    steps = re.findall(r"^\| (\d)\. ([^|]*) \| (.*) \|$", part, re.M)
    assert [(n, name) for n, name, _ in steps] == [("1", "try"), ("2", "stop, dump"), ("3", "migrate"), ("4", "read")]
    said = [what for _, _, what in steps]
    assert "without the store" in said[0] and "closes its connections" in said[1] and "**new** code" in said[2]
    assert said[3].index("one read") < said[3].index("the link moves")
    back = part[part.index("**`factory update --back`**"):]
    assert "only when the old code knows the store's schema version" in back and "refused" in back and "dump" in back
    # what step 2 asks of `factory`, who is no superuser and has no Docker
    up = store_db.up
    with store.Writer("t").transaction() as tx:
        assert re.fullmatch(r"[0-9A-F]+/[0-9A-F]+", tx.one("SELECT pg_current_wal_lsn()::text AS at")["at"])
    root = store_cluster.programs()
    dump = os.path.join(root, "usr", "lib", "postgresql", "18", "bin", "pg_dump")
    libs = ":".join(sorted({str(p.parent) for p in Path(root).glob("**/*-linux-gnu*/*.so*")}))
    out = str(tmp_path / "d.dump")
    r = subprocess.run([dump, "-h", up["run"], "-U", "factory", "--role=factory_owner", "-Fc", "-f", out, store_db.name],
                       env=dict(os.environ, PGPASSWORD=up["passwords"]["factory"], LD_LIBRARY_PATH=libs), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and os.path.getsize(out) > 10000, r.stderr


# --- the import's own files --------------------------------------------------------------------------------------------
def test_store_open_the_designs_own_files_have_a_row():
    """Every path under `H` the document names is matched by a row of section 1."""
    text = doc()
    part = text[text.index("## 1. Inventory"):text.index("## 2. Schema")]
    rows = [re.sub(r"^H/", "", re.sub(r"<[^>]*>", "*", t)) for ln in part.splitlines() if ln.startswith("|")
            for t in re.findall(r"`([^`]+)`", ln.split("|")[1])]
    rows = [r for r in rows if not re.match(r"[*~/]", r)]                               # `<repo>/*`, `~/...`: not under H
    said = {re.sub(r"<[^>]*>", "x", p) for p in re.findall(r"`H/([^`\s]+)`", text)} | {"public/tasks.json"}
    assert {"store/freeze", "store/freeze.lock", "orders/x.json", "before-store-x/", "replaced-x/"} <= said
    has = lambda p: any(fnmatch.fnmatchcase(p, r) or fnmatch.fnmatchcase(p.rstrip("/") + "/", re.sub(r"[^/]*$", "", r)) for r in rows)   # or its folder
    missing = {p for p in said if not has(p)}
    assert {p for p in missing if p.split("/")[0] not in ("spool", "lab")} == set()     # these rows come with steps 3 and 2
    step = next(ln for ln in text.splitlines() if ln.startswith("| 3. list |"))
    left = step[step.index("Left out"):]
    assert all(f"`{f}`" in left for f in ("store/freeze", "store/freeze.lock", "before-store-*", "replaced-*")) and "steps 4 and 7" in left
    stay = next(ln for ln in text.splitlines() if "| **stay** in the person's" in ln)
    assert "`orders/`" in stay


# --- a rename ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("who, role, actor", [(("demo/p1", "pane"), "orchestrator", "demo/p1"), ((orch_ident.UNKNOWN, "unknown"), "ve", "ve")])
def test_store_open_a_detached_rename_names_who_asked(store_db, capsys, monkeypatch, tmp_path, who, role, actor):
    """Through the command and its real helper. The pane is simulated: who runs it, in this process alone, and the helper's CLAUDECODE."""
    real = orch_ident.identity
    prepare("on", tmp_path, monkeypatch)
    monkeypatch.setattr(orch_ident, "identity", real)
    monkeypatch.setattr(orchestrator, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr(orch_ident, "whoami", lambda: (who[0], str(tmp_path / "demo"), who[1]))
    for k, v in store_db.env(CLAUDECODE="1", CCBRIDGE_RENAME_WAIT="0", CCBRIDGE_RENAME_GRACE="0", CCBRIDGE_TERM_PANE="1").items():
        monkeypatch.setenv(k, v)
    assert run(capsys, "repo", "private", "demo")[::2] == (0, "")
    code, out, err = run(capsys, "repo", "rename", "demo", "demo2")
    assert code == 0 and "after this command returns" in out, err
    new, end = str(tmp_path / "demo2"), time.time() + 30
    while (termrepos.rename_status(new) or {}).get("state") != "renamed" and time.time() < end:
        time.sleep(0.05)
    assert store_db.admin("SELECT from_role, actor, text FROM events ORDER BY id") == [
        (role, actor, "demo: private"), (role, actor, "demo: renamed to demo2")], (tmp_path / "store-home" / "term" / "rename.log").read_text()


@pytest.mark.parametrize("private", ["demo", "demo2", "both", "none"])
@pytest.mark.parametrize("known", ["both", "old", "new", "neither"])
def test_store_open_an_undone_rename_puts_everything_back(store_db, capsys, monkeypatch, tmp_path, known, private):
    """`demo2` was a repository once: its folder is gone, its row and its tasks are not. The answer of the COMMIT is lost."""
    prepare("on", tmp_path, monkeypatch)
    old, new = str(tmp_path / "demo"), str(tmp_path / "demo2")
    for name, path, there in (("demo", old, known in ("both", "old")), ("demo2", new, known in ("both", "new"))):
        if there:
            store_db.admin("INSERT INTO repos (key, path, name, person, doc) VALUES (%(k)s, %(p)s, %(n)s, %(who)s, %(doc)s)",
                           {"k": logs.repo_key(path), "p": path, "n": name, "who": "ve" if private in (name, "both") else None, "doc": f'{{"of": "{name}"}}'})
        for tid, repo, ended in ((name + "-key", logs.repo_key(path), None), (name + "-path", path, None), (name + "-over", path, "2026-01-01")):
            store_db.admin(TASK, dict(id=tid, kind="task", repo=repo, plan=None, of=None, ended=ended, person="ve"))
    store_db.admin("UPDATE tasks SET updated = '2026-01-02'")
    state = lambda: (store_db.admin("SELECT key, path, name, person, doc FROM repos ORDER BY key"),
                     store_db.admin("SELECT id, repo, updated, person, ended FROM tasks ORDER BY id"))
    before = state()
    with monkeypatch.context() as m:
        lost = lose_answer(m, store.Down("it broke while saving"), lambda: state()[1] != before[1])
        code, out, err = run(capsys, "repo", "rename", "demo", "demo2")
    assert lost and code == 2 and "rolled back" in err and "partially" not in err and os.path.isdir(old)
    now, key = state(), logs.repo_key(old)
    if known in ("new", "neither"):                                 # the rename wrote down whose folder it is: shared, and where it was
        row = next(r for r in now[0] if r[0] == key)
        assert row[1:4] == (old, "demo", None) and [c["path"] for c in row[4]["clones"]] == [old]
        now = ([r for r in now[0] if r[0] != key], now[1])
    assert now == before
    assert store_db.admin("SELECT id, version FROM tasks WHERE id LIKE 'demo-%%' ORDER BY id") == [      # who read one in between that changed is told;
        ("demo-key", 1), ("demo-over", 3), ("demo-path", 3)]                                           # the id stays, so one that has it did not
