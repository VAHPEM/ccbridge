# -*- coding: utf-8 -*-
"""Questions that arise while a plan runs go into a queue (`askq_file`, `askq_phase`, `askq`, `cli_ask`, `termhook`). The hook
is run as Claude Code runs it: a process of its own with the pane's dir. No real pane: a pane is a folder and a patched
`whoami`. Every text is made up."""
import contextlib
import fcntl
import io
import json
import os
import pty
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ccbridge import (askq, askq_file, askq_phase, askq_text, cli, config, orch_adopt, orch_base, orch_goals, orch_ident,  # noqa: E402
                      orch_tasks, rulepack, store, tasks, termhook)

HOOK = str(Path(termhook.__file__))
ME, OTHER, APP = "repoA/p1", "repoA/p2", "app:x"
OPTS = [{"label": "Port 1 (Recommended)", "description": "as before"}, {"label": "Port 2", "description": "new"}]


def question(text="Which port?", options=OPTS, **more):
    return {"question": text, "header": "Port", "options": options, "multiSelect": False, **more}


class World:
    def __init__(self, tmp, mp):
        self.tmp, self.mp, self.home = tmp, mp, tmp / "ccb"
        self.repo = os.path.realpath(str(tmp / "repoA"))
        self.d = self.pane(1)
        self.calls = 0

    def pane(self, n):
        d = self.home / "term" / f"pane{n}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "started.json").write_text(json.dumps({"pane": n, "repo": self.repo}))
        return d

    def setting(self, **kw):
        at = self.home / "config.json"
        doc = json.loads(at.read_text()) if at.exists() else {}
        at.write_text(json.dumps(dict(doc, **kw)))

    def be(self, who):
        repo, src = (self.repo, "pane") if "/" in who else (None, "unknown" if who == orch_ident.UNKNOWN else "as")
        self.mp.setattr(orch_ident, "whoami", lambda: (who, repo, src))
        self.mp.setattr(orch_ident, "_pane_caller", lambda: (who, repo, "tag") if src == "pane" else None)
        self.mp.setattr(askq, "_pane_dir", lambda: self.pane(int(who[-1])) if src == "pane" and who[-1].isdigit() else None)

    def plan(self, owner=ME, handed=True, title="the plan"):
        p = tasks.new_task(title, mode="plan", repo=self.repo, workdir=self.repo, owner=owner)
        p.update(status="active")
        t = tasks.new_task(title + " task", repo=self.repo, plan=p.id, owner=owner)
        t.update(status="queued" if handed else tasks.HELD)
        askq_phase.refresh()
        return p, t

    def hook(self, event, payload=None, d=None):
        """What the hook printed, parsed (None: nothing)."""
        r = subprocess.run([sys.executable, "-I", HOOK, event, str(d or self.d)], input=json.dumps(payload or {}),
                           capture_output=True, text=True, timeout=30)
        assert r.returncode == 0 and not r.stderr, r.stderr
        return json.loads(r.stdout) if r.stdout else None

    def card(self, *questions, d=None, call=None):
        self.calls += 1
        return self.hook("askq", {"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion", "tool_use_id":
                                  call or f"call{self.calls}", "tool_input": {"questions": list(questions) or [question()]}}, d)

    def stop(self, text, active=False, d=None, **more):
        return self.hook("stop", {"hook_event_name": "Stop", "stop_hook_active": active, "last_assistant_message": text, **more}, d)

    def activity(self, d=None):
        return json.loads(((d or self.d) / "activity.json").read_text())

    def why(self):
        at = self.d / askq_file.WHY
        return json.loads(at.read_text())["why"] if at.exists() else ""

    def asked(self, text="Which port?", **kw):
        self.be(ME)
        return askq.add(text, OPTS, **kw)[0]["id"]

    def confirmed(self, yes=True):
        """Ve's plain shell with a terminal; `yes`: Ve types the id."""
        def confirm(e, choice, words):
            if not yes:
                raise orch_base.OrchestratorError("not confirmed")
        self.be(orch_ident.UNKNOWN)
        self.mp.setattr(askq, "_confirm", confirm)


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in (*orch_ident._WORKER_VARS, orch_ident.ENV):             # this suite may run under a job
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_base, "job_linked", lambda *a, **k: False)
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    (tmp_path / "repoA" / ".git").mkdir(parents=True)
    (tmp_path / "ccb").mkdir()
    orch_ident.forget()
    x = World(tmp_path, monkeypatch)
    x.setting(ask_queue="on")
    x.be(ME)
    yield x
    orch_ident.forget()


def denied(got):
    out = (got or {}).get("hookSpecificOutput") or {}
    return out.get("permissionDecision") == "deny" and out["hookEventName"] == "PreToolUse" and out["permissionDecisionReason"]


