# -*- coding: utf-8 -*-
"""A repo gone quiet (`termidle`): when it counts as quiet, done / waiting, one notification per episode (board
restart, pane restart, rename, flapping, clock jumps, rate limit, off switches), and the state in the panes poll.
Nothing here runs osascript; pane dirs are files in a temp home, a harmless process plays every host."""
import json
import os
import shlex
import shutil
import subprocess
from unittest import mock

from term_helpers import key_of
from test_term_waiting import WaitBase

from ccbridge import (config, eureka_store, jobs, tasks, termidle, termnotify, termpoll, termrestart, termscan,
                      termsess, webruns)

BACKGROUND = termrestart._background                             # the real one: IdleBase fakes it


class IdleBase(WaitBase):
    def setUp(self):
        super().setUp()
        self.wall, self.mono, self.calls, self.bg = [1e9], [5000.0], [], {}
        for p in (mock.patch.object(termrestart, "_background", lambda d: self.bg.get(str(d), "")),
                  mock.patch.object(termidle, "_states", {}), mock.patch("time.time", lambda: self.wall[0]),
                  mock.patch.object(termnotify, "osascript", side_effect=AssertionError("real osascript"))):
            p.start()
            self.addCleanup(p.stop)
        self.repo = self.make_repo("my-repo")
        self.w = self.watcher()

    def make_repo(self, name):
        p = self.tmp / "repos" / name
        p.mkdir(parents=True)
        return str(p)

    def watcher(self):
        return termidle.Watcher(run=self.calls.append, clock=lambda: self.wall[0], mono=lambda: self.mono[0])

    def open(self, pane=1, repo=None):
        repo = repo or self.repo
        d = self.pane(key_of(repo), pane, repo)
        self.hook(d, "start")
        return d

    def turn(self, d, last=""):
        self.step(1, look=False)
        self.hook(d, "prompt")
        self.step()
        self.hook(d, "stop", {"last_assistant_message": last})

    def step(self, secs=15, look=True):
        self.wall[0] += secs
        self.mono[0] += secs
        return self.w.round() if look else []

    def wait(self, secs=150):
        return [m for _ in range(secs // 15) for m in self.step()]

    def state(self, repo=None):
        return termidle.states().get(key_of(repo or self.repo))

    def task(self, status="new", job=None, repo=None, **kw):
        t = tasks.new_task("T", repo=repo or self.repo, **kw)
        t.update(status=status)
        if job:
            t.add_job(self.job(job, task=t.id))
        return t

    def job(self, status, **kw):
        j = jobs.new_job("J", "claude", **kw)
        self.set_job(j, status)
        return j

    def set_job(self, j, status):
        j.update(status=status)


class TestQuiet(IdleBase):
    def test_done_after_quiet_for_once(self):
        d = self.open()
        self.turn(d)
        self.assertEqual(self.wait(120), [])                    # quiet since the first look after the stop
        self.assertIsNone(self.state())
        self.assertEqual(self.step(), ["my-repo: done, nothing left running"])
        self.assertEqual(self.state(), {"kind": "done", "since": self.wall[0] - 120, "open_tasks": 0,
                                        "open_reqs": 0, "asks": False})
        self.assertEqual(self.wait(3600), [])
        self.assertEqual(self.calls, [termnotify.argv("my-repo: done, nothing left running")])

    def test_waiting_counts_open_tasks_not_plans_nor_finished(self):
        d = self.open()
        self.task("held")
        self.task("new", job="done")
        self.task("done")
        self.task("abandoned")
        self.task("new", mode="plan")
        self.task("held", repo=self.make_repo("other"))
        self.turn(d)
        self.assertEqual(self.wait(), ['my-repo: nothing runs and the orchestrator has not continued (2 open tasks): type "tiếp tục" in its pane'])
        self.assertEqual((self.state()["kind"], self.state()["open_tasks"]), ("waiting", 2))
        self.assertEqual(termidle.text("r", "waiting", 1), 'r: nothing runs and the orchestrator has not continued (1 open task): type "tiếp tục" in its pane')

    def test_not_quiet_while_anything_runs(self):
        d, d2 = self.open(1), self.open(7)
        self.turn(d)
        self.hook(d2, "prompt")                                  # another pane's turn
        self.assertEqual(self.wait(300), [])
        self.hook(d2, "substart", {"agent_id": "a"})
        self.hook(d2, "stop")                                    # its turn ended, a subagent runs on
        self.assertEqual(self.wait(300), [])
        self.bg[str(d2)] = "background command running"
        self.hook(d2, "substop", {"agent_id": "a"})
        self.assertEqual(self.wait(300), [])
        self.bg.clear()
        q = self.task("queued")
        self.assertEqual(self.wait(300), [])
        q.update(status="done")
        with mock.patch.object(jobs.Job, "status", lambda j, m=None: j.meta["status"]), \
                mock.patch("ccbridge.webruns._alive", lambda pid: True):
            t = self.task("new", job="running")
            self.assertEqual(self.wait(300), [])
            self.set_job(t.last_job, "done")
            sub = os.path.join(self.repo, "sub")
            os.mkdir(sub)
            j = self.job("running", cwd=sub)                     # a job without a task, in the repo's folder
            self.assertEqual(self.wait(300), [])
            self.set_job(j, "done")
        req = {"id": "REQ-1", "repo": self.repo, "state": "working"}
        (self.home / "eureka").mkdir()
        with mock.patch.object(eureka_store, "all_reqs", lambda **_: [req]):
            self.assertEqual(self.wait(300), [])
            req["state"] = "completed"
            self.assertEqual(self.wait(), ['my-repo: nothing runs and the orchestrator has not continued (1 open task): type "tiếp tục" in its pane'])

    def test_dead_job_recorded_running_is_not_activity(self):
        d = self.open()
        t = self.task("new", job="running")
        t.last_job.update(runner_pid=2 ** 22 + 5, created_ts=1.0)
        self.turn(d)
        self.assertEqual(self.wait(), ['my-repo: nothing runs and the orchestrator has not continued (1 open task): type "tiếp tục" in its pane'])

    def test_no_hook_record_and_unreadable_process_list_are_unknown(self):
        d = self.open(1)
        d2 = self.pane(key_of(self.repo), 2, self.repo)          # a pane from before the hooks
        self.turn(d)
        self.assertEqual(self.wait(300), [])
        self.assertIn(key_of(self.repo), termidle.states())
        self.hook(d2, "start")
        self.bg[str(d)] = "process list unavailable"
        self.hook(d, "idle")
        self.assertEqual(self.wait(300), [])
        self.bg.clear()
        self.assertEqual(len(self.wait()), 1)
        self.bg[str(d)] = "process list unavailable"
        self.hook(d, "idle")                                     # its record changed: ps is asked again and fails
        self.wait(30)
        self.bg.clear()
        self.assertEqual(self.wait(300), [])                     # no activity was seen: the same episode

    def test_shell_pane_and_exited_pane_do_not_count(self):
        self.pane(key_of(self.repo), 0, self.repo)
        self.pane(key_of(self.repo), 1, self.repo, running=False)
        self.assertEqual(self.wait(300), [])
        self.assertEqual(termidle.states(), {})

    def test_open_question_is_waiting_and_a_given_permission_is_activity(self):
        d = self.open()
        self.hook(d, "prompt")
        self.step()
        self.hook(d, "perm")
        self.assertEqual(self.wait(), ["my-repo: waiting for you (a question is open, nothing running)"])
        self.assertEqual((self.state()["kind"], self.state()["open_tasks"]), ("waiting", 0))
        self.step(1, look=False)
        (d / "input.json").write_text(json.dumps({"at": self.wall[0], "draft": False, "sent": self.wall[0]}))
        self.assertEqual(self.wait(300), [])                     # allowed: the turn goes on, no hook says so
        self.assertIsNone(self.state())
        self.hook(d, "stop", {"last_assistant_message": "Shall I push?"})
        self.assertEqual(len(self.wait()), 1)
        self.assertEqual(self.state()["kind"], "waiting")

    def test_draft_in_the_pane_is_no_activity(self):
        d = self.open()
        self.turn(d)
        (d / "input.json").write_text(json.dumps({"at": self.wall[0], "draft": True}))
        self.assertEqual(len(self.wait()), 1)

    def test_text_never_from_claude_and_sanitised(self):
        d = self.open(1, self.make_repo('-e "x\n' + "y" * 80))
        self.turn(d, "CLAUDE-SAYS-THIS")
        self.wait()
        self.assertEqual(self.calls[0][-2:], ["--", ('-e "x' + "y" * 80)[:60] + ": done, nothing left running"])


class TestEpisodes(IdleBase):
    def test_episode_board_restart_repeats_nothing(self):
        d = self.open()
        self.turn(d)
        self.assertEqual(len(self.wait()), 1)
        self.step(60, look=False)
        self.w = self.watcher()                                  # the board server restarts
        self.assertEqual(self.wait(600), [])
        self.assertEqual(self.state()["kind"], "done")           # the page still learns it
        self.turn(d)
        self.assertEqual(len(self.wait()), 1)                    # a new episode

    def test_episode_restart_of_the_pane_repeats_nothing(self):
        d = self.open()
        self.turn(d)
        self.assertEqual(len(self.wait()), 1)
        (d / "state.json").rename(d / "state.off")
        self.step()
        self.assertEqual(termidle.states(), {})
        (d / "state.off").rename(d / "state.json")
        (d / "activity.json").unlink()                           # termsess.start
        self.step()
        self.hook(d, "start")
        self.assertEqual(self.wait(600), [])

    def test_opened_pane_without_a_turn_says_nothing(self):
        self.wait(60)
        self.open()
        self.assertEqual(self.wait(600), [])

    def test_episode_between_two_turns_and_two_jobs_does_not_flap(self):
        d = self.open()
        for _ in range(5):
            self.turn(d)
            self.assertEqual(self.wait(105), [])
        self.assertEqual(len(self.wait()), 1)
        self.step(1, look=False)
        self.hook(d, "prompt")                                   # a turn that starts and ends between two looks
        self.hook(d, "stop")
        self.assertEqual(self.wait(120), [])
        self.assertEqual(len(self.wait(30)), 1)
        self.task("new", job="done")                             # so does a job
        self.assertEqual(self.wait(120), [])
        self.assertEqual(len(self.wait(30)), 1)
        self.assertEqual(self.wait(600), [])

    def test_many_turns_of_one_pane_never_renew_another_panes_old_turn(self):
        d, d2 = self.open(1), self.open(2)
        self.turn(d2)
        for _ in range(70):
            self.turn(d)
        self.assertEqual(len(self.wait()), 1)
        self.assertEqual(self.wait(600), [])

    def test_clock_jumps(self):
        d = self.open()
        self.turn(d)
        self.step()
        self.wall[0] += 86400
        self.assertEqual(self.wait(60), [])                      # a clock set forward ends no wait
        self.wall[0] -= 2 * 86400
        self.assertEqual(len(self.wait()), 1)                    # set back: nor does it hold one up
        self.assertEqual(self.wait(600), [])

    def test_rename_mid_episode_and_deleted_repo(self):
        d = self.open()
        self.turn(d)
        self.assertEqual(len(self.wait()), 1)

        def move(d, old, name):
            new = os.path.join(os.path.dirname(old), name)
            os.rename(old, new)
            self.step()                                          # the pane still names the old folder
            self.assertEqual(termidle.states(), {})
            nd = termsess.pane_path(key_of(new), 1)
            shutil.move(str(d), str(nd))
            (nd / "started.json").write_text(json.dumps({"key": key_of(new), "pane": 1, "repo": new}))
            return nd, new
        d, new = move(d, self.repo, "renamed")
        self.assertEqual(self.wait(600), [])                     # the same episode
        self.assertEqual(self.state(new)["kind"], "done")
        self.turn(d)
        self.step(60)
        d, new = move(d, new, "again")
        self.assertEqual(self.wait(), ["again: done, nothing left running"])     # renamed before it was said
        self.turn(d)
        shutil.rmtree(new)
        self.assertEqual(self.wait(), [])
        self.assertEqual(termidle.states(), {})
        (d / "state.json").unlink()                              # kept while its pane runs, then forgotten
        self.wait(int(termidle.FORGET) + 30)
        self.assertEqual((self.w.repos, self.w.turns), ({}, {}))

    def test_many_repos_each_once_one_failure_stops_no_other(self):
        ds = [self.open(1, self.make_repo(f"r{i}")) for i in range(12)]
        self.w.run = mock.Mock(side_effect=[OSError("no osascript")] + [None] * 20)
        for d in ds:
            self.hook(d, "prompt")
        self.step(1)
        self.step()
        for d in ds:
            self.hook(d, "stop")
        real = termidle.Watcher._look

        def look(w, r, who, panes, work):
            if [p[0] for p in panes] == [str(ds[3])]:
                raise ValueError("boom")
            return real(w, r, who, panes, work)
        with mock.patch.object(termidle.Watcher, "_look", look), mock.patch("sys.stderr"), \
                mock.patch.object(self.w, "work", side_effect=termidle.Work) as work:
            got = self.wait()
            self.assertEqual(work.call_count, 10)                # the task files: once per look, not per repo
        self.assertEqual(sorted(got), sorted(f"r{i}: done, nothing left running" for i in range(12) if i != 3))
        self.assertEqual(len(self.wait()), 1)                    # r3, once it can be read again

    def test_rate_limit_holds_back_not_drops(self):
        d = self.open()
        with mock.patch.object(termidle, "QUIET_FOR", 15.0):
            self.turn(d)
            self.assertEqual(len(self.wait(30)), 1)
            self.turn(d)
            self.assertEqual(self.wait(30), [])
            self.assertEqual(len(self.wait(60)), 1)
            self.assertEqual(self.wait(300), [])

    def test_off_switches(self):
        self.assertIs(config.DEFAULTS["term_notify_idle"], True)
        d = self.open()
        for key in ("term_notify_idle", "term_notify"):
            (self.home / "config.json").write_text(json.dumps({key: False}))
            self.turn(d)
            self.assertEqual(self.wait(), [])
            self.assertEqual(self.state()["kind"], "done")       # the page's state goes on
            (self.home / "config.json").write_text("{}")
            self.assertEqual(self.wait(), [])                    # back on: what is quiet now counts as seen
            self.turn(d)
            self.assertEqual(len(self.wait()), 1)
        (self.home / "config.json").write_text(json.dumps({"term_notify_idle": False}))
        self.assertTrue(termnotify.enabled())                    # the question notification stays on
        (self.home / "config.json").write_text(json.dumps({"term_notify_idle": "no"}))
        with self.assertRaises(SystemExit):
            config.load()

    def test_background_is_asked_once_per_hook_record(self):
        d, seen = self.open(), []
        with mock.patch.object(termrestart, "_background", lambda p: seen.append(p) or ""):
            self.turn(d)
            self.wait(600)
            self.assertEqual(len(seen), 1)

    def test_loop_runs_both_rounds(self):
        import threading
        ran = threading.Event()
        bad, good = mock.Mock(), mock.Mock()
        bad.round.side_effect = RuntimeError("the questions' round fails")
        good.round.side_effect = ran.set
        with mock.patch("sys.stderr"):
            done = termnotify.start_loop(every=0.01, notifier=bad, idle=good, awake=mock.Mock(), closed=mock.Mock())
            self.assertTrue(ran.wait(5))
            done.set()


class TestReview(IdleBase):
    """Round 2: the independent review's findings F1-F7."""
    def req(self, state):
        p = self.home / "eureka" / "reqs" / "REQ-1"
        p.mkdir(parents=True, exist_ok=True)
        (p / "req.json").write_text(json.dumps({"id": "REQ-1", "repo": self.repo, "state": state}))

    def restarted(self, d, **extra):
        """The pane's session ends and ccbridge starts it again with a message of its own."""
        rec = json.loads((d / "started.json").read_text())
        (d / "started.json").write_text(json.dumps(dict(rec, own_turn=True, **extra)))
        (d / "activity.json").unlink()
        self.hook(d, "start", {"source": "resume"})
        self.step()

    def test_f1_own_first_turn_repeats_nothing_the_next_turn_does(self):
        d = self.open()
        self.turn(d)
        self.assertEqual(len(self.wait()), 1)
        self.restarted(d)
        self.turn(d)                                             # seen running
        self.assertEqual(self.wait(600), [])
        self.assertEqual(self.state()["kind"], "done")
        self.restarted(d)
        self.hook(d, "prompt")                                   # between two looks
        self.hook(d, "stop")
        self.assertEqual(self.wait(600), [])
        self.turn(d)                                             # Ve's own prompt
        self.assertEqual(len(self.wait()), 1)
        self.restarted(d)
        self.turn(d)
        self.step(1, look=False)
        self.hook(d, "prompt")                                   # the own turn, then another, between two looks
        self.hook(d, "stop")
        self.assertEqual(len(self.wait()), 1)

    def test_f1_own_turn_that_did_work_or_interrupts_an_unsaid_spell_is_said(self):
        d = self.open()
        self.turn(d)
        self.restarted(d)                                        # restarted before the spell was said
        self.turn(d)
        self.assertEqual(len(self.wait()), 1)

        def agent():
            self.hook(d, "substart", {"agent_id": "a"})
            self.step()
            self.hook(d, "substop", {"agent_id": "a"})
        t = self.task("new")
        self.wait()
        for work in (lambda: self.task("new", job="done"), lambda: t.update(status="done"),
                     lambda: self.req("completed"), agent):
            self.restarted(d)
            self.hook(d, "prompt")
            self.step()
            work()
            self.hook(d, "stop")
            self.assertEqual(len(self.wait()), 1)
            self.assertEqual(self.wait(300), [])
        self.restarted(d)
        self.hook(d, "prompt")
        self.hook(d, "stop")
        self.bg[str(d)] = "background command running"
        self.step()
        self.bg.clear()
        self.assertEqual(len(self.wait()), 1)

    def test_f1_another_panes_turn_beside_an_own_turn_arms(self):
        d, d2 = self.open(1), self.open(2)
        self.turn(d)
        self.assertEqual(len(self.wait()), 1)
        self.restarted(d)
        self.hook(d, "prompt")
        self.turn(d2)
        self.hook(d, "stop")
        self.assertEqual(len(self.wait()), 1)

    def test_f1_started_json_marks_a_session_that_begins_with_our_message(self):
        from term_helpers import CAT, stop_all_hosts
        self.addCleanup(stop_all_hosts, self.home)
        key = key_of(self.repo)

        def command(repo, pane, *, fresh=False, restart=None, **kw):
            return CAT(repo, pane, fresh=fresh)
        for restart, own in ((None, None), ({"mode": "resume"}, None), ({"mode": "resume", "message": "m"}, True),
                             ({"mode": "summary", "handoff": "h"}, True)):
            with mock.patch.object(termsess, "pane_command", command):
                termsess.start(key, self.repo, 1, restart=restart)
            rec = json.loads((termsess.pane_path(key, 1) / "started.json").read_text())
            self.assertEqual(rec.get("own_turn"), own, restart)
            termsess.stop(key, 1)

    def test_f2_work_beside_an_open_dialog_is_not_quiet(self):
        d = self.open()
        for event in ("perm", "askq", "elicit", "wait"):
            self.hook(d, "prompt")
            self.hook(d, "substart", {"agent_id": "a"})
            self.hook(d, event)
            self.assertEqual((self.wait(300), self.state()), ([], None), event)
            self.bg[str(d)] = "background command running"
            self.hook(d, "substop", {"agent_id": "a"})
            self.assertEqual((self.wait(300), self.state()), ([], None), event)
            self.bg.clear()
            self.assertEqual(self.wait(), ["my-repo: waiting for you (a question is open, nothing running)"], event)

    def test_f3_open_req_is_waiting_not_done(self):
        d = self.open(7)
        for state in ("submitted", "input_required"):
            self.req(state)
            self.turn(d)
            self.assertEqual(self.wait(), ['my-repo: nothing runs and the orchestrator has not continued (1 open request): type "tiếp tục" in its pane'])
            self.assertEqual((self.state()["kind"], self.state()["open_tasks"]), ("waiting", 0))
        self.req("completed")
        self.turn(d)
        self.assertEqual(self.wait(), ["my-repo: done, nothing left running"])
        self.assertEqual(termidle.text("r", "waiting", 2, 1),
                         'r: nothing runs and the orchestrator has not continued (2 open tasks, 1 open request): type "tiếp tục" in its pane')

    def test_f4_agent_needs_input_is_an_open_dialog_until_answered(self):
        d = self.open()
        self.hook(d, "prompt")
        self.step()
        self.hook(d, "wait")
        self.assertEqual(self.wait(), ["my-repo: waiting for you (a question is open, nothing running)"])
        self.step(1, look=False)
        (d / "input.json").write_text(json.dumps({"at": self.wall[0], "draft": False, "sent": self.wall[0]}))
        self.assertEqual((self.wait(300), self.state()), ([], None))     # answered: the turn goes on
        self.hook(d, "stop")
        self.assertEqual(self.wait(), ["my-repo: done, nothing left running"])

    def test_f5_clock_set_back_behind_the_boards_start(self):
        d = self.open()
        self.turn(d)
        self.assertEqual(len(self.wait()), 1)
        self.wall[0] -= 7200
        self.hook(d, "prompt")
        self.hook(d, "stop")
        self.assertEqual(len(self.wait()), 1)
        self.wall[0] -= 7200                                     # the last turn is now in the future
        self.w = self.watcher()                                  # a board restart still repeats nothing
        self.assertEqual(self.wait(600), [])

    def test_f6_folder_away_for_long_repeats_nothing(self):
        d = self.open()
        self.turn(d)
        self.assertEqual(len(self.wait()), 1)
        away = self.repo + "-away"
        os.rename(self.repo, away)
        self.wait(1800)
        os.rename(away, self.repo)
        self.assertEqual(self.wait(600), [])
        self.assertEqual(self.state()["kind"], "done")
        os.rename(self.repo, away)
        os.mkdir(self.repo)                                      # another folder at the same path (a new clone)
        self.assertEqual(self.wait(600), [])
        os.rmdir(self.repo)
        self.step()
        self.turn(d)                                             # a turn while the folder is away is said once it is back
        self.wait(300)
        os.rename(away, self.repo)
        self.assertEqual(len(self.wait()), 1)

    def test_f6_stopped_pane_opened_again_says_nothing(self):
        d = self.open()
        self.turn(d)
        self.wait(30)
        st = (d / "state.json").read_text()
        (d / "state.json").unlink()                              # stopped before its spell was said
        self.wait(600)
        (d / "activity.json").unlink()
        (d / "state.json").write_text(st)
        self.hook(d, "start")
        self.assertEqual(self.wait(600), [])

    def test_f7_control_and_bidi_characters_are_dropped(self):
        bad = "\x00\x1f\x7f\x80\x85\x9b\x9f\u061c\u200e\u200f\u2028\u2029\u202a\u202e\u2066\u2069\ud800"
        for ch in bad:
            self.assertEqual(termnotify.clean(f"a{ch}b"), "ab", hex(ord(ch)))
        self.assertEqual(termnotify.clean("dự-án 日本 \u00a0é"), "dự-án 日本 \u00a0é")
        self.assertEqual(termnotify.clean(bad), "repo")


class TestRealBackground(IdleBase):
    """`termrestart._background` itself (with `termscan`) on a faked `ps` output."""
    def setUp(self):
        super().setUp()
        self.ps = []                                             # the commands under the pane's claude (pid 500)
        fake = mock.Mock(wraps=subprocess, SubprocessError=subprocess.SubprocessError)
        fake.run = mock.Mock(side_effect=self.run_ps)
        for p in (mock.patch.object(termrestart, "_background", BACKGROUND), mock.patch.object(termscan, "subprocess", fake)):
            p.start()
            self.addCleanup(p.stop)
        self.d = self.open()
        st = json.loads((self.d / "state.json").read_text())
        (self.d / "state.json").write_text(json.dumps(dict(st, child_pid=500)))

    def run_ps(self, argv, **kw):
        self.assertEqual(argv[0], "ps")
        rows = ["1 0 /sbin/launchd", "500 1 claude"]
        for i, cmd in enumerate(self.ps):                        # as Claude Code runs a Bash / Monitor command
            shell = ("/bin/zsh -c source /Users/v/.claude/shell-snapshots/snapshot-zsh-1-a.sh 2>/dev/null || true && "
                     f"eval {shlex.quote(cmd)} < /dev/null && pwd -P >| /tmp/claude-1-cwd")
            rows += [f"{600 + i} 500 {shell}", f"{700 + i} {600 + i} {cmd}"]
        return subprocess.CompletedProcess(argv, 0, "\n".join(rows) + "\n", "")

    def test_only_its_own_watch_goes_quiet_and_notifies(self):
        self.ps = ["/Users/v/ccbridge/bin/ccbridge watch 2>&1"]
        self.turn(self.d)
        self.assertEqual(self.wait(), ["my-repo: done, nothing left running"])
        self.assertEqual(self.state()["kind"], "done")
        self.assertEqual(self.wait(600), [])
        self.assertEqual(termscan.subprocess.run.call_count, 1)

    def test_other_work_beside_the_watch_is_not_quiet(self):
        watch = "/Users/v/ccbridge/bin/ccbridge watch 2>&1"
        for other in ([watch, "make all"], [watch + " | tee x"], ["make all"]):
            self.ps = other
            self.turn(self.d)
            self.assertEqual((self.wait(600), self.state()), ([], None), other)
        self.ps = [watch]                                        # the other command ended, the watch stays
        self.assertEqual(self.wait(), ["my-repo: done, nothing left running"])


class TestPollState(IdleBase):
    def poll(self):
        key = key_of(self.repo)
        with mock.patch("ccbridge.termctx.pane_entry", lambda *a: {}):
            code, doc = termpoll.panes_answer(key, lambda k: self.repo)
        self.assertEqual(code, 200)
        return json.loads(json.dumps(doc))["quiet"]

    def test_poll_state_of_every_repo(self):
        key, other = key_of(self.repo), self.make_repo("other")
        self.assertEqual(self.poll(), {key: None})               # no look yet
        d, d2 = self.open(), self.open(1, other)
        self.task("held")
        self.hook(d2, "prompt")
        self.turn(d)
        self.wait()
        self.assertEqual(self.poll(), {key: {"kind": "waiting", "since": self.wall[0] - 135, "open_tasks": 1,
                                             "open_reqs": 0, "asks": False},
                                       key_of(other): None})
        self.hook(d, "prompt")
        self.step()
        self.assertEqual(self.poll(), {key: None, key_of(other): None})


class TestCount(IdleBase):
    def test_repo_idle_badge_runs_json_counts_quiet_repos_without_a_question(self):
        root = self.tmp / "no-runs"

        def counts():
            doc = webruns.runs_doc(root)
            return doc["terminal_waiting"], doc["terminal_quiet"]
        other = self.make_repo("other")
        a, b = self.open(), self.open(repo=other)
        self.turn(a)
        self.turn(b)
        self.assertEqual(counts(), (0, 0))                       # not quiet for long enough yet
        self.wait()
        self.assertEqual(counts(), (0, 2))
        self.hook(b, "stop", {"last_assistant_message": "Which one?"})
        self.assertEqual(counts(), (1, 1))                       # a question counts once, as a question
        self.hook(a, "prompt")
        self.step()
        self.assertEqual(counts(), (1, 0))
