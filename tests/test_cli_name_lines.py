# -*- coding: utf-8 -*-
"""CLI lines (task T5): `orch msg` takes `--re`, `--urgent`, `--as` before or after the recipients and the text
(keyword orch_msg_re; on 11 Dec `orch msg --re <id> <to> "<text>"` failed with "unrecognized arguments"). Hermetic:
scratch CCBRIDGE_HOME."""
import json

import pytest

from ccbridge import cli, cli_orch, config, orch_base, orch_comm, orch_ident, proctree

A, B, C = "app:alpha", "app:beta", "app:gamma"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    orch_ident.forget()
    yield tmp_path
    orch_ident.forget()


def msgs():
    p = config.orch_dir() / "messages.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def run(capsys, *argv):
    orch_ident.forget()
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


@pytest.fixture
def root(home):
    return orch_comm.post([A, B], "a heads-up")


@pytest.mark.parametrize("argv,text", [
    (["--as", A, "orch", "msg", "--re", "{re}", B, "re first"], "re first"),
    (["--as", A, "orch", "msg", B, "--re", "{re}", "re between"], "re between"),
    (["orch", "msg", B, "re last", "--re", "{re}", "--as", A], "re last"),
    (["orch", "msg", "--as", A, B, "--re={re}", "re with ="], "re with ="),
])
def test_orch_msg_re_anywhere(root, capsys, argv, text):
    code, out, err = run(capsys, *[a.replace("{re}", root["id"]) for a in argv])
    assert code == 0, err
    m = msgs()[-1]
    assert (m["re"], m["from"], m["to"], m["text"]) == (root["id"], A, [B], text)
    assert f"{m['id']} sent to {B}" in out


def test_orch_msg_re_urgent_and_two_recipients_anywhere(root, capsys):
    code, _out, err = run(capsys, "orch", "msg", B, "--urgent", C, "--re", root["id"], "both of you", "--as", A)
    assert code == 0, err
    m = msgs()[-1]
    assert m["to"] == [B, C] and m["urgent"] is True and m["re"] == root["id"] and m["text"] == "both of you"


def test_orch_msg_re_words_after_double_dash_stay_words(root, capsys):
    code, _out, err = run(capsys, "--as", A, "orch", "msg", "--re", root["id"], B, "--", "--re means reply")
    assert code == 0, err
    assert msgs()[-1]["text"] == "--re means reply" and msgs()[-1]["re"] == root["id"]


def test_orch_msg_re_unknown_message_still_refused(home, capsys):
    code, _out, err = run(capsys, "orch", "msg", B, "hello", "--re", "m-nope", "--as", A)
    assert code == 2 and "no message" in err and msgs() == []


def test_orch_msg_re_reorder_is_only_for_msg_words():
    assert cli_orch.msg_argv([B, "--re", "m-1", "t", "--urgent"]) == ["--re", "m-1", "--urgent", B, "t"]
    assert cli_orch.msg_argv([B, "--", "--urgent"]) == [B, "--", "--urgent"]
    assert cli_orch.msg_argv(["-h"]) == ["-h"]


# --- CLI lines lead with the short name, the id kept in brackets (keyword cli_names_lines) ---------------------------
@pytest.fixture
def named_world(home, monkeypatch):
    """A numbered plan P1 of repo `shop` owned by A with its task P1 · T1, plus a task never numbered."""
    from ccbridge import jobs, names, names_store, resources, tasks
    names._cache.update(key=None, ix=None)
    names._dossiers.clear()
    names_store._roots.clear()
    monkeypatch.setattr(resources, "holders", lambda: {})
    monkeypatch.setattr(jobs, "active_jobs", lambda: [])
    repo = home / "shop"
    (repo / ".git").mkdir(parents=True)
    plan = tasks.new_task("eureka tab", mode="plan", owner=A, repo=str(repo))
    names_store.allocate(plan)
    t = tasks.new_task("tab UI", plan=plan.id, owner=A, repo=str(repo))
    names_store.allocate(t)
    old = tasks.new_task("an old task", owner=A, repo=str(repo))
    yield plan, t, old
    names._cache.update(key=None, ix=None)
    names._dossiers.clear()


def test_cli_names_lines_named_helper(named_world):
    from ccbridge import orch_aware
    plan, t, old = named_world
    assert orch_aware.named(t.id) == f"P1 · T1 · {t.id}" and orch_aware.named(plan.id) == f"P1 · {plan.id}"
    assert orch_aware.named(old.id) == old.id and orch_aware.named(None) is None
    assert orch_aware.named_text(f"P1 · T1 · {t.id} `{t.id}`") == f"P1 · T1 · {t.id} `{t.id}`"   # never doubled
    assert orch_aware.named(t.id, True) == " (P1 · T1)" and orch_aware.named(old.id, True) == ""


def test_cli_names_lines_board_and_tick_rows(named_world, capsys):
    from ccbridge import orchestrator
    plan, t, old = named_world
    text, _items = orchestrator.board_items(config.load())
    row = next(ln for ln in text.splitlines() if t.id in ln)
    assert row.strip().startswith(f"P1 · T1 · {t.id}"), row
    assert any(ln.strip().startswith(old.id) for ln in text.splitlines())     # not numbered: the id as before
    code, out, _ = run(capsys, "--as", A, "tick", "--rows", "--no-window")
    assert code == 0 and f"P1 · T1 · {t.id}" in out


def test_cli_names_lines_watch_event_line(named_world):
    from ccbridge import cli_watch
    _plan, t, old = named_world
    line = cli_watch.event_line({"id": t.id, "attention": "1 open question"}, "q:Q1")
    assert line.startswith(f"P1 · T1 · {t.id}: open question Q1: `ccbridge questions {t.id}`"), line
    assert f"{t.id}: open question Q1" in line          # the old phrase stays whole (orchestrators grep it)
    assert cli_watch.event_line({"id": old.id, "attention": "x"}, "q:Q1").startswith(f"{old.id}: open question")


def test_cli_names_lines_orch_list(named_world, capsys):
    plan, t, _old = named_world
    code, out, _ = run(capsys, "--as", A, "orch", "list")
    assert code == 0
    assert f"  plans: P1 · {plan.id} " in out and f"P1 · T1 · {t.id} " in out, out


def test_cli_names_lines_orch_inbox_and_thread(named_world, capsys):
    _plan, t, old = named_world
    m = orch_comm.post([A, B], f"{t.id} and {old.id} collide; run `ccbridge task show {t.id}`",
                       subject=f"shop {t.id} waits", needs_reply=[A, B])
    code, out, _ = run(capsys, "--as", A, "orch", "inbox")
    assert code == 0
    assert f"subject: shop P1 · T1 · {t.id} waits" in out
    assert f"P1 · T1 · {t.id} and {old.id} collide; run `ccbridge task show {t.id}`" in out, out
    code, out2, _ = run(capsys, "--as", A, "orch", "thread", m["id"])
    assert code == 0 and f"P1 · T1 · {t.id} and {old.id} collide" in out2


def test_cli_names_lines_named_text_never_doubles_or_breaks_code():
    from ccbridge import orch_aware
    assert orch_aware.named_text("no ids here") == "no ids here"
    assert orch_aware.named_text("`a` `b") == "`a` `b"
    assert orch_aware.named_text(None) == ""
