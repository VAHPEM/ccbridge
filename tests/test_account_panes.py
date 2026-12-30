# -*- coding: utf-8 -*-
"""After `ccbridge account use` the repository's live panes go over to the new account by themselves (`termaccount`, `termrestart`'s round).
Real pane hosts, a made-up Claude Code (tests/test_accounts.py's world); every account, login and folder is invented. No model is called."""
import json
import os
import sys
import time

import pytest
from test_accounts import FAKE, VAR, World, tmp_path, wait  # noqa: F401 - tmp_path: the short one

from ccbridge import (accounts, billing, config, orch_ident, pause, repoid, stopall, termaccount, termctx, termhandoff, termlimit, termrestart,
                      termsess)

FORK = """
if "--fork-session" in sys.argv:
    how = open({how!r}).read().split()
    said = sys.argv[-1]
    if how[0] == "limit" and os.environ.get("{var}") == {main!r}:
        print("You've hit your usage limit")
        sys.exit(1)
    if how[0] == "slow":
        time.sleep(60)
    if how[0] != "fail":
        path = said.split("Write tool to ")[1].split(" (create")[0]
        first = said.split("must be exactly: ")[1].split(chr(10))[0]
        open(path, "w").write(first + chr(10) + "the handoff text")
    sys.exit()
"""


class Panes(World):
    """`alpha` and `beta` on main, both accounts ready, panes that are idle."""

    def __init__(self, tmp, mp):
        super().__init__(tmp, mp)
        self.how = tmp / "how"
        self.how.write_text("ok")
        text = FAKE.format(python=sys.executable, var=VAR, seen=str(self.seen))
        cut = 'if "-p" in sys.argv:'
        (tmp / "claude").write_text(text.replace(cut, FORK.format(how=str(self.how), var=VAR, main=str(self.main)) + cut))
        self.work = self.add()
        self.ready(self.main)
        self.ready(self.work)
        self.use("main", self.a)
        self.use("main", self.b)
        self.cfg = dict(config.load(), pane_auto_restart=True)
        self.tokens = 1000
        mp.setattr(termctx, "usage", lambda repo, pane: {"context_tokens": self.tokens})
        mp.setattr(termrestart, "wired", lambda repo: "")

    def ready(self, at):
        (at / ".credentials.json").write_text("{}")
        p = at / ".claude.json"
        doc = json.loads(p.read_text()) if p.exists() else {}
        p.write_text(json.dumps({**doc, "hasCompletedOnboarding": True, "hasCompletedClaudeInChromeOnboarding": True, "oauthAccount": {"emailAddress": "person@example.invalid"},
                                 "projects": {os.path.realpath(r): {"hasTrustDialogAccepted": True} for r in (self.a, self.b)}}))

    def d(self, repo=None, pane=1):
        return termsess.pane_path(repoid.pane_id(repo or self.a), pane)

    def act(self, repo=None, pane=1, **kw):
        (self.d(repo, pane) / "activity.json").write_text(json.dumps({"state": "idle", "event": "stop", "at": time.time() - 900,
                                                                      "turn": time.time() - 1000, **kw}))

    def open(self, repo=None, pane=1, said=True):
        """A running idle pane -> its conversation's id."""
        got, _ = self.pane(repo or self.a, pane)
        self.act(repo, pane)
        return self.talk(got["argv"]) if said else got["argv"][got["argv"].index("--session-id") + 1]

    def host(self, repo=None, pane=1):
        return termsess.read_state(self.d(repo, pane)).get("host_pid")

    def rec(self, repo=None, pane=1):
        return json.loads((self.d(repo, pane) / "started.json").read_text())

    def label(self, repo=None, pane=1, **kw):
        (self.d(repo, pane) / "started.json").write_text(json.dumps({**self.rec(repo, pane), **kw}))

    def round(self, repo=None, pane=1, now=None):
        return termrestart.check_pane(self.d(repo, pane), self.cfg, now)

    def panes(self):
        return [s for s in self.starts() if "--fork-session" not in s["argv"]]

    def forks(self):
        return [s for s in self.starts() if "--fork-session" in s["argv"]]

    def over(self, repo=None, pane=1):
        """Rounds until the pane is restarted -> what the new session got."""
        self.said, n = [], len(self.panes())
        wait(lambda: self.said.append(self.round(repo, pane)) or self.said[-1] == "restarted" or time.sleep(0.1))
        wait(lambda: len(self.panes()) > n)
        return self.panes()[-1]

    def log(self):
        p = termsess.term_dir() / "restarts.jsonl"
        return [json.loads(ln) for ln in p.read_text().splitlines()] if p.exists() else []

    def limited(self, repo=None, pane=1):
        self.act(repo, pane, failed=time.time() - 800, failed_error="rate_limit", event="stopfail")


