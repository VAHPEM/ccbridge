# -*- coding: utf-8 -*-
"""Round 3 of the Terminal tab (independent review F01-F12): the notification's text is never an osascript option; the
PTY host is the only authority for a pane's modes (scrollback kept, nothing stale, bounded numbers, long sequences split
across reads); who waits for Ve (dead hosts, answer keys, xterm's own replies, one episode per question, kept over an
automatic restart); a rename read half-way is followed; the tab title's count is current on every tab."""
import json
import os
import subprocess
import time
import unittest
from unittest import mock

from mac_only import mac_only
from term_helpers import ServerBase, TermBase
from test_term_ptyhost import Reader
from test_term_waiting import WaitBase, act, stand_in
from test_web_board import NODE
from test_web_terminal import run_node

from ccbridge import ptyhost, ptymodes, termhook, termnotify, termrestart, termsess, termtyped, termwait, webruns

XTERM = os.path.join(os.path.dirname(termsess.__file__), "web", "vendor", "xterm", "xterm.js")


def cat_command(repo):
    return lambda repo_path, pane, *, fresh=False, **kw: {"argv": ["/bin/cat"], "cwd": str(repo),
                                                          "env": {"PATH": "/bin:/usr/bin", "TERM": "xterm"}}


def xterm(js):
    """stdout of `js` run in node with X = the vendored xterm.js."""
    r = subprocess.run([NODE, "-e", f"global.self=global;global.window=global;const X=require({json.dumps(XTERM)});" + js],
                       capture_output=True, text=True, timeout=30)
    if r.returncode:
        raise AssertionError(r.stderr[-800:])
    return r.stdout


class TestNotify(WaitBase):
    @mac_only("osascript")
    @unittest.skipUnless(os.path.exists(termnotify.OSASCRIPT), "macOS only")
    def test_term_notify_no_injection_real_osascript(self):
        names = ('-eproperty p:(do shell script "touch pwned")--', "-foo", "-", "--", "-l", "-i",
                 '" & (do shell script "touch pwned") & "', "$(touch pwned)`touch pwned`", "plain")
        for name in names:
            with self.subTest(name=name):
                msg = termnotify.text(name, 1, "permission")
                # the notifier's own argv; only what it displays is returned instead (nothing pops up)
                av = ["return (item 1 of argv)" if a.startswith("display notification") else a for a in termnotify.argv(msg)]
                r = subprocess.run(av, cwd=self.tmp, capture_output=True, text=True, timeout=30)
                self.assertEqual((r.returncode, r.stdout.rstrip("\n")), (0, msg), r.stderr)
                self.assertFalse((self.tmp / "pwned").exists())

    def test_term_notify_no_injection_options_end_before_the_text(self):
        av = termnotify.argv("-e boom")
        self.assertEqual(av[-2:], ["--", "-e boom"])
        self.assertNotIn("boom", " ".join(av[:-1]))

    def test_term_notify_once_per_question(self):
        d = self.pane()
        now, sent = [1000.0], []
        n = termnotify.Notifier(run=sent.append, clock=lambda: now[0], waiting=lambda: termwait.all_waiting(names=True))
        n.round()
        self.hook(d, "askq")
        n.round()
        at = act(d)["ask_at"]
        self.hook(d, "perm")                                        # the same dialog's own Notification hook
        self.assertEqual((act(d)["ask"], act(d)["ask_at"], act(d)["state"]), ("question", at, "waiting"))
        for _ in range(30):
            now[0] += 5
            n.round()
        self.assertEqual([a[-1] for a in sent], ["my-repo: pane 1 is waiting for you (question)"])
        self.hook(d, "askdone")
        self.hook(d, "perm")                                        # answered, then a real permission prompt: new
        now[0] += 61
        n.round()
        self.assertEqual([a[-1] for a in sent][1:], ["my-repo: pane 1 is waiting for you (permission)"])