def run(*argv):
    """(exit code, output) of `ccbridge ARGV`."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = cli.main(list(argv))
    return code, out.getvalue()


# --- P1: the phase --------------------------------------------------------------------------------------------------
def test_askq_running_dialog_is_refused_and_queued(w):
    p, t = w.plan()
    why = denied(w.card(question(multiSelect=True)))
    assert "Q1" in why and "--parks" in why and "ccbridge ask note" in why and "does not need this answer" in why
    e, = askq.every()
    assert (e["id"], e["text"], e["header"], e["multi"], e["state"]) == ("Q1", "Which port?", "Port", True, "open")
    assert [(o["label"], o["description"], o["recommended"]) for o in e["options"]] == [
        ("Port 1 (Recommended)", "as before", True), ("Port 2", "new", False)]
    assert (e["plan"], e["repo"], e["pane"], e["asked_by"]) == (p.id, w.repo, 1, ME)
    code, out = run("ask", "note", "Q1", "--parks", "the server", "--task", t.id)
    assert code == 0, out
    assert (askq.get("Q1")["parks"], askq.get("Q1")["task"]) == ("the server", t.id)


def test_askq_upfront_twelve_open_as_today(w):
    w.plan(handed=False)
    for n in range(4):
        assert w.card(*[question(f"n {n} {i}?") for i in range(3)]) is None
        assert w.activity()["ask"] == "question" and w.activity()["dialog"]
    assert askq.every() == [] and not w.why()


def test_askq_thirteenth_goes_to_queue(w):
    askq_phase.refresh()
    for n in range(11):
        assert w.card(question(f"n {n}?")) is None
    assert denied(w.card(question("a?"), question("b?")))            # it would cross 12: whole into the queue
    assert w.card(question("the twelfth?")) is None
    assert denied(w.card(question("the thirteenth?")))
    w.hook("start", {"source": "resume"})                            # a restart: the count stays
    assert denied(w.card(question("the next?")))
    assert [e["text"] for e in askq.every()] == ["a?", "b?", "the thirteenth?", "the next?"]
    askq_phase.refresh(made=OTHER)
    assert denied(w.card(question("still?")))                        # another pane's new plan
    askq_phase.refresh(made=ME)
    assert w.card(question("a new plan?")) is None


def answer_card(w, *cards, answered=True):
    """Open each card at once, then end its dialog, answered or closed by itself. -> were all let through?"""
    calls = []
    for i, qs in enumerate(cards):
        calls.append((f"{qs[0]['question']} {i}", qs))
        if w.card(*qs, call=calls[-1][0]) is not None:
            return False
    for call, qs in calls:
        got = {"answers": {q["question"]: "Port 1" for q in qs}} if answered else {"answers": {}, "afkTimeoutMs": 60000}
        w.hook("askdone", {"tool_use_id": call, "tool_input": {"questions": qs}, "tool_response": got})
    return True


def twelve(name):
    return [[question(f"{name} {c} {i}?") for i in range(4)] for c in range(3)]


def test_askq_second_round_opens_until_the_first_task(w):
    _p, t = w.plan(handed=False)
    for name in ("one", "two", "three"):
        assert answer_card(w, *twelve(name)), name                   # 12 answered: the next 12 open too
    assert askq.every() == [] and not w.why()
    t.update(status="queued")                                        # the first task is handed out
    askq_phase.refresh()
    assert denied(w.card(question("during the run?")))
    assert [e["text"] for e in askq.every()] == ["during the run?"]


def test_askq_round_is_capped_while_ve_has_not_answered(w):
    askq_phase.refresh()
    assert answer_card(w, *twelve("one"), answered=False)            # the dialogs closed themselves
    assert denied(w.card(question("the thirteenth?")))
    w.hook("askdone", {"tool_use_id": "x", "tool_input": {"questions": twelve("one")[0]},
                       "tool_response": {"answers": {"one 0 0?": "Port 1"}}})      # one of the twelve is answered
    assert denied(w.card(question("a?"), question("b?")))
    assert w.card(question("one more?")) is None
    assert denied(w.card(question("again the thirteenth?")))


def test_askq_question_asked_again_counts_once(w):
    askq_phase.refresh()
    for qs in twelve("one"):
        assert answer_card(w, qs, answered=False)                    # Ve was away
        assert answer_card(w, qs)                                    # asked again and answered: nothing of it waits
    assert answer_card(w, *twelve("two"), answered=False)
    assert answer_card(w, twelve("two")[0], answered=False)          # at the cap: one that waits already may ask again
    assert denied(w.card(question("two 0  0?"), question("the thirteenth?")))
    w.confirmed()
    askq.answer("Q2", ["1"])                                         # "the thirteenth?": it never had a place
    w.be(ME)
    assert denied(w.card(question("the last?")))
    w.confirmed()
    askq.answer("Q1", ["1"])                                         # "two 0  0?" through the queue: its place is free
    assert w.card(question("one more?")) is None
    assert denied(w.card(question("the last?")))


@pytest.mark.parametrize("count, free", [(12, 0), (99, 0), (11, 1), ("x", 12), (-3, 12), (None, 12)])
def test_askq_pane_file_with_a_bare_count_keeps_its_cap(w, count, free):
    askq_phase.refresh()
    askq_file.write(askq_file.pane_file(w.home, w.d), {"count": count, "phase": "upfront"})
    for i in range(free):
        assert w.card(question(f"n {i}?")) is None
    assert denied(w.card(question("one too many?"))) and not w.why()
    p = tasks.new_task("new", mode="plan", repo=w.repo, workdir=w.repo, owner=ME)
    p.update(status="active")
    askq_phase.plan_made(p)
    assert w.card(question("a new round?")) is None


def test_askq_uncounted_dialog_leaves_the_count(w):
    askq_phase.refresh()
    assert answer_card(w, *twelve("one"), answered=False)
    with open(askq_file.root(w.home) + "/queue.lock", "a") as fh:    # the hook cannot get the lock: it opens uncounted
        fcntl.flock(fh, fcntl.LOCK_EX)
        assert w.card(question("the uncounted?"), call="late") is None
    w.hook("askdone", {"tool_use_id": "late", "tool_input": {"questions": [question("the uncounted?")]},
                       "tool_response": {"answers": {"the uncounted?": "Port 1"}}})
    assert denied(w.card(question("the thirteenth?")))


def test_askq_new_plan_takes_the_questions_over(w):
    askq_phase.refresh()
    for n in range(12):
        w.card(question(f"n {n}?"))
    assert denied(w.card())
    p = tasks.new_task("new", mode="plan", repo=w.repo, workdir=w.repo, owner=ME)
    p.update(status="active")
    assert "Q1" in askq_phase.plan_made(p)[0]
    assert askq.get("Q1")["plan"] == p.id and w.card(question("again?")) is None


def test_askq_own_goal_brief_has_no_cap(w):
    w.plan()
    assert denied(w.card())
    goal, _lines = orch_goals.goal_new(config.load(), w.repo, "another goal")
    assert goal["owner"] == ME
    for n in range(15):
        assert w.card(question(f"n {n}?")) is None
    orch_goals.store.update_goal(goal["id"], lambda d: d.update(state="locked"))
    askq_phase.refresh()
    assert denied(w.card(question("after the lock?")))


def test_askq_foreign_goal_brief_does_not_lift_the_block(w):
    w.plan()
    w.be(OTHER)
    orch_goals.goal_new(config.load(), w.repo, "another pane's")
    assert denied(w.card())
    gid = orch_goals.goal_new(config.load(), w.repo, "nobody's")[0]["id"]
    orch_goals.store.update_goal(gid, lambda d: d.pop("owner"))
    askq_phase.refresh()
    assert denied(w.card(question("nobody's goal?")))


def test_askq_between_two_waves_is_running(w):
    p, t = w.plan()
    t.update(status="done", jobs=["j1"])
    askq_phase.refresh()
    assert denied(w.card())
    p.update(status="done")
    assert askq_phase.closed(p)[0].startswith("question Q1 withdrawn")
    assert askq.get("Q1")["state"] == "withdrawn" and w.card(question("upfront again?")) is None


def test_askq_card_of_three_makes_three_entries(w):
    w.plan()
    why = denied(w.card(question("a?"), question("b?"), question("c?")))
    assert "Q1, Q2, Q3" in why and [e["text"] for e in askq.every()] == ["a?", "b?", "c?"]


def test_askq_new_belongs_to_the_plan_of_its_repository(w):
    mine, _t = w.plan()
    there = w.tmp / "x" / "repoA"                                    # its folder has the same name, so its pane has too
    (there / ".git").mkdir(parents=True)
    other = tasks.new_task("other", mode="plan", repo=str(there), workdir=str(there), owner=ME)
    other.update(status="active")
    t = tasks.new_task("other task", repo=str(there), plan=other.id, owner=ME)
    t.update(status="queued", queued_ts=time.time() + 60)            # the newer hand-out
    w.asked()
    assert askq.get("Q1")["plan"] == mine.id
    w.be(APP)
    p, _t = w.plan(owner=APP, title="the chat's")                    # an app chat has no repository of its own
    assert askq.add("Which name?", OPTS)[0]["plan"] == p.id


def test_askq_same_open_question_once(w):
    w.plan()
    assert denied(w.card()) and "Q1" in denied(w.card(question(" Which  port?")))
    assert len(askq.every()) == 1
    w.card(question(options=OPTS[:1]))                               # the same words about something else
    assert len(askq.every()) == 2
    w.confirmed()
    askq.answer("Q1", ["1"])
    assert "ccbridge ask take Q1" in denied(w.card()) and len(askq.every()) == 2


def test_askq_setting_off_never_refuses(w):
    w.plan()
    w.setting(ask_queue="off")
    assert w.card() is None and w.activity()["ask"] == "question" and askq.every() == []
    assert "AskUserQuestion" in w.stop("Done.\n\nShould I also push it?", d=w.pane(2))["reason"]
    code, out = run("ask", "new", "Which port?")
    assert code == 0 and "Q1" in out and "ask_queue is off" in out


def test_askq_hand_out_and_new_owner_reach_the_hook(w, monkeypatch):
    p, t = w.plan(handed=False)
    assert w.card() is None

    def start(t, cfg, window=True):
        t.update(status="active", jobs=["j"])
        return None, []
    monkeypatch.setattr(orch_tasks, "ledger_state", lambda cfg, t: None)
    monkeypatch.setattr(orch_tasks, "start_task", start)
    orch_tasks.continue_task(t, config.load())
    assert denied(w.card())
    orch_adopt.move([(p, ME, OTHER)], "test")
    assert w.card(question("mine?")) is None and denied(w.card(question("the new owner's?"), d=w.pane(2)))
    assert askq.owner_of(askq.get("Q1")) == OTHER                    # it went with the plan


# --- P2: nothing lost, nothing doubled ------------------------------------------------------------------------------
def refuse_here(w, *questions):
    """`askq_file.refuse` in this process. -> (its answer, what it printed)."""
    r, wr = os.pipe()
    try:
        got = askq_file.refuse(str(w.d), {"tool_input": {"questions": list(questions) or [question()]}}, wr)
    finally:
        os.close(wr)
        with open(r, "rb") as fh:
            said = fh.read()
    return got, said


def test_askq_unstorable_question_opens_the_dialog(w, monkeypatch):
    w.plan()
    assert w.card({"header": "no text"}) is None and w.activity()["ask"] == "question" and w.why()
    real, n = askq_file.write, []

    def full(path, doc):
        if os.path.basename(path).startswith("Q"):
            n.append(path)
            if len(n) == 2:
                raise OSError(28, "No space left on device")
        real(path, doc)
    monkeypatch.setattr(askq_file, "write", full)
    assert refuse_here(w, question("a?"), question("b?")) == (False, b"") and len(n) == 2
    assert askq.every() == [] and "No space left" in w.why()


def test_askq_unprinted_refusal_leaves_no_question(w):
    w.plan()
    r, wr = os.pipe()
    os.close(r)
    assert not askq_file.refuse(str(w.d), {"tool_input": {"questions": [question()]}}, wr)
    os.close(wr)
    assert askq.every() == []


def test_askq_hook_timeout_stores_no_second_question(w, monkeypatch):
    w.plan()
    assert askq_file.LIMIT_S <= 5                                    # Claude Code gives the hook 10 s
    with open(Path(askq_file.root(w.home)) / "queue.lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        at = time.monotonic()
        assert w.card() is None                                      # the dialog opens, in time
        assert time.monotonic() - at < 8
    assert askq.every() == [] and "limit" in w.why() and w.activity()["ask"] == "question"
    real = askq_file.write

    def slow(path, doc):                                             # the disk answers after the limit
        real(path, doc)
        if os.path.basename(path).startswith("Q"):
            time.sleep(0.6)
    monkeypatch.setattr(askq_file, "LIMIT_S", 0.5)
    monkeypatch.setattr(askq_file, "write", slow)
    assert refuse_here(w) == (False, b"") and askq.every() == []


def test_askq_killed_hook_question_is_withdrawn_after_its_dialog(w):
    w.plan()
    assert denied(w.card(call="callX"))                              # stored; say the refusal never arrived
    w.hook("askdone", {"tool_use_id": "other"})
    assert askq.get("Q1")["state"] == "open"
    w.hook("askdone", {"tool_use_id": "callX"})
    assert askq.get("Q1")["state"] == "withdrawn"
    # the same question again, which the hook cannot store: Ve answers it in the dialog, so the first one is settled too
    assert denied(w.card(call="A"))
    w.be(ME)
    other, answered = w.asked("Which name?"), w.asked("Which host?")
    w.confirmed()
    askq.answer(answered, ["1"])
    card = {"tool_use_id": "B", "tool_input": {"questions": [question(), question("Which host?"), question(options=[{}]), 3]}}
    w.hook("askdone", dict(card, tool_input={"questions": [question(options=[])]}))       # other options: another question
    w.hook("askdone", card, d=w.pane(2))                                                   # another pane's
    assert askq.get("Q2")["state"] == "open"
    with open(Path(askq_file.root(w.home)) / "queue.lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        assert w.card(call="B") is None
    w.hook("askdone", card)
    assert (askq.get("Q2")["state"], askq.get("Q2")["why"]) == ("withdrawn", "Ve answered the same question in a dialog")
    assert (askq.get(other)["state"], askq.get(answered)["state"]) == ("open", "answered")


def test_askq_unanswered_dialog_keeps_the_waiting_question(w):
    w.plan()

    def after(call, response, *card, earlier=True):
        """The state of "Which port?", stored by an earlier call (or by this one), once this dialog ended with `response`."""
        assert denied(w.card(call=call + "-earlier" if earlier else call))
        qid = askq.every()[-1]["id"]
        w.hook("askdone", {"tool_use_id": call, "tool_input": {"questions": list(card) or [question()]}, "tool_response": response})
        state = askq.get(qid)["state"]
        if state == "open":                                          # the next case stores its own
            w.be(ME)
            askq.withdraw(qid, "next case")
        return state

    port, host = {"Which port?": "Port 1"}, {"Which host?": "Port 1"}
    for i, earlier in enumerate((True, False)):
        assert after(f"a{i}", {"answers": port}, earlier=earlier) == "withdrawn"
        assert after(f"b{i}", {"answers": {}, "response": "take the first"}, earlier=earlier) == "withdrawn"
        assert after(f"c{i}", {"answers": {}}, earlier=earlier) == "open"
        assert after(f"d{i}", {"answers": port, "afkTimeoutMs": 60000}, earlier=earlier) == "open"      # it answered itself
        assert after(f"e{i}", {"answers": host}, question(), question("Which host?"), earlier=earlier) == "open"
        assert after(f"f{i}", {"answers": {"Which port?": " "}}, earlier=earlier) == "open"
        assert after(f"g{i}", "closed", earlier=earlier) == "open"


def test_askq_unreadable_state_keeps_the_last_phase(w):
    w.plan()
    at = Path(askq_file.root(w.home)) / "phase.json"
    good = at.read_text()
    at.write_text("{")
    assert w.card() is None and w.why() and askq.every() == []       # no phase known yet: the dialog, with a reason
    at.write_text(good)
    assert denied(w.card(question("a?")))
    for bad in ("{", "[]", '{"plans": 3}', json.dumps(dict(json.loads(good), stale="the store is away"))):
        at.write_text(bad)
        assert denied(w.card(question(f"{bad}?")))
    at.unlink()
    assert denied(w.card(question("gone?")))
    assert askq.get("Q2")["plan"] == askq.get("Q1")["plan"] != ""


def test_askq_phase_file_that_cannot_be_renewed_says_so(w, monkeypatch):
    w.plan()
    monkeypatch.setattr(askq_phase, "_plans", lambda: 1 / 0)
    askq_phase.refresh()
    assert "ZeroDivisionError" in json.loads((Path(askq_file.root(w.home)) / "phase.json").read_text())["stale"]


def test_askq_number_without_the_database(w):
    w.plan()
    w.card(question("a?"))
    w.setting(store="on")                                            # and no database anywhere
    assert "Q2" in denied(w.card(question("b?")))
    os.unlink(askq_file.path_of(w.home, "Q2"))
    assert "Q3" in denied(w.card(question("c?")))                    # a number is never given twice


# `ccbridge store import` freezes the state (`store_freeze`)
def queue_files(w):
    return {p.name: p.read_bytes() for p in Path(askq_file.root(w.home)).iterdir()}


@pytest.fixture
def frozen(w):
    """One waiting question, one with an answer, then the freeze. -> what the queue's folder held."""
    p, _t = w.plan()
    w.asked("a?")
    w.asked("b?")
    w.confirmed()
    askq.answer("Q2", ["Port 2"])
    w.be(ME)
    w.p = p
    (w.home / "store").mkdir(exist_ok=True)
    (w.home / "store" / "freeze").write_text(json.dumps({"why": "ccbridge store import"}))
    return queue_files(w)


