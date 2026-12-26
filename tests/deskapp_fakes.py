# -*- coding: utf-8 -*-
"""For tests/test_desktop_app_*.py: a scratch home and a fake `gi` (no real window, no session bus)."""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.dirname(os.path.abspath(__file__))]

import tmp_owner  # noqa: E402
from ccbridge import boardsock, deskapp, deskapp_win, proctree  # noqa: E402

ENSURE = deskapp.ensure_board            # with its real arguments also when a test opens two windows
PORT = 18765
FULL, MAX, CTRL, SHIFT, F11, F5, BACK = 16, 4, 4, 1, 0xffc8, 0xffc2, 0xff08


class Case(unittest.TestCase):
    """HOME and CCBRIDGE_HOME in a temporary folder, Linux simulated."""

    def setUp(self):
        tmp = tmp_owner.TemporaryDirectory(prefix="ccb-deskapp-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.home = self.tmp / "home"
        self.home.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        env.update(HOME=str(self.home), CCBRIDGE_HOME=str(self.tmp / "cc"), CCBRIDGE_GRAPH_PORT=str(PORT))
        self.patch(mock.patch.dict(os.environ, env, clear=True))
        self.patch(mock.patch.object(proctree, "_linux", lambda: True))

    def patch(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def in_worker(self):
        """A Claude Code session that is no board pane: `refuse_inside_worker` refuses."""
        return mock.patch.dict(os.environ, CLAUDECODE="1")


def fake_gi():
    """The names `deskapp_win` uses. Every widget is a mock of its own that remembers its calls."""
    def widgets():
        return mock.MagicMock(side_effect=lambda *a, **kw: mock.MagicMock())
    Gtk, Gdk, WebKit2, Soup, GLib = (mock.MagicMock() for _ in range(5))
    for name in ("Box", "Button", "HeaderBar", "Label", "Spinner", "Stack", "ApplicationWindow"):
        setattr(Gtk, name, widgets())
    Gtk.accelerator_get_default_mod_mask.return_value = CTRL | SHIFT | 8
    Gdk.KEY_F11, Gdk.KEY_F5, Gdk.KEY_BackSpace = F11, F5, BACK
    Gdk.ModifierType = SimpleNamespace(CONTROL_MASK=CTRL, SHIFT_MASK=SHIFT)
    Gdk.EventType = SimpleNamespace(BUTTON_PRESS=4, DOUBLE_BUTTON_PRESS=5, TRIPLE_BUTTON_PRESS=6, BUTTON_RELEASE=7)
    Gdk.WindowState = SimpleNamespace(FULLSCREEN=FULL, MAXIMIZED=MAX)
    Gdk.keyval_to_unicode.side_effect = lambda k: k if k < 256 else 0
    WebKit2.PolicyDecisionType = SimpleNamespace(NAVIGATION_ACTION=0, NEW_WINDOW_ACTION=1, RESPONSE=2)
    WebKit2.LoadEvent = SimpleNamespace(STARTED=0, REDIRECTED=1, COMMITTED=2, FINISHED=3)
    WebKit2.WebView.return_value.get_uri.return_value = None        # nothing is loaded yet
    GLib.idle_add.side_effect = lambda fn, *a, **kw: fn(*a)
    GLib.Variant.side_effect = lambda sig, v: v
    return SimpleNamespace(Gtk=Gtk, Gdk=Gdk, WebKit2=WebKit2, Soup=Soup, GLib=GLib, Gio=mock.MagicMock())


def window(case, board=None, login="c" * 64):
    """An App on the fake gi, its board start run at once. -> it; `board`: why the board does not answer."""
    case.ensure = case.patch(mock.patch.object(deskapp, "ensure_board", mock.create_autospec(ENSURE, return_value=board)))
    if login:
        case.mint = case.patch(mock.patch.object(deskapp, "mint", return_value=login))
        case.forget = case.patch(mock.patch.object(deskapp, "forget"))
    return deskapp_win.App(fake_gi(), PORT, background=lambda work: work())


def key(keyval, state=0):
    return SimpleNamespace(keyval=keyval, state=state, hardware_keycode=keyval & 0xff)
