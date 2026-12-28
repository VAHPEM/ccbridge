# -*- coding: utf-8 -*-
"""The test window: a WebKitGTK window that shows the page files of one tree with made-up data (`fixtures`). Started by `measure` in the
private session: window.py OPTIONS_JSON.

It is not the app: no board is started, asked or needed, and there is no login. From the tree it takes the page files and the two
classes that carry the page's requests and panes on GTK's main loop (`deskapp_scheme.Scheme`, `deskapp_panes.Panes`), so that this
part costs what it costs in the app; their "board" is `fixtures.Answers` and `fixtures.Panes`, in this process.

One JSON object per line: in {"n", "op", ...}, out {"n", ...}. ops: js (`script` -> `value`), print (`on`), marks (`on`: write
down the times of the steps from the pointer to the window's drawing; -> what was written since), facts, quit."""
import json
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fixtures  # noqa: E402

# Written down in the page itself, in ms of the wall clock. `after` runs right after the frame that began with `raf`
MARKS_JS = """
(() => {
  const now = () => performance.timeOrigin + performance.now();
  const M = window.__uiMarks = { on: false, list: [], long: [], last: 0, busy: false };
  document.addEventListener("mouseover", () => {
    if (!M.on) return;
    const m = { over: now() };
    M.list.push(m);
    requestAnimationFrame(() => {
      m.raf = now();
      document.body.offsetWidth;                       // style and layout now instead of right after this: the frame needs them anyway
      m.laid = now();
      const c = new MessageChannel();
      c.port1.onmessage = () => { m.after = now(); };
      c.port2.postMessage(0);
    });
  }, true);
  // the busy page: a message to itself again and again (a timer would wait 4 ms and more by itself); a gap is a stretch in
  // which nothing else ran. It keeps the page's processor awake, but every other task comes between two of its messages
  const c = new MessageChannel();
  c.port1.onmessage = () => {
    if (!M.busy) return;
    const t = performance.now();
    if (t - M.last >= 1) M.long.push(t - M.last);
    M.last = t;
    c.port2.postMessage(0);
  };
  M.watch = (on) => {
    const got = M.long;
    M.busy = on; M.last = performance.now(); M.long = [];
    if (on) c.port2.postMessage(0);
    return got;
  };
  M.take = (on) => { const got = M.list; M.list = []; M.on = on; return got; };
})();
"""


def gi_modules():
    import gi
    for name, version in (("Gtk", "3.0"), ("Gdk", "3.0"), ("WebKit2", "4.1"), ("Soup", "3.0")):
        gi.require_version(name, version)
    from gi.repository import Gdk, Gio, GLib, Gtk, Soup, WebKit2
    return SimpleNamespace(Gdk=Gdk, Gio=Gio, GLib=GLib, Gtk=Gtk, Soup=Soup, WebKit2=WebKit2)


