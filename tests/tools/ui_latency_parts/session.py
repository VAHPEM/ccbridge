# -*- coding: utf-8 -*-
"""A private headless GNOME session of the tool's own: buses, PipeWire, compositor, a home folder; one monitor of a given size and
scale. Everything in it is a child of this process, carries `MARK` in its environment and ends with this process, also when that is
killed (PR_SET_PDEATHSIG); `end` ends the rest by that mark and removes the folder; `outlive` is for programs that detach. Nothing of the caller's desktop is used:
the environment is built from nothing. Linux only (GNOME Shell 47 or newer; tried with 50)."""
import ctypes
import functools
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import tmp_owner  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from ccbridge import procenv  # noqa: E402

MARK = "UI_LATENCY_SESSION"
PREFIX = "ccbtui-"
START_S = 120                                           # s: on a busy machine the shell's first answer alone took more than 10
ANSWER_S = 60
PROGRAMS = ("/usr/bin/gnome-shell", "/usr/bin/dbus-daemon", "/usr/bin/pipewire", "/usr/bin/wireplumber", "/usr/bin/gsettings")
# no service folder: nothing is started by a call on the bus (no portal, no gvfs: they would leave mounts)
BUS = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>session</type><listen>unix:path=%s</listen><auth>EXTERNAL</auth>
<policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/>
<allow own="*"/></policy></busconfig>
"""
NO_HARDWARE = """wireplumber.profiles = { main = {
  hardware.audio = disabled, hardware.bluetooth = disabled, hardware.video-capture = disabled } }
