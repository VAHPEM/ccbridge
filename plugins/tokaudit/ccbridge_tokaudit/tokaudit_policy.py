# -*- coding: utf-8 -*-
"""Token audit policy: when `tick` runs which step, so a repo that keeps burning never loops audits.

`tick_step` (every `tick` / `watch` round, under the audits lock taken without waiting) does at most ONE step:
stop a worker past `token_audit_max_tokens`; turn a finished `audit.md` into its follow-up task (step 3); measure a
finished follow-up's effect; run the alert check (at most every `token_audit_check_every_min`: the board's
`webusage` alerts, recomputed); run step 1 for a repo whose `burn` / `cache` alert held over two checks at least
`token_audit_sustain_min` apart (at most once per `token_audit_analysis_every_min`); start a worker (step 2) when
that analysis has a signal id the last audit did not have, within the caps (per repo one per `token_audit_cooldown_h`,
globally one running and `token_audit_max_per_day` per 24 h, none within `token_audit_limit_hours` of a usage-limit
stop). After a follow-up task is finished no new audit until `token_audit_measure_jobs` jobs ran; their tokens per
turn against the jobs before decide whether it helped; `token_audit_max_fruitless` audits below
`token_audit_min_gain` set `auto_off` (`ccbridge audit reset`). Time is `now` (injected); a clock that went back
restarts the window it broke instead of firing early. The cheap path: one listdir + small JSON reads."""
import os
import time

from ccbridge import jobs, jobtokens, tasks, termalias

from . import tokaudit, tokaudit_scan as scan, tokaudit_state as state

DAY = 86400
_ts = scan.ts_of


def _c(cfg, key, default):
    try:
        return type(default)(cfg.get(key, default))
    except (TypeError, ValueError):
        return default


def _ago(now, ts, span):
    """True when `ts` is at least `span` seconds before `now`; a `ts` in the future (clock went back) is not."""
    return ts is not None and 0 <= now - ts and now - ts >= span


def _date(ts):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts or 0))


def _name(st):
    return os.path.basename(st.get("repo") or "") or st["key"]


def default_alerts(cfg):
    """{real repo path: [alert kinds]} from the board's own computation (`webruns.runs_doc`, audit runs excluded)."""
    from ccbridge import webruns
    doc = webruns.runs_doc(cfg["beacon_runs"])
    return {os.path.realpath(r["repo"]): sorted({a["kind"] for a in r.get("alerts") or []} & {"burn", "cache"})
            for r in doc.get("repos") or [] if r.get("repo")}


def blocked(st, now, cfg):
    """Why the repo gets no new audit now (an audit still in flight / being measured, auto_off), else ""."""
    if st.get("auto_off"):
        return "auto_off: " + st["auto_off"].get("reason", "")
    for a in st.get("audits") or []:
        if a.get("status") == "running":
            return f"audit worker {a.get('job')} running"
        if a.get("status") == "written" and not a.get("task"):
            return "audit.md waits for its follow-up task"
        if a.get("task") and not a.get("measured"):
            return (f"follow-up task {a['task']} open" if not a.get("task_done") else
                    f"measuring: {a.get('jobs_after', 0)}/{_c(cfg, 'token_audit_measure_jobs', 5)} jobs since its finish")
    return ""


def last_audit(st):
    started = [a for a in st.get("audits") or [] if a.get("started")]
    return started[-1] if started else None


def check(states, alerts, now):
    """Record one alert check in every known / alerting repo's state: the streak start `alert_since`."""
    by = {st["repo"]: st for st in states}
    for repo in alerts:
        if alerts[repo] and repo not in by:
            by[repo] = state.load(state.repo_key(repo), repo)
    changed = []
    for repo, st in by.items():
        kinds = alerts.get(repo) or []
        since = st.get("alert_since")
        if not kinds:
            since = None
        elif since is None or since > now:         # a new streak, or the clock went back: start it again
            since = now
        if (since, kinds) != (st.get("alert_since"), st.get("alert_kinds")) or st.get("last_check") != now:
            st.update(alert_since=since, alert_kinds=kinds, last_check=now)
            changed.append(st)
    return changed


