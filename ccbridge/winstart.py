# -*- coding: utf-8 -*-
"""Starting ccbridge's Terminal windows (macOS), and telling from a dead tab's scrollback that it was one.

Opening: `open -g -a Terminal <home>/ccbridge.terminal`, a settings file whose `CommandString` runs a
launcher as the window's own process (`RunCommandAsShell`). Nothing is typed: a `.command` file is
started by Terminal TYPING `<path> ; exit;` into a fresh shell, and a key pressed meanwhile (Ve typing in
another app while the window took focus) was glued in front of it, so the script never ran and the
window stayed at "[Process completed]". `-g` leaves Terminal in the background (no focus taken), and no
Apple Event is sent (no Automation permission). Ve's Terminal preferences are never written.
Terminal keeps an opened settings file as a profile named after the FILE, and imports a same-named file
with OTHER bytes as "<name> 1", "<name> 2", ... (measured 10 Dec). So every window opens the SAME file
with the SAME bytes (one profile "ccbridge"): its command runs a fixed launcher `<home>/ccbridge-window.sh`,
and the window's own script travels in a request file. `open_window` writes the request into the private
spool `<home>/window-requests/` (0700), then opens the settings; the launcher claims the oldest request by
`mv` (rename: two windows opening at once never take the same one), checks that it names a script of this
home (`jobs/<id>/view.command` or `cleanup/<stamp>.command`) and `exec`s `/bin/sh <script>`. A request
naming anything else, a missing script, or older than MAX_WAIT (its window never started) is dropped and
the next one tried, so one lost window never shifts later windows onto the wrong script; with none left
the launcher prints one line and exits 0. A failed `open` removes its own request; stale ones are swept.
The settings close the window when its process exits (`shellExitAction` 0); no look keys, the default /
startup profile untouched. The window's processes read `login -pf <user> /bin/sh <launcher>`, briefly
`-sh <launcher>`, then `/bin/sh <script>` (`-sh <script>` and `login -pf ...` forms of a script are
accepted too): `job_of_command` takes those forms of a view script of this home, nothing else.

The script prints `ccbridge window: <its own path>` (the START line) first, so its dead tab still shows which script ran there.
A dead tab is ccbridge's (windows.scan; only dead single-tab windows get this far) when its scrollback
names exactly one script of this home, by START line or by the typed line of older windows (the path
starts the word: another home whose path merely ends with this one's is not this home's), and also:
- the script's header (`ccbridge · <id>`, `ccbridge cleanup · <stamp>`): it ran; or
- (job windows) the typed line had text glued in front of the path, the shell itself (`zsh:`, `-bash:`,
  `sh:`) reported that same word missing, the id has a job id's shape and this home has that job
  (`meta.json`): a start that failed (the window is closed once its job stopped). A user's own dead tab
  that merely mistyped such a path names no job of this home, or no shell error, and is kept.
"""
import os
import plistlib
import re
import secrets
import shlex
import shutil
import subprocess
import time

from . import config

START = "ccbridge window: "
TYPED = " ; exit;"
JOB_ID = re.compile(r"\d{8}-\d{6}-[a-z0-9]+(?:-[a-z0-9]+)*\Z")
FAILED = re.compile(r"no such file or directory|command not found|permission denied", re.I)
SHELL_ERR = re.compile(r"-?(?:/bin/)?(?:z|ba|da|k)?sh:(?: line \d+:)? ")
PROFILE = "ccbridge"                     # the one profile Terminal keeps for ccbridge's windows
COMMAND = re.compile(r"(?:login -pf [^\s/]+ /bin/sh|/bin/sh|-?sh) (.+)\Z")
LAUNCHER, SPOOL = "ccbridge-window.sh", "window-requests"
STALE_AFTER = 3600                       # requests / helper files older than this belong to no window
NO_REQUEST = "ccbridge launcher: no window to start"

