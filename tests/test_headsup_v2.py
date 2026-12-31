# -*- coding: utf-8 -*-
"""Heads-ups v2 (`orch_headsup`, task T5 "orchestrators really talk"): plain-English text with a subject, one thread
per collision (the first heads-up is the root, later ONE reply only when new files / holds join, never the same text
twice), and no false positives: review copies (the 11 Dec "both change 423 file(s): review/tree/..." case), plans,
closed tasks, tasks with no changed file, two tasks of one owner, and main's own files in a worktree holding a staged
`git merge main` (the 11 Dec "20 files" case). Slot waits: information only, threaded per owner. Keyword: headsup_v2.
Hermetic: scratch CCBRIDGE_HOME, real git repos in a scratch dir, live jobs / holders are stand-ins."""
import json
import subprocess
import time

import pytest

from ccbridge import config, jobs, names, names_store, orch_base, orch_headsup, orch_ident, proctree, resources, tasks, worktree

A, B, C = "app:alpha", "app:beta", "app:gamma"
JARGON = ("Information only: the arbiter", "arbiter", "file(s)", "heads-up:", "on repo ")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    orch_ident.forget()
    names._cache.update(key=None, ix=None)
    names._dossiers.clear()
    names_store._roots.clear()
    yield tmp_path
    orch_ident.forget()
    names._cache.update(key=None, ix=None)
    names._dossiers.clear()


def cfg(**over):
    c = dict(config.DEFAULTS)
    c.update(max_parallel=3, **over)
    return c


def msgs():
    p = config.orch_dir() / "messages.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def state():
    return json.loads((config.orch_dir() / "headsup.json").read_text())


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd)] + list(args), check=True, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL).stdout.strip()


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(resources, "holders", lambda: {})
    monkeypatch.setattr(jobs, "active_jobs", lambda: [])


