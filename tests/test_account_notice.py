# -*- coding: utf-8 -*-
"""A pane that stands at a first-run notice of Claude Code (`termsilent`): the setup names the notice, the pane goes over with its account, Ve is
told. Real pane hosts and the made-up Claude Code of tests/test_account_panes.py, which runs no hook: a pane here gives no signal until a test
writes one. Every account, login and folder is invented. No model is called."""
import json
import os
import shutil
import time

import pytest
from test_account_panes import new_talk, w  # noqa: F401 - the world
from test_accounts import World, tmp_path, wait  # noqa: F401 - the short tmp_path

from ccbridge import (accountlimit, accounts, boardfacts, boardpeople, cli, cli_account, config, orchestrator, pause, repoid, stopall, termaccount,
                      termasleep, termhandoff, termidle, termlimit, termrestart, termrestore, termsess, termsilent, webterm_accounts)

LATER = termsilent.BEGAN_S + 20


# --- 1. the setup names it -------------------------------------------------------------------------------------------------
def notice(w, seen, at=None):
    p = (at or w.work) / ".claude.json"
    doc = json.loads(p.read_text())
    doc.pop("hasCompletedClaudeInChromeOnboarding", None)
    p.write_text(json.dumps({**doc, **({} if seen is None else {"hasCompletedClaudeInChromeOnboarding": seen})}))


def missing(name="work"):
    return cli_account.look(name, accounts.state(), [])["missing"]


def chrome(w, on):
    real = config.load
    w.mp.setattr(config, "load", lambda: dict(real(), term_chrome=on))


@pytest.mark.parametrize("seen", [None, False, "yes"])
def test_setup_names_the_notice(w, seen):
    assert missing() == []
    notice(w, seen)
    (line,) = missing()
    assert line.startswith(cli_account.NOTICE) and f"{accounts.sign_in('work').replace(' auth login', '')} --chrome" in line
    before = (w.work / ".claude.json").read_text()
    assert line in termaccount.unready("work", w.a) and (w.work / ".claude.json").read_text() == before     # never set by ccbridge
    (step,) = webterm_accounts._steps("work", [line])
    assert step["command"] == cli_account.chrome("work") and "Chrome" in step["what"]


def test_setup_first_setup_is_enough(w):
    (w.work / ".claude.json").write_text("{}")
    assert [m.split(":")[0] for m in missing()] == ["setup"]


def test_setup_not_for_main_nor_without_chrome(w):
    notice(w, None, w.main)
    assert missing("main") == []
    notice(w, None)
    assert missing()
    chrome(w, False)
    assert missing() == [] and termaccount.unready("work", w.a) == ""


@pytest.mark.parametrize("on", [True, False])
def test_setup_add_prints_the_step(w, on, capsys):
    chrome(w, on)
    capsys.readouterr()
    w.add("third")
    out = capsys.readouterr().out
    assert (cli_account.chrome("third") in out) is on and f"  {4 if on else 3}. in each repository" in out


def test_setup_list_shows_it(w, capsys):
    notice(w, None)
    capsys.readouterr()
    assert cli.main(["account", "list"]) == 0
    assert f"missing: {cli_account.NOTICE}" in capsys.readouterr().out


def test_setup_holds_the_pane_and_says_why(w):
    """The pane's card and Home's "Needs you" say it, by the ways that were there."""
    w.open()
    notice(w, None)
    w.use("work", w.a)
    host = w.host()
    termrestart.check_all(w.cfg)
    assert w.host() == host and cli_account.NOTICE in termrestart.marker(repoid.pane_id(w.a), 1)["waiting"]
    told = accountlimit.tell([], time.time())
    assert told["broken"][accounts.ident("work")]["why"].startswith(cli_account.NOTICE)
    facts = type("Facts", (), {"now": time.time(), "doc": {"runs": []}, "data": {}})()
    (item,) = accountlimit._items(facts, None, accountlimit.ids(accounts.state()), {"told": told}, termlimit)
    assert item["kind"] == "account_broken" and item["command"] == cli_account.chrome("work")
    notice(w, True)
    assert cli_account.NOTICE not in w.round()


