# -*- coding: utf-8 -*-
"""CLI: `ccbridge read -- CMD ARG...` and `ccbridge read FILE` (docs/design/HELPERS.md section 5): the short of a long
output, the whole in a file. The second command a worker may run (after `ccbridge log`): it calls no
`refuse_inside_worker()`, because it does only what the worker can do itself: CMD is its child, same user, sandbox,
environment (and one mark, helper_stop.VAR), folder and standard input, no shell of its own. A command that a rule refuses is
refused here (helper_judge).

The output goes to `<job folder>/out/NNNN.txt` (helper_read.new_file), outside a job or where that cannot be written (Mast's
sandbox) under the user's temporary folder; the path is never an argument. The exit code is CMD's own (a signal: 128 + n).
TERM, INT, HUP: passed on to CMD and all its descendants, what is left after GRACE_S is killed, then the answer is written.
After a normal end a process CMD left in the background lives on, as without `ccbridge read`: a detached `cat` reads its pipe to
the end (closed, the pipe would kill it at its next line); the answer says so.
Config `helpers_read` false: this process becomes CMD. An error in the reading: the output is shown whole; the
OFF_AFTER-th of a day switches the reading off for that day (a count in the temporary folder)."""
import datetime
import os
import select
import signal
import subprocess
import sys
import tempfile
import time

from . import config, helper_judge, helper_read, logs
from .cli_base import UsageError
from .helper_stop import Stop

LINGER_S = 1.0                  # after CMD's end: how long a pipe that a background process holds open is read
OFF_AFTER = 3
LAUNCHED = False                # bin/ccbridge started this process: it put its own folder first on PYTHONPATH (__main__)


def say(line):
    """One line to the standard error, past Python's buffer: what a full disk refuses there would fail again at Python's end, and
    make the exit code 120."""
    try:
        os.write(sys.stderr.fileno(), ("ccbridge read: %s\n" % line).encode("utf-8", "replace"))
    except (OSError, ValueError):
        pass


def _out(data):
    """Bytes to the standard output; one that is closed or full never changes the exit code."""
    try:
        sys.stdout.flush()
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        return True
    except OSError as e:
        if not isinstance(e, BrokenPipeError):
            say("the standard output cannot be written: %s" % (e.strerror or e))
        null = os.open(os.devnull, os.O_WRONLY)             # for what Python still holds and writes at its end
        os.dup2(null, sys.stdout.fileno())
        os.close(null)
        return False


# --- on or off ----------------------------------------------------------------------------------------------------
def _tmp():
    return helper_read.own_folder(os.path.join(os.path.realpath(tempfile.gettempdir()), "ccbridge-read-%d" % os.getuid()))


def _day():
    return "errors-" + datetime.date.today().isoformat()


def _errors_today():
    try:
        return os.path.getsize(os.path.join(_tmp(), _day()))
    except OSError:
        return 0


def _failed(why):
    """Count an error of the reading; the one that switches it off says so."""
    n = 0
    try:
        folder = _tmp()
        fd = os.open(os.path.join(folder, _day()), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, b"x")               # one byte an error: two calls at once need no lock
            n = os.fstat(fd).st_size
        finally:
            os.close(fd)
        for old in os.listdir(folder):
            if old.startswith("errors-") and old != _day():
                os.unlink(os.path.join(folder, old))
    except OSError:
        pass
    say("the reading failed (%s): the output is shown whole" % why)
    if n == OFF_AFTER:
        say("error %d of today: the reading is off until tomorrow, every output is shown whole" % n)


def enabled():
    try:
        on = config.load().get("helpers_read", True) is not False
    except (Exception, SystemExit):  # noqa: BLE001 - a broken config.json is another command's business
        on = True
    return on and _errors_today() < OFF_AFTER


def _become(cmd):
    """Without the reading: this process is the command from here on."""
    try:
        sys.stdout.flush()
        sys.stderr.flush()
        for name in ("SIGPIPE", "SIGXFSZ"):                 # Python ignores them, and an ignored signal is inherited
            signal.signal(getattr(signal, name), signal.SIG_DFL)
        os.execvp(cmd[0], cmd)
    except (OSError, ValueError) as e:
        return _not_started(cmd, e)


