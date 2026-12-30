# -*- coding: utf-8 -*-
"""The usage limit belongs to one Claude account (`accountlimit`): panes and the probe, what a waiting job holds back, the jobs `account use` frees, the
items in "Needs you", and what a pane may forge. Invented accounts and folders (tests/test_account_panes.py's world), a made-up Claude Code and
tests/fake_beacon; the only jobs stopped are these fakes."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_account_panes import Panes
from test_accounts import VAR, tmp_path, wait  # noqa: F401 - tmp_path: the short one

from ccbridge import (accounts, api_rest, boardfacts, cli, cli_account, config, jobs, merge_gate, merge_rule, next_step, orch_auto, orch_board,
                      orch_ident, orch_nextplan, orch_tasks, orchestrator, pause, repoid, small_path, stopall, tasks, termaccount, termhandoff,
                      termlimit, termrestart, termsess)

FAKES = Path(__file__).resolve().parent / "fake_beacon"


class Limits(Panes):
    """Also beacon jobs, which run until they are stopped."""

    def __init__(self, tmp, mp):
        super().__init__(tmp, mp)
        for k, v in {"CCBRIDGE_BEACON_HOME": FAKES, "CCBRIDGE_BEACON_PYTHON": sys.executable, "CCBRIDGE_BEACON_RUNS": tmp / "runs",
                     "CCBRIDGE_NO_WINDOW": 1, "CCBRIDGE_NO_NOTIFY": 1, "FAKE_BEACON_LOG": tmp / "beacon.jsonl",
                     "FAKE_BEACON_WAIT_FILE": tmp / "never"}.items():
            mp.setenv(k, str(v))
        self.cfg = dict(config.load(), pane_auto_restart=True)
        mp.setattr(orch_tasks, "refuse_inside_worker", lambda: None)
        for repo in (self.a, self.b):
            subprocess.run(["git", "-C", repo, "-c", "user.name=Tester", "-c", "user.email=tester@example.invalid", "commit", "-q",
                            "--allow-empty", "-m", "init"], check=True)
        self.shown = []

    def task(self, repo, title="Some work", **kw):
        t, _ = orch_tasks.create_task(self.cfg, repo, title, "# Work\n", "# Work\n- [ ] P1 write it\n", worktree_mode="yes", window=False, **kw)
        wait(lambda: tasks.resolve(t.id).last_job.status() == "running")          # "starting" is not certain: it counts as working
        return tasks.resolve(t.id)

    def event(self, t, **ev):
        run = Path(t.data["beacon_run"])
        run.mkdir(parents=True, exist_ok=True)
        with open(run / "watch.jsonl", "a") as fh:
            fh.write(json.dumps({"ts": time.time(), **ev}) + "\n")

    def at_limit(self, t, left=3600.0, **ev):
        self.until = time.time() + left
        self.event(t, event="wait", kind="rate_limit", **{"until": self.until, **ev})
        return t

    def switch(self, name, repo, capsys, confirm=None):
        """`account use`, its confirmation kept in `shown` -> what it printed."""
        capsys.readouterr()
        self.mp.setattr(cli_account, "only_ve", lambda: None)
        self.mp.setattr(cli_account, "confirm", confirm or (lambda word, what: self.shown.append(what)))
        assert cli.main(["account", "use", name, "--repo", repo]) == 0
        return capsys.readouterr().out

    def items(self, now=None, who=None):
        got = boardfacts.Facts(str(self.tmp / "runs"), now or time.time()).needs_you(who)
        return [n for n in got if n["kind"].startswith("account_")]

    def step(self, now=None):
        """A round's look at usage; a probe it started has then ended."""
        termlimit.step(self.cfg, now)
        for p in list(termhandoff._procs.values()):
            p.wait(30)

    def probes(self):
        return [s for s in self.starts() if "Say ok." in s["argv"]]

    def file(self, **doc):
        (termsess.term_dir() / termlimit.STATE).write_text(json.dumps(doc))

    def back(self, repo):
        d = self.d(repo)
        return termlimit.is_back(termlimit.read(), d, termlimit.failed_at(d))