class TestModes(unittest.TestCase):
    def test_term_modes_bounded_number(self):
        for bad in (b"\x1b[?" + b"1" * 5000 + b"h", b"\x1b[?" + b";" * 5000 + b"h", b"\x1b[?;;h", b"\x1b[?h",
                    b"\x1b[?\xb2h", b"\x1b[?1049;" + b"9" * 5000 + b";1000h"):
            for step in (len(bad), 100, 1):                          # in one piece (a prelude) and in small reads
                m = ptymodes.Modes()
                m.feed(b"\x1b[?1006h")
                for i in range(0, len(bad), step):
                    m.feed(bad[i:i + step])
                    self.assertLessEqual(len(m.tail), ptymodes.CUT)
                m.feed(b"text\x1b[?2004h")
                self.assertTrue({1006, 2004} <= set(m.on) <= {1006, 2004, 1049, 1000}, (bad[:12], step))
        m = ptymodes.Modes()
        m.feed(b"\x1b[?001049h")                                     # leading zeros: the same number to a terminal
        self.assertEqual(set(m.on), {1049})

    def test_term_modes_split_sequence(self):
        seq = b"\x1b[?1049;1000;1002;1003;1006;2004h"
        for cut in range(1, len(seq)):
            m = ptymodes.Modes()
            m.feed(b"x" * 1000 + seq[:cut])
            m.feed(seq[cut:] + b"y" * 10)
            self.assertEqual(set(m.on), {1049, 1000, 1002, 1003, 1006, 2004}, cut)
            self.assertEqual(set(m.on.values()), {1000}, cut)        # the offset where the sequence starts


class TestModesRestart(TermBase):
    def test_term_modes_bounded_number_restarted_pane_lives(self):
        with mock.patch.object(termsess, "pane_command", cat_command(self.repo)):
            prelude = b"\x1b[?" + b"1" * 5000 + b"h\r\nOLD-OUTPUT\r\n"
            self.assertEqual(termsess.start("repo", str(self.repo), 0, prelude=prelude), "running")
            s = termsess.attach("repo", 0)
            self.addCleanup(s.close)
            Reader(s).until(lambda x: b"OLD-OUTPUT" in x.out)
            self.assertEqual(termsess.status("repo", 0)["state"], "running")


@unittest.skipUnless(NODE, "node not found")
class TestPageModes(unittest.TestCase):
    SWITCH = """
      const t = await H.boot({hash: "#/terminal/ccbridge", panes: {ccbridge: [{state: "running"}, {state: "running"}]}});
      await t.openAll();
      const sock = () => t.WS.live().find((w) => w.url.endsWith("repo=ccbridge&pane=0"));
      sock().bin(%s);
      await t.go("#/plans");                                 // leaving the tab ends its terminals: a replay on return
      await t.go("#/terminal/ccbridge"); await t.openAll();
      sock().bin(%s);
      return t.xOf(0).text();
    """

    def switch(self, before, replay):
        return run_node(self.SWITCH % (json.dumps(before), json.dumps(replay)))

    def test_term_modes_keep_scrollback(self):
        ring = "".join(f"history {i}\r\n" for i in range(50)) + "\x1b[?1049hVIM"      # vim in the shell pane
        m = ptymodes.Modes()
        m.feed(ring.encode())
        self.assertEqual(m.prefix(len(ring)), b"")                   # the whole output is in the ring: no prefix
        page = self.switch(ring, ring)
        out = xterm("""
          const T = new X.Terminal({cols: 80, rows: 10, scrollback: 1000, allowProposedApi: true});
          T.write(%s + "\\x1b[?1049l$ ", () => { const b = T.buffer.normal; let s = "";
            for (let i = 0; i < b.length; i++) s += b.getLine(i).translateToString(true) + "\\n"; console.log(s); });
        """ % json.dumps(page))                                      # vim is then closed
        self.assertEqual(out.count("history "), 50)
        self.assertEqual(page, ring)

    def test_term_modes_not_stale(self):
        on, off = "\x1b[?1049h\x1b[?1000h\x1b[?1006h", "\x1b[?1006l\x1b[?1000l\x1b[?1049l"
        m = ptymodes.Modes()
        m.feed(on.encode())                                          # seen by the page; the rest while it was away
        m.feed(off.encode() + b"plain shell output\r\n" * 20000)
        replay = m.prefix(ptyhost.RING).decode() + "plain shell output\r\n$ "
        self.assertEqual(self.switch(on, replay), "plain shell output\r\n$ ")         # no mode of the page's own


