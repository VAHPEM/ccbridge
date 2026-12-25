# -*- coding: utf-8 -*-
"""Plain notices (P60 · T2): reminder without command, stable owner labels, `orch msg` warnings."""
import re
import time

import pytest

from ccbridge import cli, cli_orch, orch_aware, orch_base, orch_headsup, orch_comm, orch_ident, names, proctree

ROOT = "m-20261210T000000-000001"


def test_reminder_plain():
    st = {"threads": {"k": {"root": ROOT, "owners": ["alpha/p1", "app:foo"], "answered": [], "ids": [ROOT],
                            "subject": "P1 · T1 and P2 · T1 both change 1 file", "ts": time.time() - 7200}},
          "scan": orch_aware._mark_now()}
    sent = []
    orch_aware.replies(st, time.time(), {}, lambda miss, text, re=None: sent.append(text) or {"id": "m-1"})
    assert len(sent) == 1 and sent[0].startswith("Reminder 1: P1 · T1")
    assert "ccbridge" not in sent[0] and not re.search(r"m-\d{8}T", sent[0]) and "<the other" not in sent[0]


def test_who_labels():
    assert orch_headsup.who("alpha/p3") == "alpha · pane 3"
    assert orch_headsup.who("app:chat1") == "app chat · chat1"
    assert orch_headsup.who("alpha/eureka") == "Eureka · alpha"
    assert orch_headsup.who("unknown") == "no owner"


def test_who_plan_owner(monkeypatch):
    # a pane that owns an open plan: names.owner_label would give the plan title; who() must not
    monkeypatch.setattr(names, "owner_label", lambda o, **k: "P59: API billing for workers + Eureka")
    assert orch_headsup.who("ccbridge/p3") == "ccbridge · pane 3"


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


def test_warn_cli(home, monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(cli_orch.orchestrator, "orch_send",
                        lambda to, text, re=None, urgent=False: sent.append(text) or {"id": "m-x", "to": to})
    text = "reply in m-20261213T015414-2b9dcb, run ccbridge merge enqueue now, task t1211-001352-g-13-w1"
    assert cli.main(["--as", "app:alpha", "orch", "msg", "alpha/p1", text]) == 0
    out, err = capsys.readouterr()
    assert sent == [text] and "sent to" in out
    assert err.count("warning:") == 3 and "Ve reads these messages" in err


def test_plain_ok():
    assert cli_orch.plain_warnings("P58 · T4 merges first; I bring main in after.") == []
    assert cli_orch.plain_warnings("The ccbridge repo changes f2.py too.") == []
    assert cli_orch.plain_warnings("Merge order: the ccbridge pane 3 task goes first.") == []
    assert cli_orch.plain_warnings("the ccbridge · pane 3 merges first") == []
    assert cli_orch.plain_warnings("run ccbridge merge enqueue now")


@pytest.mark.parametrize("n", [59, 60, 61, 72])
def test_label_word_cut(monkeypatch, n):
    words = "Orchestrator notices and messages in plain words for the board Log tab and more"
    title = words[:n].rstrip() if n < len(words) else words
    monkeypatch.setattr(names, "_title_of", lambda tid: title)
    lab = orch_headsup.Round.label(None, "t1213-000000-x")
    t = lab.split(": ", 1)[1]
    if len(title) <= 60:
        assert t == title
    else:
        assert t.endswith("…") and len(t) <= 61 and t[:-1].split()[-1] in title.split()


def test_label_no_spaces(monkeypatch):
    monkeypatch.setattr(names, "_title_of", lambda tid: "x" * 80)
    t = orch_headsup.Round.label(None, "t1213-000000-x").split(": ", 1)[1]
    assert t == "x" * 59 + "…"
