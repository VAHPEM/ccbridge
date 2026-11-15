# -*- coding: utf-8 -*-
"""Closing ccbridge's Terminal windows (macOS; a no-op everywhere else).

Every AppleScript here runs in a process started inside a Terminal window: a job's
`view.command`, or the helper window `ccbridge cleanup` opens. Terminal then counts the Apple
Events as its own, so no Automation permission is needed (an outside process, such as the
orchestrator's shell, would trigger a permission prompt). If macOS refuses anyway, the error is
reported and nothing else changes; a job's result never depends on its window.

Which windows are ccbridge's is decided by things only ccbridge produces, never by a title:
- its tty runs `/bin/sh <ccbridge home>/jobs/<id>/view.command` (a live window, legacy ones
  waiting for Enter included), or
- the tab is dead (no process left in it) and its scrollback holds both the line Terminal
  types to start the script (`<ccbridge home>/jobs/<id>/view.command ; exit;`) and the viewer's
  header `ccbridge · <id>`.
Only single-tab windows are closed (Terminal cannot close one tab of several); anything uncertain
stays open. A window is closed by its id, which Terminal never reuses, after checking that its
tab still has the expected tty and nothing running in it.

Auto-close: view.command ends with `ccbridge _window close --job <id> --tty $(tty)`. While the
script still runs, the tty is certainly this window's, so its window id is looked up then and
handed to a detached closer (`_window wait`) that closes the window once the shell has exited.
"""
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import config, jobs

LIST_TABS = '''tell application "Terminal"
  set sep to character id 9
  set out to ""
  repeat with w in windows
    try
      set n to count of tabs of w
      repeat with t in tabs of w
        set out to out & (id of w) & sep & n & sep & (tty of t) & sep & (busy of t) & sep & (count of processes of t) & linefeed
      end repeat
    end try
  end repeat
  return out
end tell'''

CLOSE_IF_IDLE = '''tell application "Terminal"
  if not (exists window id {wid}) then return "gone"
  set w to window id {wid}
  if (count of tabs of w) is not 1 then return "tabs"
  if tty of tab 1 of w is not {tty} then return "other"
  if busy of tab 1 of w then return "busy"
  close w
  return "closed"
end tell'''

HISTORY = '''tell application "Terminal"
  set w to window id {wid}
  if (count of tabs of w) is not 1 then return ""
  if tty of tab 1 of w is not {tty} then return ""
  return history of tab 1 of w
end tell'''


def supported():
    return sys.platform == "darwin"


def in_terminal():
    return supported() and os.environ.get("TERM_PROGRAM") == "Apple_Terminal"


def _as_str(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def explain(err):
    err = (err or "").strip()
    if any(k in err for k in ("-1743", "-1744", "Not authorized", "not allowed to send Apple events")):
        return ("macOS refused Apple Events to Terminal (System Settings > Privacy & Security > "
                f"Automation): {err}")
    return err or "osascript failed"


def osascript(script, timeout=20):
    """Run one AppleScript. Returns (ok, stdout, error message). The single seam tests replace."""
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "", "osascript timed out (a macOS permission prompt may be waiting)"
    except OSError as e:
        return False, "", f"osascript: {e}"
    if r.returncode != 0:
        return False, (r.stdout or "").strip(), explain(r.stderr)
    return True, (r.stdout or "").rstrip("\n"), ""


def ps_by_tty():
    """{'ttys003': [(pid, command), ...]} for every process that has a terminal."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,tty=,command="], capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    found = {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1] not in ("??", "-"):
            found.setdefault(parts[1], []).append((int(parts[0]), parts[2]))
    return found


def ps_table():
    """{pid: (ppid, tty, command)} for every process, read now (None when ps fails)."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,tty=,command="], capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    table = {}
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit():
            table[int(parts[0])] = (int(parts[1]), parts[2], parts[3] if len(parts) == 4 else "")
    return table


def kill_targets(views, name, prefix):
    """The pids to end for a live ccbridge window, decided from a `ps` read right now (the scan's
    snapshot may be seconds old and a pid may have been reused since): each view pid that still runs
    `/bin/sh <prefix><its job>/view.command` on tty `name`, with its descendants on that same tty,
    children first. None when ps fails."""
    table = ps_table()
    if table is None:
        return None
    kids = {}
    for pid, (ppid, _, _) in table.items():
        kids.setdefault(ppid, []).append(pid)
    out = []
    for pid, jid in views:
        e = table.get(pid)
        if not e or e[1] != name or _job_of_command(e[2], prefix) != jid:
            continue                         # gone or now something else: never touch it
        found, todo = [], list(kids.get(pid, []))
        while todo:
            p = todo.pop(0)
            if p in found or p == pid:
                continue
            found.append(p)
            todo.extend(kids.get(p, []))
        out += [p for p in found if table[p][1] == name and p not in out] + ([pid] if pid not in out else [])
    return out