@pytest.fixture
def w(tmp_path, monkeypatch):  # noqa: F811
    orch_ident.forget()
    world = Panes(tmp_path, monkeypatch)
    termrestart._last.clear()
    yield world
    for repo in (world.a, world.b):
        for pane in (1, 7):
            termsess.stop(repoid.pane_id(repo), pane)
    orch_ident.forget()


def new_talk(got, sid, at):
    argv = got["argv"]
    assert "--resume" not in argv and sid not in argv and "--session-id" in argv and got["env"].get(VAR) == str(at), argv


# --- due -----------------------------------------------------------------------------------------------------------------
def test_due_pane_goes_over(w):
    sid = w.open()
    assert w.round() == "fresh"
    w.use("work", w.a)
    new_talk(w.over(), sid, w.work)
    assert w.rec()["account"] == "work" and w.rec()["account_id"] == accounts.ident("work")
    w.act()
    assert [w.round() for _ in range(3)] == ["fresh"] * 3


def test_due_before_the_old_accounts_usage(w):
    sid = w.open()
    w.limited()
    assert w.round() == termlimit.WAITS
    w.use("work", w.a)
    new_talk(w.over(), sid, w.work)
    assert termlimit.WAITS not in " ".join(w.said)


def test_due_not_in_another_repository(w):
    w.open()
    w.open(w.b)
    host = w.host(w.b)
    w.use("work", w.a)
    w.over()
    termrestart.check_all(w.cfg)
    assert w.round(w.b) == "fresh" and w.host(w.b) == host and w.rec(w.b)["account"] == "main"
    w.limited(w.b)
    assert w.round(w.b) == termlimit.WAITS


# --- the guards ----------------------------------------------------------------------------------------------------------
def typed(w, **kw):
    (w.d() / "input.json").write_text(json.dumps({"draft": False, "at": time.time() - 900, **kw}))


GUARDS = {
    "turn": (lambda w: w.act(state="busy", event="prompt"), "turn running"),
    "permission": (lambda w: w.act(state="waiting"), "waiting for Ve's answer"),
    "question": (lambda w: w.act(ask="asked", ask_at=time.time() - 900), "waiting for Ve's answer"),
    "hooks": (lambda w: (w.d() / "activity.json").unlink(), "no hook signal"),
    "draft": (lambda w: typed(w, draft=True), "unsent input"),
    "quiet": (lambda w: typed(w, at=time.time() - 5), "typed recently"),
    "background": (lambda w: w.mp.setattr(termrestart, "_scan", lambda d: {"jobs": [], "shells": [1], "watch": []}), "background command"),
    "job": (lambda w: w.mp.setattr(termrestart, "_scan", lambda d: {"jobs": [1], "shells": [], "watch": []}), "job running"),
    "pause": (lambda w: w.mp.setattr(pause, "peek", lambda cfg: {"by": "Ve"}), "paused"),
    "stopall": (lambda w: w.mp.setattr(stopall, "stopped", lambda: True), "paused"),
    "off": (lambda w: w.cfg.update(pane_auto_restart=False), "auto restart off"),
    "wired": (lambda w: w.mp.setattr(termrestart, "wired", lambda repo: "a worker's wiring"), "wiring"),
}
CUT = [g for g in GUARDS if g not in ("turn", "permission", "question", "hooks")]       # what can hold after a turn the limit cut


@pytest.mark.parametrize("limit", [False, True])
def test_guard(w, limit):
    """Each guard alone holds the pane, twice; at the old account's limit as well. One pane for all: none may restart it."""
    w.open()
    w.use("work", w.a)
    host, cfg = w.host(), dict(w.cfg)
    real = [(m, n, getattr(m, n)) for m, n in ((termrestart, "_scan"), (termrestart, "wired"), (pause, "peek"), (stopall, "stopped"))]
    for guard in CUT if limit else GUARDS:
        w.limited() if limit else w.act()
        make, word = GUARDS[guard]
        make(w)
        got = [w.round() for _ in range(2)]
        assert all(g.startswith("changes account to work after its turn: ") and word in g for g in got), (guard, got)
        assert w.host() == host and w.rec()["account"] == "main" and not w.forks() and not w.log(), guard
        for mod, name, was in real:
            w.mp.setattr(mod, name, was)
        w.cfg = dict(cfg)
        (w.d() / "input.json").unlink(missing_ok=True)
    w.act()
    assert "handoff being written" in w.round()                     # and without a guard it begins


