# -*- coding: utf-8 -*-
"""The mark "quiet for 34 min" on a running beacon job that records nothing (config `helpers_quiet_min`, 0 = off).

It says where to look and nothing else: it stands on the task's row (`ccbridge board`, `tick`) and on the Plans page, is in
no list of what needs somebody, and nothing reads it to act. Nothing is stored: each board works it out again.

Silence is counted from the last record of the run (evidence, a candidate, a verdict, a closed step: `last_record`, from
graph.json, which beacon writes) or from the job's start, whichever is later. No mark while an answer or a verdict is awaited,
the run is paused or waits for the usage limit, or the output of a command it runs grew in the last `GROWS_S` s (`grew`).
A session that goes on without a record is marked: its messages, tool calls and heartbeats (one each 30 s of a foreground
command, printing or not) are no output of a command.

What cannot be seen, so the mark stands: the output of a foreground command (Claude Code writes it down when the command
ends), of one that writes only to a file elsewhere or into a pipe, and a file in the job's folder behind `FILES_MAX` others.
Any doubt about the run (graph.json missing, half written, of an unknown shape) means no mark. Cheap: graph.json comes from
the board's own cache; the `stat`s, and the first bytes of one session file, are for a job past the limit only. Standard
library only; no `ps`, no ledger call."""
import itertools
import math
import os
import re
import time

GROWS_S = 300                    # s: output that grew this recently is not quiet
STEP_MAX = 80
# a candidate, a verdict (also one forced past the verify command), a closed step; evidence hangs on its node
RECORDS = ("propose_done", "verify", "verify_forced", "status")
OPEN = ("in_progress", "todo")
SID = re.compile(rb'"session_id": ?"([A-Za-z0-9-]{8,64})"')
HEAD = 16384                     # bytes of a session file looked at for its id
# what ccbridge and the session write in a job's folder while it runs; any other file there is a command's
OWN = frozenset(("meta.json", "meta.lock", "runner.pid", "runner.lock", "runner.log", "child.pid", "result.json", "stream.jsonl", "stderr.log",
                 "watch.out", "setup.log", "append_prompt.txt", "brief.md", "stop.requested", "window.log"))
FILES_MAX = 500                  # files and folders of a job's folder looked at, those nearest its top first


def check_config(cfg):
    n = cfg["helpers_quiet_min"]
    if isinstance(n, bool) or not isinstance(n, (int, float)) or not 0 <= n < float("inf"):
        raise SystemExit("ccbridge: helpers_quiet_min must be a number of minutes >= 0 (0 = off)")


def _ts(v):
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0
    return float(v) if ok else 0.0


def _dicts(v):
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _line(v):
    """A worker's title for a terminal line: printable, one line, short."""
    s = " ".join("".join(c if c.isprintable() else " " for c in v).split()) if isinstance(v, str) else ""
    return s if len(s) <= STEP_MAX else s[:STEP_MAX - 1] + "…"


def last_record(g):
    """What the mark needs of a graph.json dict, kept in its reduced copy (`webread.slim_graph`): {"ts": when something was
    last recorded (0.0: never), "step": the title of the step it is at, "waits": it waits for somebody or is paused}."""
    nodes = _dicts(g.get("nodes"))
    ts = [_ts(e.get("ts")) for n in nodes for e in _dicts(n.get("evidence"))]
    ts += [_ts(e.get("ts")) for e in _dicts(g.get("events")) if e.get("op") in RECORDS]
    at = [n for kind in ("approach", "solution", "problem") for n in nodes
          if n.get("kind") == kind and n.get("status") == "in_progress"]
    at = at or [n for n in nodes if n.get("id") == g.get("next") and n.get("status") in OPEN]
    probs = [n.get("status") for n in nodes if n.get("kind") == "problem"]
    held = any(s in ("proposed", "blocked") for s in probs) and not any(s in OPEN for s in probs)
    return {"ts": max(ts, default=0.0), "step": _line(at[0].get("title")) if at else "",
            "waits": bool(g.get("paused") or g.get("questions") or held or "pending_verification" in probs)}


