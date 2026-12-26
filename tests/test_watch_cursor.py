# -*- coding: utf-8 -*-
"""`ccbridge watch --once` and its per-pane cursor (`watch_cursor`): exit after the first batch, nothing printed twice
to one caller in one conversation, genuinely new events print, a new conversation (pane restart) prints what still
needs the orchestrator again. Hermetic: scratch CCBRIDGE_HOME, scripted tick rounds, no pane, no `ps`."""
import contextlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import tmp_owner  # noqa: E402
from ccbridge import (cli, cli_watch, config, eureka_ids, eureka_role, orch_base, orch_ident, orchestrator,  # noqa: E402
                      proctree, termsess, watch_cursor as wc, watch_round, webterm)

ME = "shop/p1"


def item(tid, signals, attention="", status="running"):
    return {"id": tid, "status": status, "attention": attention, "signals": list(signals), "waits_for_finish": False}


def merge(tid, seq):
    sig, line = f"merge:done:shop:{seq}", f"{tid}: merge_done: merged (seq {seq})"
    return {"id": tid, "status": "merge", "attention": line, "signals": [sig], "lines": {sig: line}, "kind": "merge",
            "waits_for_finish": False}


Q1 = item("t1", ["q:Q1"], "1 open question(s)")
V2 = item("t1", ["v:P2"], "1 candidate(s) to verify")
LINE_Q1 = "t1: open question Q1: `ccbridge questions t1`"
LINE_V2 = "t1: candidate P2 to verify: `ccbridge verify t1 P2 --accept|--reject`"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tmp_owner.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "ccb"
        self.envp = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)})
        self.envp.start()
        for var in ("CLAUDECODE", "BEACON_WATCHDOG", "CCBRIDGE_ORCH"):
            os.environ.pop(var, None)
        self.msgs = []                    # unread messages `orch_follow` returns (a fake store)

    def tearDown(self):
        self.envp.stop()
        self.tmp.cleanup()

    def cursor(self, conv="s:conv-a"):
        return wc.File(ME, conv)

    def run_watch(self, rounds_items, cursor=None, once=True, rounds=None, me="unknown"):
        """One watch over scripted tick rounds -> (rc, lines, tick calls)."""
        out, script, calls = [], list(rounds_items), []

        def tick(cfg, window=True):
            calls.append(1)
            return "board", script.pop(0) if script else []
        follow = lambda me_, mark, rd: (list(self.msgs), "mark")          # noqa: E731
        with mock.patch.object(orchestrator, "tick_items", side_effect=tick), \
                mock.patch.object(orchestrator, "orch_identity", return_value=me), \
                mock.patch.object(orchestrator, "orch_reader", return_value=object()), \
                mock.patch.object(orchestrator, "orch_follow", side_effect=follow), \
                mock.patch.object(orchestrator, "orch_pending", return_value=[]), \
                mock.patch.object(orchestrator, "orch_msg_line", side_effect=lambda m: f"msg {m['id']}: {m['text']}"):
            rc = cli_watch.watch({}, interval=0, rounds=rounds if rounds is not None else len(rounds_items) + 3,
                                 out=out.append, sleep=lambda s: None, once=once, cursor=cursor)
        return rc, out, len(calls)