def world(tmp, mp):
    orch_ident.forget()
    got = Limits(tmp, mp)
    termrestart._last.clear()
    yield got
    for j in jobs.all_jobs():
        if j.status() in jobs.ACTIVE:
            jobs.stop(j, 2, 2)
    for key in list(termhandoff._procs):
        termhandoff.cancel(key)
    for repo in (got.a, got.b):
        for pane in (1, 2, 7):
            termsess.stop(repoid.pane_id(repo), pane)
    orch_ident.forget()


@pytest.fixture
def w(tmp_path, monkeypatch):  # noqa: F811
    yield from world(tmp_path, monkeypatch)


@pytest.fixture
def two(w):
    """`alpha` on work, `beta` on main."""
    w.use("work", w.a)
    return w


@pytest.fixture
def one(tmp_path, monkeypatch):  # noqa: F811
    """No `account add` was ever run."""
    monkeypatch.setattr(Limits, "add", lambda self, name="work": self.main)
    monkeypatch.setattr(Limits, "use", lambda self, name, repo: None)
    yield from world(tmp_path, monkeypatch)


def ended(j):
    return jobs.Job(j.dir).status() not in jobs.ACTIVE


def row(name, tid="t-x", **more):
    """A row of `usage_waits`: a job at the limit of the account `name`."""
    return {"id": tid, "usage": {"until": time.time() + 3600, "reset": "", "when": "12:00"}, "billing": None,
            **({"account": name, "account_id": accounts.ident(name)} if name else {}), **more}


# --- P1: panes and the probe ------------------------------------------------------------------------------------------------
def test_pane_failure_holds_only_its_account(two):
    """A good turn of work's pane proves nothing for main's, main's own does; a later failure on work does not take that proof away."""
    w = two
    w.open(w.a), w.open(w.b), w.open(w.b, 2)
    w.limited(w.b)
    w.act(w.a, turn=time.time() - 60)
    w.act(w.b, 2, turn=time.time() - 5000)
    w.cfg["pane_usage_probe"] = False
    w.step()
    assert not w.back(w.b), "a turn on another account was taken for a proof"
    w.act(w.b, 2, turn=time.time() - 60)
    w.step()
    assert w.back(w.b)
    w.act(w.a, failed=time.time() - 10, failed_error="rate_limit", event="stopfail")
    w.step()
    assert w.back(w.b) and not w.back(w.a), "a failure on another account held this pane"


def test_probe_one_at_a_time_on_its_own_account(two):
    """Both accounts stand at their limit: at most one probe a round, each on the account it asks about, none again within `EVERY`."""
    w = two
    w.open(w.a), w.open(w.b)
    w.limited(w.a), w.limited(w.b)
    fake = w.tmp / "claude"
    fake.write_text(fake.read_text().replace('"is_error": False, "result": "ok"', '"is_error": True, "result": "hit your usage limit"'))
    now, seen = time.time(), []
    for n in range(5):
        w.step(now + n)
        seen.append(len(w.probes()))
    assert seen[0] == 1 and seen[-1] == 2 and all(b - a <= 1 for a, b in zip(seen, seen[1:])), seen
    assert {s["env"].get(VAR) for s in w.probes()} == {str(w.main), str(w.work)}
    w.step(now + termlimit.EVERY + 10)
    assert len(w.probes()) == 3


def test_probe_answer_counts_for_its_account(two):
    w = two
    w.open(w.a), w.open(w.b)
    w.limited(w.a)
    w.step()
    w.step(time.time() + 1)
    probe, = w.probes()
    w.limited(w.b)                                              # older than the probe's answer
    assert probe["env"].get(VAR) == str(w.work) and w.back(w.a) and not w.back(w.b)


def test_probe_never_for_an_unused_account(w):
    """No repository uses `work`, and a pane says it runs there: only main is asked about."""
    w.open(w.a), w.open(w.b)
    w.label(w.a, account="work", account_id=accounts.ident("work"))
    w.limited(w.a), w.limited(w.b)
    now = time.time()
    for n in (0, 1, 400, 401):
        w.step(now + n)
    assert w.probes() and {s["env"].get(VAR) for s in w.probes()} == {str(w.main)}


