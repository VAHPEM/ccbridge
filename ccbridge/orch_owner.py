# -*- coding: utf-8 -*-
"""Plan owners and orphan plans (README "Orphan plans and adopt"). A plan's tasks and reviews follow the plan's
owner (`effective_owner`); an older dossier's owner is derived from its decisions.md (`derived_owner`). A plan is
orphaned when its owner is gone (`orphaned`, keys `orphan_*`); the board, tick and watch show it to orchestrators
of its repo. `plan adopt` / `plan next` / the not-owner guard: `orch_adopt` (re-exported here)."""
import os
import re
import time
from datetime import datetime

from . import config, orch_comm, orch_ident, repoid, tasks

LEGACY = "legacy-unknown"
QUIET_MIN = 30                  # orch_aware's APP_ALIVE: an app silent longer reads "quiet", not yet orphaned
_ENTRY = re.compile(r"^## (\S+) · ", re.M)
_PANE = re.compile(r"^pane=([^;\n]+):(\d+)\s*(?:;|$)", re.M)


# --- reading ------------------------------------------------------------------------------------------------------
def epoch(iso):
    """`jobs.now_iso()` text (or ISO 8601) -> epoch seconds, None when it is no time."""
    if not isinstance(iso, str) or not iso:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z",):
        try:
            return datetime.strptime(iso, fmt).timestamp()
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(iso)
        return dt.timestamp() if dt.tzinfo else None
    except ValueError:
        return None


def data_of(tid):
    if not isinstance(tid, str) or not tid or "/" in tid or tid.startswith("."):
        return {}
    d = tasks.Task(config.tasks_dir() / tid).data
    return d if isinstance(d, dict) else {}


def plan_id_of(d):
    """The id of the plan whose owner governs task.json `d` (a review: its implementer's plan), None: no plan."""
    if d.get("mode") == "plan":
        return None
    if d.get("review_of"):
        d = data_of(d["review_of"]) or d
    p = d.get("plan")
    return p if isinstance(p, str) and p else None


def plan_task(t):
    """The plan dossier whose owner governs `t` (`t` itself for a plan), None when it has none."""
    if t.data.get("mode") == "plan":
        return t
    pid = plan_id_of(t.data)
    return tasks.Task(config.tasks_dir() / pid) if pid and data_of(pid).get("mode") == "plan" else None