class TestWaiting(WaitBase):
    def test_term_waiting_dead_host(self):
        p = subprocess.Popen(["/usr/bin/true"])
        p.wait()
        d = self.pane()
        self.hook(d, "perm")
        host = stand_in(self)
        me = ptyhost.proc_info(host)[0]
        for pid, start, want in ((10 ** 30, me, False), (None, me, False), (True, me, False), (p.pid, "x", False),
                                 (p.pid, None, False), (host, "another start", False), (host, me, True)):
            with self.subTest(pid=pid, start=start):
                termwait._ids.clear()
                (d / "state.json").write_text(json.dumps({"state": "running", "host_pid": pid, "host_start": start}))
                self.assertEqual(bool(termwait.all_waiting()), want)
                self.assertEqual(termwait.repo_count(), int(want))   # runs.json: from that check, without a ps

    def test_term_waiting_dead_host_identity_checked_once_a_minute(self):
        d = self.pane()
        self.hook(d, "perm")
        me = ptyhost.proc_info(stand_in(self))
        (d / "state.json").write_text(json.dumps({"state": "running", "host_pid": stand_in(self), "host_start": me[0]}))
        termwait._ids.clear()
        with mock.patch.object(ptyhost, "proc_info", return_value=me) as ps:
            self.assertEqual(termwait.repo_count(), 1)
            self.assertEqual(ps.call_count, 0)
            for _ in range(5):
                self.assertTrue(termwait.all_waiting())
            self.assertEqual(ps.call_count, 1)

    def keys(self, d, *chunks):
        """Type `chunks` into pane dir `d` (as its PTY host records them) after its ask -> the kind still waited for."""
        last, at = [0.0, False, b""], act(d)["ask_at"]
        if (d / "input.json").exists():
            (d / "input.json").unlink()
        for i, c in enumerate(chunks):
            termtyped.typed(str(d / "input.json"), c, last, now=at + 0.01 * (i + 1))
        return termwait.pane_ask(str(d))[0]

    def test_term_waiting_cleared_by_answer(self):
        down, tab, enter, esc = b"\x1b[B", b"\t", b"\r", b"\x1b"
        d = self.pane()
        for ev, kind, keeps, ends in (
                ("askq", "question", ((down,), (tab,), (b"o", b"t"), (enter,), (b"1",), (esc,)), ()),
                ("perm", "permission", ((down,), (tab,), (down, b"\x1b[A"), (b"n",)),
                 ((enter,), (down, enter), (b"2",), (esc,), (b"\x03",))),
                ("elicit", "elicitation", ((down,), (b"J", b"o"), (b"4", b"2")), ((b"Jo", enter), (esc,)))):
            self.hook(d, "prompt")
            self.hook(d, ev)
            for ks in keeps:
                self.assertEqual(self.keys(d, *ks), kind, (ev, ks))
            for ks in ends:
                self.assertIsNone(self.keys(d, *ks), (ev, ks))
        self.hook(d, "askq")
        self.hook(d, "askdone")                                      # an open question ends by its PostToolUse
        self.assertEqual(termwait.pane_ask(str(d)), (None, None))
        self.hook(d, "stop", {"last_assistant_message": "Go on?"})
        for ks, want in (((b"y", b"e"), "asked"), ((b"ye", b"\x03"), "asked"), ((b"a\\", enter), "asked"),
                         ((esc,), "asked"), ((b"yes", enter), None)):
            self.assertEqual(self.keys(d, *ks), want, ks)

    def test_term_waiting_cleared_by_answer_before_the_dialog_does_not_count(self):
        d = self.pane()
        termtyped.typed(str(d / "input.json"), b"go\r", [0.0, False, b""])
        time.sleep(0.02)
        self.hook(d, "perm")
        self.assertEqual(termwait.pane_ask(str(d))[0], "permission")

    @unittest.skipUnless(NODE, "node not found")
    def test_term_waiting_xterm_replies(self):
        queries = ["\x1b[c", "\x1b[>c", "\x1b[5n", "\x1b[6n", "\x1b[?6n", "\x1b[?2026$p", "\x1b[4$p", "\x1bP$qm\x1b\\",
                   "\x1b[18t", "\x1b]10;?\x07", "\x1b]4;1;?\x07"]
        got = json.loads(xterm("""
          const T = new X.Terminal({cols: 80, rows: 10, allowProposedApi: true, windowOptions: {getWinSizeChars: true}});
          const got = []; T.onData((d) => got.push(d));
          for (const q of %s) T.write(q);
          setTimeout(() => console.log(JSON.stringify(got)), 300);""" % json.dumps(queries)))
        self.assertGreaterEqual(len(got), 7, got)                     # (colours need an opened terminal: below)
        d = self.pane()
        self.hook(d, "perm")
        for a in got + ["".join(got), "\x1b]10;rgb:e6e6/eded/f3f3\x1b\\", "\x1b]11;rgb:0d0d/1111/1717\x07", "\x1b[?0u",
                        "\x1bP>|xterm.js(5.5)\x1b\\", "\x1b[8;24;80t"]:
            self.keys(d, a.encode())
            self.assertFalse((d / "input.json").exists(), a)          # nothing typed: no answer, no draft either
        self.assertEqual(termwait.pane_ask(str(d))[0], "permission")
        for typed in (b"\x1b[A", b"\x1b[1;5C", b"\x1b[3~", b"\x1b[97;5u", b"\x1bb", b"c", b"\x1b[200~5n\x1b[201~"):
            self.keys(d, typed)
            self.assertTrue(json.loads((d / "input.json").read_text())["draft"], typed)      # still typing