def list_tabs():
    """([{'window': id, 'tabs': n, 'tty': '/dev/ttys003', 'busy': bool, 'live': bool}, ...], error).
    A dead tab ("[Process completed]") has no process left and has released its tty: a live tab may
    have the same tty, so a tty names a window only together with `live`."""
    ok, out, err = osascript(LIST_TABS)
    if not ok:
        return None, err
    tabs = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 5 and parts[0].isdigit() and parts[1].isdigit() and parts[4].strip().isdigit():
            tabs.append({"window": int(parts[0]), "tabs": int(parts[1]), "tty": parts[2],
                         "busy": parts[3].strip() == "true", "live": int(parts[4]) > 0})
    return tabs, ""


def close_if_idle(wid, tty, wait=15.0, step=0.3):
    """Close window `wid` once its only tab (still on `tty`) runs nothing. Returns closed | gone |
    tabs | other | busy (still busy after `wait`) | 'error: …'."""
    end = time.time() + wait
    while True:
        ok, out, err = osascript(CLOSE_IF_IDLE.format(wid=int(wid), tty=_as_str(tty)))
        if not ok:
            return "error: " + err
        if out != "busy" or time.time() >= end:
            return out
        time.sleep(step)


def _log(path, msg):
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{jobs.now_iso()} {msg}\n")
    except OSError:
        pass


def close_own_window(tty, log=None, spawn=None):
    """Called from inside a window (its script still running): find the window by `tty` and start a
    detached closer for its id. Returns (handed_off, message)."""
    if not in_terminal():
        return False, "not in a Terminal window"
    if not tty or not tty.startswith("/dev/"):
        return False, f"no terminal ({tty!r})"
    tabs, err = list_tabs()
    if tabs is None:
        _log(log, f"window not closed: {err}")
        return False, err
    mine = [t for t in tabs if t["tty"] == tty and t["live"]]     # this script runs: our tab is live
    if len(mine) != 1:
        _log(log, f"window not closed: no single tab on {tty}")
        return False, f"no single tab on {tty}"
    if mine[0]["tabs"] != 1:
        _log(log, f"window {mine[0]['window']} not closed: it has {mine[0]['tabs']} tabs")
        return False, f"the window has {mine[0]['tabs']} tabs"
    cmd = [sys.executable, "-m", "ccbridge", "_window", "wait", str(mine[0]["window"]), tty]
    if log:
        cmd += ["--log", str(log)]
    try:
        (spawn or _spawn_detached)(cmd)
    except OSError as e:
        _log(log, f"window not closed: {e}")
        return False, str(e)
    return True, f"window {mine[0]['window']} closes when this script ends"


def _spawn_detached(cmd):
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)


def close_job_window(job, tty, spawn=None):
    """The end of a job's view.command. Returns 0 when the window will close (or cannot be closed
    for good), 1 when the job is still running (the view was interrupted): the window stays."""
    st = job.status()
    if st in jobs.ACTIVE:
        return 1
    ok, msg = close_own_window(tty, log=job.p("window.log"), spawn=spawn)
    if ok:
        _log(job.p("window.log"), f"job {st}: {msg}")
    return 0


# --- cleanup ------------------------------------------------------------------------------------
def _job_of_command(cmd, prefix):
    """Job id when `cmd` is ccbridge's view script under this home (`/bin/sh <prefix><id>/view.command`)."""
    for sh in ("/bin/sh ", "sh "):
        if cmd.startswith(sh):
            rest = cmd[len(sh):]
            if rest.startswith(prefix) and rest.endswith("/view.command"):
                jid = rest[len(prefix):-len("/view.command")]
                if jid and "/" not in jid and " " not in jid:
                    return jid
    return None


def _helper_of_history(text, cleanup_prefix):
    """Stamp when a dead tab's scrollback shows it ran one of ccbridge's cleanup helpers of this home
    (`<prefix><stamp>.command ; exit;` and the helper's header `ccbridge cleanup · <stamp>`)."""
    found = None
    tail = ".command ; exit;"
    for line in (text or "").splitlines():
        line = line.rstrip()
        if line.endswith(tail) and cleanup_prefix in line:
            stamp = line[line.rindex(cleanup_prefix) + len(cleanup_prefix):-len(tail)]
            if stamp and "/" not in stamp and " " not in stamp:
                if found and found != stamp:
                    return None
                found = stamp
    if found and f"ccbridge cleanup · {found}" in text:
        return found
    return None


