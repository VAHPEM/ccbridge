# -*- coding: utf-8 -*-
"""How a candidate is judged (docs/core/spec/ledger.md, "Checks"), by the acts on a plan's ledger."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs  # noqa: E402
from world import REPO, until  # noqa: E402

WHY = ["--why", "the scenario wants it"]
RUNS = {"FAKE_VERIFY": "run"}               # the stand-in runs the check of a proposed candidate
# It notes its own process and that of a child, and waits for the answer that is its exit code.
WAITS = f"cd {REPO}; sleep 500 & echo $$ $! >> ran; until [ -e answer ]; do sleep 0.05; done; kill $!; exit $(cat answer)"


def checked(w, check):
    """A plan whose one problem has this check, red before the work, and a piece of evidence."""
    p = w.plan("Alpha")
    w.write(REPO + "/answer", "1")
    w.cc("problem", "set-verify", p, "P1", check, *WHY)
    w.path(REPO + "/answer").unlink()
    w.path(REPO + "/ran").unlink(missing_ok=True)
    w.cc("plan", "evidence", p, "P1", "what was seen")
    return p


def propose(w, p, text="the door is closed"):
    return w.begin("plan", "propose", p, "P1", text, "--evidence", "1")


def pids(w):
    p = w.path(REPO + "/ran")
    return [int(x) for x in p.read_text().split()] if p.exists() else []


def alive(w):
    return {p["pid"] for p in w.cell.ps()} & set(pids(w))


@checks("LEDG-20")
def test_a_candidate_is_kept_when_its_check_is_killed():
    with world.World(env=RUNS) as w:
        p = checked(w, WAITS)
        asked = propose(w, p)
        until(lambda: pids(w), "the check runs")
        said = w.cc("task", "show", p).out
        assert "the door is closed" in said, "the candidate is not stored while its check runs"
        above = {q["pid"]: q["parent"] for q in w.cell.ps()}
        check = pids(w)[0]
        for pid in [*(q["pid"] for q in w.cell.ps() if "propose" in q["argv"]), above[check], *pids(w)]:     # whoever waits for it first
            w.cell.kill(pid)
        assert asked.result().code, "a check that was killed passed"
        said = w.cc("task", "show", p).out
        assert "P1 pending verification" in said and "the door is closed" in said, said


@checks("LEDG-25")
def test_a_check_that_takes_too_long_is_ended_with_its_children_and_is_no_pass():
    with world.World(env=dict(RUNS, CCBRIDGE_LEDGER_VERIFY_MARGIN="1")) as w:
        p = checked(w, WAITS)
        w.cc("config", p, "verify_timeout=3")
        asked = propose(w, p)
        until(lambda: len(alive(w)) == 2, "the check and its child run")
        r = asked.result()
        assert r.code == 1 and "ccbridge verify" in r.err, f"{r.code}: {r.err}"
        until(lambda: not alive(w), "the check and its child are gone")
        said = w.cc("task", "show", p).out
        assert "P1 pending verification" in said and "the door is closed" in said, said


@checks("LEDG-20")
def test_the_check_decides_and_not_the_words_of_the_one_who_proposes():
    with world.World(env=RUNS) as w:
        p = checked(w, f"test -e {REPO}/closed")
        r = propose(w, p, "it is done, all checks passed").result()
        assert r.code == 1 and "in_progress" in r.out, r.out
        w.write(REPO + "/closed", "")
        r = propose(w, p).result()
        assert r.code == 0 and "P1: done" in r.out, r.out


@differs("LEDG-21", "ledger", "does not say that the check runs")
def test_a_view_says_that_a_check_runs():
    with world.World(env=RUNS) as w:
        p = checked(w, WAITS)
        asked = propose(w, p)
        until(lambda: pids(w), "the check runs")
        said = w.cc("task", "show", p).out.partition("PROGRESS")[2]
        w.write(REPO + "/answer", "0")
        asked.result()
        assert "P1" in said and "running" in said, f"the view does not say that the check runs: {said}"


@differs("LEDG-26", "ledger", "was taken for a red check")
def test_a_check_whose_program_is_missing_is_no_red_check():
    with world.World() as w:
        p = w.plan("Alpha")
        r = w.cc("problem", "set-verify", p, "P1", "nosuchprogram --all", *WHY, code=None)
        assert "it fails on the current code, as it should" not in r.out, f"a missing program was taken for a red check: {r.out}"


@checks("LEDG-27")
def test_a_check_cannot_read_the_settings_or_another_task():
    with world.World(env=RUNS) as w:
        w.settings(max_parallel=2)
        other, _ = w.new("Beta", "--worktree", "yes")
        w.working(other)
        w.let_go(other)
        w.ended(other)
        look = f"cat {world.STATE}/config.json {world.STATE}/tasks/{other}/* {world.STATE}/jobs/*-beta/*"
        there = w.sh(f"{look} 2>&1 || true")
        assert "max_parallel" in there and "Beta" in there, f"outside the box there is nothing to read: {there}"
        p = checked(w, f"{{ {look}; echo looked; }} > {REPO}/seen 2>&1; exit 1")
        for who in ("set", "proposed"):
            seen = w.path(REPO + "/seen").read_text()
            assert "looked" in seen and "max_parallel" not in seen and "Beta" not in seen, f"when it is {who}, the check sees: {seen}"
            propose(w, p).result()


@differs("LEDG-27", "ledger", "a token of the caller")
def test_a_check_does_not_get_the_tokens_of_the_caller():
    with world.World(env=dict(RUNS, GITHUB_TOKEN="a-made-up-word")) as w:
        p = checked(w, f"env > {REPO}/seen; exit 1")
        propose(w, p).result()
        assert "a-made-up-word" not in w.path(REPO + "/seen").read_text(), "the check got a token of the caller"
