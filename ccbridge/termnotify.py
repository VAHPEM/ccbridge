# -*- coding: utf-8 -*-
"""Terminal: a macOS notification when a Claude pane starts waiting for Ve's answer (`termwait`).

The board server starts `start_loop()` next to termrestart's loop (`graphserver.serve`). Each round (every `EVERY`
s, a few small files per pane) it posts ONE notification per waiting episode (a pane's `ask_at`), at most one per
repo per `PER_REPO` s (an episode held back by that limit goes out on a later round if it still waits). Episodes
already waiting when the server starts are taken as seen (a board restart never repeats them). The text is built
ONLY from the repo folder's name and the pane number / owner, never from Claude's output, and reaches `osascript` as an
argv item after `--` (no shell, no AppleScript source built from it: `on run argv`; without `--` a folder named
`-e...` would be one more script for osascript). Config `term_notify` false turns it off. The same thread runs
`termidle`'s round (a repo gone quiet), which posts through `post`. Standard library only.

On Linux the same text goes to `notify-send` (`linux_argv`) when it exists and a session bus is reachable (`bus`), else
nowhere: the board may run before anyone has logged in. A click on it opens the app at the page that `post` was given
(`Click`: a thread waits for it, at most `CLICKS` at a time, `CLICK_S` s each)."""
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

from . import config, deskapp, eureka_ids, ntfy, proctree, stopall, termrecord, termsess, termwait

EVERY = 5.0                     # seconds between rounds
PER_REPO = 60.0                 # at most one notification per repo per this many seconds
GRACE = 20.0                    # a pane's host gone this long counts as closed (a restart brings it back sooner)
FORGET = 900.0                  # an episode gone this long is forgotten (a restarting pane's comes back: termsess)
CLICK_S, CLICKS = 600.0, 8      # s that a notice's click is waited for; so many at a time, the next have no click
OSASCRIPT = "/usr/bin/osascript"
SCRIPT = ("on run argv", 'display notification (item 1 of argv) with title "ccbridge"', "end run")
LABEL = {"permission": "permission", "question": "question", "elicitation": "question", "asked": "question"}
# C0, DEL, C1; bidi marks, embeddings, overrides, isolates (they reorder the text); line separators; lone surrogates
_CTRL = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]")


def clean(name):
    """A repo folder's name for a notification: control and bidi characters dropped, 60 characters at most."""
    return _CTRL.sub("", str(name))[:60] or "repo"


def text(name, pane, kind):
    """The notification's text: repo name + pane number (a per-owner Eureka, "e:<owner>": its owner)."""
    who = f"Eureka of {clean(eureka_ids.owner_of_pid(pane))}" if eureka_ids.is_owned(pane) else f"pane {int(pane)}"
    return f"{clean(name)}: {who} is waiting for you ({LABEL.get(kind, 'question')})"


class Argv(list):
    route = None                         # the app's page for the click (Linux)


def argv(msg, route=None):
    out = Argv([OSASCRIPT])
    out.route = route
    for line in SCRIPT:
        out += ["-e", line]
    out += ["--", msg]
    return out                           # the end of osascript's options: the text is never one


def osascript(av):
    if proctree._linux():
        return notify_send(av[-1], getattr(av, "route", None))
    subprocess.run(av, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
                   check=False)


def bus():
    """The address of a session bus that answers (Linux): the environment's, else the one of the user's systemd, which a
    board started at boot has; None without one."""
    run = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    for addr in (os.environ.get("DBUS_SESSION_BUS_ADDRESS"), f"unix:path={run}/bus"):
        m = re.match(r"unix:path=([^,;]+)", addr or "")
        if not m:
            if addr:
                return addr              # another kind of address: only notify-send can try it
            continue
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(2)
                s.connect(m.group(1))
            return addr
        except OSError:
            continue
    return None


