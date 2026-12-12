# -*- coding: utf-8 -*-
"""Terminal: a macOS notification when a Claude pane starts waiting for Ve's answer (`termwait`).

The board server starts `start_loop()` next to termrestart's loop (`graphserver.serve`). Each round (every `EVERY`
s, a few small files per pane) it posts ONE notification per waiting episode (a pane's `ask_at`), at most one per
repo per `PER_REPO` s (an episode held back by that limit goes out on a later round if it still waits). Episodes
already waiting when the server starts are taken as seen (a board restart never repeats them). The text is built
ONLY from the repo folder's name and the pane number, never from Claude's output, and reaches `osascript` as an
argv item after `--` (no shell, no AppleScript source built from it: `on run argv`; without `--` a folder named
`-e...` would be one more script for osascript). Config `term_notify` false turns it off. The same thread runs
`termidle`'s round (a repo gone quiet), which posts through `post`. Standard library only."""
import re
import subprocess
import sys
import threading
import time

from . import config, termwait

EVERY = 5.0                     # seconds between rounds
PER_REPO = 60.0                 # at most one notification per repo per this many seconds
FORGET = 900.0                  # an episode gone this long is forgotten (a restarting pane's comes back: termsess)
OSASCRIPT = "/usr/bin/osascript"
SCRIPT = ("on run argv", 'display notification (item 1 of argv) with title "ccbridge"', "end run")
LABEL = {"permission": "permission", "question": "question", "elicitation": "question", "asked": "question"}
# C0, DEL, C1; bidi marks, embeddings, overrides, isolates (they reorder the text); line separators; lone surrogates
_CTRL = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]")


def clean(name):
    """A repo folder's name for a notification: control and bidi characters dropped, 60 characters at most."""
    return _CTRL.sub("", str(name))[:60] or "repo"


def text(name, pane, kind):
    """The notification's text: repo name + pane number."""
    return f"{clean(name)}: pane {int(pane)} is waiting for you ({LABEL.get(kind, 'question')})"


def argv(msg):
    out = [OSASCRIPT]
    for line in SCRIPT:
        out += ["-e", line]
    return out + ["--", msg]             # the end of osascript's options: the text is never one


def osascript(av):
    subprocess.run(av, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
                   check=False)


def post(runner, msg):
    """Post `msg` with `runner` (`osascript`, a test's fake); a failure is logged, never raised."""
    try:
        runner(argv(msg))
    except (OSError, subprocess.SubprocessError) as e:
        print(f"termnotify: {type(e).__name__}: {e}", file=sys.stderr)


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
        for ep, (key, w) in sorted(eps.items(), key=lambda x: (x[1][0], x[0])):
            if ep in self.seen or now - self.last.get(key, float("-inf")) < PER_REPO:
                continue
            msg = text(w.get("name") or key, w["pane"], w["kind"])
            post(self.run, msg)
            self.seen[ep] = now
            self.last[key] = now
            sent.append(msg)
        return sent


def start_loop(every=EVERY, notifier=None, idle=None, overview=None):
    """The board server's notification thread (daemon): the questions' round, the quiet repos' (`termidle`), then the
    Overview feed's (`overview_watch.notify_round`); never raises. -> an Event: set it to end the loop."""
    from . import overview_watch, termidle                # they import this module
    done, rounds = threading.Event(), (notifier or Notifier(), idle or termidle.Watcher(), overview or overview_watch.Round())

    def loop():
        while not done.wait(every):
            for n in rounds:
                try:
                    n.round()
                except Exception as e:  # noqa: BLE001 - the loop keeps running
                    print(f"termnotify: {type(e).__name__}: {e}", file=sys.stderr)
    threading.Thread(target=loop, name="termnotify", daemon=True).start()
    return done
