# -*- coding: utf-8 -*-
"""The role gate on a busy machine: whether an Eureka (or Overview) pane's host is above the caller is asked of `ps`,
and a `ps` can fail or be too late. The caller of these tests is a real process under a real PTY host; one look after
the other is made to fail (the n-th only, or every one). Unknown must mean no: a command that pane may not run stays
refused, never let through as the Factory's, and the board's login address stays
unprinted. A caller under no such pane is still let through (or shown the address) when that is known."""
import argparse
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

from term_helpers import ROOT, TermBase, wait_until

from ccbridge import (cli_term, cli_watch, config, eureka_role, orch_base, orchestrator, overview_ids, proctree, ptyhost,
                      termsess, watch_cursor, webterm)

CAP = 120      # seconds; bounds a hang only, the wait ends on the probe's answer

PARTS = 8      # processes of one probe that ask at the same time

# The start of both probes. `cases(todo)` answers {case: a function} in PARTS processes, forked from the probe and so under
# the same real pane host: one after the other they took over a minute on a busy machine, each case has several `ps`.
# A part that fails says why on the pane, and there is no answer at all.
START = r"""
import argparse, contextlib, io, json, os, sys, traceback
from pathlib import Path
from unittest import mock
sys.path.insert(0, sys.argv[1])
from ccbridge import boardproof, cli_remote, cli_term, eureka_role, jobs, orch_base, proctree, ptyhost, termauth
out, state, PARTS = Path(sys.argv[2]), Path(sys.argv[3]) / "state.json", int(sys.argv[4])
for name in ("CLAUDECODE", proctree.TAG_VAR):
    os.environ.pop(name, None)
got = {}
LOOKS = ((ptyhost, "proc_info"), (proctree, "ps_table"), (jobs, "_ps_rows"))

def failing(real, only=None):
    n = [0]
    def look(*a, **k):
        n[0] += 1
        return None if only in (None, n[0]) else real(*a, **k)
    return look

def cases(todo):
    names, kids = list(todo), []
    sys.stdout.flush()
    for i in range(PARTS):
        part = out.with_suffix(f".part{i}")
        pid = os.fork()
        if not pid:
            code = 1
            try:
                part.write_text(json.dumps({c: todo[c]() for c in names[i::PARTS]}))
                code = 0
            except BaseException:
                traceback.print_exc()
                sys.stderr.flush()
            finally:
                os._exit(code)
        kids.append((pid, part))
    ended = [os.waitpid(pid, 0)[1] for pid, part in kids]
    if any(ended):
        sys.exit(f"a part of the probe failed: {ended}")
    for pid, part in kids:
        got.update(json.loads(part.read_text()))
    assert set(names) <= set(got)

def each_look(ask):
    # {case: a function}: every look works, one fails, none works, the caller is not in the table
    table = proctree.ps_table()
    unlisted = (proctree, "ps_table", lambda until=None: {p: r for p, r in table.items() if p != os.getpid()})
    todo = ask("every look works")
    for mod, name in LOOKS:
        for n in (None, 1, 2, 3, 4):
            todo.update(ask(f"{name} {n or 'always'} fails", (mod, name, n)))
    todo.update(ask("no ps works", *[(mod, name, None) for mod, name in LOOKS]))
    todo.update(ask("the caller is not listed", unlisted))
    return todo

def patched(st, patches):
    for mod, name, how in patches:
        st.enter_context(mock.patch.object(mod, name, how if callable(how) else failing(getattr(mod, name), how)))

def without_a_start(ask):
    # alone: it changes the state file that every case reads
    doc = json.loads(state.read_text())
    jobs.write_json(state, dict(doc, host_start=None))
    cases(ask("the host's start was not recorded"))
    jobs.write_json(state, doc)        # whole or not at all: `under` reads it all the time

def say():
    out.with_suffix(".tmp").write_text(json.dumps(got))
    os.replace(out.with_suffix(".tmp"), out)
"""

PROBE = START + r"""
def gate(label, *patches):
    def one(env, what):
        args = argparse.Namespace(command=what, eureka_cmd="open" if what == "eureka" else None)
        with contextlib.ExitStack() as st:
            st.enter_context(mock.patch.dict(os.environ, env))
            patched(st, patches)
            try:
                eureka_role.gate(args)
                return "passed"
            except orch_base.OrchestratorError:
                return "refused"
    return {f"{label}{' in Claude Code' if env else ''}: {what}": lambda env=env, what=what: one(env, what)
            for env in ENVS for what in ("eureka", "board")}

ENVS = [{"CLAUDECODE": "1"} if x == "in Claude Code" else {} for x in sys.argv[6:]]
if sys.argv[5] == "looks":
    cases(each_look(gate))
else:
    without_a_start(gate)
    cases(gate("every look works again"))
say()
"""