def _not_started(cmd, e):
    code = 127 if isinstance(e, FileNotFoundError) else 126
    say("%s: %s" % (cmd[0], getattr(e, "strerror", None) or e) +
        (" (one word: there is no shell here; for a line of shell: -- sh -c '...')" if len(cmd) == 1 and " " in cmd[0] else ""))
    return code


def _own_env():
    """CMD gets the environment of the caller: a test run in a worktree must not import the launcher's ccbridge."""
    first, _, rest = os.environ.get("PYTHONPATH", "").partition(os.pathsep)
    if LAUNCHED and first == str(config.repo_root()):
        if rest:
            os.environ["PYTHONPATH"] = rest
        else:
            del os.environ["PYTHONPATH"]


# --- the command and its processes ----------------------------------------------------------------------------------
class Sink:
    """Where the output goes: the file, or, once the disk refuses, straight to the standard output."""

    def __init__(self, keep):
        self.keep, self.open, self.why = keep, True, None

    def write(self, data):
        if self.why is None:
            try:
                self.keep.write(data)
                return
            except OSError as e:
                self.why = e.strerror or type(e).__name__
                data = self.keep.data() + self.keep.unsaved
        if self.open:
            self.open = _out(data)


def _read(p, take, step):
    """The output of the started CMD to `take` until its end and CMD's -> True when a background process still holds the pipe."""
    fd, end, held = p.stdout.fileno(), None, False
    while True:
        step(p)
        if end is None and p.poll() is not None:
            end = time.monotonic() + LINGER_S
        left = 0.2 if end is None else end - time.monotonic()
        if left <= 0:
            held = True
            break
        if select.select([fd], [], [], min(left, 0.2))[0]:
            data = os.read(fd, 1 << 16)
            if not data:
                break
            take(data)
    while p.poll() is None:                                 # it closed its output and works on
        step(p)
        time.sleep(0.05)
    return held


def _leave(p, held, stop):
    """Let go of the pipe; one that a process still holds gets another reader, after a signal too (Stop spares an older process that
    was handed the pipe). -> what the answer says about it, or None; after a signal: which were spared."""
    note = None
    if held:
        note = "a process it left in the background still runs; what that writes from now on is not kept"
        try:
            subprocess.Popen(["/bin/cat" if os.path.exists("/bin/cat") else "cat"], stdin=p.stdout, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True, cwd="/")
        except OSError:
            note = "a process it left in the background still runs, but its output is closed now: its next line may end it"
    p.stdout.close()
    return stop.spared() if stop.sent else note


def run(p, sink, stop):
    """Read all of CMD's output into `sink` -> `_leave`'s note."""
    held = _read(p, sink.write, stop.step)
    stop.end(p)
    return _leave(p, held, stop)


def _pass_on(p, sink, stop):
    """The reading broke while CMD runs: what is kept, then the rest as it comes -> `_leave`'s note. Signals go on, by the plain
    way if need be."""
    def anyway(act):
        def step(p):
            try:
                act(p)
            except Exception:  # noqa: BLE001 - perhaps the very thing that broke the reading
                if stop.got and p.poll() is None:
                    p.send_signal(signal.SIGKILL if time.monotonic() >= (stop.until or 0) else stop.got[-1])
        return step
    if sink.why is None:                                    # else the sink has shown it
        _out(sink.keep.data())
    held = _read(p, _out, anyway(stop.step))
    anyway(stop.end)(p)
    return _leave(p, held, stop)


def _open(meta):
    """-> (fd, path) of this call's file: the job's folder, else the temporary one."""
    job = (meta or {}).get("id")
    if job:
        try:
            return helper_read.new_file(str(config.jobs_dir() / job / "out"))
        except OSError:                                     # Mast's sandbox: no writes under ccbridge's home
            pass
    return helper_read.new_file(_tmp())


def _meta():
    """The meta of the job this process works for, or None."""
    from . import jobs
    try:
        ident = logs.identity()[1]
        return dict(jobs.resolve(ident).meta, id=ident) if ident else None
    except (LookupError, OSError, ValueError):
        return None