def sustained(st, now, cfg):
    """Two distinct alerting checks at least `token_audit_sustain_min` apart: the streak's first check
    (`alert_since`) and its latest (`last_check`: `check` stamps every state, so with kinds set it is an alerting
    check), measured between the checks, never against `now`: whatever the check interval, one check never counts."""
    since, last = st.get("alert_since"), st.get("last_check")
    if not st.get("alert_kinds") or not all(isinstance(v, (int, float)) for v in (since, last)):
        return False
    return since < last <= now and last - since >= _c(cfg, "token_audit_sustain_min", 30) * 60


def config_error(cfg):
    """Why the token audit refuses this config, else "": the check interval must be below the sustain window
    (else two alerting checks cannot fall inside it and the rule degrades to one check)."""
    every, sustain = _c(cfg, "token_audit_check_every_min", 15), _c(cfg, "token_audit_sustain_min", 30)
    if not (0 < every < sustain):
        return (f"token_audit_check_every_min ({every:g}) must be above 0 and below token_audit_sustain_min "
                f"({sustain:g}); automatic audits are off until it is fixed")
    return ""


def analysis_due(st, now, cfg):
    la = st.get("last_analysis")
    return la is None or _ago(now, la.get("ts"), _c(cfg, "token_audit_analysis_every_min", 60) * 60)


def run_analysis(st, now, cfg):
    """Step 1 for one repo; sets `pending_worker` when a signal is new against the last audit's, else the note."""
    an = tokaudit.analyze(st["repo"], now, skip=state.excluded())
    jpath, md = tokaudit.write(an)
    ids = [s["id"] for s in an["signals"]]
    last = last_audit(st)
    new = sorted(set(ids) - set((last or {}).get("signals") or []))
    st["waiting"] = None
    st["last_analysis"] = {"ts": now, "stamp": an["generated_utc"], "json": jpath, "md": md, "signals": ids}
    if not ids:
        st["note"] = f"analysis of {_date(now)}: no signal fired, nothing to propose"
    elif new:
        st["pending_worker"] = {"stamp": an["generated_utc"], "ts": now, "signals": ids, "new": new, "md": md}
        st["note"] = f"analysis of {_date(now)}: new signal(s) {', '.join(new)}: a worker will audit"
    else:
        st["note"] = f"same causes as the audit of {_date(last.get('started'))}"
    return f"token audit {_name(st)}: analysis written ({md}); " + st["note"]


def usage_limit_near(cfg, now, hours):
    """Reuses what ccbridge detects: a live job waiting for the usage limit (`orch_board.usage_waits`), or a job that
    ended on it within `hours` (beacon's why `usage_limit`; a claude job's error result with a limit text)."""
    from ccbridge import orch_board
    if orch_board.usage_waits(cfg):
        return "a job waits for the usage limit"
    for j in jobs.all_jobs():
        r, m = j.result or {}, j.meta
        end = m.get("ended_ts")
        if not isinstance(end, (int, float)) or not (0 <= now - end <= hours * 3600):
            continue
        text = " ".join(str(x) for x in [r.get("final_text") or ""] + list(r.get("errors") or []))[:20000]
        if str(r.get("why") or "").endswith("usage_limit") or (r.get("is_error") and tasks.LIMIT_TEXT.search(text)):
            return f"job {j.id} ended at the usage limit {_date(end)}"
    return ""


