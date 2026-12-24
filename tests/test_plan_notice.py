# -*- coding: utf-8 -*-
"""One notice when a plan begins to need Ve, one when it finishes, never twice (`ccbridge.plan_notice`)."""
import json
import time
from unittest import mock

import pytest

from ccbridge import overview_feed, plan_notice, termnotify, webparts


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "home"))
    runs = tmp_path / "runs"
    runs.mkdir()

    class B:
        root, on = str(runs), True

        def task(self, tid, **d):
            p = tmp_path / "home" / "tasks" / tid
            p.mkdir(parents=True, exist_ok=True)
            d = dict({"id": tid, "title": "Secret title", "status": "active", "jobs": [], "created_ts": time.time() - 900,
                      "repo": "/x/shop", "beacon_run": str(runs / tid)}, **d)
            (p / "task.json").write_text(json.dumps(d))

        def ask(self, since=100):
            return {"question": "Secret question?", "since": webparts.iso(time.time() - since)}

        def round(self):
            return plan_notice.notify_round(str(runs), post=lambda run, msg, key: self.sent.append(msg), on=self.on)
    b = B()
    b.sent = []
    b.task("t-plan", mode="plan")
    assert b.round() == []                     # the first look only marks what is there
    return b


def test_plan_notice_needs_you_once_and_not_after_a_restart(board):
    board.task("t-plan", mode="plan", needs_ve=board.ask())
    assert board.round() == ["shop: a plan needs you"]
    assert board.round() == [] and board.round() == []       # nothing is kept in memory: a restarted board is this same call
    assert board.sent == ["shop: a plan needs you"]


def test_plan_notice_a_question_of_its_task_counts(board):
    board.task("t-a", plan="t-plan", needs_ve=board.ask())
    assert board.round() == ["shop: a plan needs you"]
    board.task("t-b", plan="t-plan", needs_ve=board.ask(50))       # it needs him already: not a new beginning
    assert board.round() == []
    board.task("t-a", plan="t-plan")
    assert board.round() == []


def test_plan_notice_begins_again_after_the_answer(board):
    board.task("t-plan", mode="plan", needs_ve=board.ask(100))
    board.round()
    board.task("t-plan", mode="plan")
    assert board.round() == []
    board.task("t-plan", mode="plan", needs_ve=board.ask(5))
    assert board.round() == ["shop: a plan needs you"]


def test_plan_notice_finish_once_never_for_abandoned_or_old(board):
    now = time.time()
    board.task("t-plan", mode="plan", status="done", finished=webparts.iso(now - 5))
    board.task("t-gone", mode="plan", status="abandoned", finished=webparts.iso(now - 5))
    board.task("t-long", mode="plan", status="done", finished=webparts.iso(now - 2 * 86400))
    board.task("t-task", status="done", finished=webparts.iso(now - 5))
    assert board.round() == ["shop: a plan is finished"]
    assert board.round() == []


def test_plan_notice_a_task_without_a_plan_has_none(board):
    board.task("t-alone", needs_ve=board.ask())
    assert board.round() == []


def test_plan_notice_off_marks_and_never_tells_later(board):
    board.on = False
    board.task("t-plan", mode="plan", needs_ve=board.ask())
    assert board.round() == []
    board.on = True
    assert board.round() == []


def test_plan_notice_no_task_text_leaves(board):
    board.task("t-plan", mode="plan", needs_ve=board.ask(), repo="/x/sh\u202eop\n")
    with mock.patch.object(plan_notice.names, "ref", return_value="P7"):
        assert board.round() == ["shop: plan P7 needs you"]


def test_plan_notice_a_failing_post_or_crash_never_repeats(board):
    board.task("t-plan", mode="plan", needs_ve=board.ask())
    with pytest.raises(OSError):
        plan_notice.notify_round(board.root, post=mock.Mock(side_effect=OSError))
    assert board.round() == []


def test_plan_notice_goes_through_the_existing_paths(board):
    """The default post is `termnotify.post`: the desktop's notice and the phone's."""
    board.task("t-plan", mode="plan", needs_ve=board.ask())
    with mock.patch.object(termnotify.ntfy, "notify") as phone, mock.patch.object(termnotify, "osascript") as desk:
        plan_notice.notify_round(board.root)
    assert phone.call_args[0][0] == "shop: a plan needs you"
    assert desk.call_args[0][0][-1] == "shop: a plan needs you"


def test_plan_notice_is_the_only_one_for_a_finish():
    assert "plan_finished" not in overview_feed.NOTIFY


def test_plan_notice_round_paces_and_survives():
    t = [0.0]
    r = plan_notice.Round(clock=lambda: t[0])
    with mock.patch.object(plan_notice, "notify_round", side_effect=ValueError("x")) as n, \
            mock.patch.object(termnotify, "enabled", return_value=True):
        r.round()
        r.round()
        assert n.call_count == 1
        t[0] = plan_notice.EVERY
        r.round()
        assert n.call_count == 2


def test_plan_notice_runs_in_the_boards_loop():
    import threading
    seen = threading.Event()
    plans = mock.Mock()
    plans.round.side_effect = lambda: seen.set()
    done = termnotify.start_loop(0.01, *[mock.Mock() for _ in range(5)], plans=plans)
    try:
        assert seen.wait(5)
    finally:
        done.set()
