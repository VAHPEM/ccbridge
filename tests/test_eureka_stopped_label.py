# -*- coding: utf-8 -*-
"""T1: a stopped Eureka pane (its host gone after Stop all / a stop) reads "stopped" in the Eureka tab, not
"closing" (a close forgets the pane dir in the same call: no row ever waits in between). `webterm_eurekas._state`
with the pane layer faked (no real pane, no ps), and the tab's page (node harness)."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ccbridge import termsess, webterm_eurekas  # noqa: E402
from test_web_eureka_tab import EJS  # noqa: E402
from test_web_terminal import run_node  # noqa: E402


def state_of(doc, lives):
    with mock.patch.object(termsess, "connect", return_value=None), \
            mock.patch.object(termsess, "read_state", return_value=doc), \
            mock.patch.object(termsess, "_lives", return_value=lives):
        return webterm_eurekas._state(Path("/nonexistent-ccb-pane"))


class Server(unittest.TestCase):
    def test_eureka_stopped_label_host_gone_reads_stopped(self):
        self.assertEqual(state_of({"state": "stopped", "host_pid": 1, "exit_code": None}, False), "stopped")

    def test_eureka_stopped_label_other_states_unchanged(self):
        self.assertEqual(state_of({"state": "exited", "exit_code": 0}, False), "exited")
        self.assertEqual(state_of({"state": "stopped"}, None), "running")     # ps failed: could not look, not gone
        self.assertEqual(state_of({"state": "running"}, True), "running")
        self.assertEqual(state_of({}, False), "exited")

    def test_eureka_stopped_label_no_closing_left(self):
        src = (Path(webterm_eurekas.__file__).parent / "web" / "eureka_tab.js").read_text()
        self.assertIn('"stopped"', src[src.index("const STATES"):src.index("\n", src.index("const STATES"))])
        self.assertNotIn('return "closing"', Path(webterm_eurekas.__file__).read_text())


class Page(unittest.TestCase):
    def test_eureka_stopped_label_card_reads_stopped(self):
        out = run_node(EJS + """
          const t = await boot([ROWS.shared, row({pid: "e:mast/p2", owner: "mast/p2", label: "pane 2", state: "stopped"})]);
          await t.go("#/eureka"); await t.openAll();
          const c = t.ecard("pane 2");
          return {chip: txt(c.byClass("echip")[0]), cls: c.className, dot: c.byClass("tdot")[0].className,
                  shared: txt(t.ecard("shared").byClass("echip")[0]),
                  posts: t.posts().length};
        """)
        self.assertEqual(out["chip"], "stopped")
        self.assertIn("s-stopped", out["cls"])
        self.assertEqual(out["dot"], "tdot s-stopped")
        self.assertEqual(out["shared"], "running")
        self.assertEqual(out["posts"], 0)                                 # nothing started or restarted


if __name__ == "__main__":
    unittest.main()