def test_askq_hook_in_a_freeze_opens_the_dialog(w, frozen):
    at = time.monotonic()
    with open(w.home / "store" / "freeze.lock", "a") as fh:          # as the import holds it
        fcntl.flock(fh, fcntl.LOCK_EX)
        assert w.card(question("c?")) is None
    assert time.monotonic() - at < askq_file.LIMIT_S                 # it does not wait for the import's end
    assert "frozen" in w.why() and w.activity()["ask"] == "question" and queue_files(w) == frozen
    (w.home / "store" / "freeze").unlink()
    assert "Q3" in denied(w.card(question("c?")))


def test_askq_dialog_opened_in_a_freeze_changes_no_entry(w):
    w.plan()
    assert denied(w.card(call="callX"))
    was = queue_files(w)
    (w.home / "store" / "freeze").write_text("{}")
    w.hook("askdone", {"tool_use_id": "callX"})
    assert queue_files(w) == was


@pytest.mark.parametrize("act", [
    lambda w: askq.add("c?", OPTS), lambda w: askq.note("Q1", parks="x"), lambda w: askq.withdraw("Q1", "why"), lambda w: askq.take("Q2"),
    lambda w: askq.plan_closed(w.p), lambda w: askq.record_answer("Q1", ["Port 2"], "", "ve", "app")],
    ids=["new", "note", "withdraw", "take", "plan closed", "answer"])