def linux_argv(prog, msg, extra=()):
    """The text is one argument after `--`. notify-send undoes backslash escapes in it and a desktop reads markup
    (`<b>`, `&amp;`): both escaped, so a folder's name is shown as it is."""
    body = msg.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\\", "\\\\")
    return [prog, "--app-name=ccbridge", *extra, "--", "ccbridge", body]


def notify_send(msg, route=None):
    prog = shutil.which("notify-send")
    addr = bus() if prog else None
    if not addr:
        return
    env = dict(os.environ, DBUS_SESSION_BUS_ADDRESS=addr, LC_ALL="C.UTF-8")     # under a plain C locale it refuses a name that is not ASCII
    if route and _clicks.acquire(blocking=False):
        threading.Thread(target=_wait_click, args=(prog, msg, route, env), name="notice-click", daemon=True).start()
    else:
        _plain(prog, msg, env)


_clicks = threading.BoundedSemaphore(CLICKS)


def _plain(prog, msg, env):
    subprocess.run(linux_argv(prog, msg), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=10, check=False, env=env)


def _wait_click(prog, msg, route, env):
    """The notice with its click: notify-send ends when the notice was clicked or closed. An older one that does not know the
    options shows nothing and fails at once: then the plain notice."""
    p = None
    try:
        rc, clicked, token = _click(prog, msg, env)
        if clicked:
            p = deskapp.start_window(route, token)[0]
        elif rc:
            _plain(prog, msg, env)
    except Exception as e:  # noqa: BLE001 - a notice never raises
        print(f"termnotify: {type(e).__name__}: {e}", file=sys.stderr)
    finally:
        _clicks.release()
    if p:
        p.wait()                         # reaped at its end: a new window may live for days