def test_old_state_is_mains(two):
    """The file as it was written before there were accounts."""
    w = two
    w.open(w.a), w.open(w.b)
    w.limited(w.a), w.limited(w.b)
    w.file(back=time.time() - 100, probed=time.time() - 100, panes={})
    assert w.back(w.b) and not w.back(w.a)


# --- P2: what a job at the limit holds back -----------------------------------------------------------------------------------
def test_wall_other_account_starts(two):
    w = two
    a, b = (SimpleNamespace(data={"repo": r}) for r in (w.a, w.b))
    walls = api_rest.Walls(w.cfg, [row("work")])
    assert walls.of(a) and walls.of(b) is None
    walls = api_rest.Walls(w.cfg, [row(None)])                  # a job from before the accounts: main's
    assert walls.of(b) and walls.of(a) is None
    w.use("main", w.a)                                          # the account it has now
    assert walls.of(a)


def test_wall_removed_account_of_the_same_name(two):
    """The job's `work` was removed and a new one took its name: another account."""
    walls = api_rest.Walls(two.cfg, [dict(row("work"), account_id="0" * len(accounts.ident("work")))])
    assert walls.of(SimpleNamespace(data={"repo": two.a})) is None


def test_wall_in_the_queue_of_tick(two):
    """A real round: the queued task of the other account starts, the one of the same account waits."""
    w = two
    w.at_limit(w.task(w.a))
    same, other = (tasks.new_task(f"Queued {n}", repo=r, workdir=r, mode="beacon", status="queued", queued_ts=time.time())
                   for n, r in (("one", w.a), ("two", w.b)))
    for t in (same, other):
        t.update(status="queued")
    began = []
    w.mp.setattr(orch_board, "start_task", lambda t, cfg, window=True: began.append(t.id) or (None, ["started"]))
    orch_board._tick_items(dict(w.cfg, max_parallel=4), False, factory=False)
    assert other.id in began and same.id not in began


def held_nextplan(w, repo):
    w.mp.setattr(orch_nextplan, "choose", lambda *a, **kw: (["a plan"], []))
    return orch_nextplan.first(w.cfg, "me", repo, []) is None


def held_merge_rule(w, repo):
    t = tasks.new_task("Merges", repo=repo)
    return any(s.startswith("nothing starts by rule now") for s in merge_rule._switch(dict(w.cfg, next_step="all"), t, {}))


def held_merge_gate(w, repo):
    t, said = tasks.new_task("Merges", repo=repo), []
    w.mp.setattr(merge_gate, "still_ruled", lambda name, e: True)
    w.mp.setattr(config, "load", lambda: dict(w.cfg, next_step="all"))
    w.mp.setattr(merge_gate, "_leave", lambda run, e, detail, why: said.append(why))
    merge_gate.last_call(SimpleNamespace(name="q", branch="main", repo=str(t.data["repo"])), [{"task": t.id}])
    return bool(said)


def held_next_step(w, repo):
    t, asked = tasks.new_task("Steps", repo=repo, mode="beacon"), []
    t.update(status="review")
    w.mp.setattr(type(t), "status", lambda self: "review")
    w.mp.setattr(next_step, "next_of", lambda cfg, t, ts: asked.append(t.id))
    w.mp.setattr(next_step, "mode", lambda cfg: "on")
    next_step._SEEN.clear()
    next_step.run(w.cfg, False)
    return t.id not in asked


def held_orch_auto(w, repo):
    t, asked = tasks.new_task("Rounds", repo=repo, mode="beacon"), []
    w.mp.setattr(orch_auto, "_continue", lambda cfg, t, window: asked.append(t.id))
    w.mp.setattr(orch_auto.orch_trigger, "repo_on", lambda cfg, t: True)
    orch_auto.auto_round(dict(w.cfg, auto_round={"x": True}), False)
    return t.id not in asked


def held_small_path(w, repo):
    t, asked = tasks.new_task("Small", repo=repo), []
    w.mp.setattr(small_path, "_ended", lambda x: SimpleNamespace(id="j-x") if x.id == t.id else None)
    w.mp.setattr(small_path, "_held", lambda cfg: "")
    w.mp.setattr(small_path, "_open", lambda s: False)
    w.mp.setattr(small_path, "_ledger", lambda cfg, t: asked.append(t.id))
    small_path.fallback(w.cfg, False)
    return t.id not in asked


