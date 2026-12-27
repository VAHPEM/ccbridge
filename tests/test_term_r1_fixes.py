# -*- coding: utf-8 -*-
"""R1 review fixes of the Terminal tab's pane hosts: F3 (repo key = real path, re-attach checks the recorded path),
F5 (resize validation, a loop error still records the end), F6 (a dead host's leftovers killed before a restart),
F7 (host identity = pane dir + start time), F8 (WebSocket fragment cap) and the N2 races (stop deadline, accept
EMFILE spin, SIGTERM before the loop, unlinking another host's socket). Real hosts on a temporary home, harmless
children, never `claude`; every host started is stopped (TermBase cleanup)."""
import errno
import io
import json
import os
import selectors
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest

from term_helpers import ROOT, ServerBase, TermBase, alive, key_of, sh, wait_until

from ccbridge import ptyhost, termsess, termws


def start(key, repo, pane, script):
    return termsess.start(key, str(repo), pane, command=sh(script))


def run_patched_host(d, argv, patch):
    """Start `ptyhost.main(d)` the way termsess does, with `patch` (python source) run first in the host process."""
    sock = termsess.sock_path(d)
    ptyhost.write_json(str(d / "spec.json"), {"argv": argv, "cwd": "/", "env": {"PATH": "/usr/bin:/bin"},
                                              "sock": sock, "cols": 80, "rows": 24})
    code = f"import sys; sys.path.insert(0, {str(ROOT)!r})\nfrom ccbridge import ptyhost\n{patch}\nptyhost.main({str(d)!r})"
    with open(d / "host.log", "ab") as log:
        p = subprocess.Popen([sys.executable, "-c", code], cwd=str(d), stdin=subprocess.DEVNULL, stdout=log,
                             stderr=log, start_new_session=True, close_fds=True)
    p.wait(timeout=10)


class TestRepoKeyF3(ServerBase):
    def test_same_basename_two_keys_both_listed(self):
        a, b = self.tmp / "work" / "app", self.tmp / "oss" / "app"
        for i, r in enumerate((a, b)):
            r.mkdir(parents=True)
            self.task(f"t-app{i}", r, ts=1_700_000_100 + i)
        st, _, body = self.req("/api/term/repos")
        repos = {r["path"]: r for r in json.loads(body)["repos"]}
        self.assertEqual(repos[str(a)]["key"], key_of(a))
        self.assertEqual(repos[str(b)]["key"], key_of(b))
        self.assertNotEqual(key_of(a), key_of(b))
        self.assertEqual(repos[str(a)]["name"], "app")
        self.assertEqual(repos[str(b)]["name"], "app")
        self.assertEqual(self.post("/api/term/start", {"repo": key_of(b), "pane": 0})[0], 200)
        d = termsess.pane_dir(key_of(b), 0)
        self.assertEqual(termsess.read_state(d)["repo"], os.path.realpath(str(b)))
        self.assertEqual(termsess.status(key_of(a), 0)["state"], "stopped")      # a's panes are its own

    def test_same_path_one_key(self):
        self.task("t-again", self.repo, ts=1_700_000_200)
        st, _, body = self.req("/api/term/repos")
        self.assertEqual([r["key"] for r in json.loads(body)["repos"]].count(self.key), 1)