class TestOnce(Base):
    def test_once_exits_right_after_first_batch(self):
        rc, out, calls = self.run_watch([[], [], [Q1, V2], [item("t2", ["q:Q9"])]], cursor=self.cursor())
        self.assertEqual((rc, out, calls), (0, [LINE_Q1, LINE_V2], 3))   # both lines of the round, then exit

    def test_once_prints_nothing_while_nothing_is_new(self):
        rc, out, calls = self.run_watch([[], [], []], rounds=3, cursor=self.cursor())
        self.assertEqual((rc, out, calls), (0, [], 3))

    def test_once_without_cursor_keeps_todays_behaviour(self):
        rc, out, _ = self.run_watch([[Q1]])               # Memory: a later watch would print it again
        rc2, out2, _ = self.run_watch([[Q1]])
        self.assertEqual((out, out2), ([LINE_Q1], [LINE_Q1]))

    def test_without_once_the_watch_goes_on(self):
        rc, out, calls = self.run_watch([[Q1], [V2], []], once=False, rounds=3, cursor=self.cursor())
        self.assertEqual((rc, out, calls), (0, [LINE_Q1, LINE_V2], 3))

    def test_once_flag_parsed_and_passed(self):
        args = cli.build_parser().parse_args(["watch", "--once"])
        self.assertTrue(args.once)
        self.assertFalse(cli.build_parser().parse_args(["watch"]).once)
        with mock.patch.object(cli_watch, "watch", return_value=0) as w, \
                mock.patch.object(orchestrator, "refuse_inside_worker"), \
                mock.patch.object(wc, "for_caller", return_value="CUR"):
            cli_watch.cmd_watch(args)
        self.assertEqual((w.call_args.kwargs["once"], w.call_args.kwargs["cursor"]), (True, "CUR"))