def test_guard_closed_pane(w):
    w.open()
    w.use("work", w.a)
    w.stop(w.a)
    n = len(w.starts())
    assert w.round() == "not running" and len(w.starts()) == n


def test_guard_turn_ends(w):
    sid = w.open()
    w.use("work", w.a)
    w.act(state="busy", event="prompt")
    assert "turn running" in w.round()
    w.act()
    new_talk(w.over(), sid, w.work)


def test_guard_prompt_during_the_handoff(w):
    w.open()
    w.how.write_text("slow")
    w.use("work", w.a)
    assert "handoff being written" in w.round()
    fork = termhandoff._procs[str(w.d())]
    w.act(state="busy", event="prompt")
    assert "turn running" in w.round() and not (w.d() / "restart.json").exists() and w.rec()["account"] == "main"
    wait(lambda: fork.poll() is not None)


# --- the conversation ------------------------------------------------------------------------------------------------------
def one_fork(w, at, sid):
    argv = w.forks()[-1]["argv"]
    assert w.forks()[-1]["env"].get(VAR) == str(at) and argv[argv.index("--resume") + 1] == sid and "--no-session-persistence" in argv


@pytest.mark.parametrize("tokens", [1000, 400000])
def test_handoff_on_the_old_account(w, tokens):
    sid = w.open()
    w.tokens = tokens
    w.use("work", w.a)
    got = w.over()
    new_talk(got, sid, w.work)
    assert len(w.forks()) == 1 and "the handoff text" in got["argv"][-1] and "another Claude account" in got["argv"][-1]
    assert "was long" not in got["argv"][-1]
    one_fork(w, w.main, sid)


def test_handoff_on_the_new_account_at_the_limit(w):
    sid = w.open()
    w.limited()
    w.use("work", w.a)
    got = w.over()
    new_talk(got, sid, w.work)
    assert len(w.forks()) == 1 and "the handoff text" in got["argv"][-1]
    one_fork(w, w.work, sid)


def test_handoff_again_when_the_limit_cut_the_fork(w):
    sid = w.open()
    w.how.write_text("limit")
    w.use("work", w.a)
    got = w.over()
    new_talk(got, sid, w.work)
    assert [f["env"].get(VAR) for f in w.forks()] == [str(w.main), str(w.work)] and "the handoff text" in got["argv"][-1]


@pytest.mark.parametrize("why, tokens", [("failed", 1000), ("timeout", 400000), ("nothing said", 1000), ("no program", 400000)])
def test_no_handoff_is_a_new_conversation(w, why, tokens):
    sid = w.open(said=why != "nothing said")
    w.tokens = tokens
    w.how.write_text({"failed": "fail", "timeout": "slow"}.get(why, "ok"))
    if why == "timeout":
        w.mp.setattr(termhandoff, "TIMEOUT", 0.5)
    if why == "no program":
        w.mp.setattr(termhandoff, "start", lambda *a: (_ for _ in ()).throw(OSError("none")))
    w.use("work", w.a)
    got = w.over()
    new_talk(got, sid, w.work)
    assert "tick --wait 0" in got["argv"][-1] and "another Claude account" in got["argv"][-1] and "handoff text" not in got["argv"][-1]
    assert w.log()[-1]["mode"] == "new" and "no handoff" in w.log()[-1]["reason"] and len(w.forks()) <= 1


def test_new_rules_as_well_give_one_new_conversation(w):
    sid = w.open()
    w.label(rules="0123456789abcdef")
    w.use("work", w.a)
    new_talk(w.over(), sid, w.work)
    e = w.log()
    assert len(e) == 1 and e[0]["trigger"] == "account" and e[0]["reason"].startswith("account changed: work; rules updated")


# --- Eureka ------------------------------------------------------------------------------------------------------------------
def test_eureka_goes_over(w):
    sid = w.open(pane=7)
    w.use("work", w.a)
    new_talk(w.over(pane=7), sid, w.work)
    assert w.rec(pane=7)["account"] == "work"


def api(w):
    p = w.d(pane=7) / "state.json"
    p.write_text(json.dumps({**json.loads(p.read_text()), "billing": billing.API}))