@pytest.mark.parametrize("trusted", [True, False])
def test_setup_notice_does_not_move_the_fork(w, trusted):
    """The handoff's fork has no screen and no `--chrome`: the old account's missing notice leaves it there; a missing trust still does not."""
    w.use("work", w.a)
    chrome(w, False)
    w.open()
    notice(w, None)
    chrome(w, True)
    if not trusted:
        p = w.work / ".claude.json"
        p.write_text(json.dumps({**json.loads(p.read_text()), "projects": {}}))
    assert cli_account.NOTICE in termaccount.unready("work", w.a)              # a pane still does not go over to it
    w.use("main", w.a)
    w.over()
    (fork,) = w.forks()
    assert "--chrome" not in fork["argv"] and fork["env"].get(accounts.VAR) == str(w.work if trusted else w.main)


# --- 2. a pane whose conversation never began goes over ---------------------------------------------------------------------
def later(w):
    return w.round(now=time.time() + LATER)


def silent(w, **kw):
    """A pane on main that gave no signal, its repository on `work` since -> its conversation's id."""
    got, _ = w.pane(w.a, 1, **kw)
    w.use("work", w.a)
    return got["argv"][got["argv"].index("--session-id") + 1]


def gone(w, n, sid):
    wait(lambda: len(w.panes()) > n)
    new_talk(w.panes()[-1], sid, w.work)
    return w.panes()[-1]["argv"][-1]


def test_goes_over_with_the_handoff_it_never_got(w):
    """As it was seen: a pane went over with a handoff, stood at a notice, and its repository changed back. Then once more."""
    w.open()
    w.use("work", w.a)
    assert "the handoff text" in w.over()["argv"][-1] and w.rec()["account"] == "work"
    for name, at in (("main", w.main), ("work", w.work)):
        w.use(name, w.a)
        host, n = w.host(), len(w.panes())
        assert "no hook signal yet" in w.round() and w.host() == host
        assert later(w) == "restarted" and w.rec()["account"] == name
        wait(lambda n=n: len(w.panes()) > n)
        got = w.panes()[-1]
        assert got["env"].get(accounts.VAR) == str(at) and "--resume" not in got["argv"]
        assert got["argv"][-1].count("the handoff text") == 1 and "tick --wait 0" in got["argv"][-1]
    assert len(w.forks()) == 1 and "never read" in w.log()[-1]["reason"] and w.log()[-1]["mode"] == "summary"


def test_goes_over_without_a_handoff(w):
    sid, n = silent(w), len(w.panes())
    assert later(w) == "restarted"
    said = gone(w, n, sid)
    assert "tick --wait 0" in said and "wrote this handoff" not in said and not w.forks()
    assert "no handoff (nothing to hand over)" in w.log()[-1]["reason"]


def test_goes_over_not_with_a_handoff_of_another_start(w):
    sid, n = silent(w, restart={"mode": "summary", "handoff": "another message"}), len(w.panes())
    termhandoff.path(w.d()).write_text(f"{termhandoff.MARK} abc -->\nan old text")
    assert later(w) == "restarted" and "an old text" not in gone(w, n, sid)


REASONS = [termaccount.WORDS[2], termlimit.WORDS[2], "the computer restarted", termasleep.words(True, False)[2], termasleep.words(False, True)[2],
           termasleep.words(False, False)[2]]


@pytest.mark.parametrize("change", ["", "text", "mark", "link", "signal", "large", "not text"])
def test_goes_over_handoff_only_of_exactly_that_start(w, change):
    d = w.tmp / "pane"
    d.mkdir()
    path = termhandoff.path(d)
    path.write_text(f"{termhandoff.MARK} abc -->\n\nwhat was done\n")
    for why in REASONS:
        for kw in ({}, {"new": termaccount.NEW}):
            rec = {"first": termsess.first_mark(termhandoff.handoff_message(path, "what was done", why, **kw))}
            assert "what was done" in termsilent.handoff(d, rec), why
    if change == "text":
        path.write_text(path.read_text() + "and more")
    elif change == "mark":
        path.write_text("what was done")
    elif change == "link":
        path.rename(d / "other")
        path.symlink_to(d / "other")
    elif change == "signal":
        (d / "activity.json").write_text("{}")
    elif change == "large":
        w.mp.setattr(termsilent, "HANDOFF_BYTES", 10)
    elif change == "not text":
        path.write_bytes(b"\xff\xfe")
    assert bool(termsilent.handoff(d, rec)) is (change == "")
    assert termsilent.handoff(d, {}) == ""