class TestCursor(Base):
    def test_cursor_rearm_prints_only_new_events(self):
        self.run_watch([[Q1]], cursor=self.cursor())
        rc, out, _ = self.run_watch([[Q1], [Q1, V2]], cursor=self.cursor())     # a new process, same caller
        self.assertEqual(out, [LINE_V2])

    def test_cursor_new_question_and_job_end_print(self):
        st1 = item("t1", ["state:failed:j1:"], "job ended (exit 1)", status="failed")
        self.run_watch([[Q1, st1]], cursor=self.cursor())
        st2 = item("t1", ["state:failed:j2:"], "job ended (exit 1)", status="failed")      # a new job ended
        _, out, _ = self.run_watch([[Q1, item("t1", ["q:Q2"]), st2]], cursor=self.cursor())
        self.assertEqual(len(out), 2)
        self.assertIn("open question Q2", out[0])
        self.assertIn("job ended", out[1])

    def test_cursor_new_merge_result_prints_old_does_not(self):
        self.run_watch([[merge("t1", 4)]], cursor=self.cursor())
        _, out, _ = self.run_watch([[merge("t1", 4)], [merge("t1", 5)]], cursor=self.cursor())
        self.assertEqual(out, ["t1: merge_done: merged (seq 5)"])

    def test_cursor_new_message_prints_old_does_not(self):
        self.msgs = [{"id": "m1", "text": "hi"}]
        _, out, _ = self.run_watch([[]], cursor=self.cursor(), me=ME)
        self.assertEqual(out, ["msg m1: hi"])
        self.msgs = [{"id": "m1", "text": "hi"}, {"id": "m2", "text": "again"}]
        _, out, _ = self.run_watch([[]], cursor=self.cursor(), me=ME)
        self.assertEqual(out, ["msg m2: again"])

    def test_cursor_candidate_gone_then_proposed_again_prints(self):
        t = [1000.0]
        with mock.patch.object(wc.time, "time", side_effect=lambda: t[0]):
            self.run_watch([[V2]], cursor=self.cursor())
            self.run_watch([[]], rounds=1, cursor=self.cursor())        # rejected: gone from the board
            t[0] += 5
            _, out, _ = self.run_watch([[V2]], rounds=1, cursor=self.cursor())   # a blip shorter than GONE_S
            self.assertEqual(out, [])
            self.run_watch([[]], rounds=1, cursor=self.cursor())
            t[0] += wc.GONE_S + 1
            self.run_watch([[]], rounds=1, cursor=self.cursor())
            _, out, _ = self.run_watch([[V2]], cursor=self.cursor())     # proposed again: a new candidate state
        self.assertEqual(out, [LINE_V2])

    def test_cursor_candidate_proposed_again_while_no_watch_runs_prints(self):
        def cand(ts):       # a board item as `orch_board` builds it: the candidate's proposal time in `pending`
            return dict(V2, pending=[{"id": "P2", "pending_ts": ts}])
        t = [1000.0]
        with mock.patch.object(wc.time, "time", side_effect=lambda: t[0]):
            _, out, _ = self.run_watch([[cand(1000.0)]], cursor=self.cursor())
            self.assertEqual(out, [LINE_V2])
            t[0] += 5               # the pane rejects P2 in its turn, the worker proposes it again: no watch ran
            _, out, _ = self.run_watch([[cand(1600.0)]], cursor=self.cursor())
            self.assertEqual(out, [LINE_V2])
            _, out, _ = self.run_watch([[cand(1600.0)]], rounds=2, cursor=self.cursor())   # same proposal: once
        self.assertEqual(out, [])

    def test_cursor_board_item_carries_candidate_proposal_time(self):
        from ccbridge import orch_board
        src = (ROOT / "ccbridge" / "orch_board.py").read_text()
        self.assertIn('"pending": [{"id": p["id"], "pending_ts": p.get("pending_ts")} for p in v["pending"]]', src)
        self.assertEqual(wc.item_key({"id": "t1", "pending": [{"id": "P2", "pending_ts": 16.5}]}, "v:P2"),
                         "s\tt1\tv:P2@16")
        self.assertEqual(wc.item_key({"id": "t1"}, "v:P2"), "s\tt1\tv:P2")
        self.assertTrue(callable(orch_board.signals))

    def test_cursor_file_under_home_atomic_and_bounded(self):
        with mock.patch.object(wc, "KEEP_MAX", 10):
            c = self.cursor()
            for i in range(25):
                c.claim([(f"m\t{i}", "msg", f"line {i}")], now=1000.0 + i)
        self.assertTrue(str(c.path).startswith(str(config.home() / "watch")))
        doc = json.loads(c.path.read_text())
        self.assertEqual(sorted(doc["keys"], key=lambda k: int(k[2:])), [f"m\t{i}" for i in range(15, 25)])
        self.assertEqual([p.name for p in c.path.parent.iterdir() if ".tmp" in p.name], [])
        c.path.write_text("{not json")                                  # a broken file: no crash, starts again
        self.assertEqual(self.cursor().claim([("m\tx", "msg", "x")]), ["x"])
        c.path.write_text(json.dumps({"v": 1, "conv": "s:conv-a", "keys": {             # damaged values: no crash
            "s\tt1\tq:Q1": {"at": "?", "c": "sig", "gone": "?"}, "m\ty": {"at": None, "c": "msg"}}}))
        self.assertEqual(self.cursor().claim([("m\tz", "msg", "z")], present=set(), now=5.0), ["z"])

    def test_cursor_two_watches_same_caller_no_double_print_no_lost_update(self):
        code = ("import sys; sys.path.insert(0, %r)\n"
                "from ccbridge import watch_cursor as wc\n"
                "c = wc.File(%r, 's:conv-a')\n"
                "for i in range(150):\n"
                "    for line in c.claim([('m\\t%%d' %% i, 'msg', 'L%%d' %% i), ('m\\t%%s-%%d' %% (sys.argv[1], i),"
                " 'msg', '')]):\n"
                "        print(line)\n") % (str(ROOT), ME)
        procs = [subprocess.Popen([sys.executable, "-c", code, name], stdout=subprocess.PIPE, text=True,
                                  env=dict(os.environ)) for name in ("a", "b")]
        printed = [line for p in procs for line in p.communicate(timeout=120)[0].split()]
        self.assertEqual([p.returncode for p in procs], [0, 0])
        self.assertEqual(sorted(printed), sorted(f"L{i}" for i in range(150)))      # each once, by one of them
        keys = json.loads(self.cursor().path.read_text())["keys"]
        self.assertEqual(len(keys), 450)                                            # no update lost

    def test_cursor_none_for_a_caller_that_is_no_pane(self):
        os.environ["CCBRIDGE_ORCH"] = "app:alpha"           # a claimed identity: no conversation to tell apart
        orch_ident.forget()
        try:
            with mock.patch.object(orch_ident, "whoami", return_value=("app:alpha", None, "env")):
                self.assertIsInstance(wc.for_caller(), wc.Memory)
                self.assertNotIsInstance(wc.for_caller(), wc.File)
        finally:
            orch_ident.forget()


