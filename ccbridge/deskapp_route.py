# -*- coding: utf-8 -*-
"""A page asked for from outside the app's window (`ccbridge app open`, the click on a notice; docs/design/APP-ONLY.md, section 7):
the process with the route (`python -m ccbridge.deskapp_win --route ROUTE`) sends it to the window of this home that is open
(`hand_over`: `org.gtk.Actions.Activate`, action `route`, over the session bus, no display needed); the window takes it
(`action`) and turns its page there (`go`). `gi`'s modules come from the caller, as `g`."""
import sys

from . import deskapp

BUS_MS = 10000
HASH_JS = "location.hash = route;"


def load_gio():
    """-> what `hand_over` needs: no Gtk, which wants a display."""
    from types import SimpleNamespace

    from gi.repository import Gio, GLib
    return SimpleNamespace(Gio=Gio, GLib=GLib)


def hand_over(g, route, token=None):
    """Have the window of this home that is open show `route` and come to the front -> True; False: none is open."""
    name, V = deskapp.bus_name(), g.GLib.Variant
    try:
        bus = g.Gio.bus_get_sync(g.Gio.BusType.SESSION, None)
        there = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                              V("(s)", (name,)), None, g.Gio.DBusCallFlags.NONE, BUS_MS, None)
        if not there.unpack()[0]:
            return False
        about = {k: V("s", token) for k in ("desktop-startup-id", "activation-token") if token}
        bus.call_sync(name, "/" + name.replace(".", "/"), "org.gtk.Actions", "Activate",
                      V("(sava{sv})", ("route", [V("s", route)], about)), None, g.Gio.DBusCallFlags.NONE, BUS_MS, None)
        return True
    except g.GLib.Error as e:            # no bus, or the window ended meanwhile: open one
        print(f"no open window took the page: {e}", file=sys.stderr, flush=True)
        return False


def register(g, app, route):
    """Take the window's name on the bus. Another start may have taken it since `hand_over` asked: then `app.run` only has that
    window come to the front, so the page is sent to it here."""
    app.register(None)
    if route and app.get_is_remote():
        app.activate_action("route", g.GLib.Variant("s", route))


def action(g, handler):
    act = g.Gio.SimpleAction.new("route", g.GLib.VariantType.new("s"))
    act.connect("activate", handler)
    return act


def go(g, web, route):
    """The route is an argument of the script, never inside its text."""
    args = g.GLib.Variant("a{sv}", {"route": g.GLib.Variant("s", route)})
    web.call_async_javascript_function(HASH_JS, -1, args, None, None, None, None)
