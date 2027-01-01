# -*- coding: utf-8 -*-
"""The window of `ccbridge app`: GTK 3 + WebKitGTK 4.1 through `gi`, imported only in `load_gi` (the suite passes a
fake one). Everything that needs no window is in `deskapp`; the page reaches the board through `deskapp_scheme` (requests)
and `deskapp_panes` (panes), over the board's socket: no TCP connection is made.

One `Gtk.Application` per ccbridge home (`deskapp.bus_name` on the session bus): a second start only activates the first, which
comes to the front; with `--route` it shows that page (`deskapp_route`: the action `route`, sent over the bus without a display). The page is WebKit's only one; other origins never load (`on_policy`). In full screen a slim bar at the
top holds Reload, Exit full screen, Minimize and Close; a normal window has them in its title bar. Keys: F11, F5 (Reload;
Ctrl+R stays the shell's) and Ctrl+Shift+C / Ctrl+Shift+V as in every Linux terminal; all others go to the page, a held
Backspace only as fast as the page takes it (`too_fast`). Closing the window ends only this
process: the board is a process of its own."""
import os
import signal
import sys
import threading
import time

from . import boardsock, deskapp, deskapp_panes, deskapp_route, deskapp_scheme, orchestrator
from .deskapp_scheme import PASTE_JS, TAKEN_JS

# the board is dark whatever the system says (web/shell.css --p-bg): so is the window before the page has loaded
BACK = "#0a0d13"

CSS = b"""
.ccwindow { background: #0a0d13; }
.ccbar { background: #161b22; color: #e6edf3; border-bottom: 1px solid #30363d; padding: 0 4px; }
.ccbar button { background: transparent; color: #e6edf3; border: none; box-shadow: none; text-shadow: none;
  min-height: 24px; padding: 0 10px; border-radius: 4px; }
.ccbar button:hover { background: #30363d; }
.ccstatus { background: #0a0d13; color: #e6edf3; }
.ccstatus .title { font-size: 20px; font-weight: bold; }
"""

UNTAKEN = 2           # this many Backspaces on the way to the page: a repeat more would only queue
ANSWER_S = 1.0
SMALLEST = (700, 500)


def load_gi():
    """-> the GObject modules the window uses, as one namespace."""
    from types import SimpleNamespace

    import gi
    for name, version in (("Gtk", "3.0"), ("Gdk", "3.0"), ("WebKit2", "4.1"), ("Soup", "3.0")):
        gi.require_version(name, version)
    from gi.repository import Gdk, Gio, GLib, Gtk, Soup, WebKit2
    return SimpleNamespace(Gdk=Gdk, Gio=Gio, GLib=GLib, Gtk=Gtk, Soup=Soup, WebKit2=WebKit2)


def in_thread(work):
    threading.Thread(target=work, daemon=True).start()