def read_command(cmd, meta=None):
    if not enabled():
        return _become(cmd)
    try:
        fd, path = _open(meta)
    except OSError as e:
        _failed("no file for the output: %s" % (e.strerror or e))
        return _become(cmd)
    keep = helper_read.Keep(fd)
    sink = Sink(keep)
    try:
        with Stop() as stop:
            sys.stdout.flush()
            try:
                p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0, env=stop.env())
            except (OSError, ValueError) as e:              # not found, not executable, a NUL in a word
                os.unlink(path)
                return _not_started(cmd, e)
            stop.watch(p)
            try:
                held, broke = run(p, sink, stop), False
            except Exception as e:  # noqa: BLE001 - CMD goes on, whatever breaks here
                broke = True
                _failed(type(e).__name__)
                held = _pass_on(p, sink, stop)
            code = 128 - p.returncode if p.returncode < 0 else p.returncode
            if sink.why and not broke:
                broke = True
                _failed("the file could not be written: %s" % sink.why)
            if broke:
                if held:
                    say(held)
                return code
            try:
                _out(_short(keep, code, path, stop, held))
            except Exception as e:  # noqa: BLE001 - whatever breaks here, the worker gets the output and the code
                _failed(type(e).__name__)
                _out(keep.data())
                if held:
                    say(held)
            return code
    finally:
        os.close(fd)


def _short(keep, code, path, stop, held):
    data, notes = keep.finish(), []
    if keep.left:
        notes.append("the file holds the first and the last part, %d bytes between them were left out; line numbers are the file's" % keep.left)
    if stop.sent:
        notes.append("ccbridge read got %s and passed it on: this is what came until then" % signal.Signals(stop.got[0]).name)
    if held:
        notes.append(held)
    return helper_read.report(data, code, path, notes, bool(keep.left)).encode("utf-8", "replace")


def read_file(name):
    """The short of an output that exists. A file over the cap: its first and last part."""
    half, notes = helper_read.HALF, []
    try:
        with open(name, "rb") as f:
            data = f.read(2 * half + 1)
            if len(data) > 2 * half:
                last, gap, skipped = data[half:], 0, 0
                while True:
                    more = f.read(1 << 20)
                    if not more:
                        break
                    last += more
                    if len(last) > 2 * half:
                        gap, skipped, last = gap + len(last) - half, skipped + last.count(b"\n", 0, len(last) - half), last[-half:]
                if len(last) > half:
                    gap, skipped, last = gap + len(last) - half, skipped + last.count(b"\n", 0, len(last) - half), last[-half:]
                first = data[:half]
                data = first + b"\n[ccbridge read: %d bytes left out here]\n" % gap + last
                notes.append("too long to read whole: %d bytes in the middle were not looked at; a line number over %d is %d too small"
                             % (gap, first.count(b"\n") + 2, skipped - 2))
    except OSError as e:
        raise UsageError("cannot read %s: %s" % (name, e.strerror or e))
    try:
        if not enabled():
            _out(data)
            return 0
        _out(helper_read.report(data, None, os.path.abspath(name), notes, bool(notes)).encode("utf-8", "replace"))
    except Exception as e:  # noqa: BLE001
        _failed(type(e).__name__)
        _out(data)
    return 0


def cmd_read(args):
    words = list(args.words)
    command = words[:1] == ["--"]
    words = words[1:] if command else words
    if not words or not words[0] or (not command and len(words) > 1):
        raise UsageError("read: `ccbridge read -- CMD ARG...` runs a command, `ccbridge read FILE` reads an output that exists")
    for name in ("stdout", "stderr"):                       # closed by the caller (`>&-`): Python has None there
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))
    _own_env()
    meta = _meta()
    why = helper_judge.refusal(cmd=words, meta=meta) if command else helper_judge.refusal(file=words[0], meta=meta)
    if why:
        raise UsageError("refused, nothing was run: %s. A command that is refused without `ccbridge read` is refused with it; "
                         "if yours is allowed, run it without the prefix" % why)
    return read_command(words, meta) if command else read_file(words[0])


def add_parser(sub):
    import argparse
    p = sub.add_parser("read", help="run a command and print the short of its output: exit code, counts, failed tests and error lines with "
                       "their numbers, the last lines; the whole is in the file it names. Workers may run it",
                       usage="ccbridge read -- CMD ARG... | ccbridge read FILE")
    p.add_argument("words", nargs=argparse.REMAINDER, metavar="-- CMD ARG... | FILE", help="the command (no shell; its exit code is "
                   "this one's), or a file with an output")
    p.set_defaults(fn=cmd_read)
    return p