def test_eureka_on_the_api_waits_for_its_next_start(w):
    sid = w.open(pane=7)
    api(w)
    host = w.host(pane=7)
    w.use("work", w.a)
    assert [w.round(pane=7) for _ in range(2)] == ["fresh"] * 2 and w.host(pane=7) == host and not w.forks()
    assert termrestart.marker(repoid.pane_id(w.a), 7)["stale"] is False
    w.label(pane=7, rules="0123456789abcdef")                       # its ordinary restart for new rules
    new_talk(w.over(pane=7), sid, w.work)


def test_eureka_on_the_api_is_not_killed_either(w):
    w.open(pane=7)
    api(w)
    (w.work / ".credentials.json").unlink()
    w.label(pane=7, rules="0123456789abcdef")
    w.use("work", w.a)
    host = w.host(pane=7)
    assert "sign-in" in w.round(pane=7) and w.host(pane=7) == host


# --- no loop -------------------------------------------------------------------------------------------------------------------
def no_login(w):
    (w.work / ".credentials.json").unlink()


def no_setup(w):
    (w.work / ".claude.json").write_text("{}")


def no_trust(w):
    doc = json.loads((w.work / ".claude.json").read_text())
    (w.work / ".claude.json").write_text(json.dumps(dict(doc, projects={})))


def bad_link(w):
    (w.work / "settings.json").unlink()
    (w.work / "settings.json").write_text("{}")


def open_folder(w):
    w.work.chmod(0o755)


def bad_state(w):
    (w.home / "accounts.json").write_text("{")


def no_name(w):
    p = w.home / "accounts.json"
    doc = json.loads(p.read_text())
    doc["repos"][accounts.key(w.a)] = "gone"
    p.write_text(json.dumps(doc))


BAD = [(no_login, "sign-in"), (no_setup, "setup"), (no_trust, "trust"), (bad_link, "no longer a link"), (open_folder, "0700"),
       (bad_state, "accounts.json"), (no_name, "gone")]


def held(w, bad, word, n):
    """Three rounds with the new account broken by `bad`: nothing is killed, the reason is shown, and logged once, as the `n`th; then repaired."""
    keep = {p: p.read_bytes() for p in (w.home / "accounts.json", w.work / ".credentials.json", w.work / ".claude.json")}
    host = w.host()
    bad(w)
    for _ in range(3):
        termrestart.check_all(w.cfg)
    got, log = termrestart.marker(repoid.pane_id(w.a), 1), w.log()
    assert got["waiting"].startswith("stays on its account: ") and word in got["waiting"] and got["stale"] and got["last"] is None, (word, got)
    assert w.host() == host and w.rec()["account"] == "main" and not w.forks(), word
    assert len(log) == n and log[-1]["kept"] is True and word in log[-1]["reason"] and "example.invalid" not in json.dumps(log), (word, log)
    (w.work / "settings.json").unlink()
    (w.work / "settings.json").symlink_to(w.main / "settings.json")
    w.work.chmod(0o700)
    for p, data in keep.items():
        p.write_bytes(data)


@pytest.mark.parametrize("stale", [False, True])
def test_no_loop_when_the_new_account_cannot_start(w, stale):
    """Held, also when its rules are new; once repaired, the pane goes over."""
    w.open()
    w.use("work", w.a)
    if stale:
        w.label(rules="0123456789abcdef")
    for n, (bad, word) in enumerate(BAD, 1):
        held(w, bad, word, n)
    w.over()
    assert w.rec()["account"] == "work" and [e.get("kept") for e in w.log()] == [True] * len(BAD) + [None]


def test_no_loop_two_accounts_at_their_limit(w):
    w.open()
    w.limited()
    w.use("work", w.a)
    w.over()
    w.limited()
    host = w.host()
    assert [w.round() for _ in range(4)] == [termlimit.WAITS] * 4 and w.host() == host and len(w.log()) == 1


def test_no_loop_forged_label(w):
    """Each costs one new conversation on the same account, and the fork never runs on the account the label names."""
    sid = w.open()
    w.open(w.b)
    other, work = w.host(w.b), accounts.ident("work")
    for n, label in enumerate(({"account": "work", "account_id": work}, {"account": "work"}, {"account": ["x"]}, {"account": "gone", "account_id": "f" * 16}), 1):
        w.label(**label)
        got = w.over()
        new_talk(got, sid, w.main)
        w.act()
        sid = w.talk(got["argv"])
        assert [w.round() for _ in range(2)] == ["fresh"] * 2 and len(w.log()) == n and w.rec()["account"] == "main", label
    assert all(f["env"].get(VAR) == str(w.main) for f in w.forks()) and w.host(w.b) == other
    assert accounts.for_repo(w.a) == accounts.for_repo(w.b) == "main"