def background_folder(run, cwd):
    """Where Claude Code keeps the output of the background commands of the run's newest session, or None:
    <tmp>/claude-<uid>/<cwd, all but letters and digits as "-">/<session id>/tasks (<id>.output)."""
    try:
        names = sorted(n for n in os.listdir(f"{run}/sessions") if n.endswith(".jsonl"))
        with open(f"{run}/sessions/{names[-1]}", "rb") as fh:
            sid = SID.search(fh.read(HEAD))
    except (OSError, IndexError):
        return None
    base = os.environ.get("CLAUDE_CODE_TMPDIR") or "/tmp"
    return "/".join((base, f"claude-{os.getuid()}", re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(cwd)),
                     sid.group(1).decode("ascii"), "tasks")) if sid else None


def _files(folder, most=None):
    """The plain files in `folder`; with `most`: and in all folders below it, level by level, `most` entries in all. A link is
    left out: a subagent's `.output` is one, to its conversation, which is no output of a command."""
    folders, left = [folder], most
    for at in folders:                   # grows while it is walked
        try:
            with os.scandir(at) as it:
                entries = list(itertools.islice(it, left))
        except OSError:
            continue
        for e in entries:
            if e.is_file(follow_symlinks=False):
                yield e
            elif most and e.is_dir(follow_symlinks=False):
                folders.append(e.path)
        if most:
            left -= len(entries)
            if not left:
                return


def grew(job, run, cwd, now):
    """Did the output of a command the job runs grow in the last `GROWS_S` s: a file in the job's own folder, at any depth,
    that is not in `OWN`, or a background command's output?"""
    mine = (e for e in _files(job, FILES_MAX) if e.name not in OWN)
    folder = background_folder(run, cwd)
    for e in itertools.chain(mine, _files(folder) if folder else ()):
        try:
            if now - e.stat(follow_symlinks=False).st_mtime < GROWS_S:
                return True
        except OSError:                  # gone meanwhile
            pass
    return False


def mark(cfg, job, meta, run, graph=None, now=None):
    """{"min": whole minutes, "step": title or ""} for a job that runs now and is quiet, else None. `job`, `run`: its folder
    and its run's; `meta`: its meta.json; `graph`: the run's `webread.read_graph`, when the caller has it."""
    try:
        limit = cfg["helpers_quiet_min"]
        if not limit or not run or meta.get("kind") != "beacon":
            return None
        from . import webread                        # late: it imports this module
        now = time.time() if now is None else now
        start = _ts(meta.get("started_ts")) or _ts(meta.get("created_ts"))
        if not start or now - start < limit * 60:
            return None
        last = ((webread.read_graph(f"{run}/graph.json") if graph is None else graph) or {}).get("last")
        if not last or last["waits"]:
            return None
        silent = now - max(start, last["ts"])
        if silent < limit * 60 or grew(str(job), str(run), meta.get("cwd") or "", now):
            return None
        from . import digest
        if digest.usage_limit(run, now=now):         # it has its own note
            return None
        return {"min": int(silent // 60), "step": last["step"]}
    except Exception:  # noqa: BLE001 - a view: whatever is wrong with one run's files, the board shows the rest
        return None


def text(m):
    """The row's words; "" without a mark."""
    return (f"quiet for {m['min']} min" + (f" at: {m['step']}" if m["step"] else "")) if m else ""


def annotate(cfg, root, rows, jobs, now):
    """runs.json: `quiet` (`mark`) on each run that has one; the key is absent else. `rows`: [(run, graph, task)] of `webruns`."""
    for run, g, t in rows if cfg["helpers_quiet_min"] else ():
        if run["status"] == "running" and t["meta"]:
            m = mark(cfg, f"{jobs}/{t['jid']}", t["meta"], f"{root}/{run['id']}", g or {}, now)
            if m:
                run["quiet"] = m