@pytest.fixture
def repo(home, quiet):
    r = home / "shop"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "t@example.invalid")
    git(r, "config", "user.name", "t")
    for i in range(30):
        (r / f"f{i}.py").write_text("x\n")
    (r / "CLAUDE.md").write_text("# map\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "base")
    return r


def wt_task(repo, name, owner, edits=(), new=(), title=None, **more):
    """A worktree task on branch `name` from main (base_branch main, as `task new` stores it)."""
    wt = repo.parent / name
    git(repo, "worktree", "add", "-q", "-b", name, str(wt))
    base = git(wt, "rev-parse", "HEAD")
    for f in edits:
        (wt / f).write_text(f"{name}\n")
    for f in new:
        (wt / f).parent.mkdir(parents=True, exist_ok=True)
        (wt / f).write_text("new\n")
    return tasks.new_task(title or name, owner=owner, repo=str(repo), workdir=str(wt), worktree=True,
                          base_commit=base, base_branch="main", branch=name, **more)


# --- text and subject ----------------------------------------------------------------------------------------
def test_headsup_v2_overlap_text_and_subject_plain_english(repo):
    a = wt_task(repo, "ta", A, edits=["f1.py", "f2.py", "f3.py", "f4.py"], title="eureka tab UI")
    b = wt_task(repo, "tb", B, edits=["f2.py", "f3.py", "f4.py"], new=["CLAUDE2.md"], title="names core")
    orch_headsup.step(cfg())
    (m,) = msgs()
    assert m["subject"] == f"shop {a.id} and {b.id} both change 3 files"
    t = m["text"]
    assert t.startswith(f"{a.id}: eureka tab UI (app chat · alpha) and {b.id}: names core (app chat · beta) both change f2.py, "
                        "f3.py and f4.py.")
    assert "Both of you: reply in this thread and agree who merges first and who waits or brings main in after." in t
    assert not [j for j in JARGON if j in t], t
    assert m["needs_reply"] == sorted([A, B]) == sorted(m["to"]) and m["kind"] == "system" and m["v"] == 1


def test_headsup_v2_numbered_tasks_named_by_plan_and_task_no_ids(repo):
    pa = tasks.new_task("eureka tab", mode="plan", owner="shop/p5", repo=str(repo))
    pb = tasks.new_task("names", mode="plan", owner=B, repo=str(repo))
    names_store.allocate(pa)
    names_store.allocate(pb)
    a = wt_task(repo, "ta", "shop/p5", edits=["f1.py", "f2.py"], title="eureka tab UI", plan=pa.id)
    b = wt_task(repo, "tb", B, edits=["f2.py"], title="names core", plan=pb.id)
    names_store.allocate(a)
    names_store.allocate(b)
    orch_headsup.step(cfg())
    (m,) = msgs()
    assert m["subject"] == "shop P1 · T1 and P2 · T1 both change 1 file"
    assert m["text"].startswith('P1 · T1: eureka tab UI (shop · pane 5) and P2 · T1: names core (app chat · beta) '
                                "both change f2.py. The merge queue would take ")
    assert a.id not in m["text"] + m["subject"] and b.id not in m["text"] + m["subject"]


def test_headsup_v2_many_files_named_then_counted(repo):
    fs = [f"f{i}.py" for i in range(9)]
    wt_task(repo, "ta", A, edits=fs)
    wt_task(repo, "tb", B, edits=fs)
    orch_headsup.step(cfg())
    (m,) = msgs()
    assert "both change f0.py, f1.py, f2.py, f3.py, f4.py and 4 more files." in m["text"]
    assert m["subject"].endswith("both change 9 files")


# --- one thread per pair, new files only, never repeated ----------------------------------------------------------
def test_headsup_v2_one_thread_per_pair_reply_lists_only_new_files(repo):
    wt_task(repo, "ta", A, edits=["f1.py", "f2.py", "f5.py", "f6.py"])
    wt_task(repo, "tb", B, edits=["f2.py"])
    now = time.time()
    c = cfg(heads_up_reply_min=600)                     # no reminder inside this test
    for i in range(10):                                 # the file set grows step by step: 10 rounds
        if i == 3:
            (repo.parent / "tb" / "f1.py").write_text("b\n")
        if i == 6:
            for f in ("f5.py", "f6.py"):
                (repo.parent / "tb" / f).write_text("b\n")
        orch_headsup.step(c, now=now + i * 400)
    root, r1, r2 = msgs()
    assert "needs_reply" in root and r1["re"] == r2["re"] == root["id"]
    assert r1["text"].endswith("now also both change f1.py.") and "f2.py" not in r1["text"]
    assert r2["text"].endswith("now also both change f5.py and f6.py.") and "f1.py" not in r2["text"]
    assert "needs_reply" not in r1 and "subject" not in r1
    assert len({m["text"] for m in msgs()}) == 3        # never the same text twice
    (key,) = state()["threads"]
    assert key.startswith("overlap|") and state()["threads"][key]["items"] == ["f1.py", "f2.py", "f5.py", "f6.py"]


def test_headsup_v2_shrinking_then_regrowing_set_does_not_repeat(repo):
    wt_task(repo, "ta", A, edits=["f1.py", "f2.py"])
    wt_task(repo, "tb", B, edits=["f1.py", "f2.py"])
    now, c = time.time(), cfg(heads_up_reply_min=600)
    orch_headsup.step(c, now=now)
    git(repo.parent / "tb", "checkout", "--", "f2.py")              # the set shrinks...
    orch_headsup.step(c, now=now + 400)
    (repo.parent / "tb" / "f2.py").write_text("again\n")              # ... and grows back: nothing new
    orch_headsup.step(c, now=now + 800)
    assert len(msgs()) == 1


# --- no false positives --------------------------------------------------------------------------------------------
def test_headsup_v2_review_copies_423_files_never_overlap(repo):
    tree = [f"review/tree/d{i // 50}/g{i}.py" for i in range(423)]
    impl_a = wt_task(repo, "ia", A, edits=["f1.py"])
    impl_b = wt_task(repo, "ib", C, edits=["f9.py"])
    ra = wt_task(repo, "ra", A, new=tree, review_of=impl_a.id)
    rb = wt_task(repo, "rb", B, new=tree, review_of=impl_b.id)
    assert len(orch_headsup.changed_files(ra.data, cfg())) == 423     # the files are there ...
    orch_headsup.step(cfg())
    assert msgs() == []                                                # ... but review copies never collide
    rb.update(review_of=None)                                          # control: as plain tasks they would
    ra.update(review_of=None)
    orch_headsup.step(cfg(), now=time.time() + 400)
    assert len(msgs()) == 1 and msgs()[0]["subject"].endswith("423 files")


def test_headsup_v2_plans_closed_empty_and_same_owner_never_overlap(repo):
    p = wt_task(repo, "pl", B, edits=["f1.py"])
    p.update(mode="plan")                                              # a plan (even with a workdir)
    gone = wt_task(repo, "ab", C, edits=["f1.py"])
    gone.update(status="abandoned")                                    # an abandoned task
    done = wt_task(repo, "dn", C, edits=["f1.py"])
    done.update(status="done")                                         # a finished task
    wt_task(repo, "ta", A, edits=["f1.py"])
    wt_task(repo, "tb", A, edits=["f1.py"])                            # same owner as ta
    wt_task(repo, "te", B)                                             # no changed file
    orch_headsup.step(cfg())
    assert msgs() == []


def test_headsup_v2_staged_merge_of_main_counts_only_own_files(repo):
    a = wt_task(repo, "ta", A, edits=["f1.py", "f2.py", "f3.py"])
    git(repo.parent / "ta", "add", "-A")
    git(repo.parent / "ta", "commit", "-qm", "own work")
    for i in range(10, 30):                                            # main moves on: 20 files
        (repo / f"f{i}.py").write_text("main\n")
    git(repo, "commit", "-qam", "main work")
    b = wt_task(repo, "tb", B, edits=["f12.py"])                       # forked from the new main, changes f12
    git(repo.parent / "ta", "merge", "--no-commit", "--no-ff", "main")  # staged, not committed
    assert git(repo.parent / "ta", "diff", "--cached", "--name-only").count(".py") == 20
    assert orch_headsup.changed_files(a.data, cfg()) == {"f1.py", "f2.py", "f3.py"}
    orch_headsup.step(cfg())
    assert msgs() == []                                                # f12.py is main's, not ta's
    (repo.parent / "ta" / "f12.py").write_text("ta's own edit\n")      # now ta really changes f12 too
    assert orch_headsup.changed_files(a.data, cfg()) == {"f1.py", "f2.py", "f3.py", "f12.py"}
    orch_headsup.step(cfg(), now=time.time() + 400)
    (m,) = msgs()
    assert a.id in m["text"] and b.id in m["text"] and "both change f12.py." in m["text"]


def test_headsup_v2_main_moving_on_is_not_the_tasks_change(repo):
    a = wt_task(repo, "ta", A, edits=["f1.py"])
    (repo / "f7.py").write_text("main\n")
    git(repo, "commit", "-qam", "main work")                           # main changed f7 after ta forked
    assert orch_headsup.changed_files(a.data, cfg()) == {"f1.py"}
    git(repo.parent / "ta", "add", "-A")
    git(repo.parent / "ta", "commit", "-qm", "own")
    git(repo.parent / "ta", "merge", "-q", "--no-edit", "main")        # main brought in, committed
    assert orch_headsup.changed_files(a.data, cfg()) == {"f1.py"}


# --- links ccbridge made (`linked`) --------------------------------------------------------------------------------
def venv_tasks(repo, linked=".venv"):
    """Two tasks of different owners, each with ccbridge's link to the main checkout's `.venv`; `.venv/` is ignored with
    a slash, so git shows the link as untracked."""
    (repo / ".gitignore").write_text(".venv/\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-qm", "ignore")
    (repo / ".venv").mkdir()
    out = []
    for name, owner in (("ta", A), ("tb", B)):
        t = wt_task(repo, name, owner)
        t.update(linked=worktree.link(str(repo), t.data["workdir"], [linked]))
        assert git(t.data["workdir"], "status", "--porcelain") == "?? .venv"
        out.append(t)
    return out


@pytest.mark.parametrize("linked", [".venv", "./.venv"])
def test_headsup_v2_made_link_in_two_tasks_gives_no_message(repo, linked):
    a, b = venv_tasks(repo, linked)
    assert a.data["linked"] == [linked]
    assert orch_headsup.changed_files(a.data, cfg()) == orch_headsup.changed_files(b.data, cfg()) == set()
    orch_headsup.step(cfg())
    assert msgs() == []


def test_headsup_v2_made_link_replaced_by_a_real_file_counts(repo):
    for t in venv_tasks(repo):
        wt = repo.parent / t.data["branch"]
        (wt / ".venv").unlink()
        (wt / ".venv").write_text("mine\n")
        assert orch_headsup.changed_files(t.data, cfg()) == {".venv"}
    orch_headsup.step(cfg())
    (m,) = msgs()
    assert "both change .venv." in m["text"]


def test_headsup_v2_made_link_is_not_the_tasks_own_link_which_counts(repo):
    for t in venv_tasks(repo):
        (repo.parent / t.data["branch"] / "own").symlink_to("f1.py")
        assert orch_headsup.changed_files(t.data, cfg()) == {"own"}
    orch_headsup.step(cfg())
    (m,) = msgs()
    assert "both change own." in m["text"]


# --- hold waits and slot waits -------------------------------------------------------------------------------------
class Job:
    def __init__(self, jid, task):
        self.id = jid
        self.meta = {"task": task, "status": "running", "started_ts": time.time() - 600}


def queued(title, owner, holds=(), ago=60):
    t = tasks.new_task(title, owner=owner, holds=list(holds))
    t.update(status="queued", queued_ts=time.time() - ago, waiting_for=list(holds) or None)
    return t


def test_headsup_v2_hold_wait_names_hold_holder_and_waiter_one_thread(home, quiet, monkeypatch):
    holder = tasks.new_task("training run", owner=B)
    j = Job("j-1", holder.id)
    monkeypatch.setattr(resources, "holders", lambda: {"ollama": [(j, holder.id)]})
    w = queued("eval sweep", A, ["ollama", "lab-vm"])
    now, c = time.time(), cfg(heads_up_reply_min=600)
    orch_headsup.step(c, now=now)
    (m,) = msgs()
    assert m["subject"].endswith(f"{w.id} waits for {holder.id}: hold ollama")
    assert m["text"].startswith(f"{w.id}: eval sweep (app chat · alpha) waits for the hold ollama, which "
                                f"{holder.id}: training run (app chat · beta) has held since")
    assert "agree who goes first" in m["text"] and m["needs_reply"] == [A, B]
    assert not [x for x in JARGON if x in m["text"]] and j.id not in m["text"]
    orch_headsup.step(c, now=now + 60)
    assert len(msgs()) == 1                                            # same hold: nothing
    monkeypatch.setattr(resources, "holders", lambda: {"ollama": [(j, holder.id)], "lab-vm": [(j, holder.id)]})
    orch_headsup.step(c, now=now + 120)
    root, more = msgs()
    assert more["re"] == root["id"] and more["text"] == f"{w.id} now also waits for the hold lab-vm that {holder.id} holds."
    orch_headsup.step(c, now=now + 180)
    assert len(msgs()) == 2


def test_headsup_v2_slot_waits_threaded_per_owner_without_needs_reply(home, quiet, monkeypatch):
    bs = [tasks.new_task(f"beta {i}", owner=B) for i in range(3)]
    js = [Job(f"j{i}", t.id) for i, t in enumerate(bs)]
    monkeypatch.setattr(jobs, "active_jobs", lambda: js)
    queued("alpha one", A, ago=25 * 60)
    orch_headsup.step(cfg())
    queued("alpha two", A, ago=22 * 60)
    orch_headsup.step(cfg(), now=time.time() + 3601)
    to_a = [m for m in msgs() if m["to"] == [A]]
    to_b = [m for m in msgs() if m["to"] == [B]]
    assert len(to_a) == 2 and to_a[1]["re"] == to_a[0]["id"] and to_a[0]["subject"] == "job slot waits"
    assert len(to_b) == 2 and to_b[1]["re"] == to_b[0]["id"]
    assert not [m for m in msgs() if m.get("needs_reply")]
    assert all("no reply needed" in m["text"] for m in msgs())
    assert state()["threads"] == {}