class TestPaneHostFixes(TermBase):
    def test_reattach_checks_recorded_repo_f3(self):
        other = self.tmp / "other"
        other.mkdir()
        start("k", self.repo, 0, "exec /bin/cat")
        self.assertEqual(start("k", self.repo, 0, "exec /bin/cat"), "running")
        with self.assertRaises(termsess.TermError):
            start("k", other, 0, "exec /bin/cat")                  # a running pane of another repo
        self.assertIsNone(termsess.attach("k", 0, repo_path=str(other)))
        s = termsess.attach("k", 0, repo_path=str(self.repo))
        self.assertIsNotNone(s)
        s.close()

    def test_resize_bad_values_host_survives_f5(self):
        start("rz", self.repo, 0, "exec /bin/sleep 60")
        d = termsess.pane_dir("rz", 0)
        hp = termsess.read_state(d)["host_pid"]
        s = termsess.connect(d)
        for bad in (b'{"cols": 1e999, "rows": 24}', b'{"cols": 80.5, "rows": 24}', b'{"cols": true, "rows": 2}',
                    b'{"cols": "80", "rows": 24}', b'{"cols": 99999999999999999999999, "rows": 24}'):
            ptyhost.send_msg(s, b"r", bad)
        ptyhost.send_msg(s, b"r", b'{"cols": 100, "rows": 30}')
        time.sleep(0.5)
        s.close()
        self.assertTrue(alive(hp))
        self.assertEqual(termsess.status("rz", 0)["state"], "running")
        with self.assertRaises(ValueError):
            ptyhost.winsize(float("inf"), 24)

    def test_loop_error_still_records_end_f5(self):
        d = termsess.pane_dir("boom", 0)
        run_patched_host(d, ["/bin/sh", "-c", "trap '' HUP; exec /bin/sleep 120"],
                         "def boom(self, payload):\n    raise RuntimeError('boom')\nptyhost.Host.resize = boom")
        self.assertTrue(wait_until(lambda: termsess.connect(d), timeout=10))
        st = termsess.read_state(d)
        s = termsess.connect(d)
        ptyhost.send_msg(s, b"r", b'{"cols": 80, "rows": 24}')
        s.close()
        self.assertTrue(wait_until(lambda: termsess.read_state(d).get("state") == "exited", timeout=10))
        self.assertTrue(wait_until(lambda: not alive(st["child_pid"]), timeout=10))
        self.assertIn("RuntimeError: boom", (d / "host.log").read_text())

    def test_dead_host_leftovers_killed_on_restart_f6(self):
        ready = self.tmp / "ready"
        start("orph", self.repo, 0, f"trap '' HUP; touch '{ready}'; exec /bin/sleep 120")
        self.assertTrue(wait_until(ready.exists, timeout=20))       # before its trap, the host's end would end it too
        d = termsess.pane_dir("orph", 0)
        st = termsess.read_state(d)
        os.kill(st["host_pid"], signal.SIGKILL)                     # dies unrecorded
        self.assertTrue(wait_until(lambda: not alive(st["host_pid"]), timeout=60))
        self.assertTrue(alive(st["child_pid"]))
        self.assertEqual(start("orph", self.repo, 0, "exec /bin/cat"), "running")
        self.assertTrue(wait_until(lambda: not alive(st["child_pid"]), timeout=60))   # before any stop
        self.assertNotEqual(termsess.read_state(d)["host_pid"], st["host_pid"])

    def test_host_identity_pane_dir_and_start_f7(self):
        start("reuse", self.repo, 0, "exec /bin/sleep 60")
        start("reuse", self.repo, 1, "exec /bin/sleep 60")
        da, db = termsess.pane_dir("reuse", 0), termsess.pane_dir("reuse", 1)
        sa, sb = termsess.read_state(da), termsess.read_state(db)
        self.assertTrue(sb.get("host_start"))
        self.assertTrue(termsess.host_alive(sb, db))
        self.assertFalse(termsess.host_alive(dict(sb, state="running"), da))            # another pane's host
        self.assertFalse(termsess.host_alive(dict(sb, host_start="Mon Jan  1 00:00:00 2001"), db))   # pid reused
        termsess.stop("reuse", 0)
        (da / "state.json").write_text(json.dumps(dict(sa, state="running", host_pid=sb["host_pid"])))
        self.assertEqual(start("reuse", self.repo, 0, "exec /bin/sleep 60"), "running")
        self.assertNotEqual(termsess.read_state(da)["host_pid"], sb["host_pid"])         # a host of its own
        termsess.stop("reuse", 0)
        time.sleep(0.3)
        self.assertTrue(alive(sb["host_pid"]))                                           # B untouched
        self.assertEqual(termsess.status("reuse", 1)["state"], "running")

    # ---- N2
    def test_stop_one_overall_deadline_n2(self):
        d = termsess.pane_dir("chatty", 0)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(termsess.sock_path(d))
        srv.listen(4)
        quit_ = threading.Event()

        def serve():                                  # a "host" that never ends and keeps sending
            c, _ = srv.accept()
            while not quit_.is_set():
                try:
                    c.sendall(ptyhost.frame(b"o", b"x" * 100))
                except OSError:
                    break
                time.sleep(0.05)
            c.close()
        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(lambda: (quit_.set(), srv.close()))
        old = termsess.STOP_WAIT
        termsess.STOP_WAIT = 1.0
        self.addCleanup(setattr, termsess, "STOP_WAIT", old)
        errors = []

        def stop():                                   # still served after the waits: an error, never "stopped"
            try:
                termsess.stop("chatty", 0)
            except termsess.TermError as e:
                errors.append(str(e))
        t = threading.Thread(target=stop, daemon=True)
        t0 = time.time()
        t.start()
        t.join(15)
        self.assertFalse(t.is_alive(), "stop() never returned")
        self.assertLess(time.time() - t0, 8)
        self.assertEqual(len(errors), 1)
        self.assertIn("still served", errors[0])

    def test_accept_emfile_pauses_listener_n2(self):
        class Listener:
            def __init__(self):
                self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)

            def fileno(self):
                return self.s.fileno()

            def accept(self):
                raise OSError(errno.EMFILE, "Too many open files")
        h = ptyhost.Host(str(self.tmp), {})
        h.lsock = Listener()
        self.addCleanup(h.lsock.s.close)
        h.sel.register(h.lsock, selectors.EVENT_READ, "listen")
        h.accept()
        self.assertNotIn(h.lsock, [k.fileobj for k in h.sel.get_map().values()])
        self.assertGreater(h.paused, time.time())

    def test_sigterm_before_loop_stops_child_n2(self):
        d = termsess.pane_dir("early", 0)
        patch = ("import os, signal, time\n_spawn = ptyhost.spawn\n"
                 "def spawn(*a):\n    r = _spawn(*a)\n    os.kill(os.getpid(), signal.SIGTERM)\n    time.sleep(0.2)\n"
                 "    return r\nptyhost.spawn = spawn")
        run_patched_host(d, ["/bin/sh", "-c", "trap '' HUP; exec /bin/sleep 120"], patch)
        self.assertTrue(wait_until(lambda: termsess.read_state(d).get("child_pid"), timeout=10))
        st = termsess.read_state(d)
        self.assertTrue(wait_until(lambda: termsess.read_state(d).get("state") == "stopped", timeout=10),
                        termsess.read_state(d))
        self.assertTrue(wait_until(lambda: not alive(st["child_pid"]), timeout=10))

    # a pane's program that ran before state.json named its host was under no known pane: the Eureka gate let its
    # `ccbridge` command through (seen once in a whole-suite run on a busy machine)
    SLOW_PS = "import time\n_ps = ptyhost.proctree.ps_table\ndef slow(*a):\n    time.sleep(0.7)\n    %s\n" \
              "    return _ps(*a)\nptyhost.proctree.ps_table = slow"

    def test_pane_recorded_before_its_program_runs(self):
        d, seen = termsess.pane_dir("first", 0), self.tmp / "seen"
        run_patched_host(d, ["/bin/sh", "-c", f"cat '{d}/state.json' > '{seen}.t' 2>&1; mv '{seen}.t' '{seen}'; "
                                              "exec /bin/sleep 60"], self.SLOW_PS % "pass")
        self.assertTrue(wait_until(seen.exists, timeout=20))
        self.assertIn('"state": "running"', seen.read_text())
        self.assertEqual(json.loads(seen.read_text())["host_pid"], termsess.read_state(d)["host_pid"])

    def test_host_dead_before_it_recorded_the_pane_starts_no_program(self):
        d, seen = termsess.pane_dir("first", 1), self.tmp / "seen"
        run_patched_host(d, ["/bin/sh", "-c", f"trap '' HUP; touch '{seen}'; exec /bin/sleep 60"],
                         self.SLOW_PS % f"open({str(self.tmp / 'died')!r}, 'w').close(); import os; os._exit(9)")
        self.assertTrue(wait_until((self.tmp / "died").exists, timeout=20))
        time.sleep(0.5)
        self.assertFalse(seen.exists())
        self.assertEqual(termsess.read_state(d), {})

    def test_ending_host_never_unlinks_a_newer_socket_n2(self):
        start("sock", self.repo, 0, "exec /bin/sleep 60")
        d = termsess.pane_dir("sock", 0)
        st, path = termsess.read_state(d), termsess.sock_path(d)
        os.unlink(path)                                             # a newer host's socket at the same path
        new = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        new.bind(path)
        self.addCleanup(new.close)
        ino = os.stat(path).st_ino
        os.kill(st["host_pid"], signal.SIGTERM)
        self.assertTrue(wait_until(lambda: not alive(st["host_pid"]), timeout=10))
        self.assertEqual(os.stat(path).st_ino, ino)