def test_goes_over_knows_the_restores_reason():
    with open(termrestore.__file__, encoding="utf-8") as fh:
        assert f'"{termsilent.RESTARTED}")' in fh.read()


def write(name, text):
    return lambda w: (w.d() / name).write_text(text if isinstance(text, str) else json.dumps(text))


def state(**kw):
    return lambda w: (w.d() / "state.json").write_text(json.dumps({**termsess.read_state(w.d()), **kw}))


def stored(w):
    at = w.main / "projects" / "-elsewhere"
    at.mkdir()
    (at / f"{w.sid}.jsonl").write_text("")


def away(w):
    (w.main / "projects").rename(w.main / "projects-away")
    (w.main / "projects").write_text("")


HOLDS = {
    "signal": (write("activity.json", {"state": "busy", "event": "prompt", "at": 1, "turn": 1}), "turn running"),
    "broken signal": (write("activity.json", "{"), "no hook signal"),
    "start unknown": (state(started=None), "no hook signal"),
    "start ahead": (state(started=4e9), "no hook signal"),
    "start absurd": (state(started=10 ** 400), "no hook signal"),
    "start no number": (state(started=float("nan")), "no hook signal"),
    "host": (lambda w: w.mp.setattr(termsess, "host_alive", lambda st, d: None), "host"),
    "typed": (write("input.json", {"at": 1, "draft": False}), "typed"),
    "draft": (write("input.json", {"at": 1, "draft": True}), "typed"),
    "typed, unreadable": (write("input.json", "{"), "typed"),
    "transcript": (stored, "may have begun"),
    "transcripts away": (away, "may have begun"),
    "no conversation id": (lambda w: (termsess.term_dir() / "sessions.json").write_text("{}"), "may have begun"),
    "old question": (lambda w: w.label(asked_at=time.time() - 900), "waiting for Ve's answer"),
    "processes unknown": (lambda w: w.mp.setattr(termrestart, "_scan", lambda d: None), "process list unavailable"),
    "pause": (lambda w: w.mp.setattr(pause, "peek", lambda cfg: {"by": "Ve"}), "paused"),
    "stop all": (lambda w: w.mp.setattr(stopall, "stopped", lambda: True), "paused"),
    "auto restart off": (lambda w: w.cfg.update(pane_auto_restart=False), "auto restart off"),
    "wiring": (lambda w: w.mp.setattr(termrestart, "wired", lambda repo: "a worker's wiring"), "wiring"),
    "account not ready": (lambda w: (w.work / ".credentials.json").unlink(), "sign-in"),
    "account's notice": (lambda w: notice(w, None), cli_account.NOTICE),
}


def test_goes_over_only_when_all_is_certain(w):
    """Each condition alone holds the pane; with every one put right again, the same pane goes over."""
    w.sid = silent(w)
    host, n, cfg, real, at = w.host(), len(w.panes()), dict(w.cfg), w.mp, w.main / "projects"
    kept = {p: p.read_bytes() for p in (w.d() / "state.json", w.d() / "started.json", w.work / ".claude.json", w.work / ".credentials.json",
                                        termsess.term_dir() / "sessions.json")}
    for name, (spoil, word) in HOLDS.items():
        with pytest.MonkeyPatch.context() as w.mp:
            spoil(w)
            said = [later(w) for _ in range(2)]
        assert all(word in s for s in said) and w.host() == host and len(w.panes()) == n, (name, said)
        for p, was in kept.items():
            p.write_bytes(was)
        for f in ("activity.json", "input.json"):
            if (w.d() / f).exists():
                (w.d() / f).unlink()
        if (w.main / "projects-away").exists():
            at.unlink()
            (w.main / "projects-away").rename(at)
        shutil.rmtree(at / "-elsewhere", ignore_errors=True)
        w.cfg.clear()
        w.cfg.update(cfg)
    w.mp = real
    early = termsess.read_state(w.d())["started"] + termsilent.BEGAN_S - 1
    assert w.round(now=early).endswith("no hook signal yet") and w.host() == host
    assert later(w) == "restarted"
    gone(w, n, w.sid)


def test_goes_over_not_when_a_signal_comes_before_the_stop(w):
    silent(w)
    host, real = w.host(), termaccount.has_talk
    w.mp.setattr(termaccount, "has_talk", lambda *a: w.act(state="busy", event="prompt") or real(*a))
    assert later(w) == "turn running" and w.host() == host