def test_askq_command_in_a_freeze_is_refused(w, frozen, act):
    w.be(orch_ident.UNKNOWN if act.__code__.co_names[1] == "record_answer" else ME)
    with pytest.raises(store.StoreError, match="nothing was written.*has frozen"):
        act(w)
    assert queue_files(w) == frozen


def test_askq_phase_file_stays_in_a_freeze(w, frozen):
    askq_phase.refresh(made=ME)
    assert queue_files(w) == frozen


def test_askq_import_waits_for_a_hook_that_writes(w, monkeypatch):
    w.plan()
    real, free = askq_file.write, []

    def look(path, doc):
        with open(w.home / "store" / "freeze.lock", "a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                free.append(path)
            except BlockingIOError:
                pass
        real(path, doc)
    monkeypatch.setattr(askq_file, "write", look)
    assert refuse_here(w)[0] and not free
    askq.note("Q1", parks="x")
    askq_phase.refresh()
    assert not free


def test_askq_hooks_at_once_get_their_own_numbers(w):
    w.plan()
    w.plan(owner=OTHER)
    ps = [subprocess.Popen([sys.executable, "-I", HOOK, "askq", str(d)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
          for d in (w.d, w.pane(2)) * 4]
    for i, p in enumerate(ps):
        p.stdin.write(json.dumps({"tool_use_id": f"c{i}", "tool_input": {"questions": [question(f"n {i}?")]}}))
        p.stdin.close()
    for p in ps:
        assert denied(json.loads(p.stdout.read())) and p.wait(20) == 0
        p.stdout.close()
    assert sorted(e["text"] for e in askq.every()) == [f"n {i}?" for i in range(8)]


# --- P3: the pane keeps working -------------------------------------------------------------------------------------
PLAIN = "Done.\n\nShould I also push it?"


def refused_turn(w, *more):
    """A transcript: Ve's prompt, a dialog that was refused, then `more` lines."""
    why = denied(w.card())
    at = w.tmp / "transcript.jsonl"
    use = {"type": "tool_use", "id": "callT", "name": "AskUserQuestion", "input": {}}
    back = {"type": "tool_result", "tool_use_id": "callT", "is_error": True, "content": why}
    lines = [{"type": "user", "message": {"content": "go"}}, {"type": "assistant", "message": {"content": [use]}},
             {"type": "user", "message": {"content": [back]}}, *more]
    at.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return str(at)


def test_askq_refusal_leaves_no_waiting_mark(w):
    w.plan()
    w.hook("prompt")
    before = w.activity()
    assert denied(w.card())
    assert w.activity() == before and before["state"] == "busy" and not before["ask"] and "dialog" not in before
    assert w.stop("Q1 is queued, the rest goes on.") is None
    assert (w.activity()["state"], w.activity()["ask"]) == ("idle", None)


def test_askq_refused_dialog_does_not_excuse_plain_text(w):
    w.plan()
    w.hook("prompt")
    assert w.stop(PLAIN, transcript_path=refused_turn(w))["decision"] == "block"
    opened = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "callU", "name": "AskUserQuestion"}]}}
    w.hook("prompt")
    assert w.stop(PLAIN, transcript_path=refused_turn(w, opened)) is None     # that one did open