class TestRestartKeepsAsk(TermBase):
    KEY = "a" * 12

    def setUp(self):
        super().setUp()
        p = mock.patch.object(termsess, "pane_command", cat_command(self.repo))
        p.start()
        self.addCleanup(p.stop)
        termsess.start(self.KEY, str(self.repo), 1)
        self.d = termsess.pane_path(self.KEY, 1)
        termhook.update(str(self.d), "start", {"source": "startup"})
        termhook.update(str(self.d), "prompt", {})

    def restart(self, mode="resume"):
        got = termrestart.restart(self.d, termrestart._json(self.d / "started.json"), mode, "rules updated", 1000)
        self.assertIsInstance(got, dict, got)

    def test_term_waiting_survives_restart(self):
        termhook.update(str(self.d), "stop", {"last_assistant_message": "Shall I delete the old table?"})
        before = termwait.all_waiting(names=True)
        self.assertEqual(before[self.KEY][0]["kind"], "asked")
        now, sent = [1000.0], []
        n = termnotify.Notifier(run=sent.append, clock=lambda: now[0], waiting=lambda: termwait.all_waiting(names=True))
        n.seen = {}
        n.round()
        self.restart()
        now[0] += 5
        n.round()                                                    # the new session has not started yet
        termhook.update(str(self.d), "start", {"source": "resume"})
        self.assertEqual(termwait.all_waiting(names=True), before)   # the same question, the same time
        now[0] += 120
        n.round()
        self.assertEqual(len(sent), 1)                               # still the same episode: no second notification
        termhook.update(str(self.d), "idle", {})
        self.assertEqual(termwait.all_waiting(names=True), before)
        self.restart()                                               # again, before he answered
        termhook.update(str(self.d), "start", {"source": "resume"})
        self.assertEqual(termwait.all_waiting(names=True), before)
        termhook.update(str(self.d), "prompt", {})                   # he answers
        self.assertEqual(termwait.all_waiting(), {})
        termhook.update(str(self.d), "start", {"source": "resume"})  # /resume in the same process: nothing comes back
        self.assertEqual(termwait.all_waiting(), {})

    def test_term_waiting_survives_restart_only_when_unanswered(self):
        termhook.update(str(self.d), "stop", {"last_assistant_message": "All done."})
        self.restart()
        termhook.update(str(self.d), "start", {"source": "resume"})
        self.assertEqual(termwait.all_waiting(), {})
        termhook.update(str(self.d), "stop", {"last_assistant_message": "Which one?"})
        self.restart()
        termhook.update(str(self.d), "start", {"source": "clear"})   # /clear: a new conversation asked nothing
        self.assertEqual(termwait.all_waiting(), {})
        termhook.update(str(self.d), "stop", {"last_assistant_message": "Which one?"})
        termsess.stop(self.KEY, 1)
        termsess.start(self.KEY, str(self.repo), 1)                  # Ve's own Stop / Start
        termhook.update(str(self.d), "start", {"source": "resume"})
        self.assertEqual(termwait.all_waiting(), {})

    def test_term_waiting_survives_restart_by_a_rename(self):
        termhook.update(str(self.d), "stop", {"last_assistant_message": "Which one?"})
        want = act(self.d)["ask_at"]
        termsess.stop(self.KEY, 1)
        from ccbridge import termrepos
        with mock.patch.object(termrepos, "pane_keys", return_value=[self.KEY]):
            out = termrestart.after_rename([(self.KEY, 1)], [str(self.repo)], str(self.repo))
        self.assertEqual(out, [(self.KEY, 1, "running")])
        termhook.update(str(self.d), "start", {"source": "resume"})
        self.assertEqual([(w["kind"], w["at"]) for w in termwait.all_waiting()[self.KEY]], [("asked", want)])