class TestOnceArmed(unittest.TestCase):
    """A background `watch --once` is the pane's own watch (restart when idle, re-arm message): Claude Code's Bash
    shell runs a `run_in_background` command with the same `eval '...' < /dev/null` line as a foreground one."""
    @staticmethod
    def line(cmd):
        import shlex
        return ("/bin/zsh -c source /Users/v/.claude/shell-snapshots/snapshot-zsh-1-a.sh 2>/dev/null || true && "
                "{ \\builtin unalias -- 'which'; } >/dev/null 2>&1 || true && "
                f"eval {shlex.quote(cmd)} < /dev/null && pwd -P >| /tmp/claude-1111-cwd")

    def test_once_background_watch_counts_as_the_panes_watch(self):
        from ccbridge import termscan
        for cmd in ("ccbridge watch --once", "~/ccbridge/bin/ccbridge watch --once --task t1 --plan p1",
                    "cd ~ && ccbridge watch --once --req REQ-3 2>&1"):
            self.assertTrue(termscan.only_watch(self.line(cmd)), cmd)
        self.assertFalse(termscan.only_watch(self.line("ccbridge watch --once; sleep 99")))

    def test_once_rearm_message_says_background_once(self):
        from ccbridge import termrestart
        msg = termrestart.rearm(2, "rules updated")
        self.assertIn("`ccbridge watch --once` in the background", msg)
        self.assertNotIn("Monitor", msg)


