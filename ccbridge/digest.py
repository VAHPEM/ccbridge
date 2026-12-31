# -*- coding: utf-8 -*-
"""What the orchestrator reads back: a status line, a digest (summary + timeline + final message)."""
import json
import os
import subprocess
import time
from pathlib import Path

from . import desk, jobhand, jobs, jobsays, jobtokens, stream
from .runner import beacon_env


def fmt_dur(sec):
    sec = int(sec or 0)
    if sec >= 3600:
        return f"{sec // 3600}h{sec % 3600 // 60:02d}m"
    if sec >= 60:
        return f"{sec // 60}m{sec % 60:02d}s"
    return f"{sec}s"


def fmt_cost(c):
    return f"${c:.2f}" if isinstance(c, (int, float)) else "$?"


def _latest_session_file(run):
    d = Path(run) / "sessions"
    files = sorted(d.glob("*.jsonl")) if d.is_dir() else []
    return files[-1] if files else None


def _jsonl_tail(path, n):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()[-n:]
    except OSError:
        return out
    for line in lines:
        ev = stream.parse_line(line)
        if ev is not None:
            out.append(ev)
    return out


def _hm(until):
    return time.strftime("%H:%M", time.localtime(until))


def usage_limit(run, ended=False, now=None):
    """The run's usage-limit state from beacon's watch.jsonl, or None: {"until" (epoch s or None), "reset" (beacon's
    reset text), "when" ("HH:MM" local, + the reset text; "" when unknown)}.
    Not `ended`: only while the last session / wait / end event is a `rate_limit` wait whose `until` (older
    beacons: the event's ts + seconds) is still ahead. `ended` (the job ended with `usage_limit`): the reset of
    `accountended.reset_of` (end event, wait or session right before it), else what the end or wait says, else an
    empty `when`."""
    path = Path(run or "") / "watch.jsonl"
    evs = [e for e in _jsonl_tail(path, 40) if isinstance(e, dict) and e.get("event") in ("session", "wait", "end")]
    if ended:
        if evs and evs[-1].get("event") == "end":
            from . import accountended
            try:
                got = accountended.reset_of(evs, path, accountended.end_time(evs[-1], path))
            except OSError:
                got = None
            if got:
                return _limit_of(got, path)
        for ev in reversed(evs[-2:]):
            if ev.get("until") or ev.get("reset") or (ev.get("event") == "wait" and ev.get("kind") == "rate_limit"):
                return _limit_of(ev, path)
            if ev.get("event") != "end":
                break
        return {"until": None, "reset": "", "when": ""}
    if not evs or evs[-1].get("event") != "wait" or evs[-1].get("kind") != "rate_limit":
        return None
    lim = _limit_of(evs[-1], path)
    if lim["until"] is None or lim["until"] <= (time.time() if now is None else now):
        return None
    return lim


def limit_until(ev, path):
    """The reset (epoch s) that a wait or end event names, or None."""
    def num(x):
        try:
            x = float(x)
        except (TypeError, ValueError, OverflowError):
            return None
        return x if abs(x) < 1e11 else None         # nan, inf: no time
    until, secs, ts = num(ev.get("until")), num(ev.get("seconds")), num(ev.get("ts"))
    if until is None and secs is not None:
        if ts is None:
            try:
                ts = path.stat().st_mtime
            except OSError:
                ts = None
        until = ts + secs if ts is not None else None
    return until


def _limit_of(ev, path):
    until = limit_until(ev, path)
    reset = str(ev.get("reset") or "")
    when = " ".join(x for x in (_hm(until) if until else "", f"({reset})" if reset and until else reset) if x)
    return {"until": until, "reset": reset, "when": when}


def usage_text(lim, ended=False, task=None):
    """The board's words for a usage-limit wait (or a run that ended at the limit; `now_on`: `accountended.on_now`)."""
    when = lim.get("when") if lim else ""
    if not ended:
        return "waiting for the usage limit" + (f", resets {when}" if when else "")
    if lim and lim.get("now_on"):
        return ("ended at the usage limit of another Claude account" + (f" (resets {when})" if when else "") + f"; its repository uses {lim['now_on']} now: "
                f"`ccbridge task continue {task or '<task>'}` lets it go on now with {lim['now_on']}")
    return ("ended at the usage limit" + (f" (resets {when})" if when else "") + f": `ccbridge task continue "
            f"{task or '<task>'}` after the reset resumes it")