@pytest.mark.parametrize("held", [held_nextplan, held_merge_rule, held_merge_gate, held_next_step, held_orch_auto, held_small_path],
                         ids=lambda f: f.__name__[5:])
def test_caller_holds_only_the_same_account(two, held):
    two.mp.setattr(orch_board, "usage_waits", lambda cfg, every=None: [row("work")])
    assert held(two, two.a), "a start on the account at its limit was let through"
    assert not held(two, two.b), "a start on the other account was held"


def test_caller_warnings_name_the_account(two):
    """The board's header and doctor's row are both `usage_warning`."""
    t = two.at_limit(two.task(two.a))
    got, = orch_board.usage_waits(two.cfg)
    said = orch_board.usage_warning([got, row("main", "t-y")])
    assert f"1 job(s) waiting for the usage limit of the Claude account work ({t.id};" in said and "account main (t-y;" in said
    assert got["id"] == t.id and got["account_id"] == accounts.ident("work")


# --- P3: the switch frees what only waits -------------------------------------------------------------------------------------
def test_frees_waiting_job(w, capsys):
    t = w.at_limit(w.task(w.a))
    old = t.last_job
    out = w.switch("work", w.a, capsys)
    t = tasks.resolve(t.id)
    assert ended(old) and t.last_job.id != old.id and t.status() == "running", out
    meta = t.last_job.meta
    assert (meta["account"], meta["account_id"]) == ("work", accounts.ident("work")) and not meta.get("fork")
    assert f"job {old.id} only waited at the usage limit of the Claude account main" in t.read("decisions.md")
    assert f"job {old.id} ({t.id}) was stopped; its task goes on with work" in out
    assert old.id in w.shown[-1] and "are stopped and their tasks go on with work" in w.shown[-1]


def test_frees_nothing_before_the_word(w):
    """The list is shown before the typed word; without it nothing happens."""
    t = w.at_limit(w.task(w.a))

    def no(word, what):
        w.shown.append(what)
        raise cli_account.OrchestratorError("refused: not confirmed")
    w.mp.setattr(cli_account, "only_ve", lambda: None)
    w.mp.setattr(cli_account, "confirm", no)
    assert cli.main(["account", "use", "work", "--repo", w.a]) != 0
    assert t.last_job.id in w.shown[-1] and not ended(t.last_job) and accounts.for_repo(w.a) == "main"


def test_frees_only_the_jobs_that_were_listed(w, capsys):
    """Another one comes to its limit while Ve types: it was not in the list, and the same command again frees it."""
    t, new = w.at_limit(w.task(w.a)), w.task(w.a, "Later")
    old = t.last_job
    out = w.switch("work", w.a, capsys, lambda word, what: w.at_limit(new))
    assert ended(old) and not ended(new.last_job) and f"job {new.last_job.id} ({new.id}) came to its limit meanwhile" in out
    old = new.last_job
    assert f"job {old.id} ({new.id}) was stopped" in w.switch("work", w.a, capsys) and ended(old)


@pytest.mark.parametrize("case", ["working", "past", "before", "broken", "goes_on", "api", "other_repo", "new_account", "unknown_account"])
def test_untouched(w, capsys, case):
    """A second job that waits is freed by the same command: it did look."""
    if case == "new_account":
        w.use("work", w.a)
    t = w.task(w.b if case == "other_repo" else w.a)
    if case == "new_account":
        w.use("main", w.a)
    freed = w.at_limit(w.task(w.a, "Waits"))
    if case == "past":
        w.at_limit(t, -5)
    elif case == "before":                                      # written for a job before this one
        w.at_limit(t, ts=time.time() - 86400)
    elif case == "broken":
        w.event(t, event="wait", kind="rate_limit", until="soon")
    elif case != "working":
        w.at_limit(t)
    if case == "goes_on":
        w.event(t, event="session")
    if case == "api":
        t.last_job.update(billing="api")
    if case == "unknown_account":
        t.last_job.update(account="gone", account_id="0" * 8)
    job, freed = t.last_job, freed.last_job
    out = w.switch("work", w.a, capsys)
    assert ended(freed), out
    assert not ended(job) and tasks.resolve(t.id).last_job.id == job.id and job.id not in out + w.shown[-1], out