class Window:
    def __init__(self, o):
        self.o, self.g = o, gi_modules()
        sys.path.insert(0, o["tree"])
        from ccbridge import deskapp_panes, deskapp_scheme, deskapp_win
        self.css = deskapp_win.CSS                 # only how the app's bar looks: its height moves everything below it
        self.scheme_mod = deskapp_scheme
        self.answers = fixtures.Answers(Path(o["tree"]) / "ccbridge" / "web", o["delays"])
        self.panes = fixtures.Panes(o["replay"], o["lines"], o["rate"], o["echo_ms"] / 1000.0, o["redraw_all"])
        self.scheme = deskapp_scheme.Scheme(self.g, dict, self.soon, request=self.answers.answer)
        self.page = deskapp_panes.Panes(self.panes.connect, dict, self.soon,
                                        lambda script, done: deskapp_scheme.in_page(self.web, script, done))
        self.marks, self.marking, self.failed = [], False, []
        self.build()

    def soon(self, fn, *args):
        def once():
            fn(*args)
            return False
        self.g.GLib.idle_add(once, priority=self.g.GLib.PRIORITY_DEFAULT)

    def build(self):
        Gtk, W = self.g.Gtk, self.g.WebKit2
        Gtk.Settings.get_default().set_property("gtk-enable-animations", self.o["motion"])      # the page's prefers-reduced-motion
        self.win = win = Gtk.Window(title="ui-latency")
        box, bar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL), Gtk.EventBox()
        self.floor(bar)
        data = W.WebsiteDataManager.new_ephemeral()
        ctx = W.WebContext.new_with_website_data_manager(data)
        self.scheme.register(ctx)
        content = self.scheme_mod.shell(self.g, self.page.message)
        content.add_script(W.UserScript.new(MARKS_JS, W.UserContentInjectedFrames.TOP_FRAME, W.UserScriptInjectionTime.START, None, None))
        self.web = web = W.WebView(web_context=ctx, user_content_manager=content)
        self.scheme_mod.no_network(self.g, data, web.get_settings())
        web.get_settings().set_enable_write_console_messages_to_stdout(False)
        back = self.g.Gdk.RGBA()
        back.parse("#0a0d13")
        web.set_background_color(back)
        web.connect("web-process-terminated", lambda _w, why: self.failed.append("the page's process ended: %s" % why.value_nick))
        kinds = (self.g.Gdk.EventType.MOTION_NOTIFY, self.g.Gdk.EventType.ENTER_NOTIFY)
        web.connect("event", lambda _w, e: self.mark("motion") if e.get_event_type() in kinds else False)
        box.pack_start(bar, False, False, 0)
        box.pack_start(web, True, True, 0)
        win.add(box)
        win.connect("destroy", lambda _w: Gtk.main_quit())
        win.fullscreen()
        win.show_all()
        clock = win.get_window().get_frame_clock()          # not "draw": its cairo argument needs a package more
        clock.connect("before-paint", lambda _c: self.mark("draw") and None)
        clock.connect("after-paint", lambda _c: self.mark("drawn") and None)
        web.grab_focus()
        web.load_uri("ccbridge://board/" + self.o["route"])

    def floor(self, bar):
        """The bar changes its colour when the pointer comes and goes, as a row does, with no page in it: the time that takes is
        what the pointer, GTK, the compositor and the reading of the screen cost by themselves. It has the app's
        buttons (without a use here) in the app's style: they make it as high as the app's bar in full screen."""
        Gtk, css = self.g.Gtk, self.g.Gtk.CssProvider()
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        css.load_from_data(self.css + b".ccbar.lit { background: #30363d; }")
        Gtk.StyleContext.add_provider_for_screen(self.g.Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        bar.add(row)
        for text, put in (("Reload", row.pack_start), ("✕ Close", row.pack_end), ("– Minimize", row.pack_end),
                          ("Exit full screen (F11)", row.pack_end)):
            b = Gtk.Button(label=text)
            b.set_can_focus(False)
            put(b, False, False, 0)
        style = row.get_style_context()
        style.add_class("ccbar")
        bar.connect("enter-notify-event", lambda _w, _e: style.add_class("lit") and None)
        bar.connect("leave-notify-event", lambda _w, _e: style.remove_class("lit") and None)

    def bar_height(self):
        return self.web.translate_coordinates(self.win, 0, 0)[1]

    def mark(self, what):
        if self.marking:
            self.marks.append((what, time.monotonic()))
        return False

    # ---- the orders of the measuring side
    def read(self):
        for text in sys.stdin:
            self.soon(self.order, json.loads(text))
        self.soon(self.g.Gtk.main_quit)            # the tool is gone

    def say(self, n, **more):
        sys.stdout.write(json.dumps(dict(more, n=n)) + "\n")
        sys.stdout.flush()

    def order(self, m):
        n, op = m["n"], m["op"]
        if self.failed:
            self.say(n, error=self.failed[0])
        elif op == "js":
            self.run_js(n, m["script"])
        elif op == "print":
            (self.panes.print_out.set if m["on"] else self.panes.print_out.clear)()
            self.answers.moving = m["on"]
            self.say(n, ok=True)
        elif op == "marks":
            got, self.marks, self.marking = self.marks, [], m["on"]
            self.say(n, marks=got)
        elif op == "facts":
            W, win = self.g.WebKit2, self.win.get_window()
            self.say(n, connections=self.panes.opened, active=self.win.is_active(), focus=self.web.has_focus(), buffer_scale=win.get_scale_factor(), width=win.get_width(), height=win.get_height(), bar=self.bar_height(),
                     no_fixture=sorted(self.answers.unknown),
                     webkit="%d.%d.%d" % (W.get_major_version(), W.get_minor_version(), W.get_micro_version()))
        elif op == "quit":
            self.say(n, ok=True)
            self.g.Gtk.main_quit()

    def run_js(self, n, script):
        def ended(web, result):
            try:
                self.say(n, value=json.loads(web.evaluate_javascript_finish(result).to_string()))
            except Exception as e:  # noqa: BLE001 - told to the measuring side
                self.say(n, error=str(e)[:300])
        self.web.evaluate_javascript("JSON.stringify((() => { const BAR = %d; %s })() ?? null)" % (self.bar_height(), script), -1, None, None, None, ended)


if __name__ == "__main__":
    w = Window(json.loads(sys.argv[1]))
    threading.Thread(target=w.read, daemon=True).start()
    w.g.Gtk.main()
    os._exit(0)                                    # threads of the fixtures may be in the middle of a write