def test_askq_ask_new_leaves_no_asked_mark(w):
    w.plan()
    w.hook("prompt")
    assert w.stop("Waiting for Ve:\n- the port\n- the name")["decision"] == "block"
    assert w.activity()["blocked"] and w.activity()["wait_list"]
    qid = w.asked()
    assert w.stop(f"Queued as {qid}, going on.", active=True) is None
    got = w.activity()
    assert (got["state"], got["ask"]) == ("idle", None) and "blocked" not in got and "wait_list" not in got


def test_askq_block_without_ask_new_stays_marked(w):
    w.plan()
    w.asked()
    w.hook("prompt")
    assert w.stop(PLAIN)["decision"] == "block"
    w.stop("I go on.", active=True)
    assert w.activity()["ask"] == "asked"                            # what it stored earlier excuses nothing


NAMED = [
    ("Waiting for Ve: Q1", True), ("Waiting for Ve:\n- Q1 the port\n- Q2: which name?", True), ("Chờ Ve:\n\n1. Q1\n2. Q2", True),
    ("Waiting for Ve: Q1, Q2.", True), ("Waiting for Ve: Q1, Q2?", True), ("Waiting for Ve:\n- Q2: which name, foo or bar?", False),
    ("Waiting for Ve:\n- **Q2** (the name) - Port 1, or Port 2?", True), ("Which name, Q2?", True),
    ("Q1 is queued, the rest goes on.", True), ("Q1 is queued, I need your decision.", True),
    ("Q1 is queued, should I also push it?", False), ("Q1 is queued - may I delete the old backups now?", False),
    ("Q1 and Q2 are queued; should I also push it?", False), ("Should I also push it, now that Q1 is queued?", False),
    ("Should I push it while Q1 is queued?", False), ("May I delete the old backups while Q1 waits?", False),
    ("Q1 is queued and should I also push it?", False), ("Q1 is queued (should I also push it?)", False),
    ("Q1 is queued: should I push it?", False), ("Em có nên push luôn trong lúc Q1 đang chờ không?", False),
    ("Waiting for Ve:\n- Q1, and approve the merge", False), ("Waiting for Ve:\n- Q1 and also Q2", True),
    ("Waiting for Ve:\n- Q1 and approve the merge\n- Q2", False), ("Q1 is queued, and the rest goes on.", True),
    ("Q1 is queued. Should I also push it?", False), ("Waiting for Ve:\n- Q1 the port\n- approve the merge", False),
    ("Waiting for Ve: (1) Q1 the port, (2) approve the merge", False), ("Waiting for Ve:\n- Q9 nobody knows\n- Q8", False),
    ("Waiting for Ve:\n- approve the merge, and Q1", False), ("Waiting for Ve:\n- approve the merge and Q1", False),
    ("Waiting for Ve:\n- approve it and also **Q1**", False), ("Waiting for Ve:\n- approve the merge & your answer to Q1", False),
    ("Chờ Ve:\n- duyệt merge và Q1", False), ("Waiting for Ve:\n- Q1 & approve the merge", False),
    ("Waiting for Ve:\n- Q1 (and approve the merge)", False), ("Waiting for Ve:\n- Q1 (the port) and approve the merge", False),
    ("Waiting for Ve:\n- Q1 (Which port?)", True), ("Waiting for Ve:\n- Q1 (the port, and the host)", True),
    ("Waiting for Ve:\n- **Q1** (the port, and the host)\n- Q2 (Which name?)", True),
    ("Waiting for Ve:\n- your answers to Q1 and Q2", True), ("Waiting for Ve:\n- also your answer to Q1", True),
    ("Waiting for Ve:\n- Q1 the port and Q2 the name", True), ("Waiting for Ve:\n- your answer and decision on Q1", True),
    # any word that is not known keeps the sentence: in brackets, in front of an id, without an "and"
    ("Q1 (still open, shall I merge meanwhile?)", False), ("Q1 (still open - may I push to main meanwhile?)", False),
    ("Q1 (còn việc gộp thì sao, bạn đồng ý không?)", False), ("Q1 (the port) - may I push?", False),
    ("Q1 (queued): shall I merge now?", False), ("Waiting for Ve:\n- approve the merge and give your answer to Q1", False),
    ("Waiting for Ve:\n- approve the merge and then answer Q1", False), ("Chờ Ve:\n- duyệt gộp và cho biết Q1", False),
    ("Waiting for Ve:\n- approve the merge, Q1", False), ("Waiting for Ve:\n- Q1, approve the merge", False),
    ("Waiting for Ve:\n- Q1: the port, and approve the merge", False), ("Waiting for Ve:\n- Q1 (the port; approve the merge)", False),
    ("Waiting for Ve:\n- Q1, open the port", False), ("Waiting for Ve:\n- Q1 and port 2", False),
    ("Waiting for Ve:\n- Q1 (the merge)", False), ("Q1 (the port, the merge?)", False), ("Waiting for Ve:\n- Q1 and Q9", False),
    ("Waiting for Ve:\n- your decision and Q1", False),
    ("Waiting for Ve:\n- the port (Q1) and the name (Q2)", True), ("Waiting for Ve:\n- please answer Q1 and Q2", True),
    ("Q1 is queued and waiting for your answer; I go on with the rest.", True), ("Q1 (Which port?) is still open.", True),
    ("Q1 và Q2 vẫn chờ bạn trả lời.", True), ("Chờ Ve:\n- câu trả lời cho Q1", True),
    # below a waiting id: the item goes on, or a block follows; a paragraph of its own after the list is no part of it
    ("Waiting for Ve:\n- Q1 the port\n  and approve the deploy", False), ("Chờ Ve:\n- Q1\n  và duyệt việc gộp", False),
    ("Waiting for Ve:\n- Q1 the port\nand approve the deploy", False), ("Waiting for Ve:\n- Q1\n\n  approve the deploy", False),
    ("Waiting for Ve:\n- Q1\n  and Q2\n  and approve the deploy", False), ("Waiting for Ve:\n- Q1\n  and Q2", True),
    ("Waiting for Ve:\n- Q1\n- Q2\n  and approve the deploy", False),
    ("Waiting for Ve:\n- Q1\n```\nsudo systemctl restart app\n```", False),
    ("Waiting for Ve:\n- Q1\n\n```\nsudo systemctl restart app\n```", False),
    ("Waiting for Ve:\n- Q1\n\n| what | who |\n|---|---|\n| approve the deploy | Ve |", False),
    ("Waiting for Ve:\n- Q1\n\n> approve the deploy", False), ("Waiting for Ve:\n**1.** Q1\n**2.** approve the deploy", False),
    ("Waiting for Ve:\n– Q1\n– approve the deploy", False), ("Waiting for Ve:\n**1.** Q1\n**2.** Q2", True),
    ("Waiting for Ve:\n- Q1\n\nThe tests pass.", True), ("Waiting for Ve:\n- Q1\n\n---\nThe tests pass.", True),
    ("Waiting for Ve:\n- Q1\n- Q2\n## The tests pass", True)]