def _click(prog, msg, env):
    """-> (notify-send's exit code or None: nobody clicked in time, clicked, the desktop's token or None)."""
    r, w = os.pipe()
    with open(r, "rb") as token:
        try:
            p = subprocess.Popen(linux_argv(prog, msg, ("--action=default=Open", f"--activation-token-fd={w}")), pass_fds=(w,),
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        finally:
            os.close(w)
        try:
            out = p.communicate(timeout=CLICK_S)[0]
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            return None, False, None
        said = token.read(4096).decode("ascii", "replace").strip()
    return p.returncode, out.strip() == b"default", said if re.fullmatch(r"[!-~]{1,1000}", said) else None


def linux_row():
    """`ccbridge doctor`'s row on Linux."""
    prog, name = shutil.which("notify-send"), "screen notifications"
    if not prog:
        return "INFO", name, "none: notify-send not found: sudo apt install libnotify-bin"
    if not bus():
        return "INFO", name, "none here: no session bus answers (nobody is logged in to a desktop?)"
    return "OK", name, f"{prog} (a waiting pane, a quiet repo)"


def post(runner, msg, route="#/"):
    """Post `msg` with `runner` (`osascript`, a test's fake), its click opening the app's page `route`; a failure is logged, never raised. Also to ntfy
    (`ntfy.notify`, off without config `ntfy_topic`)."""
    ntfy.notify(msg)
    try:
        runner(argv(msg, route))
    except (OSError, subprocess.SubprocessError) as e:
        print(f"termnotify: {type(e).__name__}: {e}", file=sys.stderr)


def pane_route(key, pane):
    """The Terminal page of repository `key` (`webterm.repo_key`), at its pane; a Eureka's owner has no page of its own there."""
    return f"#/terminal/{key}" + (f"/{pane}" if type(pane) is int else "")


def enabled(*keys):
    """Is none of the config `keys` (default `term_notify`) false?"""
    try:
        cfg = config.load()
        return all(cfg.get(k, True) is not False for k in keys or ("term_notify",))
    except (SystemExit, Exception):  # noqa: BLE001 - a broken config.json: keep the default (on)
        return True


class Notifier:
    def __init__(self, run=None, clock=time.time, waiting=None):
        self.run = run or osascript
        self.clock, self.waiting = clock, waiting or (lambda: termwait.all_waiting(names=True))
        self.seen = None        # {episode (pane, ask_at): last time it waited}: notified, or waiting at the first round
        self.last = {}          # repo key -> time of its last notification

    def round(self):
        """One round; -> the texts posted."""
        if not enabled():
            self.seen = None    # turned back on later: what waits then counts as seen
            return []
        now, now_waiting = self.clock(), self.waiting()
        # no repo key in an episode: a rename gives the pane a new key, its unanswered question stays the same one
        eps = {(w["pane"], w["at"]): (k, w) for k, ws in now_waiting.items() for w in ws}
        if self.seen is None:
            self.seen = dict.fromkeys(eps, now)
            return []
        self.seen.update((ep, now) for ep in eps if ep in self.seen)
        self.seen = {ep: t for ep, t in self.seen.items() if now - t < FORGET}
        sent = []
        for ep, (key, w) in sorted(eps.items(), key=lambda x: (x[1][0], str(x[0][0]), x[0][1])):
            if ep in self.seen or now - self.last.get(key, float("-inf")) < PER_REPO:
                continue
            msg = text(w.get("name") or key, w["pane"], w["kind"])
            post(self.run, msg, pane_route(key, w["pane"]))
            self.seen[ep] = now
            self.last[key] = now
            sent.append(msg)
        return sent


class Closed:
    """A Claude pane (1-6) the record says should run whose host was seen running and is now gone for `GRACE` s: ONE
    "pane N of <repo> closed". Never for Stop all (`stopall.stopped`), Ve's Stop / Close (they drop the record's
    entry), a pane already stopped when the board started, or a `ps` that failed (`termsess.status`: still running)."""
    def __init__(self, run=None, clock=time.time, status=None, record=None):
        self.run, self.clock = run or osascript, clock
        self.status, self.record = status or termsess.status, record or termrecord.read_record
        self.live, self.gone = set(), {}

    def round(self):
        if not enabled() or stopall.stopped():
            self.live, self.gone = set(), {}
            return []
        now, sent = self.clock(), []
        recs = {r: e for r, e in self.record().items() if type(e["pane"]) is int and 1 <= e["pane"] <= 6}
        self.live &= set(recs)
        self.gone = {r: t for r, t in self.gone.items() if r in recs}
        for r, e in sorted(recs.items()):
            try:
                state = self.status(e["key"], e["pane"])["state"]
            except Exception:  # noqa: BLE001 - could not look: not "gone"
                continue
            if state == "running":
                self.live.add(r)
                self.gone.pop(r, None)
            elif r in self.live and now - self.gone.setdefault(r, now) >= GRACE:
                msg = f"{clean(os.path.basename(str(e.get('repo')).rstrip('/')) or e['key'])}: pane {e['pane']} closed"
                post(self.run, msg, pane_route(e["key"], e["pane"]))
                self.live.discard(r)
                self.gone.pop(r, None)
                sent.append(msg)
        return sent


def start_loop(every=EVERY, notifier=None, idle=None, overview=None, awake=None, closed=None, plans=None):
    """The board server's notification thread (daemon): the questions' round, the quiet repos' (`termidle`), then the
    Overview feed's (`overview_watch.notify_round`), the plans' (`plan_notice`); never raises. -> an Event: set it to end the loop."""
    from . import overview_watch, pause_step, plan_notice, termidle    # they import this module
    if not awake and sys.platform == "darwin":
        from .macos import keepawake
        awake = keepawake.Round()
    done, rounds = threading.Event(), (notifier or Notifier(), idle or termidle.Watcher(), overview or overview_watch.Round(),
                    *([awake] if awake else []), closed or Closed(), pause_step.Round(),
                    plans or plan_notice.Round())

    def loop():
        while not done.wait(every):
            for n in rounds:
                try:
                    n.round()
                except Exception as e:  # noqa: BLE001 - the loop keeps running
                    print(f"termnotify: {type(e).__name__}: {e}", file=sys.stderr)
    threading.Thread(target=loop, name="termnotify", daemon=True).start()
    return done
