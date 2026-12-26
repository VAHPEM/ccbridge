# -*- coding: utf-8 -*-
"""A plan agreed in an app chat goes to a new pane (`plan handoff --mine`): which slot it gets, also in a repository that never
had a pane and without the desktop app, what it says when every slot is taken, and the note. Scratch homes; the pane's
program is a stand-in (no Claude Code runs), its host and the start are the real ones where `home` is used."""
import json
import os
import subprocess

import pytest
from term_helpers import key_of, wait_until

from test_handoff_mine import OLD, run, snap, w  # noqa: F401 - `w`: the fixture with the stand-in Terminal
from test_handoff_mine_pane import home, short  # noqa: F401 - `home`: a real pane host, a stand-in claude

from ccbridge import logs, orch_comm, orch_handoff, tasks, termclose, termrepos, termrestart, termsess


def pane(w, n, *, runs=False, idle=None):  # noqa: F811
    """Pane `n` of repoA as it is on disk; `idle`: what its hook record says (None: no record)."""
    d = termsess.pane_dir("k1", n)
    (d / "started.json").write_text(json.dumps({"key": "k1", "repo": w.repo, "pane": n}))
    if idle is not None:
        (d / "activity.json").write_text(json.dumps({"state": "idle" if idle else "running", "at": 1.0, "turn": 1.0}))
    if runs:
        w.running.add(n)


def hand(w, capsys, *more):  # noqa: F811
    p = w.plan("alpha")
    code, out, err = run(capsys, "plan", "handoff", "--mine", p[0].id, *more)
    return p, code, out, err


# --- the slot -----------------------------------------------------------------------------------------------------
def test_app_plan_new_pane_prefers_unused_slot(w, capsys):  # noqa: F811
    pane(w, 1)
    pane(w, 2, runs=True)
    _p, code, out, _ = hand(w, capsys)
    assert code == 0 and [s[2] for s in w.starts] == [3] and "stopped pane" not in out


def test_app_plan_new_pane_stopped_pane_only_when_no_slot_is_unused_and_says_so(w, capsys, monkeypatch):  # noqa: F811
    for n in range(1, 6):
        pane(w, n, runs=n in (1, 5))
    w.plan("still open", owner="repoA/p2")
    monkeypatch.setattr(orch_handoff, "recorded", lambda key, repo: {3})        # waits to be restored
    p, code, out, _ = hand(w, capsys, "--dry-run")
    assert code == 0 and "would start repoA/p4" in out and "repoA/p4 is a stopped pane" in out and not w.starts
    code, out, _ = run(capsys, "plan", "handoff", "--mine", p[0].id)
    assert code == 0 and [s[2] for s in w.starts] == [4] and "repoA/p4 is a stopped pane that owned no open plan" in out


def test_app_plan_new_pane_unused_slot_whose_name_owns_a_plan_comes_last_and_is_named(w, capsys):  # noqa: F811
    left = w.plan("left behind", owner="repoA/p1")
    _a, code, out, _ = hand(w, capsys)
    assert code == 0 and w.starts[-1][2] == 2 and "already owns" not in out
    w.running.update((3, 4, 5))
    b = w.plan("beta")
    code, out, _ = run(capsys, "plan", "handoff", "--mine", b[0].id)
    assert code == 0 and w.starts[-1][2] == 1 and f"already owns plan {left[0].id}" in out
    msg = w.starts[-1][3]
    assert "already owns" not in w.starts[0][3] and "nothing is yours" not in msg
    said = msg.partition("already owns")[2]
    assert all(t.id in said for t in left) and f"plan adopt {b[0].id}" in msg, msg


def test_app_plan_new_pane_sixth_pane_from_before_counts_for_the_limit(w, capsys):  # noqa: F811
    for n in (1, 2, 3, 4, 6):
        pane(w, n, runs=True)
    _p, code, _out, err = hand(w, capsys)
    assert code == 1 and not w.starts and "repoA/p6: runs" in err and "repoA/p5: no pane, but not usable" in err