THROUGH_THE_HOOK = ("Waiting for Ve:\n- Q1 the port\n- Q2: which name?",
                    "Q1 is queued, the rest goes on.", "Q1 is queued, should I also push it?",
                    "Q1 (still open, shall I merge meanwhile?)", "Waiting for Ve:\n- approve the merge and then answer Q1",
                    "Waiting for Ve:\n- Q1 the port\n  and approve the deploy", "Waiting for Ve:\n- Q1\n\nThe tests pass.")


def test_askq_only_queued_ids_are_no_question(w):
    """Every message is judged by the hook's own `asked` on the real queue; one of each kind goes through the hook itself."""
    w.plan()
    w.asked()
    w.asked("Which name?")
    wrong = [text for text, silent in NAMED if bool(termhook.asked({"last_assistant_message": text}, str(w.d))) is silent]
    assert not wrong
    for text in THROUGH_THE_HOOK:
        silent = dict(NAMED)[text]
        w.hook("prompt")
        assert (w.stop(text) is None) is silent, text
        assert ("blocked" in w.activity()) is not silent and w.activity()["ask"] is None, text


def test_askq_long_message_is_judged_in_time():
    started = time.process_time()
    for text in ("Q1 " + "is " * 20000 + "x", "still " * 20000 + "Q1", "Q1 và " + "vẫn " * 20000):
        askq_text.without_queued(text, termhook.WAIT_HEAD, lambda names: {"Q1": {"text": "Which port?"}})
    assert time.process_time() - started < 5