def _job_of_history(text, prefix):
    """Job id when a dead tab's scrollback shows it ran ccbridge's view script of this home."""
    found = None
    for line in (text or "").splitlines():
        line = line.rstrip()
        tail = "/view.command ; exit;"
        if line.endswith(tail) and prefix in line:
            path = line[line.rindex(prefix):]
            jid = path[len(prefix):-len(tail)]
            if jid and "/" not in jid and " " not in jid:
                if found and found != jid:
                    return None          # two different jobs: not one job's window
                found = jid
    if found and f"ccbridge · {found}" in text:
        return found
    return None


def _kill(pid, sig):
    os.kill(pid, sig)


def scan(own_tty=None, dry_run=False, kill=None):
    """Run inside the helper window: close every ccbridge window whose job is not running.
    Returns {'closed': [...], 'would_close': [...], 'kept': [...], 'errors': [...]}."""
    kill = kill or _kill
    res = {"closed": [], "would_close": [], "kept": [], "errors": []}
    tabs, err = list_tabs()
    if tabs is None:
        res["errors"].append({"why": f"cannot list Terminal windows: {err}"})
        return res
    procs = ps_by_tty()
    if procs is None:
        res["errors"].append({"why": "cannot list processes (ps failed)"})
        return res
    prefix = os.path.abspath(str(config.jobs_dir())) + "/"
    cleanup_prefix = os.path.abspath(str(config.home() / "cleanup")) + "/"
    for t in tabs:
        if own_tty and t["tty"] == own_tty and t["live"]:
            continue                         # the helper window itself
        name = t["tty"][len("/dev/"):] if t["tty"].startswith("/dev/") else t["tty"]
        here = procs.get(name, []) if t["live"] else []   # a dead tab's old tty may be a live tab's now
        views = [(pid, jid) for pid, cmd in here for jid in [_job_of_command(cmd, prefix)] if jid]
        jid, live, helper = None, False, False
        if views:
            ids = {j for _, j in views}
            if len(ids) != 1:
                continue                     # two jobs' scripts on one tty: not ours to judge
            jid, live = ids.pop(), True
        elif not t["live"] and not t["busy"] and t["tabs"] == 1:
            ok, text, err = osascript(HISTORY.format(wid=t["window"], tty=_as_str(t["tty"])), timeout=30)
            jid = _job_of_history(text, prefix) if ok else None
            if ok and not jid:
                stamp = _helper_of_history(text, cleanup_prefix)
                if stamp:                    # an earlier cleanup's helper that could not close itself
                    jid, helper = f"cleanup {stamp}", True
        if not jid:
            continue                         # not a ccbridge window, or not sure: leave it
        item = {"window": t["window"], "tty": name, "job": jid}
        if helper:
            st = "helper"
        else:
            job = jobs.Job(Path(prefix) / jid)
            st = job.status() if job.p("meta.json").exists() else "gone"
        item["status"] = st
        if st in jobs.ACTIVE:
            res["kept"].append(dict(item, why="job still running (its window closes itself at the end)"))
            continue
        if t["tabs"] != 1:
            res["kept"].append(dict(item, why=f"the window has {t['tabs']} tabs"))
            continue
        if dry_run:
            res["would_close"].append(item)
            continue
        if live:                             # a viewer or a legacy "press Enter" wait: end it first
            targets = kill_targets(views, name, prefix)      # re-read now: pids may have been reused
            if targets is None:
                res["errors"].append(dict(item, why="cannot list processes (ps failed)"))
                continue
            for p in targets:
                try:
                    kill(p, signal.SIGHUP)
                except (ProcessLookupError, PermissionError):
                    pass
        out = close_if_idle(t["window"], t["tty"], wait=8.0)
        if out in ("closed", "gone"):
            res["closed"].append(item)
        elif out.startswith("error: "):
            res["errors"].append(dict(item, why=out[len("error: "):]))
        elif out == "busy":
            res["errors"].append(dict(item, why="something still runs in it"))
        else:
            res["kept"].append(dict(item, why={"tabs": "it now has several tabs",
                                               "other": "its tab changed"}.get(out, out)))
    return res


def helper_script(out_path, dry_run):
    py = shlex.quote(sys.executable)
    stamp = Path(out_path).stem
    env = f"export PYTHONPATH={shlex.quote(str(config.repo_root()))}\n"
    env += f"export CCBRIDGE_HOME={shlex.quote(str(config.home()))}\n"
    return ("#!/bin/sh\n" + env + "printf '\\033]0;ccbridge cleanup\\007'\n"
            + f"echo {shlex.quote('ccbridge cleanup · ' + stamp)}\n"
            + f"{py} -m ccbridge _window cleanup --out {shlex.quote(str(out_path))}"
            + (" --dry-run" if dry_run else "") + ' --tty "$(tty)"\n')


