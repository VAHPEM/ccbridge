# -*- coding: utf-8 -*-
"""Stop all / Restart all's "bg" kind (`stopall_parts`): `stopall_bg`'s detached work plus the REQ background runs
(`orch_reqbg`), each stopped and started again through its record.

A run item is {"kind": "reqbg", "req", "run", "name": "reqbg:<REQ>:<run>"} (`stopall._ident` keys it by `name`). Stop
all stops it like `req bg stop` (the tree, pid + start time checked) but records state `stopped` with
`stopped_by` "Stop all" (no caller gate: ccbridge's own act; an item's "by": whom the watch line names instead, a
pause); Restart all resumes it from its record (same argv / cwd /
env, a new pid): exactly one process. `stopall_bg`'s anonymous "proc" items are dropped when their tree holds a run's
recorded pid (start time equal), so no run is ever also restarted as a "proc".

A "rulecheck" item (`next_merge.live_checks`) is the process that runs a task's checks again before a merge by rule. It ends
by SIGTERM like any other; Restart all does not start it: the next round does, when the task may still merge."""
import contextlib

from . import stopall_bg, watch_round


def runs():
    """[(rid, name, record)] of every run recorded live (running / pausing / stopping)."""
    from . import eureka_store as store, orch_reqbg, config
    if not store.on() and not (config.home() / "eureka" / "reqs").is_dir():
        return []
    out = []
    with watch_round.one() if store.on() else contextlib.nullcontext():         # one question for all REQs
        for r in store.all_reqs(dirs_only=True):
            for name, rec in sorted(store.read_bg(r["id"]).items()):
                if isinstance(rec, dict) and rec.get("state") in orch_reqbg.LIVE:
                    out.append((r["id"], name, rec))
    return out


def find(cfg=None):
    """`stopall_bg.find` without the runs' own trees, plus one item per live run whose process is there. A run whose
    look fails is listed (stopping it looks again, and says "could not look")."""
    from . import next_merge, reqbg_proc
    live = runs()
    t = reqbg_proc.table() if live else None
    mine, items = set(), []
    for rid, name, rec in live:
        seen = reqbg_proc.look(rec, t) if t is not None else None
        if seen == "gone":
            continue
        if t is not None:
            mine.update((p, s) for p, s in stopall_bg._tree(t, rec["pid"]))
        items.append({"kind": "reqbg", "req": rid, "run": name, "name": f"reqbg:{rid}:{name}",
                      "pid": rec.get("pid"), "start": rec.get("start")})
    other = [x for x in stopall_bg.find(cfg)
             if not (x.get("kind") == "proc" and any((p, s) in mine for p, s in x.get("tree") or []))]
    return other + items + next_merge.live_checks()


def stop(x, soft=False):
    """One item: a run through its record (always the whole stop: its state is final at once), else `stopall_bg`."""
    if x.get("kind") != "reqbg":
        return stopall_bg.stop(x, soft)
    from . import orch_reqbg
    got = orch_reqbg.control(x["req"], "stop", x["run"], why=x.get("why") or "Stop all stopped it; Restart all starts it again",
                             by=orch_reqbg.STOPALL, actor="ccbridge", shown=x.get("by"))
    return x if got and got[0][1].startswith("stopped") else None


def start(x, cfg, by, when):
    """Restart all: a run again from its record. -> ("started" | "skipped" | "failed", why)."""
    if x.get("kind") == "rulecheck":
        return "skipped", "the next round of the rules starts it again"
    if x.get("kind") != "reqbg":
        return stopall_bg.start(x, cfg, by, when)
    from . import eureka_store as store, orch_reqbg
    from .orch_base import OrchestratorError
    try:
        rec = store.read_bg(x["req"]).get(x["run"]) or {}
        if rec.get("state") != "stopped" or rec.get("stopped_by") != orch_reqbg.STOPALL:
            return "skipped", f"its record is {rec.get('state') or 'gone'} now: not Stop all's to start"
        got = orch_reqbg.control(x["req"], "resume", x["run"], by=orch_reqbg.RESTARTALL, actor="ccbridge",
                                 why="" if x.get("by") else f"Restart all by {by}", shown=x.get("by"))
    except (OrchestratorError, LookupError, OSError) as e:
        return "failed", f"{type(e).__name__}: {e}"[:200]
    text = got[0][1] if got else "?"
    return ("started", text) if text.startswith("running") else ("skipped", text)


def label(x):
    if x.get("kind") == "rulecheck":
        return f"checks of task {x.get('task')} before its merge by rule"
    if x.get("kind") != "reqbg":
        return stopall_bg.label(x)
    return f"background run {x.get('run')} of {x.get('req')}"


def public(x, keep=False):
    if x.get("kind") == "rulecheck":
        return dict(x) if keep else {"kind": "rulecheck", "what": label(x), "pid": x.get("pid"), "start": x.get("start")}
    if x.get("kind") != "reqbg":
        return stopall_bg.public(x, keep)
    return {k: x.get(k) for k in ("kind", "req", "run", "name")} if keep else {
        "kind": "reqbg", "what": label(x), "pid": x.get("pid"), "start": x.get("start")}


def kill_left(items):
    """`stopall_bg.kill_left` of the anonymous items only: a run was stopped in full already."""
    return stopall_bg.kill_left([x for x in items if isinstance(x, dict) and x.get("kind") != "reqbg"])