def test_untouched_when_it_works_again_right_before_the_stop(w, capsys):
    """Between the list and the stop its limit ended: looked at again under the job's lock."""
    t, real = w.at_limit(w.task(w.a)), termaccount.unready

    def late(name, repo, **kw):                                       # the last thing asked before the stop
        if accounts.for_repo(w.a) == "work":
            w.event(t, event="session")
        return real(name, repo, **kw)
    w.mp.setattr(termaccount, "unready", late)
    out = w.switch("work", w.a, capsys)
    assert not ended(t.last_job) and "no longer waits: it was left alone" in out


# --- P4: nothing is stopped for nothing ---------------------------------------------------------------------------------------
def test_cannot_start_stops_nothing(w, capsys):
    (w.work / ".credentials.json").unlink()
    t = w.at_limit(w.task(w.a))
    out = w.switch("work", w.a, capsys)
    assert not ended(t.last_job) and "They stay as they are now" in w.shown[-1]
    assert f"job {t.last_job.id} ({t.id}) was not stopped: the Claude account 'work' is not ready" in out
    w.ready(w.work)
    assert "its task goes on with work" in w.switch("work", w.a, capsys)


def test_chrome_notice_does_not_hold_a_job(w, capsys):
    """A job has no screen: the notice, which holds a pane, does not keep its task from going on."""
    p = w.work / ".claude.json"
    doc = json.loads(p.read_text())
    p.write_text(json.dumps({k: v for k, v in doc.items() if k != "hasCompletedClaudeInChromeOnboarding"}))
    assert "Chrome notice" in termaccount.unready("work", w.a)
    old = w.at_limit(w.task(w.a)).last_job
    out = w.switch("work", w.a, capsys)
    assert "its task goes on with work" in out and ended(old), out


@pytest.mark.parametrize("by", ["pause", "stopall"])
def test_halted_stops_nothing(w, capsys, by):
    t, word = w.at_limit(w.task(w.a)), f"HALTED by {by}"
    if by == "pause":
        w.mp.setattr(pause, "line", lambda cfg: word)
    else:
        w.mp.setattr(stopall, "stopped", lambda: True)
        w.mp.setattr(stopall, "line", lambda expire=False: word)
    out = w.switch("work", w.a, capsys)
    assert not ended(t.last_job) and tasks.resolve(t.id).last_job.id == t.last_job.id
    assert word in w.shown[-1] and f"was not stopped: {word}" in out


def test_failed_continue_leaves_an_open_task(w, capsys):
    t = w.at_limit(w.task(w.a))

    def fails(*a, **kw):
        raise cli_account.OrchestratorError("the start was refused")
    w.mp.setattr(orchestrator, "continue_task", fails)
    out = w.switch("work", w.a, capsys)
    t = tasks.resolve(t.id)
    assert ended(t.last_job) and t.status() not in tasks.FINAL
    for text in (out, t.data["error"], t.read("decisions.md")):
        assert "the start was refused" in text and f"ccbridge task continue {t.id}" in text


# --- P5: "Needs you" -----------------------------------------------------------------------------------------------------------
def test_item_of_an_account_at_its_limit(two):
    w = two
    w.open(w.b), w.open(w.b, 2)
    w.limited(w.b), w.limited(w.b, 2)
    w.cfg["pane_usage_probe"] = False
    w.step()
    n, = w.items()
    assert (n["kind"], n["account"], n["until"], n["resets"]) == ("account_limit", "main", None, "reset time not known")
    assert n["repositories"] == [{"name": "beta", "path": os.path.realpath(w.b), "panes": 2, "jobs": 0}]
    assert n["accounts"] == [{"name": "work", "at_limit": None}] and n["command"] == "ccbridge account use work"
    w.at_limit(w.task(w.b))
    n, = w.items()
    assert n["until"] == pytest.approx(w.until) and n["repositories"][0]["jobs"] == 1 and "not known" not in n["resets"]
    w.at_limit(w.task(w.a, "Other"))
    first, second = sorted(w.items(), key=lambda n: n["account"])
    assert first["accounts"] == [{"name": "work", "at_limit": True}] and second["accounts"] == [{"name": "main", "at_limit": True}]
    assert "person@example.invalid" not in json.dumps(w.items()) + (termsess.term_dir() / termlimit.STATE).read_text()