def info(job):
    m, r = job.meta, job.result or {}
    st = job.status()
    d = {"id": job.id, "kind": m.get("kind"), "title": m.get("title"), "status": st,
         "elapsed": fmt_dur(job.elapsed()), "cwd": m.get("cwd"), "permission_mode": m.get("permission_mode"),
         "session_id": r.get("session_id") or m.get("session_id"), "parent": m.get("parent"),
         "cost_usd": r.get("cost_usd"), "runner_alive": jobs.pid_alive(job.runner_pid, expect=job.id),
         "child_alive": jobs.pid_alive(job.child_pid)}
    if m.get("kind") == "beacon":
        d.update(beacon_run=m.get("beacon_run"), why=r.get("why"), sessions=r.get("sessions"),
                 report_path=r.get("report_path"))
        f = _latest_session_file(m.get("beacon_run") or "")
        evs = stream.load_events(f) if f else []
    else:
        evs = stream.load_events(job.p("stream.jsonl"))
    s = stream.summarize(evs)
    lines = stream.timeline(evs, width=140)
    d.update(tool_calls=s["tool_calls"], files_changed=s["files_changed"],
             report_status=s["report"].get("STATUS"), last=lines[-1] if lines else "",
             # claude -p stays alive after its turn while background commands it started still run
             turn_finished=bool(s["result"]) and m.get("kind") != "beacon" and st in jobs.ACTIVE)
    return d


def status_line(job):
    d = info(job)
    extra = f" · {d['why']}" if d.get("why") else ""
    head = (f"{d['id']} · {d['status']} · {d['elapsed']} · tools {d['tool_calls']} · "
            f"{fmt_cost(d['cost_usd']) if d['cost_usd'] is not None else 'cost when done'}{extra}")
    if word := desk.mark(job.meta):
        head += f" · {word}"
    if d.get("report_status"):
        head += f" · report: {d['report_status']}"
    if d.get("turn_finished"):
        head += " · turn finished, Claude Code still waits for background work (stop ends it)"
    return head + (f"\n  last: {d['last']}" if d["last"] else "")


def _final_block(text, limit):
    return stream.clip(text, limit) if text else ""


def digest_claude(job, full=False, max_chars=16000):
    m, r = job.meta, job.result or {}
    st = job.status()
    evs = stream.load_events(job.p("stream.jsonl"))
    s = stream.summarize(evs)
    head = [f"JOB {job.id} · {st} · {fmt_dur(job.elapsed())} · {fmt_cost(r.get('cost_usd'))} · "
            f"turns {r.get('num_turns', '?')} · tools {s['tool_calls']}",
            f"cwd {m.get('cwd')} · session {s['session_id'] or m.get('session_id')} · "
            f"mode {s['permission_mode'] or m.get('permission_mode')} · model {s['model'] or m.get('model') or '?'}" + (f" ({m['model_why']})" if m.get("model_why") else "")]
    tok = jobtokens.line(jobtokens.of_job(job, st))
    if tok:
        head.append(tok)
    if m.get("parent"):
        head.append(f"resumes job {m['parent']}")
    head += jobsays.quoted(jobsays.left(job))
    head += _handoffs(job, r, full)
    try:
        brief = job.p("brief.md").read_text(encoding="utf-8")
    except OSError:
        brief = ""
    head.append("brief: " + stream.one_line(brief, 400))
    tools = ", ".join(f"{k} {v}" for k, v in s["tools"].items()) or "none"
    head.append(f"activity: {tools}")
    if s["files_changed"]:
        head.append("files edited with Edit/Write: " + ", ".join(s["files_changed"][:30])
                    + (f" (+{len(s['files_changed']) - 30})" if len(s["files_changed"]) > 30 else ""))
    denials = r.get("permission_denials") or ((s["result"] or {}).get("permission_denials") or [])
    if denials:
        head.append(f"permission denials: {len(denials)}: "
                    + "; ".join(stream.one_line(json.dumps(x, ensure_ascii=False), 160) for x in denials[:5]))
    if s["errors"]:
        head.append(f"tool errors: {len(s['errors'])} (last ones below)")
        head += ["  " + e for e in s["errors"][-5:]]
    if s["api_retries"]:
        head.append(f"API retries: {s['api_retries']}")

    final = s["final_text"]
    tail = []
    if st in jobs.ACTIVE:
        tail.append("(still running: no final message yet)")
    elif final:
        tail += ["", "FINAL MESSAGE:", _final_block(final, 9000)]
    if st in ("failed", "lost", "stopped") and r.get("stderr_tail"):
        tail += ["", "stderr (tail):", stream.clip(r["stderr_tail"], 1500)]
    if r.get("error"):
        tail += ["runner error: " + r["error"]]

    budget = max_chars - sum(len(x) + 1 for x in head + tail)
    tl = stream.timeline(evs, width=150)
    if not full:
        kept, used = [], 0
        for line in reversed(tl):
            if used + len(line) + 1 > max(budget, 1500):
                kept.append(f"… ({len(tl) - len(kept)} earlier timeline lines; --full shows all)")
                break
            kept.append(line)
            used += len(line) + 1
        tl = list(reversed(kept))
    return "\n".join(head + ["", "TIMELINE:"] + tl + tail)


