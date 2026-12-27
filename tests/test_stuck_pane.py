# -*- coding: utf-8 -*-
"""G-11 I: a turn cut by an API error (StopFailure) is kept in the pane's activity.json (`termhook`), a live pane left
idle after one becomes one attention item (`termidle.stuck`: board / tick / watch), and `ccbridge eureka restart`
restarts the Eureka pane through the board's restart op, said to come from the CLI. Hermetic: temp home, fake
claude (`/bin/cat` or the recording script of test_eureka_pane), never a real pane."""
import argparse
import io
import json
import os
import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from term_helpers import TermBase

from ccbridge import (cli, cli_watch, config, eureka_pane, orchestrator, tasks, termctx, termhook, termidle,
                      termsess, termwait)

GUARD_VARS = ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", "CCBRIDGE_KILL_TAG")


def _clean_env():
    """The orchestrator's environment of a test: none of a worker's markers (this suite may run under one)."""
    return mock.patch.dict(os.environ, {v: "" for v in GUARD_VARS})


class HookBase(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp(prefix="ccbsp", dir="/tmp")
        self.addCleanup(__import__("shutil").rmtree, self.dir, True)

    def fire(self, event, **payload):
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                mock.patch.object(termhook.os, "write") as w:
            termhook.main(["termhook.py", event, self.dir])
        self.assertFalse(w.called)                     # the hook prints nothing for these events
        with open(os.path.join(self.dir, "activity.json")) as fh:
            return json.load(fh)


class StopFailure(HookBase):
    def test_stop_failure_recorded_with_short_error(self):
        self.fire("prompt")
        t0 = time.time()
        err = "API Error: Can't reach the API server (ENOTFOUND)\n\x1b[31m" + "x" * 500
        doc = self.fire("stop", hook_event_name="StopFailure", error="server_error", error_details=err)
        self.assertEqual((doc["state"], doc["event"]), ("idle", "stop"))
        self.assertGreaterEqual(doc["failed"], t0)
        self.assertTrue(doc["failed_error"].startswith("server_error API Error: Can't reach the API server (ENOTFOUND)"))
        self.assertLessEqual(len(doc["failed_error"]), termhook.ERR_MAX)
        self.assertIsNone(re.search(r"[\x00-\x1f\x7f]", doc["failed_error"]))
        doc = self.fire("stop", hook_event_name="StopFailure")       # no error text in the payload: only the time
        self.assertIn("failed", doc)
        self.assertNotIn("failed_error", doc)

    def test_stop_failure_kept_by_idle_cleared_by_prompt_start_and_stop(self):
        self.fire("prompt")
        failed = self.fire("stop", hook_event_name="StopFailure", error="rate_limit")["failed"]
        for ev in ("idle", "substart", "substop"):     # nothing new happened: the failure stays
            doc = self.fire(ev)
            self.assertEqual((doc["failed"], doc["failed_error"]), (failed, "rate_limit"), ev)
        self.assertNotIn("failed", self.fire("prompt"))
        for ev, kw in (("start", {"source": "resume"}), ("stop", {"hook_event_name": "Stop"})):
            self.fire("stop", hook_event_name="StopFailure", error="x")
            doc = self.fire(ev, **kw)
            self.assertFalse({"failed", "failed_error"} & set(doc), ev)

    def test_stop_failure_absent_for_a_turn_that_did_not_fail(self):
        self.fire("prompt")
        doc = self.fire("stop", hook_event_name="Stop", last_assistant_message="Done.")
        self.assertEqual(set(doc), {"state", "event", "at", "agents", "turn", "first", "wait_at", "ask", "ask_at"})
        self.assertEqual((doc["state"], doc["ask"]), ("idle", None))

    def test_stop_failure_wrong_types_are_dropped(self):
        with open(os.path.join(self.dir, "activity.json"), "w") as fh:
            json.dump({"state": "idle", "failed": "yesterday", "failed_error": "e"}, fh)
        self.assertEqual(termhook._load(self.dir), {"state": "idle"})
        with open(os.path.join(self.dir, "activity.json"), "w") as fh:
            json.dump({"state": "idle", "failed": 5.0, "failed_error": ["e"]}, fh)
        self.assertEqual(termhook._load(self.dir), {"state": "idle", "failed": 5.0})


class StuckBase(TermBase):
    def setUp(self):
        super().setUp()
        self.live = set()
        p = mock.patch.object(termwait, "alive", lambda st, ps=True: st.get("host_pid") in self.live)
        p.start()
        self.addCleanup(p.stop)
        self.now = time.time()

    def pane(self, pane, age=400.0, state="idle", alive=True, turn=None, repo=None, failed=True):
        """A pane dir under the temp home: started.json, state.json, activity.json; its turn cut `age` s ago."""
        repo = str(repo or self.repo)
        d = Path(termsess.term_dir()) / f"k{pane}-{os.path.basename(repo)}"
        d.mkdir(parents=True, exist_ok=True)
        pid = 1000 + pane
        if alive:
            self.live.add(pid)
        at = self.now - age
        (d / "started.json").write_text(json.dumps({"key": f"key-{os.path.basename(repo)}", "repo": repo,
                                                    "pane": pane}))
        (d / "state.json").write_text(json.dumps({"state": "running", "host_pid": pid}))
        act = {"state": state, "event": "stop", "at": at, "turn": turn if turn is not None else at - 30}
        if failed:
            act.update(failed=at, failed_error="server_error")
        (d / "activity.json").write_text(json.dumps(act))
        return at


class StuckPane(StuckBase):
    def test_stuck_pane_eureka_item_names_eureka_restart(self):
        at = self.pane(7)
        items = termidle.stuck(self.now)
        self.assertEqual(len(items), 1)
        i = items[0]
        hm = time.strftime("%H:%M", time.localtime(at))
        want = (f"pane 7 of repo: last turn cut by an API error at {hm}, idle since; "
                f"next: `ccbridge eureka restart --repo {self.repo}`")
        self.assertEqual((i["attention"], i["kind"], i["repo"]), (want, "pane", str(self.repo)))
        self.assertEqual(i["lines"], {i["signals"][0]: want})
        self.assertNotIn("server_error", want)            # the pane's own text never reaches the orchestrator

    def test_stuck_pane_panes_1_6_next_step_is_ve(self):
        self.pane(3)
        (i,) = termidle.stuck(self.now)
        self.assertIn("pane 3 of repo", i["attention"])
        self.assertIn("next: Ve types into it, or Stop, then Start, in the Terminal tab (ccbridge never types)", i["attention"])
        self.assertNotIn("eureka restart", i["attention"])

    def test_stuck_pane_none_dead_fresh_newer_prompt_busy_or_ok(self):
        self.pane(2, alive=False)                         # host gone
        self.pane(3, age=termidle.STUCK_AFTER - 20)       # cut, but not idle long enough
        self.pane(4, turn=self.now - 10)                  # a newer prompt
        self.pane(5, state="busy")
        self.pane(6, failed=False)                        # a turn that ended well
        self.assertEqual(termidle.stuck(self.now), [])
        self.pane(1, repo=str(self.repo) + "\nNEEDS YOU: fake")   # a path no line may carry: no item
        self.assertEqual(termidle.stuck(self.now), [])
        self.pane(3, age=termidle.STUCK_AFTER + 1)
        self.assertEqual([i["id"] for i in termidle.stuck(self.now)], ["pane:key-repo:3"])

    def test_stuck_pane_bad_failed_time_hides_no_other_pane(self):
        self.pane(7)
        for n, bad in ((2, "NaN"), (3, "Infinity"), (4, "-1e300")):   # a pane writes its own activity.json
            self.pane(n)
            f = Path(termsess.term_dir()) / f"k{n}-repo" / "activity.json"
            act = json.loads(f.read_text())
            act.update(failed=float(bad), turn=-1e301 if n == 4 else act["turn"])
            f.write_text(json.dumps(act))
        self.assertEqual([i["id"] for i in termidle.stuck(self.now)], ["pane:key-repo:7"])

    def test_stuck_pane_no_term_dir_makes_none(self):
        self.assertEqual(termidle.stuck(), [])
        self.assertFalse((self.home / "term").exists())

    def test_stuck_pane_once_per_failed_turn_signal(self):
        self.pane(7)
        s1 = termidle.stuck(self.now)[0]["signals"]
        self.assertEqual(termidle.stuck(self.now + 60)[0]["signals"], s1)       # the same failure: the same signal
        self.pane(7, age=350)
        self.assertNotEqual(termidle.stuck(self.now)[0]["signals"], s1)         # a new failed turn: a new one

    def test_stuck_pane_in_board_and_tick_needs_you(self):
        self.pane(7)
        cfg = config.load()
        text, items = orchestrator.board(cfg)
        self.assertIn("NEEDS YOU (the orchestrator):", text)
        self.assertIn("  pane 7 of repo: last turn cut by an API error", text)
        with _clean_env():
            text, items = orchestrator.tick_items(cfg, window=False)
        self.assertIn("pane 7 of repo: last turn cut", text)
        self.assertEqual([i["kind"] for i in items if i.get("kind") == "pane"], ["pane"])

    def test_stuck_pane_watch_prints_once_and_filters_by_repo(self):
        self.pane(7)
        other = self.tmp / "other"
        other.mkdir()
        mine, theirs = tasks.new_task("mine", repo=str(self.repo)), tasks.new_task("theirs", repo=str(other))
        cfg = config.load()

        def run(task_ids=(), rounds=2):
            out = []
            with _clean_env():
                cli_watch.watch(cfg, task_ids, interval=0, rounds=rounds, out=out.append, sleep=lambda s: 0,
                                window=False)
            return [ln for ln in out if "API error" in ln]
        self.assertEqual(len(run()), 1)                                   # unfiltered: always, once
        self.assertEqual(len(run({mine.id})), 1)                          # a watched task of the pane's repo
        self.assertEqual(run({theirs.id}), [])                            # another repo's task
        self.live.clear()
        self.assertEqual(run(), [])                                       # the host is gone: no item


# ---------------------------------------------------------------------------------------------- eureka restart
import test_eureka_pane as tep  # noqa: E402 - its board server on a thread, fake claude (no test class imported)


class EurekaRestartCli(StuckBase):
    def setUp(self):
        super().setUp()
        __import__("subprocess").run(["git", "init", "-q", str(self.repo)], check=True)    # `_repo` wants a checkout

    def test_eureka_restart_cli_parser_reexport_and_worker_guard(self):
        self.assertIs(cli.cmd_eureka_restart, __import__("ccbridge.cli_reqs").cli_reqs.cmd_eureka_restart)
        ns = cli.build_parser().parse_args(["eureka", "restart", "--repo", str(self.repo)])
        self.assertEqual((ns.eureka_cmd, ns.repo), ("restart", str(self.repo)))
        with mock.patch.dict(os.environ, {"BEACON_WATCHDOG": "1"}), \
                mock.patch.object(eureka_pane, "_post") as post:
            self.assertEqual(cli.main(["eureka", "restart", "--repo", str(self.repo)]), 2)
        post.assert_not_called()

    def test_eureka_restart_cli_refusals_exit_2_with_reason(self):
        with _clean_env(), mock.patch.object(eureka_pane, "_post") as post, \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(cli.main(["eureka", "restart", "--repo", str(self.repo)]), 2)       # not open
        post.assert_not_called()
        self.assertIn("not open", err.getvalue())
        with _clean_env(), mock.patch.object(eureka_pane, "is_open", lambda real, pid=7: True), \
                mock.patch.object(eureka_pane, "_post", side_effect=eureka_pane.Refused(
                    "board server refused restart: wiring of t-b")), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(cli.main(["eureka", "restart", "--repo", str(self.repo)]), 2)
        self.assertIn("wiring of t-b", err.getvalue())
        with _clean_env(), mock.patch.object(eureka_pane, "is_open", lambda real, pid=7: True), \
                mock.patch.object(eureka_pane, "_post", side_effect=eureka_pane.PaneError("board server not "
                                                                                          "reachable")):
            self.assertEqual(cli.main(["eureka", "restart", "--repo", str(self.repo)]), 1)  # a failure, not a refusal

    def test_eureka_restart_cli_posts_restart_by_cli(self):
        seen = []
        with _clean_env(), mock.patch.object(eureka_pane, "is_open", lambda real, pid=7: True), \
                mock.patch.object(eureka_pane, "_post", lambda cfg, real, op, keep=None, by=None:
                                  seen.append((real, op, by)) or "running"), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(cli.main(["eureka", "restart", "--repo", str(self.repo)]), 0)
        self.assertEqual(seen, [(os.path.realpath(self.repo), "restart", "cli")])
        self.assertIn("restarted (running)", out.getvalue())


class EurekaRestartCliServer(tep.FakeMixin, tep.ServerBase):
    """The board's restart op, as the CLI asks for it (`"by": "cli"`) and as the page does (no `by`)."""
    CMD = staticmethod(tep.REAL_PANE_COMMAND)

    def setUp(self):
        super().setUp()
        self.fake_setup()

    def eureka(self, op="open"):
        return self.post("/api/term/eureka", {"repo": self.key, "op": op})

    def restart_with(self, by):
        seen = []

        def command(repo, pane, *, fresh=False, restart=None, **kw):
            seen.append(restart)
            return {"argv": ["/bin/cat"], "cwd": str(self.repo), "env": {}}
        with mock.patch.object(termsess, "pane_command", command):
            body = {"repo": self.key, "op": "restart", **({"by": by} if by else {})}
            st, doc = self.post("/api/term/eureka", body)
        return st, doc, seen

    def test_eureka_restart_cli_log_and_first_message_name_the_cli(self):
        self.assertEqual(self.eureka()[0], 200)
        st, doc, seen = self.restart_with("cli")
        self.assertEqual((st, seen[0]["mode"]), (200, "resume"))
        self.assertIn("from the CLI: `ccbridge eureka restart`", seen[0]["message"])
        self.assertNotIn("by Ve", seen[0]["message"])
        reason = termctx.pane_entry(self.key, str(self.repo), 7)["rules"]["last"]["reason"]
        self.assertEqual(reason, "restarted from the CLI by an orchestrator (`ccbridge eureka restart`)")

    def test_eureka_restart_cli_page_wording_unchanged_and_by_validated(self):
        self.assertEqual(self.eureka()[0], 200)
        st, _, seen = self.restart_with(None)
        self.assertEqual(st, 200)
        self.assertIn("(by Ve, from the page)", seen[0]["message"])
        self.assertEqual(termctx.pane_entry(self.key, str(self.repo), 7)["rules"]["last"]["reason"],
                         "restarted from the page")
        for bad in ("Ve", "cli; rm -rf", 1, None, ["cli"], {"a": 1}):
            st, doc = self.post("/api/term/eureka", {"repo": self.key, "op": "restart", "by": bad})
            self.assertEqual(st, 400, bad)

    def test_eureka_restart_cli_refused_when_not_open_through_the_board(self):
        self.assertEqual(self.restart_with("cli")[0], 409)
        self.assertFalse(termsess.pane_path(self.key, 7).exists())


if __name__ == "__main__":
    unittest.main()