MAX_WAIT = 120                           # a request no window took within this long: its window never started
LAUNCH = """#!/bin/sh
# ccbridge window launcher (ccbridge/winstart.py): run the window script named by the oldest request.
# A request is claimed by rename (never twice); a refused, outdated or scriptless one is dropped, the next tried.
H={home}
now=$(date +%s)
for f in "$H/{spool}"/*.req; do
  [ -f "$f" ] || continue
  c="$H/{spool}/claimed.$$"
  mv "$f" "$c" 2>/dev/null || continue
  p=; IFS= read -r p < "$c"; rm -f "$c"
  t=${{f##*/}}; t=${{t%%.*}}
  case "$t" in ''|*[!0-9]*) continue ;; esac
  [ $((now - t)) -gt {wait} ] && continue
  case "$p" in
    "$H"/jobs/*/view.command) n=${{p#"$H"/jobs/}}; n=${{n%/view.command}} ;;
    "$H"/cleanup/*.command) n=${{p#"$H"/cleanup/}}; n=${{n%.command}} ;;
    *) continue ;;
  esac
  case "$n" in ''|.*|*/*|*' '*) continue ;; esac
  [ -f "$p" ] && exec /bin/sh "$p"
done
echo "{none}"
exit 0
"""


def start_line(script):
    """The script's first shell line: prints START and its own absolute path."""
    return "echo " + shlex.quote(START + os.path.abspath(str(script))) + "\n"


def _home():
    return os.path.abspath(str(config.home()))


def launcher():
    """The launcher's bytes: fixed for this home, never per window."""
    text = LAUNCH.format(home=shlex.quote(_home()), spool=SPOOL, none=NO_REQUEST, wait=MAX_WAIT)
    return text.encode("utf-8")


def command():
    """What every window runs (as its process, never typed): the launcher."""
    return "/bin/sh " + shlex.quote(os.path.join(_home(), LAUNCHER))


def settings():
    """The .terminal file's bytes, the same for every window: only the keys that run the launcher and
    close the window when it exits."""
    return plistlib.dumps({"type": "Window Settings", "name": PROFILE, "ProfileCurrentVersion": 2.07,
                           "CommandString": command(), "RunCommandAsShell": True, "shellExitAction": 0})


def settings_path():
    return os.path.join(_home(), PROFILE + ".terminal")


def window_name(script):
    """Job id / helper stamp when `script` is a window script of this home (what the launcher accepts)."""
    path, home = str(script), _home()
    if "\n" in path or path != os.path.abspath(path):
        return None
    n = _name(path, home + "/jobs/", "/view.command") or _name(path, home + "/cleanup/", ".command")
    return n if n and not n.startswith(".") else None


def job_of_command(cmd, prefix):
    """Job id when process `cmd` is ccbridge's view script of this home: `/bin/sh <prefix><id>/view.command`,
    its login form `-sh <...>`, or a parent `login -pf <user> /bin/sh <...>`."""
    m = COMMAND.match(cmd or "")
    return _name(m.group(1), prefix, "/view.command") if m else None


def doctor_row(which=None):
    """`ccbridge doctor`'s "Terminal windows" row: (level, detail). The launch needs only `open`."""
    detail = ("open -g -a Terminal <home>/ccbridge.terminal (one shared profile; its launcher runs the "
              "window's script from a request; nothing typed, no focus; the 'Terminal profile' row checks "
              "Terminal's profiles named ccbridge, read-only)")
    return ("OK", detail) if (which or shutil.which)("open") else ("WARN", "`open` not found: " + detail)


def _run(argv, **kw):
    return subprocess.run(argv, **kw)


def _unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def _ensure(path, data, mode):
    """Write `data` to `path` atomically, only when its bytes differ (Terminal then sees one file)."""
    try:
        with open(path, "rb") as fh:
            if fh.read() == data:
                return
    except OSError:
        pass
    tmp = f"{path}.tmp{os.getpid()}"
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError:
        _unlink(tmp)
        raise