def test_app_plan_new_pane_folder_the_tab_can_never_open_is_refused(w, capsys):  # noqa: F811
    p = w.plan("gone", repo="nowhere")
    code, _, err = run(capsys, "plan", "handoff", "--mine", p[0].id)
    assert code == 2 and "not a repo of the Terminal tab" in err and not w.starts


@pytest.fixture
def fresh(home):  # noqa: F811
    """A repository no pane ever ran in and nobody registered; no board server or app runs in this home."""
    repo = home / "newrepo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return os.path.realpath(repo)


def chat_plan(repo):
    p = tasks.new_task("agreed in the chat", mode="plan", repo=repo, workdir=repo, owner=OLD)
    p.update(status="active")
    return p


def test_app_plan_new_pane_never_had_a_pane(home, fresh, capsys):  # noqa: F811
    p = chat_plan(fresh)
    note = (('Ve: "giao cho pane hợp lí"\n' + "x" * 79 + "\n") * 60)[:3990] + "\nTHE END."
    (home / "note").write_text(note, encoding="utf-8")
    code, out, err = run(capsys, "--as", OLD, "plan", "handoff", "--mine", p.id, "--dry-run")
    assert code == 0 and "would start newrepo/p1" in out, err
    assert fresh not in [x["path"] for x in termrepos.registered()] and not termclose.exists(key_of(fresh), 1)
    code, out, err = run(capsys, "--as", OLD, "plan", "handoff", "--mine", p.id, "--note-file", home / "note")
    assert code == 0 and "started newrepo/p1" in out, err
    assert wait_until((home / "message").exists, timeout=30)
    head, _, got = (home / "message").read_text(encoding="utf-8").partition(f"A note, text from {OLD}:\n")
    lines = got.split("\n")
    assert head and all(ln.startswith("> ") for ln in lines) and "\n".join(ln[2:] for ln in lines) == note
    (home / "go").write_text("")
    assert wait_until((home / "adopted").exists, timeout=60)
    assert (home / "adopted").read_text().startswith("0\n") and p.data["owner"] == "newrepo/p1"


def test_app_plan_new_pane_app_closed(home, fresh, capsys):  # noqa: F811
    """No board server and no app: the pane runs in a session of its own (it outlasts the chat's shell), and the list an app
    reads when it opens has the repository with the pane."""
    p, key = chat_plan(fresh), key_of(fresh)
    code, out, err = run(capsys, "--as", OLD, "plan", "handoff", "--mine", p.id)
    assert code == 0 and "started newrepo/p1" in out, err
    assert wait_until((home / "message").exists, timeout=30) and termsess.status(key, 1)["state"] == "running"
    assert os.getsid(termsess.read_state(termsess.pane_path(key, 1))["host_pid"]) != os.getsid(0)
    assert not (home / "h" / "run" / "board.json").exists()
    assert orch_handoff.terminal_repos().get(fresh) == key and termclose.listed(key) == [1]