class App:
    def __init__(self, g, route=None, background=in_thread, ve=False):
        self.g, self.route, self.background, self.ve = g, route, background, ve     # `route`: a page asked for and not shown yet; `ve`: `mint`
        self.state = deskapp.load_state()
        self.win = self.web = self.login = None
        self.busy = self.closing = self.on_link = self.pasting = self.loaded = False
        self.down = set()                 # F5 and Backspace while held, by hardware code
        self.scheme = deskapp_scheme.Scheme(g, self.headers, self.soon)
        self.panes = deskapp_panes.Panes(boardsock.connect, self.headers, self.soon,
                                         lambda script, done: deskapp_scheme.in_page(self.web, script, done), self.reload)
        self.untaken, self.sent_at = 0, 0.0         # Backspaces the page has not taken yet, when the last one went
        self.app = g.Gtk.Application(application_id=deskapp.bus_name())
        self.app.connect("activate", self.on_activate)
        self.app.connect("shutdown", self.on_shutdown)
        self.app.add_action(deskapp_route.action(g, self.on_route))

    def run(self):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):      # the login record is dropped then too
            self.g.GLib.unix_signal_add(self.g.GLib.PRIORITY_DEFAULT, sig, self.on_signal)
        deskapp_route.register(self.g, self.app, self.route)
        return self.app.run(None)

    def soon(self, fn, *args):
        """`fn(*args)` once on GTK's main loop, before it draws: a pane's echo does not wait for a frame."""
        def once():
            fn(*args)
            return False
        self.g.GLib.idle_add(once, priority=self.g.GLib.PRIORITY_DEFAULT)

    def headers(self):
        return deskapp.headers(self.login)

    def on_signal(self):
        self.close()
        return False

    # ---- building
    def on_activate(self, _app):
        if self.win is None:
            self.build()
            self.win.show_all()
            self.show_bar()
            self.start()
        self.win.present()                # a second start: the open window comes to the front

    def on_route(self, _action, value):
        """Another process asks for a page (`deskapp_route.hand_over`)."""
        route = value.get_string()
        if deskapp.is_route(route) and not self.closing:
            self.route = route
            self.on_activate(self.app)
            self.show_route()

    def show_route(self):
        """Not into a page that is still loading: `on_load_changed` comes back to it."""
        if self.route and self.loaded:
            deskapp_route.go(self.g, self.web, self.route)
            self.route = None

    def build(self):
        Gtk, Gdk = self.g.Gtk, self.g.Gdk
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)   # title bar, buttons
        css = Gtk.CssProvider()
        css.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        Gtk.Window.set_default_icon_name(deskapp.APP_ID)
        self.win = win = Gtk.ApplicationWindow(application=self.app, title="ccbridge")
        win.get_style_context().add_class("ccwindow")
        win.set_default_size(self.state["width"], self.state["height"])
        win.set_size_request(*SMALLEST)
        head = Gtk.HeaderBar(title="ccbridge", show_close_button=True)
        head.pack_start(self.button("Reload", self.reload))
        head.pack_end(self.button("Full screen (F11)", self.toggle))
        win.set_titlebar(head)
        self.bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.bar.get_style_context().add_class("ccbar")
        self.bar.pack_start(self.button("Reload", self.reload), False, False, 0)
        for text, fn in (("✕ Close", self.close), ("– Minimize", win.iconify), ("Exit full screen (F11)", self.toggle)):
            self.bar.pack_end(self.button(text, fn), False, False, 0)
        self.stack = Gtk.Stack()
        self.stack.add_named(self.status_page(), "status")
        self.web = self.web_view()
        self.stack.add_named(self.web, "web")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.pack_start(self.bar, False, False, 0)
        box.pack_start(self.stack, True, True, 0)
        win.add(box)
        win.connect("key-press-event", self.on_key)
        win.connect("key-release-event", self.on_key_up)
        win.connect("focus-out-event", self.on_focus_out)
        win.connect("window-state-event", self.on_window_state)
        win.connect("delete-event", self.on_delete)
        if self.state["maximized"]:
            win.maximize()
        if self.state["fullscreen"]:
            win.fullscreen()

    def button(self, text, fn):
        b = self.g.Gtk.Button(label=text)
        b.set_can_focus(False)            # a click leaves the keyboard in the terminal
        b.connect("clicked", lambda _b: fn())
        return b

    def status_page(self):
        Gtk = self.g.Gtk
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_valign(Gtk.Align.CENTER)
        self.spinner, self.title, self.detail = Gtk.Spinner(), Gtk.Label(), Gtk.Label()
        self.title.get_style_context().add_class("title")
        self.detail.set_line_wrap(True)
        self.detail.set_selectable(True)
        self.detail.set_can_focus(False)
        self.detail.set_max_width_chars(100)
        self.again = self.button("Try again", self.start)
        self.again.set_halign(Gtk.Align.CENTER)
        for w in (self.spinner, self.title, self.detail, self.again):
            box.pack_start(w, False, False, 0)
        outer = Gtk.Box()
        outer.get_style_context().add_class("ccstatus")
        outer.pack_start(box, True, True, 0)
        return outer

    def web_view(self):
        WebKit2 = self.g.WebKit2
        base = str(deskapp.app_dir() / "web")
        data = WebKit2.WebsiteDataManager(base_data_directory=base, base_cache_directory=base + "-cache")
        self.ctx = WebKit2.WebContext.new_with_website_data_manager(data)
        self.ctx.connect("download-started", lambda _c, d: d.cancel())
        self.scheme.register(self.ctx)
        web = WebKit2.WebView(web_context=self.ctx, user_content_manager=deskapp_scheme.shell(self.g, self.panes.message))
        deskapp_scheme.no_network(self.g, data, web.get_settings())
        back = self.g.Gdk.RGBA()
        back.parse(BACK)
        web.set_background_color(back)                  # WebKit's own is white until the page paints
        web.get_settings().set_property("javascript-can-access-clipboard", True)      # the board's Copy buttons
        web.connect("decide-policy", self.on_policy)
        web.connect("mouse-target-changed", self.on_target)
        web.connect("button-press-event", self.on_press)
        web.connect("button-release-event", self.on_release)
        web.connect("create", lambda _w, _a: None)
        web.connect("permission-request", self.on_permission)
        web.connect("load-changed", self.on_load_changed)
        web.connect("load-failed", self.on_load_failed)
        web.connect("web-process-terminated", self.on_crash)
        return web

    # ---- the board: started off the main loop, then loaded with a login
    def start(self):
        if self.busy or self.closing:
            return
        self.busy = True
        self.status("Starting the board…", "")

        def work():
            try:
                why = deskapp.ensure_board()
                login = None if why else deskapp.mint(self.login, self.ve)
            except Exception as e:  # noqa: BLE001 - whatever it is, the window shows it
                why, login = f"{type(e).__name__}: {e}", None
            self.g.GLib.idle_add(self.started, why, login)
        self.background(work)

    def started(self, why, login):
        self.busy = False
        if self.closing:                  # closed meanwhile: on_shutdown did not know this login
            deskapp.forget(login)
        elif why:
            deskapp.forget(self.login)    # the next good start makes a new one
            self.login = None
            self.status("The board could not be opened", why, failed=True)
        else:
            self.login = login
            self.stack.set_visible_child_name("web")
            if deskapp.own(self.web.get_uri()):
                self.web.reload()         # the tab Ve was on stays
            else:
                self.web.load_uri(deskapp.board_url(self.route))
                self.route = None
            self.web.grab_focus()
        return False

    def reload(self):
        self.start()                      # the same way as at the start: a stopped board, an ended login

    def status(self, title, detail, failed=False):
        self.title.set_text(title)
        self.detail.set_text(detail.encode("utf-8", "replace").decode())        # a path in it may not be UTF-8: GTK refuses that
        self.again.set_visible(failed)
        self.spinner.set_visible(not failed)
        (self.spinner.stop if failed else self.spinner.start)()
        self.stack.set_visible_child_name("status")

    def on_load_changed(self, _web, event):
        """Another page is there: the panes of the one before end. Not at STARTED: a load given up before it commits (an outside
        link clicked while the board is slow) leaves the page shown, and its panes with it."""
        E = self.g.WebKit2.LoadEvent
        self.loaded = event == E.FINISHED
        if event == E.COMMITTED:
            self.panes.reset()
        elif self.loaded:
            self.show_route()

    def on_load_failed(self, _web, _event, uri, error):
        W = self.g.WebKit2
        if error.matches(W.NetworkError.quark(), W.NetworkError.CANCELLED) or \
                error.matches(W.PolicyError.quark(), W.PolicyError.FRAME_LOAD_INTERRUPTED_BY_POLICY_CHANGE):
            return True                   # a refused link or a second load: the page shown stays
        self.status("The board could not be opened", error.message, failed=True)
        return True

    def on_crash(self, _web, reason):
        self.untaken, self.loaded = 0, False
        self.panes.reset()
        self.status("The page's process ended", str(getattr(reason, "value_nick", reason)), failed=True)

    # ---- only the board loads here
    def on_policy(self, web, decision, kind):
        T = self.g.WebKit2.PolicyDecisionType
        if kind == T.RESPONSE:
            return self.no_page(decision)
        act = decision.get_navigation_action()
        uri, new = act.get_request().get_uri(), kind == T.NEW_WINDOW_ACTION
        todo = deskapp.decide(uri, act.is_user_gesture(), new)
        if todo == "load" and not new:
            return False                  # WebKit goes on
        decision.ignore()
        if todo == "load":
            web.load_uri(uri)
        elif todo == "browser":
            self.browse(uri)
        return True

    def no_page(self, decision):
        """The page itself got no answer from the board (`deskapp_scheme` says 502 or 504): the reason with "Try again"."""
        answer = decision.get_response()
        if not decision.is_main_frame_main_resource() or answer.get_status_code() < 500:
            return False
        decision.ignore()
        self.status("The board could not be opened", self.scheme.trouble(answer) or "The board answered with an error.", failed=True)
        return True

    def browse(self, uri):
        ctx = self.g.Gdk.Display.get_default().get_app_launch_context()
        keep = deskapp.child_env()
        for k in os.environ:
            if k not in keep:
                ctx.unsetenv(k)
        try:
            self.g.Gio.AppInfo.launch_default_for_uri(uri, ctx)
        except Exception as e:  # noqa: BLE001 - GLib.Error: no browser; the board stays
            print(f"link not opened: {e}", file=sys.stderr, flush=True)

    def on_permission(self, _web, request):
        request.deny()                    # camera, location, notifications, ...: the board asks for none
        return True

    # ---- keys and window state
    def on_key(self, _win, ev):
        Gdk = self.g.Gdk
        mods = ev.state & self.g.Gtk.accelerator_get_default_mod_mask()
        if ev.keyval == Gdk.KEY_F11 and not mods:
            self.toggle()
            return True
        if ev.keyval == Gdk.KEY_F5 and not mods:
            if ev.hardware_keycode not in self.down:        # held: one reload
                self.down.add(ev.hardware_keycode)
                self.reload()
            return True
        if mods == (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK):
            cmd = {"c": "Copy", "v": "Paste"}.get(chr(Gdk.keyval_to_unicode(ev.keyval)).lower())
            if cmd and self.stack.get_visible_child_name() == "web":
                self.web.execute_editing_command(cmd)
                return True
        return ev.keyval == Gdk.KEY_BackSpace and self.too_fast(ev.hardware_keycode in self.down, ev.hardware_keycode)

    def too_fast(self, repeat, code):
        """-> True: this repeat of a held Backspace is dropped, the page has not taken the ones before it. WebKit keeps
        the keys a busy page has no time for and hands them over later: it went on deleting for 1.5 s after the release.
        A press always goes through; all do in a WebKit before 2.40, which cannot tell. After
        ANSWER_S with no answer the count starts again: a lost one never blocks."""
        call = getattr(self.web, "call_async_javascript_function", None)
        if call is None:
            return False
        now = time.monotonic()
        if now - self.sent_at > ANSWER_S:
            self.untaken = 0
        if repeat and self.untaken >= UNTAKEN:
            return True
        self.down.add(code)
        self.untaken, self.sent_at = self.untaken + 1, now
        call(TAKEN_JS, -1, None, None, None, None, self.on_taken)
        return False

    def on_taken(self, _web, _result):    # also when the page went away meanwhile: an error is an answer too
        self.untaken = max(0, self.untaken - 1)

    def on_key_up(self, _win, ev):
        self.down.discard(ev.hardware_keycode)
        return False

    def on_focus_out(self, *_a):          # the release goes to another window
        self.down.clear()
        return False

    def on_target(self, _web, hit, _mods):
        self.on_link = hit.context_is_link()

    def on_press(self, web, ev):
        """A middle click pastes the primary selection. WebKit's own hands the page's paste handler (xterm.js) the
        clipboard instead: other text than the one selected, into a shell."""
        if ev.button != 2:
            return False
        self.pasting = not self.on_link
        if self.on_link:
            return False
        if ev.type != self.g.Gdk.EventType.BUTTON_PRESS:
            return True                   # GTK's extra event for a double or triple click: its press has pasted
        x, y = ev.x / web.get_zoom_level(), ev.y / web.get_zoom_level()
        V = self.g.GLib.Variant

        def got(_clip, text):
            if text:
                args = V("a{sv}", {"x": V("d", x), "y": V("d", y), "text": V("s", text)})
                web.call_async_javascript_function(PASTE_JS, -1, args, None, None, None, None)
        self.g.Gtk.Clipboard.get(self.g.Gdk.SELECTION_PRIMARY).request_text(got)
        return True

    def on_release(self, _web, ev):
        """WebKit pastes at the release: not after `on_press` did."""
        done, self.pasting = ev.button == 2 and self.pasting, self.pasting and ev.button != 2
        return done

    def toggle(self):
        (self.win.unfullscreen if self.state["fullscreen"] else self.win.fullscreen)()

    def show_bar(self):
        self.bar.set_visible(self.state["fullscreen"])

    def on_window_state(self, _win, ev):
        if self.closing:
            return False
        S = self.g.Gdk.WindowState
        new = dict(self.state, fullscreen=bool(ev.new_window_state & S.FULLSCREEN))
        if not new["fullscreen"]:
            new["maximized"] = bool(ev.new_window_state & S.MAXIMIZED)
        if new != self.state:
            self.state = new
            self.show_bar()
            deskapp.save_state(new)
        return False

    # ---- the end
    def on_delete(self, *_a):
        self.close()
        return True

    def close(self):
        if self.closing:
            return
        if self.win is not None:
            if not (self.state["fullscreen"] or self.state["maximized"]):
                self.state["width"], self.state["height"] = self.win.get_size()
            deskapp.save_state(self.state)
        self.closing = True
        self.app.quit()

    def on_shutdown(self, _app):
        self.closing = True
        deskapp.forget(self.login)
        self.login = None