def sweep(now=None):
    """Remove requests no launcher took (and leftovers) older than STALE_AFTER."""
    d, now = os.path.join(_home(), SPOOL), now or time.time()
    try:
        names = os.listdir(d)
    except OSError:
        return
    for n in names:
        p = os.path.join(d, n)
        try:
            if now - os.lstat(p).st_mtime > STALE_AFTER:
                os.unlink(p)
        except OSError:
            pass


def _request(script):
    """Queue `script` for the next launcher: `<spool>/<time_ns>-<pid>-<rand>.req`, written atomically."""
    d = os.path.join(_home(), SPOOL)
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    sweep()
    s, ns = divmod(time.time_ns(), 10 ** 9)          # `<epoch s>.<ns>`: sorts oldest first, the launcher reads s
    name = f"{s:d}.{ns:09d}-{os.getpid()}-{secrets.token_hex(4)}"
    tmp, req = os.path.join(d, name + ".tmp"), os.path.join(d, name + ".req")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(script + "\n")
        os.replace(tmp, req)
    except OSError:
        _unlink(tmp)
        raise
    return req


def open_window(script, run=None):
    """Open a background Terminal window running `script` (a window script of this home).
    Returns (ok, why)."""
    script = os.path.abspath(str(script))
    if not window_name(script):
        return False, f"not a ccbridge window script of this home: {script}"
    req = None
    try:
        os.makedirs(_home(), mode=0o700, exist_ok=True)
        _ensure(os.path.join(_home(), LAUNCHER), launcher(), 0o700)
        _ensure(settings_path(), settings(), 0o600)
        req = _request(script)
        r = (run or _run)(["open", "-g", "-a", "Terminal", settings_path()], capture_output=True, text=True,
                          timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        if req:
            _unlink(req)
        return False, str(e)
    if r.returncode != 0:
        _unlink(req)
    return r.returncode == 0, (r.stderr or "").strip()


def _name(path, prefix, suffix):
    if path.startswith(prefix) and path.endswith(suffix) and len(path) > len(prefix) + len(suffix):
        n = path[len(prefix):len(path) - len(suffix)]
        if "/" not in n and " " not in n:
            return n
    return None


def _of_history(text, prefix, suffix, header, shape=None):
    text = text or ""
    lines = [ln.rstrip() for ln in text.splitlines()]
    names, exact, glued = set(), set(), {}
    for line in lines:
        if line.startswith(START):
            word, typed = line[len(START):], False
        elif line.endswith(TYPED) and line[:-len(TYPED)].split():
            word, typed = line[:-len(TYPED)].split()[-1], True
        else:
            continue
        i = word.find(prefix) if typed else (0 if word.startswith(prefix) else -1)
        n = _name(word[i:], prefix, suffix) if i >= 0 else None
        if n:
            names.add(n)
            if i == 0:
                exact.add(n)
            else:
                glued[n] = word
    if len(names) != 1:
        return None                  # none, or two different scripts: not one window's
    n = names.pop()
    if n in exact and header.format(n) in text:
        return n
    w = glued.get(n)
    if shape and w and shape.match(n) and os.path.isfile(prefix + n + "/meta.json") and any(
            SHELL_ERR.match(ln) and w in ln and FAILED.search(ln) and not ln.endswith(TYPED) for ln in lines):
        return n
    return None


def job_of_history(text, prefix):
    """Job id when a dead tab's scrollback shows ccbridge's view script of this home ran, or failed to start."""
    return _of_history(text, prefix, "/view.command", "ccbridge · {}", JOB_ID)


def helper_of_history(text, cleanup_prefix):
    """Stamp when a dead tab's scrollback shows it ran one of ccbridge's cleanup helpers of this home."""
    return _of_history(text, cleanup_prefix, ".command", "ccbridge cleanup · {}")