def frame(op, payload, fin):
    k = b"\x01\x02\x03\x04"
    masked = bytes(b ^ k[i % 4] for i, b in enumerate(payload))
    n = len(payload)
    head = bytes([n]) if n < 126 else (bytes([126]) + struct.pack("!H", n) if n < 65536
                                        else bytes([127]) + struct.pack("!Q", n))
    return bytes([(0x80 if fin else 0) | op, 0x80 | head[0]]) + head[1:] + k + masked


class TestWsFragmentsF8(unittest.TestCase):
    def test_fragment_count_capped(self):
        n = getattr(termws, "MAX_FRAGMENTS", 1024) + 1
        wire = frame(0x1, b"a", False) + frame(0x0, b"", False) * (n - 2) + frame(0x0, b"a", True)
        out = io.BytesIO()
        ws = termws.WebSocket(io.BytesIO(wire), out)
        self.assertIsNone(ws.recv())
        self.assertEqual(ws.close_code, 1009)

    def test_fragments_at_cap_accepted(self):
        n = getattr(termws, "MAX_FRAGMENTS", 1024)
        wire = frame(0x1, b"a", False) + frame(0x0, b"b", False) * (n - 2) + frame(0x0, b"c", True)
        self.assertEqual(termws.WebSocket(io.BytesIO(wire), io.BytesIO()).recv(), ("text", "a" + "b" * (n - 2) + "c"))

    def test_second_fragment_over_cap_refused_before_read(self):
        ws_max = 1000
        first = frame(0x2, b"x" * 600, False)
        second_head = bytes([0x80, 0x80 | 126]) + struct.pack("!H", 600)    # payload never sent
        ws = termws.WebSocket(io.BytesIO(first + second_head), io.BytesIO(), max_message=ws_max)
        self.assertIsNone(ws.recv())
        self.assertEqual(ws.close_code, 1009)


if __name__ == "__main__":
    unittest.main()