def worker_gate(cfg, st, states, now):
    """Why no worker may start now for `st`, else ""."""
    cd = _c(cfg, "token_audit_cooldown_h", 24) * 3600
    last = last_audit(st)
    if last and not _ago(now, last["started"], cd):
        return f"cooldown: {_left(now, last['started'], cd)} left"
    started = [a for s in states for a in s.get("audits") or [] if a.get("started")]
    if any(a.get("status") == "running" for a in started):
        return "another audit worker runs"
    day = [a for a in started if not _ago(now, a["started"], DAY)]
    if len(day) >= _c(cfg, "token_audit_max_per_day", 3):
        return f"{len(day)} audit workers in the last 24 h"
    lim = usage_limit_near(cfg, now, _c(cfg, "token_audit_limit_hours", 5.0))
    if lim:
        return "usage limit near: " + lim
    if len(jobs.active_jobs()) >= int(cfg.get("max_parallel") or 1):
        return "no free job slot"
    return ""


def _left(now, ts, span):
    s = max(0, int(span - max(0.0, now - ts)))
    return f"{s // 3600}h{s % 3600 // 60:02d}m"


def repo_jobs(repo, skip):
    """The repo's ended jobs (its tasks' jobs, plain jobs in it; those from before a rename too), audit work left out,
    oldest first."""
    rows = termalias.renames()

    def now_at(p, d):
        return termalias.current(p, d.get("created_ts") or _ts(d.get("created")), rows)
    tids = {t.id for t in tasks.all_tasks() if scan._same_repo(now_at(t.data.get("repo"), t.data), repo)}
    out = []
    for j in jobs.all_jobs():
        m = j.meta
        if m.get("token_audit") or j.id in skip or m.get("task") in skip:
            continue
        if (m.get("task") in tids or scan._inside(now_at(m.get("cwd"), m), repo)) and isinstance(m.get("ended_ts"), (int, float)):
            out.append(j)
    return sorted(out, key=lambda j: j.meta.get("created_ts") or 0)


def per_turn(js):
    """(tokens per turn, cache reuse) of jobs' sessions (their stream / beacon session files)."""
    total = turns = seen = read = 0
    for j in js:
        for f in jobtokens.files(j, j.meta):
            s = scan.scan(f, [])
            if s:
                t = s["tot"]
                total += sum(t.values())
                turns += s["turns"]
                seen += t["input"] + t["cache_write"] + t["cache_read"]
                read += t["cache_read"]
    return (total / turns if turns else None), (read / seen if seen else None)


def measure(cfg, st, a, now):
    """A finished follow-up's effect, once `token_audit_measure_jobs` jobs ran after it; True when recorded."""
    n = _c(cfg, "token_audit_measure_jobs", 5)
    skip = state.excluded()
    js = repo_jobs(st["repo"], skip)
    after = [j for j in js if (j.meta.get("created_ts") or 0) >= a["task_done"]]
    a["jobs_after"] = len(after)
    if len(after) < n:
        return False
    before = [j for j in js if (j.meta.get("created_ts") or 0) < a["started"]][-n:]
    (b_tpt, b_hit), (a_tpt, a_hit) = per_turn(before), per_turn(after[:n])
    gain = (b_tpt - a_tpt) / b_tpt if b_tpt and a_tpt is not None else None
    a.update(measured=now, before={"tokens_per_turn": b_tpt, "cache_reuse": b_hit, "jobs": [j.id for j in before]},
             after={"tokens_per_turn": a_tpt, "cache_reuse": a_hit, "jobs": [j.id for j in after[:n]]}, gain=gain,
             fruitless=gain is not None and gain < _c(cfg, "token_audit_min_gain", 0.10))
    bad = [x for x in st.get("audits") or [] if x.get("fruitless") and not x.get("fruitless_reset")]
    if len(bad) >= _c(cfg, "token_audit_max_fruitless", 2) and not st.get("auto_off"):
        st["auto_off"] = {"ts": now, "reason": f"{len(bad)} audits changed tokens per turn by less than "
                          f"{_c(cfg, 'token_audit_min_gain', 0.10) * 100:.0f}%: `ccbridge audit reset {st['repo']}` "
                          "turns it back on"}
    return True