def test_askq_plain_text_question_is_sent_to_queue(w):
    w.plan()
    why = w.stop(PLAIN)["reason"]
    assert "ccbridge ask new" in why and "AskUserQuestion" not in why and termhook.NO_QUESTION in why
    assert w.activity()["state"] == "busy"
    assert "AskUserQuestion" in w.stop(PLAIN, d=w.pane(2))["reason"]  # a pane without a running plan: as today


# --- P4: who may do what --------------------------------------------------------------------------------------------
def refused(fn, *a, **kw):
    with pytest.raises(orch_base.OrchestratorError) as e:
        fn(*a, **kw)
    return str(e.value)


def still_open(qid="Q1"):
    e = askq.get(qid)
    return e["state"] == "open" and not e["words"] and not e["choice"] and not e["answered_by"]


@pytest.fixture
def q(w):
    w.plan()
    w.asked()
    w.confirmed()                            # the terminal would say yes: the guard alone refuses below
    return w


def test_askq_answer_refused_in_pane(q):
    q.be(ME)
    code, out = run("ask", "answer", "Q1", "--choice", "1")
    assert code == 2 and "only Ve answers" in out and still_open()


def test_askq_answer_through_the_function_is_refused_in_pane(q):
    q.be(ME)
    assert "only Ve answers" in refused(askq.answer, "Q1", ["1"])
    assert "under a pane" in refused(askq.record_answer, "Q1", ["1"], "", "ve", "app")
    assert still_open()


def test_askq_answer_refused_in_worker(q, monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(orch_base, "_orchestrator_pane", lambda: False)
    assert run("ask", "answer", "Q1", "--choice", "1")[0] == 2
    refused(askq.answer, "Q1", ["1"])
    refused(askq.record_answer, "Q1", ["1"], "", "ve", "app")
    monkeypatch.delenv("CLAUDECODE")
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: True)       # its child with a clean environment
    refused(askq.record_answer, "Q1", ["1"], "", "ve", "app")
    monkeypatch.setattr(orch_base, "job_linked", lambda *a, **k: True)
    assert run("ask", "answer", "Q1", "--choice", "1")[0] == 2 and still_open()
    refused(askq.add, "A worker's question?")


def test_askq_answer_refused_in_eureka(q):
    q.be("repoA/eureka")
    assert run("ask", "answer", "Q1", "--choice", "1")[0] == 2
    refused(askq.record_answer, "Q1", ["1"], "", "ve", "app")
    assert still_open() and "req ask" in refused(askq.add, "Which one?")


# a child process that looks like Ve's own shell, also when this suite runs under a job
PLAIN_SHELL = ("from ccbridge import askq, orch_base, orch_ident\n"
               "orch_ident.whoami = lambda: (orch_ident.UNKNOWN, None, 'unknown')\n"
               "orch_ident._workerish = lambda: False\n"
               "orch_ident.worker_above = lambda *a: False\n"
               "orch_ident._pane_caller = lambda: None\n"
               "askq.orch_give.refuse_inside_worker = askq.refuse_inside_worker = lambda: None\n")


def test_askq_answer_refused_in_app_chat(q, monkeypatch):
    q.be(APP)
    assert run("ask", "answer", "Q1", "--choice", "1")[0] == 2 and "app:x" in refused(askq.answer, "Q1", ["1"])
    assert "acts for app:x" in refused(askq.record_answer, "Q1", ["1"], "", "ve", "app") and still_open()
    # without its name it looks like Ve's shell: then the terminal is asked, and it has none
    code = (PLAIN_SHELL +
            "try:\n    askq.answer('Q1', ['1'])\nexcept orch_base.OrchestratorError as e:\n    print(e)\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, start_new_session=True, timeout=60,
                       stdin=subprocess.DEVNULL, cwd=str(Path(HOOK).parent.parent))
    assert "confirmed on a terminal" in r.stdout, r.stdout + r.stderr
    assert still_open()


def test_askq_unconfirmed_answer_changes_nothing(q):
    q.confirmed(yes=False)
    assert run("ask", "answer", "Q1", "--choice", "1")[0] == 2 and still_open()


def test_askq_confirmation_needs_the_id(q):
    """The real `_confirm`: a child whose controlling terminal is a pseudo-terminal, where a person types."""
    wrong = ["", "y", "1", "Q12", "Q2", "Q"]
    code = ("import fcntl, termios\n"
            "fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n" + PLAIN_SHELL +
            f"for _ in range({len(wrong) + 1}):\n"
            "    try:\n        print(askq.answer('Q1', ['2'], 'not on Sunday')['state'], flush=True)\n"
            "    except orch_base.OrchestratorError as e:\n        print(e, flush=True)\n")
    master, slave = pty.openpty()
    child = None
    try:
        child = subprocess.Popen([sys.executable, "-c", code], stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, start_new_session=True, cwd=str(Path(HOOK).parent.parent))

        def typed(line):
            """Type `line` once the child asks for the id; what the terminal showed and what the child then said."""
            shown, end = b"", time.time() + 30
            while b"to send this answer: " not in shown:
                assert select.select([master], [], [], max(0, end - time.time()))[0], (shown, child.poll())
                shown += os.read(master, 4096)
            os.write(master, line.encode() + b"\n")
            return shown.decode(), child.stdout.readline().strip()

        for line in wrong:
            shown, said = typed(line)
            assert "not confirmed" in said and still_open(), (line, said)
        assert "Which port?" in shown and "your choice: Port 2" in shown and "your words: not on Sunday" in shown
        assert typed(" q1 ")[1] == "answered"
        e = askq.get("Q1")
        assert (e["state"], e["choice"], e["words"], e["channel"]) == ("answered", ["Port 2"], "not on Sunday", "shell")
    finally:
        if child:
            child.kill()
            child.communicate()
        os.close(master)
        os.close(slave)