LOGIN = START + r"""
secret = termauth.ensure_secret()

def ask(label, *patches):
    def one(fn, args):
        said = io.StringIO()
        with contextlib.ExitStack() as st:
            patched(st, patches)
            st.enter_context(mock.patch.object(cli_term, "open_in_browser", lambda url, hidden=False: None))
            st.enter_context(mock.patch.object(boardproof, "host", lambda *a, **k: "127.0.0.1"))     # no board runs here
            st.enter_context(mock.patch.object(cli_remote, "find_tailscale", lambda: "tailscale"))
            st.enter_context(mock.patch.object(cli_remote, "dns_name", lambda cli: ("mac.example.ts.net", None)))
            st.enter_context(mock.patch.object(cli_remote, "run_serve", lambda *a, **k: (0, "", "", "", False)))
            st.enter_context(contextlib.redirect_stdout(said))
            try:
                fn(args)
            except orch_base.OrchestratorError as e:
                print(e)
        return "shown" if secret in said.getvalue() else "hidden"
    return {f"{label}: {what}": lambda fn=fn, args=args: one(fn, args) for what, fn, args in (
        ("open", cli_term.term_open, argparse.Namespace(port=9127, print=False, rotate=False)),
        ("open --print", cli_term.term_open, argparse.Namespace(port=9127, print=True, rotate=False)),
        ("remote setup", cli_remote.remote_setup, argparse.Namespace(port=9127, dry_run=False)))}

if sys.argv[5] == "looks":
    cases(each_look(ask))
else:
    without_a_start(ask)
say()
"""


class PaneBase(TermBase):
    def under(self, key, repo, pane, probe, *what):
        """What `probe` found in a process under the real PTY host of that pane: {case: answer}. `what`: "looks" (one look
        or all of them fail) or "start" (the host's start was not recorded), for PROBE then the environments."""
        out = self.tmp / "said.json"
        d = termsess.pane_dir(key, pane)

        def cmd(repo_path, pane, *, fresh=False):
            return {"argv": [sys.executable, "-c", probe, str(ROOT), str(out), str(d), str(PARTS), *what],
                    "cwd": str(self.repo),
                    "env": dict(os.environ, PYTHONDONTWRITEBYTECODE="1")}
        termsess.start(key, repo, pane, command=cmd)
        self.addCleanup(termsess.stop, key, pane)
        ok = wait_until(lambda: out.exists() or termsess.read_state(d).get("state") != "running", timeout=CAP)
        self.assertTrue(ok and out.exists(), f"no answer: {termsess.replay(key, pane)!r}")
        return json.loads(out.read_text())

    def other_pane(self, pane=7, **state):
        """A live pane host, Eureka's by default (a stand-in with its command line), not above this process."""
        real = os.path.realpath(self.repo)
        d = termsess.pane_dir(webterm.repo_key(real), pane)
        p = subprocess.Popen([sys.executable, "-c", "print(flush=True); input()", "-m", "ccbridge.ptyhost", str(d)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdin.close(), p.stdout.close()))
        p.stdout.readline()
        ptyhost.write_json(str(d / "state.json"), dict({
            "state": "running", "repo": real, "host_pid": p.pid, "host_start": ptyhost.proc_info(p.pid)[0],
            "tag": "a" * 32}, **state))
        return p