@unittest.skipUnless(NODE, "node not found")
class TestPageFollowsMidRename(unittest.TestCase):
    PRE = """
      const old = {key: "nr", name: "new-repository", path: "/t/new-repository", created_ts: 5};
      const mast = {key: "mast", name: "mast", path: "/t/mast"};
      const t = await H.boot({hash: "#/terminal/nr", repos: [old, mast]});
      await t.openAll();
      const gets = () => t.ts.log.filter((x) => x.method === "GET" && x.path === "/api/term/repos").length;
      const shiny = {key: "shiny", name: "shiny", path: "/t/shiny", created_ts: 5};
      t.ts.repos = [shiny, mast]; t.ts.reposVersion = "v2"; delete t.ts.panes.nr;       // registry written, status not yet
      t.ts.panes.shiny = [0, 1].map(() => ({state: "running", exit_code: null}));
      await t.timers.fire();
      const mid = t.win.location.hash;
    """

    def test_term_repos_follow_mid_rename(self):
        out = run_node(self.PRE + """
          await t.timers.fire();                                        // still not recorded
          t.ts.repos = [Object.assign({renamed_from: old.path}, shiny), mast]; t.ts.reposVersion = "v3";
          await t.timers.fire(); await t.openAll();
          const n = gets(), after = t.win.location.hash;
          for (let i = 0; i < 4; i++) await t.timers.fire();
          return {mid, after, cards: t.cards().length, more: gets() - n};
        """)
        self.assertEqual((out["mid"], out["after"]), ("#/terminal/nr", "#/terminal/shiny"))
        self.assertGreaterEqual(out["cards"], 1)
        self.assertEqual(out["more"], 0)                                 # followed: no further list reads

    def test_term_repos_follow_mid_rename_retries_are_bounded_and_stop_when_hidden_or_left(self):
        out = run_node(self.PRE + """
          const n = gets();
          for (let i = 0; i < 40; i++) await t.timers.fire();          // deleted by a pane: never recorded as renamed
          const total = gets() - n;
          const idle = t.timers.delays().filter((d) => d !== 2500);
          return {mid, total, idle};
        """)
        self.assertLessEqual(out["total"], 12)
        self.assertEqual(out["idle"], [15000])                           # then only the list's markers poll
        out = run_node(self.PRE + """
          const n = gets();
          t.doc.hidden = true; t.doc.dispatch("visibilitychange");
          for (let i = 0; i < 3; i++) await t.timers.fire();
          const hidden = gets() - n;
          t.doc.hidden = false; await t.go("#/terminal/mast");
          const m = gets();
          for (let i = 0; i < 4; i++) await t.timers.fire();
          return {hidden, left: gets() - m, hash: t.win.location.hash};
        """)
        self.assertEqual(out["hidden"], 0)
        self.assertLessEqual(out["left"], 1)
        self.assertEqual(out["hash"], "#/terminal/mast")


class TestTitle(ServerBase):
    def waiting(self, key, ev="perm"):
        d = termsess.pane_dir(key, 1)
        (d / "started.json").write_text(json.dumps({"key": key, "pane": 1, "repo": "/x/" + key}))
        (d / "state.json").write_text(json.dumps({"state": "running", "host_pid": stand_in(self), "host_start": "x"}))
        termhook.update(str(d), ev, {})
        return d

    def test_term_waiting_title_live_server(self):
        termwait._ids.clear()
        root = self.tmp / "no-runs"
        self.assertEqual(webruns.runs_doc(root)["terminal_waiting"], 0)
        a = self.waiting("k1")
        self.waiting("k2", "askq")
        boom = mock.Mock(side_effect=AssertionError("subprocess in runs.json"))
        with mock.patch.object(subprocess, "Popen", boom), mock.patch.object(subprocess, "run", boom):
            self.assertEqual(webruns.runs_doc(root)["terminal_waiting"], 2)      # a number only: no key, no name
        termhook.update(str(a), "prompt", {})
        self.assertEqual(webruns.runs_doc(root)["terminal_waiting"], 1)

    @unittest.skipUnless(NODE, "node not found")
    def test_term_waiting_title_live_page(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/ccbridge"});
          await t.openAll();
          t.ts.waiting = {ccbridge: [{pane: 1, kind: "permission", at: 5}]};
          await t.timers.fire();
          const during = t.doc.title;
          await t.go("#/");
          t.ts.waiting = {};
          await t.timers.fire();
          const after = t.doc.title, delays = t.timers.delays();
          t.ts.waiting = {ccbridge: [{pane: 1, kind: "asked", at: 9}], mast: [{pane: 2, kind: "question", at: 9}]};
          await t.timers.fire();
          return {during, delays, after, again: t.doc.title};
        """)
        self.assertEqual((out["during"], out["after"], out["again"]),
                         ("[1 waiting] (2) ccbridge", "(2) ccbridge", "[2 waiting] (2) ccbridge"))
        self.assertEqual(out["delays"], [1000])                          # only the board's poll (home, running runs: 1 s)


if __name__ == "__main__":
    unittest.main()
