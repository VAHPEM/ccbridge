# -*- coding: utf-8 -*-
"""Live view of a job (what the Terminal window shows) and the Terminal window itself."""
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import config, jobs, stream

_COLORS = (("⚙", "36"), ("  ↳ ERROR", "31"), ("  │   ↳ ERROR", "31"), ("  ↳", "2"), ("  │   ↳", "2"),
           ("Claude:", "1"), ("  │ Claude:", "1"), ("■", "32"), ("▶", "35"), ("⛔", "31"), ("⟳", "33"),
           ("beacon ▸", "33"))


class Tail:
    """Incremental reader of a growing text file (whole lines only)."""

    def __init__(self, path):
        self.path, self.pos, self.buf = Path(path), 0, ""

    def read_new(self):
        try:
            with open(self.path, encoding="utf-8", errors="replace") as fh:
                fh.seek(self.pos)
                data = fh.read()
                self.pos = fh.tell()
        except FileNotFoundError:
            return []
        self.buf += data
        lines = self.buf.split("\n")
        self.buf = lines.pop()
        return lines


def _painter(enabled):
    def paint(line):
        if not enabled:
            return line
        for prefix, code in _COLORS:
            if line.startswith(prefix):
                return f"\033[{code}m{line}\033[0m"
        return line
    return paint


def _width():
    return max(60, min(220, shutil.get_terminal_size((160, 40)).columns - 2))


def _print_end(job, emit):
    r = job.result or {}
    st = job.status()
    emit("")
    emit(f"■ job {job.id} ended: {st}" + (f" · ${r['cost_usd']:.2f}" if isinstance(r.get("cost_usd"), (int, float)) else ""))
    if r.get("why"):
        emit(f"  beacon: {r['why']}" + (f" · report: {r['report_path']}" if r.get("report_path") else ""))
    rep = r.get("report") or {}
    for key in stream.REPORT_KEYS:
        if rep.get(key):
            emit(f"  {key}: " + rep[key].replace("\n", "\n      "))
    if r.get("error"):
        emit("  error: " + r["error"])
    if st in ("failed", "lost") and r.get("stderr_tail"):
        emit("  stderr: " + stream.one_line(r["stderr_tail"], 600))


def view_claude(job, follow, emit):
    t = Tail(job.p("stream.jsonl"))
    width = _width()
    while True:
        for line in t.read_new():
            ev = stream.parse_line(line)
            if ev:
                for out in stream.render(ev, width=width, full_text=True):
                    emit(out)
        if job.status() not in jobs.ACTIVE:
            for line in t.read_new():
                ev = stream.parse_line(line)
                if ev:
                    for out in stream.render(ev, width=width, full_text=True):
                        emit(out)
            _print_end(job, emit)
            return
        if not follow:
            emit(f"… still {job.status()} ({int(job.elapsed())}s)")
            return
        time.sleep(0.5)


def _render_decision(d):
    if not isinstance(d, dict):
        return []
    what = d.get("action") or d.get("verdict") or "?"
    why = d.get("why") or d.get("reason") or ""
    text = next((d[k] for k in ("reply", "message", "text", "report") if d.get(k)), "")
    return [f"beacon ▸ {what}" + (f" ({why})" if why else "") + (f": {stream.one_line(text, 300)}" if text else "")]


def view_beacon(job, follow, emit):
    run = Path(job.meta["beacon_run"])
    width = _width()
    decisions = Tail(run / "decisions.jsonl")
    decisions.read_new()          # only decisions made from now on
    watch_out = Tail(job.p("watch.out"))
    cur = {"file": None, "tail": None}

    def drain_session():
        if cur["tail"]:
            for line in cur["tail"].read_new():
                ev = stream.parse_line(line)
                for out in (stream.render(ev, width=width, full_text=True) if ev else []):
                    emit(out)

    def pump():
        for line in watch_out.read_new():
            if line.startswith("[beacon watch]"):
                emit("beacon ▸ " + line[len("[beacon watch]"):].strip())
        files = sorted((run / "sessions").glob("*.jsonl")) if (run / "sessions").is_dir() else []
        if files and files[-1] != cur["file"]:
            drain_session()      # finish the previous session's file first
            cur["file"], cur["tail"] = files[-1], Tail(files[-1])
            emit(f"── session log {files[-1].name}")
        drain_session()
        for line in decisions.read_new():
            for out in _render_decision(stream.parse_line(line)):
                emit(out)

    while True:
        pump()
        if job.status() not in jobs.ACTIVE:
            pump()
            _print_end(job, emit)
            return
        if not follow:
            emit(f"… still {job.status()} ({int(job.elapsed())}s)")
            return
        time.sleep(1.0)


def view(job, follow=False, out=sys.stdout):
    paint = _painter(out.isatty() and not os.environ.get("NO_COLOR"))

    def emit(line):
        out.write(paint(line) + "\n")
        out.flush()
    m = job.meta
    emit(f"ccbridge · {job.id} · {m.get('kind')} · {m.get('title')}")
    emit(f"cwd {m.get('cwd')} · mode {m.get('permission_mode') or 'default'}"
         + (f" · resumes {m['parent']}" if m.get("parent") else "")
         + (f" · run {m['beacon_run']}" if m.get("beacon_run") else ""))
    emit("─" * 60)
    try:
        if m.get("kind") == "beacon":
            view_beacon(job, follow, emit)
        else:
            view_claude(job, follow, emit)
    except KeyboardInterrupt:
        emit("(view closed; the job keeps running — `ccbridge stop` ends it)")
    return 0


WAIT_FOR_ENTER = "printf '\\n(this window only watches the job; press Enter to close it) '\nread -r _\n"


def window_script(job, autoclose=True):
    """The window's view.command. With `autoclose`, once the view ends (the job ended) the script
    asks `_window close` to close this window (see windows.py); if the job is still running (the
    view was interrupted) or autoclose is off, it waits for Enter instead."""
    py = shlex.quote(sys.executable)
    env = f"export PYTHONPATH={shlex.quote(str(config.repo_root()))}\n"
    if os.environ.get("CCBRIDGE_HOME"):
        env += f"export CCBRIDGE_HOME={shlex.quote(os.environ['CCBRIDGE_HOME'])}\n"
    body = f"{py} -m ccbridge view {shlex.quote(job.id)} --follow\n"
    if autoclose:
        body += (f'{py} -m ccbridge _window close --job {shlex.quote(job.id)} --tty "$(tty)" || {{\n'
                 + WAIT_FOR_ENTER + "}\n")
    else:
        body += WAIT_FOR_ENTER
    return "#!/bin/sh\n" + env + f"printf '\\033]0;ccbridge {job.id}\\007'\n" + body


def open_window(job, autoclose=True):
    """Open a Terminal window that follows the job. Uses a .command file (`open -a Terminal`),
    which needs no Automation permission. Closing the window does not touch the job; with
    `autoclose` the window closes itself when the job ends."""
    if sys.platform != "darwin":
        return False, "not macOS"
    script = job.p("view.command")
    # Written to a new file then renamed: a window already running the old script (sh reads
    # its script as it goes) keeps reading the old file.
    tmp = job.p(f"view.command.tmp{os.getpid()}")
    tmp.write_text(window_script(job, autoclose), encoding="utf-8")
    tmp.chmod(0o700)
    os.replace(tmp, script)
    try:
        r = subprocess.run(["open", "-a", "Terminal", str(script)], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return r.returncode == 0, (r.stderr or "").strip()


def dump_json(obj):
    return json.dumps(obj, indent=2, ensure_ascii=False, default=str)