class TestRestart(Base):
    def first_conversation(self):
        self.msgs = [{"id": "m1", "text": "hi"}]
        c = self.cursor("s:conv-a")
        _, out, _ = self.run_watch([[Q1, V2, merge("t1", 4)]], cursor=c, me=ME)
        c.claim([("d\tt0\tdone", "hist", "t0: task done")])
        return out

    def test_restart_new_conversation_prints_pending_again_not_history(self):
        self.assertEqual(len(self.first_conversation()), 4)
        c = self.cursor("s:conv-b")                                     # the pane restarted, a new conversation
        _, out, _ = self.run_watch([[Q1, V2, merge("t1", 4)]], cursor=c, me=ME)
        self.assertEqual(out, ["msg m1: hi", LINE_Q1, LINE_V2])          # no old merge result
        self.assertEqual(c.claim([("d\tt0\tdone", "hist", "t0: task done")]), [])     # no done line again

    def test_restart_resume_same_conversation_prints_nothing_again(self):
        self.first_conversation()
        _, out, _ = self.run_watch([[Q1, V2, merge("t1", 4)]], rounds=2, cursor=self.cursor("s:conv-a"), me=ME)
        self.assertEqual(out, [])

    def pane(self, sid):
        d = self.home / "term" / "panedir"
        d.mkdir(parents=True, exist_ok=True)
        (d / "started.json").write_text(json.dumps({"repo": "/r/shop", "pane": 1, "key": "k"}))
        (self.home / "term" / "sessions.json").write_text(json.dumps({"/r/shop#1": sid}))
        return d

    def test_restart_conversation_from_the_pane_above_by_ancestry(self):
        a, b = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
        d = self.pane(a)
        with mock.patch.object(orch_ident, "whoami", return_value=(ME, "/r/shop", "pane")), \
                mock.patch.object(orch_base, "pane_host_ancestor", return_value="tag1"), \
                mock.patch.object(orch_base, "_known_pane_hosts", return_value={42: (d, "tag1", "T0")}):
            self.assertEqual(wc.conversation(), (ME, f"s:{a}"))
            self.pane(b)                                                  # New conversation: a new session id
            c = wc.for_caller()
            self.assertEqual((type(c), c.conv), (wc.File, f"s:{b}"))

    def hook(self, d, source, sid):
        """The pane's own SessionStart hook, run as the pane runs it."""
        payload = {"hook_event_name": "SessionStart", "source": source, "session_id": sid, "cwd": "/r/shop"}
        subprocess.run([sys.executable, "-I", str(ROOT / "ccbridge" / "termhook.py"), "start", str(d)],
                       input=json.dumps(payload), text=True, check=True, timeout=30)

    def test_restart_clear_in_same_host_is_a_new_conversation(self):
        a, b = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
        d = self.pane(a)
        with mock.patch.object(orch_ident, "whoami", return_value=(ME, "/r/shop", "pane")), \
                mock.patch.object(orch_base, "pane_host_ancestor", return_value="tag1"), \
                mock.patch.object(orch_base, "_known_pane_hosts", return_value={42: (d, "tag1", "T0")}):
            self.hook(d, "startup", a)
            self.assertEqual(wc.conversation(), (ME, f"s:{a}"))
            subprocess.run([sys.executable, "-I", str(ROOT / "ccbridge" / "termhook.py"), "prompt", str(d)],
                           input="{}", text=True, check=True, timeout=30)      # other events keep the id
            self.assertEqual(wc.conversation(), (ME, f"s:{a}"))
            self.hook(d, "clear", b)            # /clear: same host, sessions.json unchanged, a new conversation
            self.assertEqual(wc.conversation(), (ME, f"s:{b}"))
            self.hook(d, "compact", "33333333-3333-4333-8333-333333333333")     # inside a turn: not a new one
            self.assertEqual(wc.conversation(), (ME, f"s:{b}"))
            self.hook(d, "startup", "../not-a-uuid")                            # never stored
            self.assertNotIn("sid", json.loads((d / "activity.json").read_text()))
            self.assertEqual(wc.conversation(), (ME, f"s:{a}"))                 # falls back to sessions.json

    def test_restart_no_role_from_env(self):
        os.environ["CCBRIDGE_ORCH"] = "app:alpha"
        os.environ["CCBRIDGE_TERM_PANE"] = "shop:1"                         # a label, never trusted
        d = self.pane("11111111-1111-4111-8111-111111111111")
        orch_ident.forget()
        try:
            with mock.patch.object(orch_base, "_known_pane_hosts", return_value={42: (d, "tag1", "T0")}), \
                    mock.patch.object(orch_base, "pane_host_ancestor", return_value=None), \
                    mock.patch.object(orch_ident, "worker_above", return_value=False):
                self.assertIsNone(wc.conversation())                      # no pane host above: no pane cursor
        finally:
            orch_ident.forget()
            os.environ.pop("CCBRIDGE_TERM_PANE", None)


A_SID, B_SID = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


