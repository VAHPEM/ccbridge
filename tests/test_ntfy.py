import json, os, tempfile, unittest
from unittest import mock

from ccbridge import config, mergeq, ntfy, termnotify


class Fake:
    def __init__(self, fail=False):
        self.reqs, self.fail = [], fail

    def __call__(self, req, timeout=None):
        self.reqs.append((req, timeout))
        if self.fail:
            raise OSError("down")
        return mock.MagicMock()


class NtfyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": self.tmp.name})
        p.start(); self.addCleanup(p.stop)
        self.fake = Fake()
        q = mock.patch.object(ntfy, "_open", self.fake)
        q.start(); self.addCleanup(q.stop)

    def cfg(self, **kv):
        with open(os.path.join(self.tmp.name, "config.json"), "w") as f:
            json.dump(kv, f)

    def test_off_without_topic(self):
        self.assertIsNone(ntfy.send("t", "b"))
        termnotify.post(lambda av: None, "repo: pane 1 is waiting for you (question)", "k")
        self.assertEqual(self.fake.reqs, [])

    def test_post_headers_and_click(self):
        self.cfg(ntfy_topic="ccb-x")     # remote_host is task A's key: not in DEFAULTS here
        real = ntfy._cfg
        p = mock.patch.object(ntfy, "_cfg", lambda: dict(real(), remote_host="mac.ts.net"))
        p.start(); self.addCleanup(p.stop)
        termnotify.post(lambda av: None, "repo: pane 1 is waiting for you (question)", "repo-key")
        for t in __import__("threading").enumerate():
            if t.name == "ntfy":
                t.join(3)
        req, to = self.fake.reqs[0]
        self.assertEqual(req.full_url, "https://ntfy.sh/ccb-x")
        self.assertEqual(req.get_header("Title"), "ccbridge")
        self.assertEqual(req.get_header("Click"), "https://mac.ts.net/#/r/repo-key")
        self.assertEqual(to, 5.0)
        self.assertIn(b"pane 1", req.data)

    def test_no_click_without_host(self):
        self.cfg(ntfy_topic="ccb-x", ntfy_server="https://s.example/")
        ntfy.send("t", "b", wait=True)
        req, _ = self.fake.reqs[0]
        self.assertEqual(req.full_url, "https://s.example/ccb-x")
        self.assertIsNone(req.get_header("Click"))

    def test_failure_swallowed_and_rate_limited(self):
        self.cfg(ntfy_topic="ccb-x")
        self.fake.fail = True
        ntfy._last_log[0] = float("-inf")
        with mock.patch("sys.stderr") as err:
            ntfy.send("t", "b", wait=True); ntfy.send("t", "b", wait=True)
        self.assertEqual(len(self.fake.reqs), 2)
        self.assertEqual(err.write.call_count, 2)   # one message: text + newline

    def test_random_topic(self):
        self.assertTrue(ntfy.random_topic().startswith("ccb-"))
        self.assertNotEqual(ntfy.random_topic(), ntfy.random_topic())

    def test_merge_result_notifies(self):
        self.cfg(ntfy_topic="ccb-x")
        for state, phrase in (("done", "merge done"), ("failed", "merge failed"), ("conflict", "merge conflict")):
            self.fake.reqs.clear()
            mergeq._pushed.clear()
            mergeq.add_result({"repo": "/a/my-repo", "results": []}, "t1", state, "secret detail")
            for t in __import__("threading").enumerate():
                if t.name == "ntfy":
                    t.join(3)
            self.assertEqual(self.fake.reqs[0][0].data.decode(), f"ccbridge: {phrase} in my-repo")

    def test_merge_batch_pushes_once(self):
        self.cfg(ntfy_topic="ccb-x")
        mergeq._pushed.clear()
        for i in range(3):
            mergeq.add_result({"repo": "/a/my-repo", "results": []}, f"t{i}", "done", "d")
        ntfy._drain()
        self.assertEqual(len(self.fake.reqs), 1)

    def test_two_batches_push_twice(self):
        self.cfg(ntfy_topic="ccb-x")
        mergeq._pushed.clear()
        for bid in ("b1", "b2"):
            mergeq.add_result({"repo": "/a/r", "results": [], "running": {"id": bid}}, "t", "conflict", "d")
        ntfy._drain()
        self.assertEqual(len(self.fake.reqs), 2)

    def test_exec_runner_drains_before_execv(self):
        order = []
        with mock.patch.object(ntfy, "drain", lambda: order.append("drain")), \
                mock.patch.object(mergeq, "log_event"), \
                mock.patch.object(mergeq.os, "execv", lambda *a: order.append("execv")):
            mergeq.exec_runner("q", True, None)
        self.assertEqual(order, ["drain", "execv"])

    def test_pending_post_drained_at_exit(self):
        self.cfg(ntfy_topic="ccb-x")
        done = []
        slow = lambda req, timeout=None: (__import__("time").sleep(0.2), done.append(1))  # noqa: E731
        with mock.patch.object(ntfy, "_open", slow):
            ntfy.send("t", "b")
            ntfy._drain()
        self.assertEqual(done, [1])

    def test_config_keys(self):
        self.assertEqual(config.DEFAULTS["ntfy_topic"], "")
        self.cfg(keep_awake="yes")
        with self.assertRaises(SystemExit):
            config.load()