def test_no_loop_forged_repository(w):
    """A pane that names another repository is not taken over to that one's account."""
    w.open()
    w.use("work", w.b)
    (w.d() / "started.json").write_text(json.dumps(dict(w.rec(), repo=os.path.realpath(w.b))))
    host = w.host()
    assert "account" not in w.round() and w.host() == host


# --- what is said ----------------------------------------------------------------------------------------------------------------
def separators(w):
    """What each start is given to show before the new session's output."""
    real, got = termsess.start, []

    def start(*a, prelude=None, **kw):
        got.append(prelude or b"")
        return real(*a, prelude=prelude, **kw)
    w.mp.setattr(termsess, "start", start)
    return got


def test_said_in_log_separator_and_state(w):
    w.open()
    shown = separators(w)
    key = repoid.pane_id(w.a)
    assert termrestart.marker(key, 1)["stale"] is False
    w.use("work", w.a)
    got = termrestart.marker(key, 1)                                 # before the first round
    assert got["stale"] and got["auto"] and got["waiting"] == "changes account to work after its turn"
    w.act(state="busy", event="prompt")
    termrestart.check_all(w.cfg)
    assert termrestart.marker(key, 1)["waiting"] == "changes account to work after its turn: turn running"
    w.act()
    w.over()
    e = termrestart.last_restart(os.path.realpath(w.a), 1)
    assert e["reason"] == "account changed: work" and e["trigger"] == "account" and e["mode"] == "summary"
    assert len(shown) == 1 and b"account changed: work; pane restarted (new conversation with a handoff summary)" in shown[0]
    got = termrestart.marker(key, 1)
    assert got["stale"] is False and got["last"]["reason"] == "account changed: work"
    assert "example.invalid" not in json.dumps([w.log(), got]) and b"example.invalid" not in shown[0]


@pytest.mark.parametrize("wrong", [{"key": None}, {"key": 5}])
def test_said_of_a_record_the_pane_damaged(w, wrong):
    """No error on the page, and nothing said: whose choice counts is not known."""
    w.open()
    w.use("work", w.a)
    w.label(**wrong)
    assert termrestart.marker(repoid.pane_id(w.a), 1)["stale"] is False


def test_said_without_a_handoff(w):
    w.open(said=False)
    shown = separators(w)
    w.use("work", w.a)
    w.over()
    assert b"account changed: work; no handoff (nothing to hand over); pane restarted (new conversation) ---" in shown[0]


def test_said_on_the_page():
    from test_web_terminal import run_node
    out = run_node("""
      const p = (rules) => ({state: "running", exit_code: null, started: {model: null, effort: null}, rules});
      const now = Date.now() / 1000;
      const t = await H.boot({shell: true, hash: "#/terminal/mast", panes: {mast: [p(),
        p({stale: true, auto: true, waiting: "changes account to work after its turn: turn running", last: null}),
        p({stale: true, auto: true, waiting: "stays on its account: no sign-in", last: null}),
        p({stale: false, auto: true, waiting: null, last: {at: now - 5, mode: "new", reason: "account changed: work; no handoff (done)"}})]}});
      await t.openAll();
      return [1, 2, 3].map((i) => { const e = t.cards()[i].byClass("tctx")[1]; return [e.textContent, e.getAttribute("title")]; });
    """)
    assert [x[0] for x in out] == ["changes account when idle", "account not changed", "restarted: account changed"]
    assert "changes account to work after its turn: turn running" in out[0][1] and "stays on its account: no sign-in" in out[1][1]
    assert out[2][1] == "account changed: work; no handoff (done) (new conversation)"


def test_one_account_looks_at_nothing(w, monkeypatch):
    """Without a second account: no reason of this kind, no file."""
    w.open()
    monkeypatch.setattr(accounts, "state", lambda: None)
    monkeypatch.setattr(accounts, "for_repo", lambda repo: pytest.fail("asked"))
    w.label(account="work", account_id="f" * 16)
    assert w.round() == "fresh" and termaccount.look(w.d(), w.rec()) == ("", "")
    assert not (termsess.term_dir() / termaccount.WAITS).exists()