def test_goes_over_only_for_an_account_move(w):
    """New rules, a context limit, a sleep: a pane without a signal waits, also with a second account there."""
    w.pane(w.a, 1)
    host = w.host()
    assert later(w) == "fresh"
    w.label(rules="0123456789abcdef")
    assert later(w) == "no hook signal yet"
    w.label(rules=termrestart.fingerprint(w.rec()["repo"], 1))
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(termrestart.termctxrestart, "threshold", lambda *a: 10)
        assert later(w) == "no hook signal yet"
    w.mp.setattr(termasleep, "slept", lambda *a: {"t0101-000000": ["x"]})
    assert later(w) == "no hook signal yet" and w.host() == host


# --- 3. Ve is told ------------------------------------------------------------------------------------------------------------
OWN = {"restart": {"mode": "resume", "message": "go on"}}


def told(after=termsilent.TOLD_S + 5):
    now = time.time() + after
    items = termidle.stuck(now)
    assert len(items) == len(termsilent.needs(None, now))           # the board's and Home's
    return items


@pytest.fixture
def here(w):
    w.mp.setattr(boardpeople, "is_here", lambda person: True)
    return w


def test_told_after_the_wait_until_the_first_signal(here):
    w = here
    w.pane(w.a, 1, **OWN)
    assert told(0) == [] and told(termsilent.TOLD_S - 30) == []
    (item,) = told()
    assert item["kind"] == "pane" and item["repo"] == os.path.realpath(w.a) and "pane 1 of alpha" in item["attention"]
    assert "opens the pane" in item["attention"] and "answers it" in item["attention"]
    assert [told(termsilent.TOLD_S + s)[0]["signals"] for s in (10, 100, 9000)] == [item["signals"]] * 3       # one item, one signal
    (home,) = termsilent.needs(None, time.time() + 400)
    assert home["kind"] == "pane" and home["link"] == f"#/terminal/{repoid.pane_id(w.a)}/1" and "answer it" in home["why"]
    w.act(state="busy", event="prompt")
    assert told() == []


def test_told_not_of_an_ended_or_restarted_pane(here):
    w = here
    w.pane(w.a, 1, **OWN)
    (first,) = told()
    w.stop(w.a)
    assert told() == []
    w.pane(w.a, 1, **OWN)
    assert told(10) == [] and told()[0]["signals"] != first["signals"]


def test_told_not_of_a_pane_without_a_message(here):
    here.pane(here.a, 1)
    assert told(9000) == []


def test_told_eureka_and_no_odd_record(here):
    w = here
    w.pane(w.a, 7, **OWN)
    assert len(told()) == 1
    rec, d = w.rec(pane=7), w.d(pane=7)
    for bad in ({"repo": "/x/a\nb"}, {"repo": 5}, {"key": None}, {"pane": True}, {"own_turn": "yes"}):
        (d / "started.json").write_text(json.dumps({**rec, **bad}))
        assert told() == [], bad
        (d / "started.json").write_text(json.dumps(rec))
    assert len(told()) == 1


def test_told_absurd_start_hides_no_other_pane(here):
    w = here
    w.pane(w.a, 1, **OWN)
    w.pane(w.b, 1, **OWN)
    state(started=10 ** 400)(w)
    assert ["pane 1 of beta" in i["attention"] for i in told()] == [True]


def test_told_on_the_board_and_home_once(w):
    w.pane(w.a, 1, **OWN)
    w.mp.setattr(termsilent, "TOLD_S", 0.0)
    for _ in range(2):
        text, items = orchestrator.board_items(config.load())
        assert [i["status"] for i in items if i.get("kind") == "pane"] == ["silent"] and text.count("has not begun") == 1
        assert [x["kind"] for x in boardfacts.needs_you() if ":silent:" in x["id"]] == ["pane"]


def test_told_with_one_account(tmp_path, monkeypatch):  # noqa: F811
    one = World(tmp_path, monkeypatch)
    monkeypatch.setattr(boardpeople, "is_here", lambda person: True)
    monkeypatch.setattr(termrestart, "wired", lambda repo: "")
    try:
        one.pane(one.a, 1, **OWN)
        assert len(told()) == 1 and not accounts.several()
        assert termrestart.check_pane(termsess.pane_path(repoid.pane_id(one.a), 1), config.load(), time.time() + LATER) == "fresh"
    finally:
        one.stop(one.a)
