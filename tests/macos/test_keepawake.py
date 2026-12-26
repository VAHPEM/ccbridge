import unittest
from unittest import mock

from mac_only import mac_branch

from ccbridge.macos import keepawake


class P:
    made = []

    def __init__(self, argv, **kw):
        self.argv, self.alive, self.killed = argv, True, False
        P.made.append(self)

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.alive, self.killed = False, True

    def wait(self, timeout=None):
        pass


@mac_branch(keepawake)
class KeepAwakeTest(unittest.TestCase):
    def mk(self, state):
        P.made = []
        self.t = [0.0]
        return keepawake.Round(popen=P, is_busy=lambda: state["busy"], want=lambda: state.get("want", True),
                               clock=lambda: self.t[0], pid=lambda: 42)

    def tick(self, r, dt=16):
        self.t[0] += dt
        return r.round()

    def test_one_child_held_and_released(self):
        s = {"busy": True}
        r = self.mk(s)
        self.assertTrue(self.tick(r)); self.tick(r); self.tick(r)
        self.assertEqual(len(P.made), 1)
        self.assertEqual(P.made[0].argv, ["/usr/bin/caffeinate", "-i", "-w", "42"])
        s["busy"] = False
        self.assertFalse(self.tick(r))
        self.assertTrue(P.made[0].killed)

    def test_dead_child_replaced_never_two(self):
        r = self.mk({"busy": True})
        self.tick(r); P.made[0].alive = False
        self.tick(r)
        self.assertEqual(len(P.made), 2)
        self.assertEqual(sum(p.alive for p in P.made), 1)

    def test_keep_awake_false(self):
        r = self.mk({"busy": True, "want": False})
        self.assertFalse(self.tick(r)); self.assertEqual(P.made, [])

    def test_throttled(self):
        r = self.mk({"busy": True})
        self.tick(r); self.assertTrue(self.tick(r, 1)); self.assertEqual(len(P.made), 1)

    def test_popen_failure(self):
        r = keepawake.Round(popen=mock.Mock(side_effect=OSError("x")), is_busy=lambda: True, want=lambda: True)
        self.assertFalse(r.round())


if __name__ == "__main__":
    unittest.main()