class LoadRobustGate(PaneBase):
    # each pane, environment and kind of case is a test of its own: none takes long on a busy machine
    def check(self, said, cases):
        self.assertEqual({c for c, r in said.items() if c.endswith(": eureka") and r != "refused"}, set())
        self.assertEqual({c for c, r in said.items() if c.endswith(": board") and r != "passed"}, set())   # a read
        self.assertEqual(len(said), cases)

    def eureka(self, *what):
        real = os.path.realpath(self.repo)
        return self.under(webterm.repo_key(real), real, 7, PROBE, *what)

    def overview(self, *what):
        return self.under(overview_ids.key(), str(overview_ids.home(create=True)), overview_ids.PID, PROBE, *what)

    def test_load_robust_eureka_gate_refuses_an_eureka_whichever_look_fails(self):
        self.check(self.eureka("looks", "plain"), 36)

    def test_load_robust_eureka_gate_refuses_an_eureka_in_claude_code_whichever_look_fails(self):
        self.check(self.eureka("looks", "in Claude Code"), 36)

    def test_load_robust_eureka_gate_refuses_an_eureka_whose_hosts_start_is_not_recorded(self):
        self.check(self.eureka("start", "plain", "in Claude Code"), 8)

    def test_load_robust_eureka_gate_refuses_the_overview_pane_whichever_look_fails(self):
        self.check(self.overview("looks", "plain"), 36)

    def test_load_robust_eureka_gate_refuses_the_overview_pane_in_claude_code_whichever_look_fails(self):
        self.check(self.overview("looks", "in Claude Code"), 36)

    def test_load_robust_eureka_gate_refuses_the_overview_pane_whose_hosts_start_is_not_recorded(self):
        self.check(self.overview("start", "plain", "in Claude Code"), 8)

    def gate(self):
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", proctree.TAG_VAR)}
        with mock.patch.dict(os.environ, env, clear=True):
            return eureka_role.gate(argparse.Namespace(command="eureka", eureka_cmd="open"))

    def test_load_robust_eureka_gate_lets_a_known_outsider_through(self):
        p = self.other_pane()
        self.assertIsNone(self.gate())
        with mock.patch.object(ptyhost, "proc_info", return_value=None):       # who is above is known all the same
            self.assertIsNone(self.gate())
        with mock.patch.object(proctree, "ps_table", return_value=None):
            with self.assertRaisesRegex(orch_base.OrchestratorError, "run it again"):
                self.gate()
            p.kill()
            p.wait()
            self.assertIsNone(self.gate())                                     # its host is gone: nobody is under it

    def test_load_robust_eureka_gate_a_host_without_a_start_refuses_only_its_own(self):
        self.other_pane(host_start=None)
        self.assertIsNone(self.gate())

    def test_load_robust_eureka_host_records_its_start_though_one_ps_fails(self):
        d = self.tmp / "hostdir"
        d.mkdir()
        h = ptyhost.Host(str(d), {"argv": ["cat"], "cwd": str(d), "env": {"PATH": "/usr/bin:/bin"}, "sock": str(d / "s")})
        self.addCleanup(lambda: proctree.kill_tree(h.child, h.tag))
        with mock.patch.object(ptyhost, "proc_info", return_value=None):
            h.start()
        self.addCleanup(h.lsock.close)
        self.assertEqual(json.loads((d / "state.json").read_text())["host_start"], ptyhost.proc_info(os.getpid())[0])

    def watch(self, bad, cursor=None):
        """A watch of three rounds, no pane above it, while the process table cannot be had at its start and in its
        first `bad` rounds. -> [(did the round do the Factory's part?, the lines it printed)]."""
        real, n, rounds, factory, lines = proctree.ps_table, [0], [], [], []
        item = {"id": "goal:G-1", "kind": "goal", "signals": ["x:1"], "attention": "look at it"}

        def tick_items(cfg, window=True, only=None):
            factory.append(only is None)
            return "", [item] if only is None else []

        def sleep(_s):
            rounds.append((factory == [True], list(lines)))
            n[0] += 1
            del factory[:], lines[:]
        with mock.patch.object(proctree, "ps_table", lambda until=None: real(until) if n[0] >= bad else None), \
                mock.patch.object(orchestrator, "tick_items", tick_items), \
                mock.patch.object(orchestrator, "eureka_items", lambda *a, **k: []):
            cli_watch.watch(config.load(), rounds=4, window=False, out=lines.append, sleep=sleep, cursor=cursor)
        return rounds

    def test_load_robust_watch_asks_again_who_it_is(self):
        self.other_pane()
        line = ["goal:G-1: x:1: look at it"]
        self.assertEqual(self.watch(0), [(True, line), (True, []), (True, [])])
        self.assertEqual(self.watch(1), [(False, []), (True, line), (True, [])])     # unknown: nothing in that round
        self.assertEqual(self.watch(2), [(False, []), (False, []), (True, line)])

    def test_load_robust_watch_forgets_no_line_while_it_does_not_know_who_it_is(self):
        self.other_pane()
        with mock.patch.object(watch_cursor, "GONE_S", 0):
            self.assertEqual(len(self.watch(0, watch_cursor.File("factory", "s:1"))[0][1]), 1)
            self.assertEqual(self.watch(2, watch_cursor.File("factory", "s:1")), [(False, []), (False, []), (True, [])])


class LoadRobustLogin(PaneBase):
    """The board's login address (it carries the secret) is not printed under a pane, nor when nobody can tell."""

    def hidden(self, pane, what, cases):
        real = os.path.realpath(self.repo)
        said = self.under(webterm.repo_key(real), real, pane, LOGIN, what)
        self.assertEqual({c for c, r in said.items() if r != "hidden"}, set())
        self.assertEqual(len(said), cases)

    def test_load_robust_login_is_hidden_under_a_pane_whichever_look_fails(self):
        self.hidden(0, "looks", 54)                                            # a plain shell's pane

    def test_load_robust_login_is_hidden_under_a_claude_pane_whichever_look_fails(self):
        self.hidden(1, "looks", 54)

    def test_load_robust_login_is_hidden_under_a_pane_whose_hosts_start_is_not_recorded(self):
        for pane in (0, 1):
            with self.subTest(pane=pane):
                (self.tmp / "said.json").unlink(missing_ok=True)
                self.hidden(pane, "start", 3)

    def in_session(self):
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", proctree.TAG_VAR)}
        with mock.patch.dict(os.environ, env, clear=True):
            return cli_term.in_session()

    def test_load_robust_login_is_shown_to_a_known_outsider(self):
        self.assertFalse(self.in_session())                                    # no pane at all
        p = self.other_pane(pane=0)
        self.assertFalse(self.in_session())
        with mock.patch.object(ptyhost, "proc_info", return_value=None):       # who is above is known all the same
            self.assertFalse(self.in_session())
        with mock.patch.object(proctree, "ps_table", return_value=None):
            self.assertTrue(self.in_session())
            p.kill()
            p.wait()
            self.assertFalse(self.in_session())                                # its host is gone: nobody is under it


if __name__ == "__main__":
    unittest.main()