# --- every slot taken ---------------------------------------------------------------------------------------------
def test_app_plan_new_pane_all_slots_in_use_changes_nothing(w, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(termrestart, "_background", lambda d: "")
    pane(w, 1, runs=True, idle=True)
    pane(w, 2, runs=True, idle=False)
    pane(w, 3)
    pane(w, 4)
    pane(w, 5, runs=True)
    busy, stopped = w.plan("busy one", owner="repoA/p2"), w.plan("stopped one", owner="repoA/p3")
    monkeypatch.setattr(orch_handoff, "recorded", lambda key, repo: {4})
    orch_comm._update_status("repoA/p2", text="builds the\x1b[31m search")
    mine = w.plan("alpha")
    before = snap(*mine, *busy, *stopped)
    code, out, err = run(capsys, "plan", "handoff", "--mine", mine[0].id)
    lines = {ln.split(":")[0].strip(): ln for ln in err.splitlines()[1:]}
    assert code == 1 and not out and "all 5 slots are taken; nothing was changed" in err and len(lines) == 5, err
    assert "idle" in lines["repoA/p1"] and "only Ve may free it" in lines["repoA/p1"]
    assert all(x in lines["repoA/p2"] for x in ("turn running", "builds the", busy[0].id))
    assert "stopped" in lines["repoA/p3"] and stopped[0].id in lines["repoA/p3"]
    assert "waits to be restored" in lines["repoA/p4"] and "not known whether idle" in lines["repoA/p5"]
    assert err.count("only Ve") == 1 and "\x1b" not in err
    assert snap(*mine, *busy, *stopped) == before and not w.starts and not w.stops


def test_app_plan_new_pane_pane_with_an_offer_is_not_called_free(w, capsys, monkeypatch):  # noqa: F811
    """Started for a plan it has not adopted, by `--mine` or for an orphan: named; an offer that ended: free again."""
    monkeypatch.setattr(termrestart, "_background", lambda d: "")
    a, orphan, b = w.plan("first"), w.plan("orphan", owner="app:gone"), w.plan("second")
    assert run(capsys, "plan", "handoff", "--mine", a[0].id)[0] == 0 and w.starts[0][2] == 1
    orphan[0].update(handoff={"repo": w.repo, "key": "k1", "pane": 2, "by": "cli", "ts": "x", "from": "app:gone"})
    for n in range(1, 6):
        pane(w, n, runs=True, idle=True)

    def lines():
        code, _, err = run(capsys, "plan", "handoff", "--mine", b[0].id)
        assert code == 1
        return {ln.split(":")[0].strip(): ln for ln in err.splitlines()[1:]}
    got = lines()
    assert f"take over {a[0].id}, not adopted yet" in got["repoA/p1"] and orphan[0].id in got["repoA/p2"], got
    assert "only Ve" not in got["repoA/p1"] + got["repoA/p2"] and "only Ve may free it" in got["repoA/p3"]
    a[0].update(lambda d: d["handoff"].update(host=[1, "another start"]))
    orphan[0].update(owner="app:other")
    assert all("only Ve may free it" in ln for ln in lines().values())


def test_app_plan_new_pane_trust_prompt_is_named_while_not_adopted(w, capsys):  # noqa: F811
    p, code, out, _ = hand(w, capsys)
    assert code == 0 and "folder trust prompt" in out
    for cmd in (("plan", "show", p[0].id), ("board",)):
        assert "folder trust prompt" in run(capsys, *cmd)[1], cmd
    p[0].update(lambda d: d["handoff"].update(done="x"))
    assert "folder trust prompt" not in run(capsys, "plan", "show", p[0].id)[1]


# --- is the folder trusted (Claude Code's own user file, read only) ------------------------------------------------
@pytest.fixture
def trust(w, tmp_path, monkeypatch):  # noqa: F811
    """trust(projects or raw text) writes the user file; `.lines`: what went to the log; `.kept`: that the file is untouched."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cc"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    f, lines, last = tmp_path / "cc" / ".claude.json", [], []
    f.parent.mkdir()
    monkeypatch.setattr(logs, "write", lambda text, **k: lines.append((k["kind"], text)) if k["kind"] == "needs-ve" else None)

    def put(projects):
        raw = projects if isinstance(projects, str) else json.dumps({"oauthAccount": "SECRET", "projects": projects})
        f.write_text(raw)
        last[:] = [raw]
    put.lines, put.kept = lines, lambda: f.read_text() == last[0]
    return put


YES, NO = {"hasTrustDialogAccepted": True, "lastPrompt": "SECRET"}, {"hasTrustDialogAccepted": False}


def test_app_plan_trust_said(w, trust, capsys):  # noqa: F811
    subprocess.run(["git", "init", "-q", w.repo], check=True)
    for projects in ({}, {w.repo: NO}, {w.repo: {}}, {str(w.tmp): YES}):    # a folder above does not cover a repository
        trust(projects)
        p, code, out, err = hand(w, capsys, "--dry-run")
        assert code == 0 and "Ve must answer first" in out and not trust.lines and not w.starts, err
        code, out, err = run(capsys, "plan", "handoff", "--mine", p[0].id)
        assert code == 0 and "Ve must answer first" in out.splitlines()[1] and "the log tells Ve" in out, err
        assert len(w.starts) == 1 and "handoff" in p[0].data and trust.kept() and "SECRET" not in out + err
        (kind, text), = trust.lines
        assert kind == "needs-ve" and "repoA" in text and "trust" in text and str(w.tmp) not in text and "/" not in text
        assert len(text) < 200 and not logs.lint(text) and p[0].id not in text and "SECRET" not in text
        w.starts.clear(), w.running.clear(), trust.lines.clear()


def test_app_plan_trust_said_with_may_when_only_a_folder_above_is_trusted(w, trust, capsys):  # noqa: F811
    trust({str(w.tmp): YES})                                # repoA is no git repository here
    _p, code, out, _ = hand(w, capsys)
    assert code == 0 and "Ve may have to answer first" in out and [k for k, _t in trust.lines] == ["needs-ve"]


def test_app_plan_trust_said_also_when_the_log_fails(w, trust, capsys, monkeypatch):  # noqa: F811
    def full(*a, **k):
        raise logs.LogError("full")
    monkeypatch.setattr(logs, "write", full)
    trust({})
    p, code, out, _ = hand(w, capsys)
    assert code == 0 and "Ve must answer first" in out and "tell Ve yourself" in out and "handoff" in p[0].data


def test_app_plan_trust_not_logged_when_the_pane_did_not_start(w, trust, capsys):  # noqa: F811
    trust({})
    w.result = "failed"
    _p, code, _, _ = hand(w, capsys)
    assert code == 1 and not trust.lines


def test_app_plan_trust_known(w, trust, capsys):  # noqa: F811
    trust({w.repo: YES})
    _p, code, out, _ = hand(w, capsys)
    assert code == 0 and w.starts and "trust" not in out and not trust.lines and trust.kept()


def test_app_plan_trust_known_by_the_main_checkout_but_never_for_home(w, trust, monkeypatch):  # noqa: F811
    git = ["git", "-C", w.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", w.repo], check=True)
    subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "x"], check=True)
    tree = os.path.realpath(w.tmp / "tree")
    subprocess.run(git + ["worktree", "add", "-q", tree], check=True)
    sub = os.path.join(w.repo, "sub")
    os.mkdir(sub)
    trust({w.repo: YES})
    assert [orch_handoff.trust(x) for x in (w.repo, tree, sub)] == ["yes"] * 3
    trust({w.repo: NO, tree: YES})
    assert [orch_handoff.trust(x) for x in (w.repo, tree, sub)] == ["no", "may", "no"]
    trust({w.repo: YES})
    monkeypatch.setenv("HOME", w.repo)
    assert orch_handoff.trust(w.repo) == "no"


def test_app_plan_trust_unreadable(w, trust, capsys):  # noqa: F811
    for bad in ("{ not json", "[]", "{}", '{"projects": 3}', "[" * 100000, json.dumps({"projects": {w.repo: "x"}}),
                json.dumps({"projects": {w.repo: {"hasTrustDialogAccepted": "yes"}}}), None):
        if bad is None:
            os.unlink(w.tmp / "cc" / ".claude.json")
        else:
            trust(bad)
        p, code, out, err = hand(w, capsys)
        assert code == 0 and "not known whether Claude Code trusts this folder" in out and "must" not in out, (bad or "")[:60] + err
        assert w.starts and "handoff" in p[0].data and not trust.lines
        w.starts.clear(), w.running.clear()


# --- the note -----------------------------------------------------------------------------------------------------
def test_app_plan_new_pane_long_note_refused(w, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(orch_handoff, "terminal_repos", lambda: pytest.fail("looked further"))
    (w.tmp / "long").write_text("é" * 4321, encoding="utf-8")
    p, code, _, err = hand(w, capsys, "--note-file", w.tmp / "long")
    assert code == 2 and "4321 characters, at most 4000" in err and not w.starts and "handoff" not in p[0].data