def test_item_other_account_has_usage(two):
    two.at_limit(two.task(two.b))
    termsess.term_dir().mkdir(parents=True, exist_ok=True)
    two.file(accounts={accounts.ident("work"): {"back": time.time() - 60}}, panes={})
    n, = two.items()
    assert n["accounts"] == [{"name": "work", "at_limit": False}]


def test_item_other_account_works_again(two):
    """A good turn is written down also while no pane stands at a limit: `gone` is, and the item shows the later one."""
    w, now = two, time.time()
    w.cfg["pane_usage_probe"] = False
    w.open(w.a)
    w.act(w.a, turn=now - 1900, failed=now - 1800, failed_error="rate_limit", event="stopfail")
    w.step()
    w.at_limit(w.task(w.b))
    n, = [n for n in w.items() if n["account"] == "main"]
    assert n["accounts"] == [{"name": "work", "at_limit": True}]
    w.act(w.a, turn=now - 600, event="stop")
    w.step()
    n, = w.items()
    assert (n["account"], n["accounts"]) == ("main", [{"name": "work", "at_limit": False}])


def test_item_goes_away(two):
    """A pane that goes on, a job that goes on, and a round's word that is old."""
    w = two
    t = w.at_limit(w.task(w.a))
    w.open(w.b)
    w.limited(w.b)
    w.cfg["pane_usage_probe"] = False
    w.step()
    assert len(w.items()) == 2
    assert [n["account"] for n in w.items(now=time.time() + 1200)] == ["work"]
    w.act(w.b)
    w.step()
    w.event(t, event="session")
    assert w.items() == []


def test_item_only_for_its_person(two):
    w = two
    w.at_limit(w.task(w.a))
    t = w.at_limit(w.task(w.b))
    t.update(owner="other:app:someone")
    assert [n["account"] for n in w.items()] == ["work"]
    assert w.items(who="other") == []


def test_item_of_an_account_that_cannot_start(two):
    w = two
    (w.work / ".credentials.json").unlink()
    termsess.term_dir().mkdir(parents=True, exist_ok=True)
    w.step()
    n, = w.items()
    assert (n["kind"], n["account"]) == ("account_broken", "work") and "it is not signed in" in n["why"]
    assert n["command"] == accounts.sign_in("work") and [Path(r).name for r in n["repositories"]] == ["alpha"]
    w.ready(w.work)
    w.step()
    assert w.items() == []


@pytest.mark.parametrize("left", ["another account", "main only"])
def test_item_of_a_choice_that_is_not_there(two, left):
    """An accounts.json changed by hand: no job starts on the repository, and the item says so until it has another account."""
    w, p = two, accounts.state_path()
    was = json.loads(p.read_text())
    st = dict(was, repos={k: "gone" if v == "work" else v for k, v in was["repos"].items()})
    if left == "main only":
        st["accounts"] = {}
    st["repos"]["0" * 12] = "gone"                          # a repository that is not on the list: nobody starts there
    p.write_text(json.dumps(st))
    with pytest.raises(accounts.AccountError, match="which is not there"):
        accounts.for_repo(w.a)
    termsess.term_dir().mkdir(parents=True, exist_ok=True)
    w.step()
    n, = w.items()
    at = os.path.realpath(w.a)
    assert (n["kind"], n["account"], n["repositories"]) == ("account_broken", "gone", [at]) and "which is not there" in n["why"]
    assert n["command"] == f"ccbridge account use {'main' if left == 'main only' else 'NAME'} --repo {at}"
    assert w.items(who="other") == []
    p.write_text(json.dumps(was))
    w.step()
    assert w.items() == []