def main(argv=(), g=None):
    """The window's process (`python -m ccbridge.deskapp_win [--route ROUTE]`, `deskapp.start_window`), until it is closed."""
    orchestrator.refuse_inside_worker()
    ve, route = deskapp.is_ve(), argv[1] if len(argv) == 2 and argv[0] == "--route" else None      # `is_ve`: while its starter is there
    if argv and not deskapp.is_route(route):
        sys.exit("ccbridge: usage: python -m ccbridge.deskapp_win [--route '#/...']")
    token = os.environ.get("XDG_ACTIVATION_TOKEN") or os.environ.get("DESKTOP_STARTUP_ID")
    if route and deskapp_route.hand_over(g or deskapp_route.load_gio(), route, token):
        return 0
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        sys.exit("ccbridge: no display: nobody is logged in to the desktop of this machine")
    os.environ.update({k: v for k, v in deskapp.RENDERER.items() if k not in os.environ})
    g = g or load_gi()
    if token:        # importing Gtk took the click's token out of the environment; a second start passes it to the
        os.environ["DESKTOP_STARTUP_ID"] = token        # open window, which GNOME else does not bring to the front
    g.GLib.set_prgname(deskapp.APP_ID)    # the Wayland app id: GNOME groups the window under the launcher's icon
    g.GLib.set_application_name("ccbridge")
    return App(g, route, ve=ve).run()


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except orchestrator.OrchestratorError as e:
        sys.exit(f"ccbridge: {e}")