class TestOwnerEureka(Base):
    """A per-owner Eureka pane (`e:<owner>`) has no address (`whoami`: unknown) but a cursor of its own."""
    def setUp(self):
        super().setUp()
        os.environ["CLAUDECODE"] = "1"                  # as in a pane's own Claude Code
        orch_ident.forget()
        self.addCleanup(orch_ident.forget)
        self.repo = self.folder("a")

    def folder(self, parent):
        p = Path(os.path.realpath(self.tmp.name)) / parent / "shop"
        p.mkdir(parents=True, exist_ok=True)
        return str(p)

    def pane(self, pid, repo=None, sid=A_SID):
        """The pane dir as `termsess.start` writes it, its conversation in sessions.json."""
        repo = repo or self.repo
        d = termsess.pane_dir(webterm.repo_key(repo), pid)
        (d / "started.json").write_text(json.dumps({"repo": repo, "pane": pid}))
        if eureka_ids.kind(pid) == "eureka":
            (d / "role.json").write_text(json.dumps({"role": "eureka", "repo": repo, **eureka_ids.owner_field(pid)}))
        f = self.home / "term" / "sessions.json"
        doc = json.loads(f.read_text()) if f.exists() else {}
        f.write_text(json.dumps({**doc, f"{repo}#{pid}": sid}))
        return d

    @contextlib.contextmanager
    def under(self, d, worker=False, tag="tag1"):
        """This process runs below the pane host of `d`."""
        orch_ident.forget()
        with mock.patch.object(orch_base, "_known_pane_hosts", return_value={42: (d, tag, "T0")}), \
                mock.patch.object(orch_base, "pane_host_ancestor", return_value=tag), \
                mock.patch.object(orch_ident, "worker_above", return_value=worker):
            yield
        orch_ident.forget()

    def cursor_of(self, d, **kw):
        with self.under(d, **kw):
            return wc.for_caller()

    def test_owner_eureka_prints_only_new_lines_until_a_new_conversation(self):
        d = self.pane("e:shop/p1")
        _, out, _ = self.run_watch([[Q1]], cursor=self.cursor_of(d))
        self.assertEqual(out, [LINE_Q1])
        _, out, _ = self.run_watch([[Q1]], rounds=2, cursor=self.cursor_of(d))
        self.assertEqual(out, [])
        _, out, _ = self.run_watch([[Q1], [Q1, V2]], cursor=self.cursor_of(d))
        self.assertEqual(out, [LINE_V2])
        self.pane("e:shop/p1", sid=B_SID)
        _, out, _ = self.run_watch([[Q1, V2]], cursor=self.cursor_of(d))
        self.assertEqual(out, [LINE_Q1, LINE_V2])

    def test_owner_eureka_clear_is_a_new_conversation(self):
        d = self.pane("e:app:alpha")
        (d / "activity.json").write_text(json.dumps({"sid": B_SID}))
        c = self.cursor_of(d)
        self.assertEqual((type(c), c.conv), (wc.File, f"s:{B_SID}:tag1"))

    def test_owner_eureka_resume_in_a_new_host_prints_standing_lines(self):
        """--resume keeps the session id; a line printed just before the restart may never have been read."""
        d = self.pane("e:shop/p1")
        (d / "activity.json").write_text(json.dumps({"sid": A_SID}))
        for tag, want in (("tag1", [LINE_Q1]), ("tag1", []), ("tag2", [LINE_Q1]), ("tag2", [])):
            _, out, _ = self.run_watch([[Q1]], rounds=2, cursor=self.cursor_of(d, tag=tag))
            self.assertEqual(out, want, tag)
        p1 = self.pane(1)                                   # an orchestrator pane: `--resume` still keeps its cursor
        self.assertEqual([self.cursor_of(p1, tag=t).conv for t in ("tag1", "tag2")], [f"s:{A_SID}"] * 2)

    def test_owner_eureka_cursor_write_failure_still_prints(self):
        d = self.pane("e:shop/p1")
        self.run_watch([[Q1]], cursor=self.cursor_of(d))
        for name in ("write_json", "read_json", "locked"):
            c = self.cursor_of(d)
            with mock.patch.object(wc.jobs, name, side_effect=OSError(28, "No space left on device")):
                _, out, _ = self.run_watch([[Q1, V2]] * 3, once=False, rounds=3, cursor=c)
            # a failed write knows the old lines; a failed read or lock repeats them; nothing twice in one process
            self.assertEqual(out, [LINE_V2] if name == "write_json" else [LINE_Q1, LINE_V2], name)
        _, out, _ = self.run_watch([[Q1, V2]], rounds=2, once=False, cursor=c)      # writable again: saved
        self.assertEqual(out, [])
        _, out, _ = self.run_watch([[Q1, V2]], rounds=2, cursor=self.cursor_of(d))
        self.assertEqual(out, [])

    def test_owner_eureka_shares_its_cursor_with_no_pane(self):
        other = self.folder("b")                            # another repo, the same folder name
        panes = [(p, r) for r in (self.repo, other) for p in ("e:shop/p1", "e:shop/p2", "e:app:alpha")]
        cursors = [self.cursor_of(self.pane(p, r)) for p, r in panes + [(7, self.repo), (1, self.repo)]]
        self.assertTrue(all(type(c) is wc.File for c in cursors))
        self.assertEqual(len({c.path for c in cursors}), len(cursors))
        self.assertEqual(cursors[-2].path, wc.File("shop/eureka", "x").path)      # these two keep their files
        self.assertEqual(cursors[-1].path, wc.File("shop/p1", "x").path)

    def test_owner_eureka_address_is_unchanged(self):
        d = self.pane("e:shop/p1")
        with self.under(d):
            self.assertIs(type(wc.for_caller()), wc.File)
            self.assertEqual(orch_ident.whoami(), ("unknown", None, "unknown"))
            self.assertIsNone(orch_ident.pane_of_dir(d))
            self.assertEqual(orch_ident.live_panes(), {})

    def test_owner_eureka_below_a_worker_gets_memory(self):
        self.assertIs(type(self.cursor_of(self.pane("e:shop/p1"), worker=True)), wc.Memory)

    def test_owner_eureka_real_ancestry_and_tags(self):
        """The real walks over a scripted `ps`: the pane's own claude passes; a job, a `req bg` run, a failed `ps` and
        a caller below no pane host do not."""
        d = self.pane("e:shop/p1")
        me, up, host, tag, job = os.getpid(), 999990, 999991, "a" * 32, "b" * 32

        def look(cmd="claude", tags=(), ps=True, hosted=True):
            plain = {me: (up, me, "T1", "python3 watch"), up: (host if hosted else 1, up, "T1", cmd),
                     host: (1, host, "T0", f"python3 -m ccbridge.ptyhost {d}")}
            full = dict(plain)
            if tags:
                full[up] = (*plain[up][:3], f"{cmd} {proctree.TAG_VAR}={','.join(tags)}")
            table = {p: (r[0], r[1], r[2], list(tags) if p == up else []) for p, r in plain.items()}
            orch_ident.forget()
            with mock.patch.object(orch_base, "_known_pane_hosts", return_value={host: (d, tag, "T0")}), \
                    mock.patch.object(os, "getppid", return_value=up), \
                    mock.patch.object(watch_round, "table", return_value=table), \
                    mock.patch.object(proctree, "_ps", side_effect=lambda c, until=None: (
                        None if not ps else full if c == proctree.PS_CMD else plain)):
                return type(wc.for_caller())
        self.assertIs(look(tags=[tag]), wc.File)
        self.assertIs(look(tags=[tag, job]), wc.Memory)                         # a job's or a verify's tag
        self.assertIs(look(cmd="python3 -m ccbridge _runner /x/jobs/j1"), wc.Memory)
        self.assertIs(look(cmd="python3 -m ccbridge.reqbg_proc REQ-1 x"), wc.Memory)
        self.assertIs(look(ps=False), wc.Memory)
        os.environ["CCBRIDGE_TERM_PANE"] = "shop:eureka:shop/p1"                # a label, never trusted
        self.assertIs(look(hosted=False), wc.Memory)

    def test_owner_eureka_dir_that_does_not_match_its_record_gets_memory(self):
        d = self.pane("e:shop/p1")
        for doc in ({"role": "eureka", "repo": self.repo, "owner": "shop/p2"},
                    {"role": "eureka", "repo": self.folder("b"), "owner": "shop/p1"},
                    {"role": "eureka", "repo": self.repo, "owner": "../x"}, {"role": "eureka", "repo": self.repo}, []):
            (d / "role.json").write_text(json.dumps(doc))
            self.assertIs(type(self.cursor_of(d)), wc.Memory, doc)
        (d / "role.json").unlink()
        self.assertIs(type(self.cursor_of(d)), wc.Memory)

    def test_owner_eureka_any_failure_gives_memory(self):
        d = self.pane("e:shop/p1")
        with mock.patch.object(eureka_role, "_pane_role_owner", side_effect=OSError("x")):
            self.assertIs(type(self.cursor_of(d)), wc.Memory)
        (self.home / "watch").write_text("a file where the folder goes")
        self.assertIs(type(self.cursor_of(d)), wc.Memory)


if __name__ == "__main__":
    unittest.main()