STALE_AFTER = 3600      # helper files older than this belong to no running cleanup


def _unlink(*paths):
    for p in paths:
        try:
            p.unlink()
        except OSError:
            pass


def _sweep(d, now=None):
    """Remove helper files a crashed or timed-out cleanup left behind (a late report included)."""
    now = now or time.time()
    try:
        entries = list(d.iterdir())
    except OSError:
        return
    for f in entries:
        try:
            ours = f.name.endswith((".json", ".command")) or ".json.tmp" in f.name
            if ours and now - f.stat().st_mtime > STALE_AFTER:
                f.unlink()
        except OSError:
            pass


def cleanup(dry_run=False, timeout=120, opener=None):
    """`ccbridge cleanup`: open a helper Terminal window that runs `scan` (so no Automation
    permission is needed), wait for its report. Returns the report dict. Every path removes the
    helper's files; removing the script also tells a helper that starts late not to act."""
    if not supported():
        return {"closed": [], "would_close": [], "kept": [], "errors": [],
                "skipped": "Terminal windows exist only on macOS"}
    d = config.home() / "cleanup"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    _sweep(d)
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}"
    out, script = d / f"{stamp}.json", d / f"{stamp}.command"
    fail = {"closed": [], "would_close": [], "kept": [], "errors": []}
    try:
        script.write_text(helper_script(out, dry_run), encoding="utf-8")
        script.chmod(0o700)
        try:
            if opener:
                ok, why = opener(script)
            else:
                r = subprocess.run(["open", "-a", "Terminal", str(script)], capture_output=True, text=True,
                                   timeout=20)
                ok, why = r.returncode == 0, (r.stderr or "").strip()
        except (OSError, subprocess.SubprocessError) as e:
            ok, why = False, str(e)
        if not ok:
            fail["errors"].append({"why": f"could not open the helper Terminal window: {why}"})
            return fail
        end = time.time() + timeout
        while True:
            rep = jobs.read_json(out)
            if isinstance(rep, dict):
                return rep
            if time.time() >= end:
                break
            time.sleep(0.3)
        fail["errors"].append({"why": f"the helper Terminal window did not report within {timeout:.0f}s "
                                      "(a macOS permission prompt may be waiting); nothing was closed by it "
                                      "after this point, and a later `ccbridge cleanup` closes its window"})
        return fail
    finally:
        _unlink(script, out)


def run_helper(out_path, dry_run, tty):
    """`_window cleanup` inside the helper window: scan, write the report, close this window.
    The outer command removes the script when it stops waiting: then nothing is scanned or written."""
    out_path = Path(out_path)
    script = out_path.with_suffix(".command")
    if script.exists():
        try:
            rep = scan(own_tty=tty, dry_run=dry_run)
        except Exception as e:  # the outer command must get a report, never wait for nothing
            rep = {"closed": [], "would_close": [], "kept": [], "errors": [{"why": f"{type(e).__name__}: {e}"}]}
        if script.exists():
            jobs.write_json(out_path, rep)
        for line in report_lines(rep, dry_run):
            print(line)
    else:
        print("ccbridge cleanup stopped waiting: nothing done")
    ok, msg = close_own_window(tty)
    if not ok:
        print(f"this window stays open ({msg}); a later `ccbridge cleanup` closes it")
    return 0


def report_lines(rep, dry_run):
    def one(i):
        if i.get("status") == "helper":
            return f"window {i.get('window')} ({i.get('tty')}) · an earlier `ccbridge {i.get('job')}` helper"
        return f"window {i.get('window')} ({i.get('tty')}) · job {i.get('job')} ({i.get('status')})"
    lines = []
    if rep.get("skipped"):
        return [f"nothing to do: {rep['skipped']}"]
    for i in rep.get("closed", []):
        lines.append("closed       " + one(i))
    for i in rep.get("would_close", []):
        lines.append("would close  " + one(i))
    for i in rep.get("kept", []):
        lines.append("left open    " + one(i) + f": {i.get('why')}")
    for i in rep.get("errors", []):
        lines.append("NOT CLOSED   " + (one(i) + ": " if i.get("window") else "") + str(i.get("why")))
    if not rep.get("closed") and not rep.get("would_close") and not rep.get("errors"):
        lines.append("nothing to close")
    return lines