if __name__ == "__main__":
    unittest.main()


class PaneClosedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": self.tmp.name})
        p.start(); self.addCleanup(p.stop)
        self.t, self.state, self.rec, self.sent = [1000.0], {}, {}, []
        self.fake = Fake()
        q = mock.patch.object(ntfy, "_open", self.fake)
        q.start(); self.addCleanup(q.stop)
        s = mock.patch("ccbridge.stopall.stopped", return_value=False)
        self.stopped = s.start(); self.addCleanup(s.stop)
        self.c = termnotify.Closed(run=lambda av: self.sent.append(av[-1]), clock=lambda: self.t[0],
                                   status=self.status, record=lambda: dict(self.rec))

    def status(self, key, pane):
        v = self.state[pane]
        if isinstance(v, Exception):
            raise v
        return {"state": v}

    def add(self, pane, st):
        self.rec[f"k#{pane}"] = {"key": "k", "repo": "/x/myrepo", "pane": pane}
        self.state[pane] = st

    def step(self, dt=10):
        self.t[0] += dt
        return self.c.round()

    def test_pane_closed_after_grace(self):
        self.add(2, "running"); self.step()
        self.state[2] = "stopped"
        self.assertEqual(self.step(), [])           # inside the grace: a restart may bring it back
        self.assertEqual(self.step(25), ["myrepo: pane 2 closed"])
        self.assertEqual(self.sent, ["myrepo: pane 2 closed"])
        self.assertEqual(self.step(60), [])         # once

    def test_pane_closed_not_for_restart_stop_all_or_boot(self):
        self.add(1, "stopped"); self.add(3, "running"); self.step()
        self.state[3] = "stopped"; self.step()
        self.state[3] = "running"
        self.assertEqual(self.step(60), [])         # back inside the grace; pane 1 was stopped at the first look
        self.state[3] = "stopped"; self.step()
        self.stopped.return_value = True
        self.assertEqual(self.step(60), [])         # Stop all
        self.stopped.return_value = False
        self.assertEqual(self.step(60), [])         # forgotten with it

    def test_pane_closed_not_after_ves_stop_or_failed_look(self):
        self.add(4, "running"); self.add(5, "running"); self.step()
        self.state[4] = "stopped"; self.step()
        del self.rec["k#4"]                          # page_stop drops the record entry
        self.state[5] = termsess_error()
        self.assertEqual(self.step(60), [])
        self.assertEqual(self.step(60), [])


def termsess_error():
    return RuntimeError("ps failed")