def entries(t):
    """[(epoch or None, pane identity or None)] of the plan's decisions.md entries, oldest first. The identity: the
    entry's `pane=<repo>:<n>` line -> `<repo>/p<n>` (7: `<repo>/eureka`); `pane=-` / `pane=<repo>:?` give None."""
    text = t.read("decisions.md") or ""
    out = []
    heads = list(_ENTRY.finditer(text))
    for i, m in enumerate(heads):
        body = text[m.end():heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        first = body.split("\n", 2)[1] if body.count("\n") >= 1 else ""
        pm = _PANE.match(first.strip())
        ident = None
        if pm and 1 <= int(pm.group(2)) <= 7:
            n = int(pm.group(2))
            ident = f"{pm.group(1).strip()}/{'eureka' if n == 7 else f'p{n}'}"
            ident = orch_ident.canon(ident) if orch_ident.is_pane(ident) else None
        out.append((epoch(m.group(1)), ident))
    return out


def derived_owner(t):
    """-> (identity, source): task.json `owner` (source `owner_source`, else "owner"); else the last `pane=` line of
    decisions.md (source "decisions.md pane= line"); else ("legacy-unknown", "none"). Read-only."""
    d = t.data
    if isinstance(d.get("owner"), str) and d["owner"]:
        return d["owner"], d.get("owner_source") or "owner"
    for _ts, ident in reversed(entries(t)):
        if ident:
            return ident, "decisions.md pane= line"
    return LEGACY, "none"


def effective_owner(t):
    """The owner that governs `t`: its plan's owner for a plan's task / review (derived for an older plan), else its
    own `owner`. None: nobody known."""
    p = plan_task(t)
    if p is None:
        o = t.data.get("owner")
        return o if isinstance(o, str) and o else None
    o, src = derived_owner(p)
    return None if src == "none" else o


def open_plans_of(identity, limit=20):
    """Ids of the open plans (mode "plan", status not final) whose `effective_owner` is `identity`, sorted, at most
    `limit`: the sender's plans stored in a message at send time (`orch_comm.append`, "from_plans"). May raise."""
    out = [t.id for t in tasks.all_tasks() if t.data.get("mode") == "plan" and t.status() not in tasks.FINAL
           and effective_owner(t) == identity]
    return sorted(out)[:limit]


def claim(t, me=None):
    """Write the owner of plan `t` once (`owner`, `owner_source`) under its flock when it has none: derived from
    decisions.md, else the caller ("first command"). -> the owner written, or None (it had one / nobody to name)."""
    if t.data.get("mode") != "plan" or t.data.get("owner"):
        return None
    me = me or orch_ident.identity()
    got = {}

    def change(d):
        if d.get("owner"):
            return
        o, src = derived_owner(t)
        if src == "none":
            if orch_ident.is_unknown(me):
                return
            o, src = me, "first command"
        d["owner"], d["owner_source"] = o, src
        got["o"] = o
    t.update(change)
    return got.get("o")


def plan_activity(t):
    """The plan's last activity (epoch): the newer of decisions.md's mtime and task.json `updated`."""
    return max(epoch(t.data.get("updated")) or 0.0, t.logged_at())


def last_seen(o, t=None, seen=None):
    """Epoch an orchestrator identity last acted, None: never seen. status.json `last_seen` (every command stamps
    it), and for a pane slot also the newest decisions.md entry of `t` made from that slot (any host of it)."""
    seen = orch_comm.statuses() if seen is None else seen
    try:
        best = float((seen.get(o) or {}).get("last_seen") or 0) or None
    except (TypeError, ValueError):
        best = None
    if t is not None and not orch_ident.is_app(o):
        for ts, ident in entries(t):
            if ident == o and ts and ts > (best or 0):
                best = ts
    return best


def pane_hosts():
    """{pane identity: True (a live PTY host) | False (gone) | None (`ps` failed, state.json garbled: could not look)} over every pane
    dir under `<home>/term` naming its repo. A slot with no pane dir is absent: gone."""
    out = {}
    for name, _repo, alive in _pane_dirs():
        cur = out.get(name, False)
        out[name] = True if True in (cur, alive) else (None if None in (cur, alive) else False)
    return out


def pane_repos():
    """{pane identity: the repositories (first clone, `repoid.main`) where a PTY host of that name is live}. Two
    repositories of one folder name share the identity (`pane_hosts`): this tells which of them it runs in."""
    out = {}
    for name, repo, alive in _pane_dirs():
        if alive:
            out.setdefault(name, set()).add(repoid.main(repo))
    return out


def _pane_dirs():
    """(identity, repo realpath, alive as `pane_hosts`) of each pane dir under `<home>/term` naming its repo."""
    from . import termsess
    for st_path in (config.home() / "term").glob("*/state.json"):
        d, hit = st_path.parent, None
        try:
            hit = orch_ident.pane_of_dir(d)
            if not hit:
                continue
            st = termsess.read_state(d)
            alive = termsess.host_alive(st, d) if st else None
        except Exception:  # noqa: BLE001 - a pane dir we cannot read: could not look
            if not hit:
                continue
            alive = None
        yield hit[0], hit[1], alive


def boot_ts():
    """This boot's epoch (`bootinfo.boot_ts`), None: could not look."""
    try:
        from . import bootinfo
        return bootinfo.boot_ts()
    except Exception:  # noqa: BLE001 - no boot time: the boot grace does not apply
        return None


def age(sec):
    if sec is None:
        return "never"
    sec = max(0, int(sec))
    if sec < 3600:
        return f"{sec // 60}m"
    return f"{sec // 3600}h{sec % 3600 // 60:02d}m" if sec < 86400 else f"{sec // 86400}d{sec % 86400 // 3600}h"


# --- the orphan rule ----------------------------------------------------------------------------------------------
def orphaned(t, now, boot_ts, cfg, hosts=None, seen=None, pid=None):
    """-> (orphaned?, why). An open plan's owner `o` (`derived_owner`):
    - missing / unknown / legacy-unknown / no valid identity: the plan's own silence > `orphan_app_silence_min`;
    - a pane: its PTY host gone (a failed `ps`: not orphaned) AND no action from that slot (any host of it) for
      `orphan_pane_silence_min`;
    - an app: no command for `orphan_app_silence_min` (30 min up to that: quiet, not orphaned).
    Another person's (than `pid`, default: whose process this is): never. One given to this person that no orchestrator of
    theirs has yet (`orch_person.give`): at once.
    A known owner last seen before this boot: also not before `boot_ts + orphan_boot_grace_min`."""
    d = t.data
    if d.get("mode") != "plan" or t.status() in tasks.FINAL:
        return False, "not an open plan"
    app_s = float(cfg.get("orphan_app_silence_min", 60)) * 60
    grace = float(cfg.get("orphan_boot_grace_min", 45)) * 60
    pane_s = float(cfg.get("orphan_pane_silence_min", 120)) * 60
    o, _src = derived_owner(t)
    from . import orch_person
    if orch_ident.person_of(o) != (orch_ident.person() if pid is None else pid):
        return False, f"{orch_ident.person_of(o)}'s plan: it moves only by `ccbridge plan give`"
    if orch_person.waits(d):
        return True, f"given by {d['given'].get('from')}, no orchestrator has it yet"
    if orch_ident.is_unknown(o) or o == LEGACY or not orch_ident.valid(o):
        q = now - plan_activity(t)
        return q > app_s, f"no known owner ({o}); the plan quiet {age(q)}"
    from . import bootinfo
    last, boot_ts = last_seen(o, t, seen), bootinfo.wall(boot_ts)
    if boot_ts is not None and (last or 0) < boot_ts and now - boot_ts <= grace:
        return False, f"owner {o} last seen before this boot; boot grace until {age(boot_ts + grace - now)} from now"
    if orch_ident.is_app(o):
        q = now - (last if last is not None else plan_activity(t))
        if q > app_s:
            return True, f"app owner {o} silent {age(q)}"
        return False, f"{'quiet' if q > QUIET_MIN * 60 else 'alive'}, last seen {age(q)} ago"
    alive = (pane_hosts() if hosts is None else hosts).get(o, False)
    if alive is None:
        return False, f"pane {o}: could not look (ps failed)"
    if alive:
        return False, f"alive, pane {o} host running"
    if last is not None and now - last <= pane_s:
        return False, f"pane {o} host gone, but its slot acted {age(now - last)} ago"
    return True, f"pane {o} host gone, slot silent {age(None if last is None else now - last)}"


def orphans(cfg, repo=None, now=None, pid=None, every=None, hosts=None, seen=None):
    """[{"plan", "title", "repo", "owner", "last_seen", "next", "why"}] of the open plans orphaned now (of `repo`), as person `pid` sees it.
    `every`, `hosts`, `seen`: the dossiers, `pane_hosts()` and status records when the caller has read them."""
    pid = orch_ident.person() if pid is None else pid
    now = time.time() if now is None else now
    want = repoid.main(repo) if repo else None
    boot, out = False, []       # looked up at the first open plan (no plan: no `sysctl`)
    for t in tasks.all_tasks() if every is None else every:
        d = t.data
        if d.get("mode") != "plan" or d.get("status") in tasks.FINAL:
            continue
        if want and repoid.main(d.get("repo") or "") != want:
            continue
        if boot is False:
            boot, seen = boot_ts(), orch_comm.statuses() if seen is None else seen
        o = derived_owner(t)[0]
        if hosts is None and orch_ident.is_pane(o):
            hosts = pane_hosts()
        yes, why = orphaned(t, now, boot, cfg, hosts=hosts or {}, seen=seen, pid=pid)
        if yes:
            out.append({"plan": t.id, "title": d.get("title") or "", "repo": d.get("repo") or "", "owner": o,
                        "last_seen": last_seen(o, t, seen) if orch_ident.valid(o) else plan_activity(t),
                        "next": next_text(d), "why": why})
    return out


def next_text(d):
    """The plan's next action as data: control characters stripped, the cap applied again. "" when none."""
    from .orch_adopt import clean_text
    n = d.get("next")
    return clean_text(n.get("text")) if isinstance(n, dict) else ""


def orphan_line(o, now=None):
    now = time.time() if now is None else now
    seen = age(now - o["last_seen"]) + " ago" if o.get("last_seen") else "never"
    nxt = f'"{o["next"]}"' if o.get("next") else "none"
    return (f'orphan plan {o["plan"]} "{o["title"]}" (owner {o["owner"]}, last seen {seen}; next: {nxt}): '
            f'ccbridge plan adopt {o["plan"]} --why "..."')


def caller_repos():
    """The repos (each its first clone, `repoid.main`) the caller orchestrates (a pane: its repo; an app: its declared repo, `orch status
    --repo`, and its open dossiers' repos). None: Ve's shell / an unknown caller, who sees every repo."""
    me, repo, _src = orch_ident.whoami()
    if me == orch_ident.UNKNOWN:
        return None
    if repo:
        return {repoid.main(repo)}
    out = set()
    rec = orch_comm.statuses().get(me) or {}
    if isinstance(rec.get("repo"), str) and rec["repo"]:
        out.add(repoid.main(rec["repo"]))
    for t in tasks.all_tasks():
        d = t.data
        if d.get("owner") == me and d.get("status") not in tasks.FINAL and d.get("repo"):
            out.add(repoid.main(d["repo"]))
    return out


def board_items(cfg):
    """NEEDS YOU items `plan:orphan:<plan>` for the caller's repos; signal per (plan, owner, boot): tick / watch
    show the line once each. Never fails the board."""
    try:
        found = orphans(cfg)
        if not found:
            return []
        mine, boot = caller_repos(), boot_ts()
        from . import bootinfo
        stable = bootinfo.stable_boot(boot)     # the boot's recorded time: a clock adjustment moves the live one
        out = []
        for o in found:
            if mine is not None and repoid.main(o["repo"]) not in mine:
                continue
            line = orphan_line(o)
            sig = f"plan:orphan:{o['plan']}:{o['owner']}:{int(stable or 0)}"
            out.append({"id": f"plan:orphan:{o['plan']}", "kind": "orphan", "plan": o["plan"], "status": "orphan",
                        "attention": line, "waits_for_finish": False, "signals": [sig], "lines": {sig: line}})
        return out
    except Exception:  # noqa: BLE001 - the orphan check is a view: the board shows the rest
        return []


from .orch_adopt import adopt, plan_next, refuse_not_owner, guard, after, show_lines  # noqa: E402,F401