def test_askq_another_persons_question_is_not_answered(q, monkeypatch):
    monkeypatch.setattr(orch_ident, "person", lambda: "ana")
    assert "ve's to answer" in refused(askq.answer, "Q1", ["1"]) and still_open()


def test_askq_never_answers_itself(w):
    p, t = w.plan()
    w.card()
    e = askq.get("Q1")
    askq_file.write(askq_file.path_of(w.home, "Q1"), dict(e, asked_ts=1, asked_at="2020-01-01T00:00:00+0000"))
    t.ask_ve("Which port?")
    t.ask_ve(clear=True)
    run("log", "--done", "1")
    run("ask", "list")
    w.stop("The rest goes on.")
    askq_phase.refresh()
    assert still_open() and "no answer yet" in refused(askq.take, "Q1")
    p.update(status="abandoned")
    askq_phase.closed(p)
    e = askq.get("Q1")
    assert (e["state"], e["choice"], e["words"], e["answered_by"]) == ("withdrawn", [], "", "")


def test_askq_second_answer_is_refused(q):
    code, out = run("ask", "answer", "Q1", "--choice", "2", "--words", "but not on Sunday")
    assert code == 0, out
    e = askq.get("Q1")
    assert (e["state"], e["choice"], e["words"], e["answered_by"], e["channel"]) == (
        "answered", ["Port 2"], "but not on Sunday", "ve", "shell")
    assert "is answered" in refused(askq.answer, "Q1", ["1"]) and askq.get("Q1") == e


def test_askq_answer_needs_a_choice_it_knows(q):
    for choice, words in (((), ""), (["Port 3"], ""), (["1", "2"], "")):
        refused(askq.answer, "Q1", choice, words)
    assert still_open()
    assert askq.answer("Q1", (), "neither, wait")["words"] == "neither, wait"


def test_askq_answered_cannot_be_withdrawn(q):
    askq.answer("Q1", ["1"])
    q.be(ME)
    assert "is answered" in refused(askq.withdraw, "Q1", "no longer needed")
    askq.take("Q1")
    refused(askq.withdraw, "Q1", "no longer needed")
    q.asked("Another?")
    assert askq.withdraw("Q2", "no longer needed")["state"] == "withdrawn"
    q.confirmed()
    refused(askq.answer, "Q2", ["1"])


def test_askq_take_twice_says_so(q):
    words = "yes, but " + "x" * 900 + " END"
    askq.answer("Q1", ["1"], words)
    assert [e["id"] for e in askq.untaken(ME)] == ["Q1"] and [e for e in askq.every() if e["state"] == askq.OPEN and askq.person_of(e) == "ve"] == []
    q.be(OTHER)
    assert "repoA/p1's" in refused(askq.take, "Q1")
    q.be(ME)
    code, out = run("ask", "take", "Q1")
    assert code == 0 and words in out and "taken before" not in out
    at = "2020-01-01T00:00:00+0000"                    # long ago: a second take would show a new time
    askq_file.write(askq_file.path_of(q.home, "Q1"), dict(askq.get("Q1"), taken_at=at))
    code, out = run("ask", "take", "Q1")
    assert code == 0 and words in out and "taken before" in out and askq.get("Q1")["taken_at"] == at
    assert askq.untaken(ME) == []


def test_askq_only_the_owner_notes_and_withdraws(q):
    q.be(OTHER)
    for fn in (askq.note, askq.withdraw):
        assert "nothing was changed" in refused(fn, "Q1", "x")
    q.be(orch_ident.UNKNOWN)
    refused(askq.withdraw, "Q1", "x")
    assert still_open()


# --- P5 -------------------------------------------------------------------------------------------------------------
def test_askq_rules_name_the_queue():
    for node in ("orchestrator", "app"):
        text = rulepack.pack(node)
        assert "ccbridge ask new" in text and "and go on" in text and "step `questions`" in text, node
    src = (Path(HOOK).parent / "orchestrator_rules" / "src" / "30-supervise.md").read_text(encoding="utf-8")
    block = src.split("## ask-queue\n")[1].split("\n## ")[0]
    assert "nodes: orchestrator, app\nstep: questions" in block
    for words in ("ccbridge ask new", "ccbridge ask take", "does not need the answer", "stays closed until Ve answers"):
        assert words in block


def test_askq_compaction_and_restart_keep_question_and_answer(w):
    """A pane compacts by itself (`pane_autocompact`) or is restarted: nothing of the queue lives in the conversation."""
    w.plan()
    w.hook("prompt")
    assert denied(w.card(question("answered?"))) and denied(w.card(question("waiting?")))
    w.confirmed()
    askq.answer("Q1", ["2"], "")
    before = w.activity(), askq.every()
    w.hook("start", {"source": "compact"})
    assert (w.activity(), askq.every()) == before
    w.hook("start", {"source": "resume"})
    assert [(e["id"], e["state"]) for e in askq.every()] == [("Q1", "answered"), ("Q2", "open")]
    w.be(ME)
    code, out = run("ask", "take", "Q1")
    assert code == 0 and "Port 2" in out, out
    assert denied(w.card(question("the next?")))