def test_item_of_a_choice_that_is_not_there_second_clone(two):
    """The first clone's folder is gone, a second one is used: starts there are refused, so the item stays and names that one."""
    w, p, second = two, accounts.state_path(), str(two.tmp / "second")
    subprocess.run(["git", "clone", "-q", w.a, second], check=True)
    repoid.join(second, w.a)
    st = json.loads(p.read_text())
    st["repos"] = {k: "gone" if v == "work" else v for k, v in st["repos"].items()}
    p.write_text(json.dumps(st))
    termsess.term_dir().mkdir(parents=True, exist_ok=True)
    w.step()
    assert [n["repositories"] for n in w.items()] == [[os.path.realpath(w.a)]]
    os.rename(w.a, w.a + "-old")
    with pytest.raises(accounts.AccountError, match="which is not there"):
        accounts.for_repo(second)
    w.step()
    n, = w.items()
    at = os.path.realpath(second)
    assert (n["kind"], n["repositories"], n["command"]) == ("account_broken", [at], f"ccbridge account use NAME --repo {at}")


def test_item_when_the_accounts_cannot_be_read(two):
    accounts.state_path().write_text("{")
    n, = two.items()
    assert n["kind"] == "account_broken" and n["why"]


def test_item_reads_no_login_and_starts_nothing(two):
    """In a request of the board: files of ccbridge only."""
    w = two
    w.at_limit(w.task(w.a))

    def no(*a, **kw):
        raise AssertionError("a request looked at a login or asked for usage")
    w.mp.setattr(cli_account, "look", no)
    w.mp.setattr(accounts, "ready", no)
    w.mp.setattr(termhandoff, "spawn", no)
    assert [n["kind"] for n in w.items()] == ["account_limit"]


# --- P6: what a pane writes into its own folder ---------------------------------------------------------------------------------
@pytest.mark.parametrize("label", ["work", "nobody", {"x": 1}, "../../x"], ids=["other", "unknown", "no_text", "path"])
def test_forged_label_and_failure(two, capsys, label):
    """beta's pane says it is alpha's, on alpha's account, and at its limit: no job stops, no account changes, alpha's pane goes on."""
    w = two
    job = w.task(w.a).last_job                                  # works, on the account the pane names
    w.open(w.a), w.open(w.b)
    (w.d(w.b) / "started.json").write_text(json.dumps({**w.rec(w.b), "account": label, "account_id": accounts.ident("work"), "repo": w.a}))
    w.act(w.b, failed=time.time() - 5, failed_error="rate_limit", event="stopfail")
    w.limited(w.a)
    w.file(accounts={accounts.ident("work"): {"back": time.time() - 60}}, panes={})
    chosen = accounts.state_path().read_text()
    w.cfg["pane_usage_probe"] = False
    w.step()
    assert w.back(w.a), "a forged failure took another account's proof away"
    assert accounts.state_path().read_text() == chosen
    assert orch_board.usage_waits(w.cfg) == [] and next_step.blocked(w.cfg) == ""
    out = w.switch("main", w.a, capsys)
    assert not ended(job) and job.id not in out + w.shown[-1]


def test_forged_good_turn_is_no_proof_for_another_account(two):
    w = two
    w.open(w.a), w.open(w.b)
    w.label(w.b, account="work", account_id=accounts.ident("work"))
    w.act(w.b, turn=time.time() - 5)
    w.limited(w.a)
    w.cfg["pane_usage_probe"] = False
    w.step()
    assert not w.back(w.a)


# --- P7: one account ------------------------------------------------------------------------------------------------------------
def test_one_account_texts_and_files(one):
    t = one.at_limit(one.task(one.a))
    got, = orch_board.usage_waits(one.cfg)
    assert set(got) == {"id", "usage", "billing"}
    assert orch_board.usage_warning([got]) == (f"WARNING: 1 job(s) waiting for the usage limit ({t.id}; resets {got['usage']['when']}): new jobs would "
                                               "hit the same limit, start none before then")
    assert api_rest.Walls(one.cfg, [got]).of(SimpleNamespace(data={"repo": one.b})) == got["usage"]
    assert next_step.blocked(one.cfg) and next_step.run(one.cfg, False) == []
    assert orch_nextplan.halted(one.cfg) == f"{t.id} waits for the usage limit"
    one.open(one.b)
    one.limited(one.b)
    one.step()
    one.step(time.time() + 1)
    assert set(json.loads((termsess.term_dir() / termlimit.STATE).read_text())) == {"gone", "back", "probed", "panes"} and one.back(one.b)
    assert one.items() == [] and not accounts.state_path().exists()