"""
SETTINGS = (("org.gnome.shell", "welcome-dialog-last-shown-version", "'999'"),
            ("org.gnome.desktop.session", "idle-delay", "uint32 0"),
            ("org.gnome.desktop.screensaver", "lock-enabled", "false"),
            ("org.gnome.desktop.interface", "enable-hot-corners", "false"),
            ("org.gnome.desktop.interface", "enable-animations", "false"),      # the shell's; the page's is an option of `window`
            ("org.gnome.desktop.notifications", "show-banners", "false"),       # the shell's own would lie over the window
            ("org.gnome.mutter", "experimental-features", "['scale-monitor-framebuffer']"))
DC = "org.gnome.Mutter.DisplayConfig"


class Trouble(Exception):
    """The session or something in it does not work; the text says what."""


def aside(call, seconds):
    """call() on a thread of its own, for what may never come back -> whether it did within `seconds`; else it is left behind."""
    ended, wrong = threading.Event(), []

    def body():
        try:
            call()
        except BaseException as e:  # noqa: BLE001 - raised below, in the caller's thread
            wrong.append(e)
        ended.set()
    threading.Thread(target=body, daemon=True).start()
    came = ended.wait(seconds)
    if came and wrong:
        raise wrong[0]
    return came


def _with_parent(parent):
    """In a new child: it ends with the tool, also when that ended just now."""
    ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0)            # PR_SET_PDEATHSIG
    if os.getppid() != parent:
        os._exit(1)


def marked(ident, folder):
    """[(pid, start time)] of the running processes of this session, whoever their parent is by now: they have its mark or name its
    folder (a new one for each session) in their environment or arguments."""
    want, folder, out = ("%s=%s" % (MARK, ident)).encode(), os.fsencode(folder), []
    envs = {}
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == os.getpid():
            continue
        try:
            with open("/proc/%s/environ" % name, "rb") as f:
                envs[name] = f.read()
        except OSError:
            pass
    # environ (and cmdline) read empty in the middle of an exec: the empty ones are read again, all together
    for name, (again, _sure) in procenv._settle([n for n, env in envs.items() if not env]).items():
        envs[name] = again or b""
    for name, found in envs.items():
        try:
            with open("/proc/%s/cmdline" % name, "rb") as f:
                if want not in found.split(b"\0") and folder not in found and folder not in f.read():
                    continue
            with open("/proc/%s/stat" % name, "rb") as f:
                st = f.read().rpartition(b")")[2].split()
            if st[0] not in (b"Z", b"X"):
                out.append((int(name), st[19]))
        except (OSError, IndexError):
            pass
    return out


def mounts_below(folder):
    """The mount points at or below `folder`."""
    out = []
    with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as f:
        for line in f:
            at = line.split()[4].replace("\\040", " ")
            if at == folder or at.startswith(folder + "/"):
                out.append(at)
    return out


class Session:
    """`with Session(3840, 2160, 1.5) as s:` ... `s.spawn(argv, more_env)`; `s.left`, after the end: what could not be removed."""

    running = []                                                  # those not ended yet, for the guard of `ui_latency.bounded`

    def __init__(self, width, height, scale):
        self.width, self.height, self.scale = width, height, scale
        self.folder = self.con = None
        self.watcher = self.watching = None                       # the pipe's end here; (pid, start time) of the process that watches
        self.procs, self.left, self.found = [], None, 0           # found: lost drawings a second look brought (`eyes`)
        self.ident = "%d-%s" % (os.getpid(), os.urandom(4).hex())

    def __enter__(self):
        Session.running.append(self)
        try:
            self._start()
            return self
        except BaseException:
            self.end()
            raise

    def __exit__(self, *_exc):
        self.end()

    # ---- the start
    def _start(self):
        missing = [p for p in PROGRAMS if not os.access(p, os.X_OK)]
        if missing or not sys.platform.startswith("linux"):
            raise Trouble("the test window needs Linux with GNOME; missing: " + (", ".join(missing) or "Linux"))
        tmp_owner.sweep()
        self.folder = tmp_owner.folder(PREFIX)
        home, run = self.folder + "/home", self.folder + "/run"
        self.env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "SHELL": "/bin/sh", "USER": "tester", "LOGNAME": "tester",
            "HOME": home, "TMPDIR": self.folder + "/tmp", "XDG_RUNTIME_DIR": run, MARK: self.ident,
            "XDG_CONFIG_HOME": home + "/.config", "XDG_CACHE_HOME": home + "/.cache",
            "XDG_DATA_HOME": home + "/.local/share", "XDG_STATE_HOME": home + "/.local/state",
            "XDG_DATA_DIRS": "/usr/local/share:/usr/share", "XDG_CONFIG_DIRS": "/etc/xdg",
            "XDG_CURRENT_DESKTOP": "GNOME", "XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "ui-wl",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=%s/bus" % run, "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=%s/sys" % run,
            "GSETTINGS_BACKEND": "keyfile", "GVFS_DISABLE_FUSE": "1", "GIO_USE_VFS": "local", "NO_AT_BRIDGE": "1",
            "PULSE_SERVER": "unix:%s/no-pulse" % run, "PYTHONDONTWRITEBYTECODE": "1"}
        for name in ("HOME", "TMPDIR", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
            os.makedirs(self.env[name], 0o700, exist_ok=True)
        for sock in ("sys", "bus"):
            conf = "%s/%s.conf" % (self.folder, sock)
            Path(conf).write_text(BUS % ("%s/%s" % (run, sock)))
            self.spawn(["/usr/bin/dbus-daemon", "--nofork", "--config-file=" + conf], name="bus")
            self.wait("the bus", lambda sock=sock: os.path.exists("%s/%s" % (run, sock)))
        for schema, key, value in SETTINGS:
            self.setting(schema, key, value)
        conf = Path(self.env["XDG_CONFIG_HOME"], "wireplumber", "wireplumber.conf.d")
        conf.mkdir(parents=True)
        (conf / "50-no-hardware.conf").write_text(NO_HARDWARE)
        self.spawn(["/usr/bin/pipewire"])
        self.wait("PipeWire", lambda: os.path.exists(run + "/pipewire-0"))
        self.spawn(["/usr/bin/wireplumber"])
        env = {"WAYLAND_DISPLAY": None}
        self.spawn(["/usr/bin/gnome-shell", "--headless", "--no-x11", "--unsafe-mode", "--wayland-display", self.env["WAYLAND_DISPLAY"],
                    "--virtual-monitor", "%dx%d" % (self.width, self.height)], env)
        from gi.repository import Gio
        self.con = Gio.DBusConnection.new_for_address_sync(
            self.env["DBUS_SESSION_BUS_ADDRESS"], Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        self.con.set_exit_on_close(False)
        self.wait("GNOME Shell", lambda: self.owned("org.gnome.Shell") and self.owned(DC), START_S)
        self.set_scale()
        self.no_overview()
        self.redraw(True)

    def no_overview(self):
        """GNOME starts in its overview, where windows are small pictures."""
        from gi.repository import GLib
        shell, props = ("org.gnome.Shell", "/org/gnome/Shell"), "org.freedesktop.DBus.Properties"
        def shown():
            try:
                return self.call(*shell, props, "Get", "(ss)", "org.gnome.Shell", "OverviewActive")[0]
            except GLib.Error:                     # the shell has its name before it has its object
                return None
        def left():
            if shown():
                self.call(*shell, props, "Set", "(ssv)", "org.gnome.Shell", "OverviewActive", GLib.Variant("b", False))
                time.sleep(0.2)
                return False
            return True
        # it opens at the end of the shell's start; left before that, the pane that keeps the pointer away meanwhile may stay
        self.wait("the overview", shown, START_S)
        time.sleep(1)
        self.wait("the end of the overview", left, START_S)

    def setting(self, schema, key, value):
        r = subprocess.run(["/usr/bin/gsettings", "set", schema, key, value], env=self.env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=20)
        if r.returncode:
            raise Trouble("gsettings %s %s: %s" % (schema, key, r.stderr.strip()[-200:]))

    def spawn(self, argv, env=None, name=None, out=None):
        """A program in the session; `env`: more variables, None takes one away. Its output goes to <folder>/<name>.log."""
        full = dict(self.env)
        for k, v in (env or {}).items():
            if v is None:
                full.pop(k, None)
            else:
                full[k] = v
        log = open("%s/%s.log" % (self.folder, name or os.path.basename(argv[0])), "ab")
        with log:
            p = subprocess.Popen(argv, env=full, cwd=full["HOME"], stdin=subprocess.PIPE if out else subprocess.DEVNULL,
                                 stdout=out or log, stderr=log, start_new_session=True,
                                 preexec_fn=functools.partial(_with_parent, os.getpid()))
        p.ui_name = name or os.path.basename(argv[0])
        self.procs.append(p)
        return p

    def outlive(self):
        """For programs that detach, which PR_SET_PDEATHSIG does not reach: a process that ends the session when this one is gone without
        `end`, or in the middle of it. It is no child of this process and has no tag of a pane, so what kills this one with all below
        it spares it. `end` ends it last."""
        self.watcher = subprocess.Popen([sys.executable, "-B", os.path.abspath(__file__), self.ident, self.folder], env={"PATH": self.env["PATH"]},
                                        cwd="/", stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        ready = self.watcher.stdout.read()                        # its first process ends once the second is on its own
        self.watcher.stdout.close()
        self.watching = next((p for p in marked(self.ident, self.folder) if b"%d" % p[0] == ready), None)
        if self.watcher.wait() or not self.watching:
            raise Trouble("the watcher of the session did not start")

    def tail(self, name, most=600):
        try:
            return Path(self.folder, name + ".log").read_text("utf-8", "replace")[-most:].strip()
        except OSError:
            return ""

    def alive(self):
        """Trouble as soon as a part of the session has ended by itself (`TestWindow.close` takes its window off the list)."""
        for p in self.procs:
            if p.poll() is not None and p.ui_name in ("bus", "pipewire", "wireplumber", "gnome-shell", "window", "recorder"):
                raise Trouble("%s ended with %s: %s" % (p.ui_name, p.returncode, self.tail(p.ui_name)))

    def wait(self, what, test, seconds=30):
        end = time.monotonic() + seconds
        while not test():
            self.alive()
            if time.monotonic() > end:
                raise Trouble("%s did not come within %d s" % (what, seconds))
            time.sleep(0.05)

    # ---- the bus
    def call(self, name, path, interface, method, signature=None, *values):
        from gi.repository import Gio, GLib
        body = GLib.Variant(signature, values) if signature else None
        out = self.con.call_sync(name, path, interface, method, body, None, Gio.DBusCallFlags.NO_AUTO_START, ANSWER_S * 1000, None)
        return out.unpack() if out else ()

    def redraw(self, sure=False):
        """The compositor draws its whole screen once more (`--unsafe-mode` lets the bus of this session ask for it). It is only
        told so; `sure`: wait for the answer, Trouble if it does not."""
        from gi.repository import Gio, GLib
        shell, script = ("org.gnome.Shell", "/org/gnome/Shell", "org.gnome.Shell", "Eval"), "global.stage.queue_redraw()"
        if not sure:
            self.con.call(*shell, GLib.Variant("(s)", (script,)), None, Gio.DBusCallFlags.NO_AUTO_START, 10000, None, None)
        elif not self.call(*shell, "(s)", script)[0]:
            raise Trouble("GNOME Shell does not draw again when asked")

    def owned(self, name):
        return self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner", "(s)", name)[0]

    # ---- the monitor
    def monitors(self):
        return self.call(DC, "/org/gnome/Mutter/DisplayConfig", DC, "GetCurrentState")

    def set_scale(self):
        """The nearest scale the compositor offers for the mode (1.5 is offered as 1.5 at 3840x2160)."""
        from gi.repository import GLib
        serial, monitors, _logical, _props = self.monitors()
        (connector, *_id), modes, _p = monitors[0]
        mode = next((m for m in modes if m[1] == self.width and m[2] == self.height), modes[0])
        scale = min(mode[5], key=lambda s: abs(s - self.scale))
        if abs(scale - self.scale) > 0.02:
            raise Trouble("the compositor offers no scale of %g, only %s" % (self.scale, ", ".join("%g" % s for s in mode[5])))
        self.call(DC, "/org/gnome/Mutter/DisplayConfig", DC, "ApplyMonitorsConfig", "(uua(iiduba(ssa{sv}))a{sv})", serial, 1,
                  [(0, 0, scale, 0, True, [(connector, mode[0], {})])], {"layout-mode": GLib.Variant("u", 1)})
        self.wait("the scale", lambda: abs(self.monitors()[2][0][2] - scale) < 0.001, 10)

    def logical_size(self):
        """-> (logical width, logical height, scale) of the one monitor, as the compositor says it."""
        _serial, monitors, logical, _props = self.monitors()
        scale = logical[0][2]
        mode = next(m for m in monitors[0][1] if m[6].get("is-current"))
        return round(mode[1] / scale), round(mode[2] / scale), scale

    def compositor(self):
        """What the compositor draws with, by its own log: without a graphics card its part of each time is longer than on a desktop."""
        log = self.tail("gnome-shell", 100000)
        return "the processor" if "renderer without GPU" in log else "a graphics card" if "renderer for " in log else "unknown"

    # ---- the end
    def others(self, folder):
        """The session's running processes without its watcher."""
        return [p for p in marked(self.ident, folder) if p != self.watching]

    def unwatch(self, folder):
        """The watcher ends, and has ended on return."""
        end = time.monotonic() + 5
        while self.watching in marked(self.ident, folder) and time.monotonic() < end:
            try:
                os.kill(self.watching[0], signal.SIGKILL)
            except OSError:
                pass
            time.sleep(0.02)
        if self.watcher:
            self.watcher.stdin.close()

    def end(self):
        """Nothing stays: processes, mounts, files. Sets `left`. The guard may call it while the main thread is in it."""
        folder, con, self.con = self.folder, self.con, None
        if folder is None:
            self.left = self.left or {}
            self.off()
            return
        if con is not None:
            try:
                aside(lambda: con.close_sync(None), 2)
            except Exception:  # noqa: BLE001 - the bus may be gone already
                pass
        for sig, seconds in ((signal.SIGTERM, 3), (signal.SIGKILL, 5)):
            for p in reversed(self.procs):
                if p.poll() is None:
                    p.send_signal(sig)
            for pid, _start in self.others(folder):
                try:
                    os.kill(pid, sig)
                except OSError:
                    pass
            end = time.monotonic() + seconds
            while time.monotonic() < end and (any(p.poll() is None for p in self.procs) or self.others(folder)):
                time.sleep(0.02)
            if not self.others(folder):
                break
        for p in self.procs:
            for f in (p.stdin, p.stdout):
                if f:
                    f.close()
        left = {"processes": self.others(folder), "mounts": mounts_below(folder)}
        if not left["mounts"]:
            tmp_owner.remove(folder)
        self.unwatch(folder)                                      # last: until here a kill of this process leaves the rest to it
        left["folder"] = [folder] if os.path.lexists(folder) else []
        self.left = {k: v for k, v in left.items() if v}
        self.folder = None
        self.off()

    def off(self):
        if self in Session.running:
            Session.running.remove(self)


def watch(ident, folder):
    """The process of `Session.outlive`: waits until the tool's end of the pipe is closed, however the tool ended."""
    if os.fork():
        os._exit(0)
    os.setsid()
    os.write(1, b"%d" % os.getpid())
    os.dup2(2, 1)
    while os.read(0, 4096):
        pass
    s = Session(0, 0, 1)
    s.ident, s.folder = ident, folder
    s.end()


if __name__ == "__main__":
    watch(*sys.argv[1:])