def _handoffs(job, r, full):
    """The handoffs of a job without a task, which have no other place than its result."""
    return jobhand.shown(r["handoffs"], None if full else f"`ccbridge digest {job.id} --full`", "result.json in the job's folder") if r.get("handoffs") else []


def digest_beacon(job, full=False, max_chars=16000):
    m, r = job.meta, job.result or {}
    st = job.status()
    run = m.get("beacon_run") or ""
    out = [f"BEACON JOB {job.id} · {st} · {fmt_dur(job.elapsed())} · {fmt_cost(r.get('cost_usd'))}"
           + (f" · ended: {r['why']}" if r.get("why") else ""),
           f"project {m.get('cwd')} · run {run} · mode {m.get('permission_mode')}"] + jobsays.quoted(jobsays.left(job)) + _handoffs(job, r, full)
    tok = jobtokens.line(jobtokens.of_job(job, st))
    if tok:
        out.append(tok)
    if st in jobs.ACTIVE and usage_limit(run):
        out.append("USAGE LIMIT: " + usage_text(usage_limit(run)) + "; new jobs would hit the same limit")
    elif st not in jobs.ACTIVE and (r.get("why") or "").endswith("usage_limit"):
        from . import accountended
        out.append("USAGE LIMIT: " + usage_text(accountended.on_now(m.get("repo"), m, usage_limit(run, ended=True)), ended=True, task=m.get("task")))
    for ev in _jsonl_tail(Path(run) / "watch.jsonl", 8):
        if ev.get("event") == "session":
            res, gate = ev.get("result") or {}, ev.get("gate") or {}
            out.append(f"  session {ev.get('n')}: {res.get('subtype') or res.get('error_kind') or '?'} · "
                       f"{fmt_cost(0.0 if m.get('model') == 'local' else res.get('cost_usd'))} · gate {gate.get('action', '-')} {gate.get('why', '')}")
        elif ev.get("event") in ("wait", "end", "warning"):
            out.append(f"  {ev.get('event')}: " + stream.one_line({k: v for k, v in ev.items() if k != 'ts'}, 200))
    py, home = m.get("beacon_python"), m.get("beacon_home")
    if py and home and run and os.path.isdir(run):
        env = beacon_env({"beacon_home": home})
        try:
            p = subprocess.run([py, "-m", "beacon", "status", "--run", run], capture_output=True, text=True,
                               timeout=60, env=env, cwd=run)
            out += ["", "LEDGER (beacon status):", stream.clip(p.stdout or p.stderr, 6000)]
        except (OSError, subprocess.SubprocessError) as e:
            out.append(f"(beacon status failed: {e})")
    f = _latest_session_file(run)
    if f:
        evs = stream.load_events(f)
        s = stream.summarize(evs)
        tl = stream.timeline(evs, width=150, last=None if full else 25)
        out += ["", f"LATEST SESSION ({f.name}): tools {s['tool_calls']}, files edited with Edit/Write "
                    f"{len(s['files_changed'])}, tool errors {len(s['errors'])}"] + tl
        if s["final_text"]:
            out += ["", "LATEST SESSION FINAL MESSAGE:", stream.clip(s["final_text"], 4000)]
    rp = Path(run) / "REPORT.md"
    if rp.exists():
        out += ["", f"REPORT.md ({rp}):", stream.clip(rp.read_text(encoding="utf-8", errors="replace"), 6000)]
    if st in ("failed", "lost") and r.get("stderr_tail"):
        out += ["", "stderr (tail):", stream.clip(r["stderr_tail"], 1500)]
    if r.get("error"):
        out.append("runner error: " + r["error"])
    text = "\n".join(out)
    return text if full else stream.clip(text, max_chars)


def digest(job, full=False, max_chars=16000):
    if job.meta.get("kind") == "beacon":
        return digest_beacon(job, full, max_chars)
    return digest_claude(job, full, max_chars)
