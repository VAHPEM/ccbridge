# -*- coding: utf-8 -*-
"""The Claude stream's readable rows (logread): `who` (a name Ve can read, built from the raw `by`) and the
default view's importance rule.

`who(by, cache)`: a task id `t<mmdd>-<hhmmss>-<slug>[/<job>]` -> "Worker · <task title>" (the dossier's
`task.json`, `config.tasks_dir()`), "Reviewer · <title>" for a review task (`review_of` set, or a title starting
"review"), "Worker · <slug, dashes as spaces>" without a dossier; "pane 7" -> "Eureka"; "pane N" ->
"Orchestrator pane N"; "shell" -> "Shell"; anything else as is. Titles cut to TITLE_MAX characters with "…".
`cache` is per request: one dossier read per distinct task, whatever the number of rows.

`progress(row)`: True for a row hidden in the default ("important only") view: `kind` "progress" at level info.
Rows without `kind` (written before it existed) and warn / error rows always show."""
import datetime
import json
import os
import re
import threading
import time

from . import config, names

TASK_RE = re.compile(r"(t\d{4}-\d{6}-([a-z0-9][a-z0-9-]{0,80}))(?:/.*)?")
TASK_ID_RE = re.compile(r"t\d{4}-\d{6}-[a-z0-9][a-z0-9-]{0,80}")
PANE_RE = re.compile(r"pane ([0-9]{1,2})")
EUREKA_PANE = 7
TITLE_MAX = 60
SEP = " · "


def _cut(s):
    s = " ".join(s.split())
    return s if len(s) <= TITLE_MAX else s[:TITLE_MAX - 1].rstrip() + "…"


def _task(task_id, slug):
    try:
        with open(config.tasks_dir() / task_id / "task.json", encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = None
    title = d.get("title") if isinstance(d, dict) else None
    if not isinstance(title, str) or not title.strip():
        return "Worker" + SEP + _cut(slug.replace("-", " "))
    review = bool(d.get("review_of")) or "review" in str(d.get("kind") or "").lower() \
        or title.strip().lower().startswith("review")
    return ("Reviewer" if review else "Worker") + SEP + _cut(title)


def who(by, cache=None):
    """-> the readable name of a raw `by` (see the module doc)."""
    if not isinstance(by, str):
        return ""
    cache = {} if cache is None else cache
    if by in cache:
        return cache[by]
    m = TASK_RE.fullmatch(by)
    if m:
        key = ("task", m.group(1))
        if key not in cache:
            cache[key] = _task(m.group(1), m.group(2))
        out = cache[key]
    else:
        p = PANE_RE.fullmatch(by)
        if p:
            out = "Eureka" if int(p.group(1)) == EUREKA_PANE else f"Orchestrator pane {int(p.group(1))}"
        elif by == "shell":
            out = "Shell"
        else:
            out = by
    cache[by] = out
    return out


def progress(row):
    """-> True when `row` is hidden from the default view (see the module doc)."""
    return row.get("kind") == "progress" and str(row.get("level") or "").lower() not in ("warn", "error")


# ---- the Orchestrators stream's names and its "who is doing what" table
WHO_TTL = 15.0            # seconds the table is kept: one `orch_aware.who` (every dossier, one `ps`) per WHO_TTL
_who, _who_lock = {}, threading.Lock()


def orch_display(identity, repo=False):
    """THE name the Log tab shows for an orchestrator identity (`repo=True`: where repos mix, the repo too):
    `names.owner_label` (one seam: every shown identity); the Eureka `<repo>/eureka`: `eureka_names.identity_name`."""
    if not isinstance(identity, str):
        return ""
    if identity.endswith("/eureka"):
        from . import eureka_names
        try:
            got = eureka_names.identity_name(identity)
        except Exception:  # noqa: BLE001 - a broken REQ store: the plain name below
            got = None
        if got:
            return got
    return names.owner_label(identity, repo=repo)


def task_display(task_id):
    """THE name the Log tab shows for a task or plan: `names.label(repo=True)`; not numbered yet: its id and title
    ("<id> · <title>"; the id alone without a readable dossier). One seam: every shown task / plan."""
    if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id):
        return task_id if isinstance(task_id, str) else ""
    if names.number_of(task_id):
        return names.label(task_id, repo=True)
    try:
        with open(config.tasks_dir() / task_id / "task.json", encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return task_id
    title = d.get("title") if isinstance(d, dict) else None
    return task_id + SEP + _cut(title) if isinstance(title, str) and title.strip() else task_id


def _ago(seconds):
    s = max(0, int(seconds))
    return f"{s}s ago" if s < 60 else f"{s // 60}m ago" if s < 3600 else f"{s // 3600}h ago" if s < 86400 \
        else f"{s // 86400}d ago"


def _wait(w):
    t = task_display(w.get("task"))
    what = w.get("what")
    if what == "hold":
        return f"{t}: waits for the hold {w.get('hold')}"
    if what == "slot":
        return f"{t}: waits for a job slot"
    if what == "merge":
        return f"{t}: merging now ({w.get('queue')})" if w.get("pos") == 0 \
            else f"{t}: merge queue {w.get('queue')}, place {w.get('pos')}"
    n = int(w.get("count") or 0)
    return f"{t}: {n} open question{'' if n == 1 else 's'}"


def who_table(now=None):
    """-> [row] of `orch_aware.who`: the name is `stable_label(identity)` (the threads' label; the plan is in
    "plans"), plans and waits through `task_display`: {"name", "identity", "repo" (folder name), "alive", "seen"
    ("2m ago" / ""), "last_seen", "status", "plans": [name], "waits": [text]}. Kept WHO_TTL seconds; a failed
    gather is an empty table (the Log tab never fails for it)."""
    from . import orch_aware                       # here: orch_aware pulls in the task machinery
    t0 = time.monotonic()
    with _who_lock:
        hit = _who.get("v")
        if hit is not None and 0 <= t0 - hit[0] < WHO_TTL:
            return hit[1]
    wall = time.time() if now is None else now
    try:
        rows = [{"name": stable_label(e["identity"]), "identity": e["identity"],
                 "repo": os.path.basename(e["repo"] or "") or ", ".join(os.path.basename(r) for r in e["repos"]),
                 "alive": bool(e["alive"]), "seen": _ago(wall - e["last_seen"]) if e["last_seen"] else "",
                 "last_seen": e["last_seen"], "status": e["status"] if isinstance(e["status"], str) else "",
                 "plans": [task_display(p["id"]) for p in e["plans"]], "waits": [_wait(w) for w in e["waits"]]}
                for e in orch_aware.who(now)]
    except Exception:  # noqa: BLE001 - the table is a view: never a failed Log page
        rows = []
    with _who_lock:
        _who["v"] = (t0, rows)
    return rows


def forget():
    """Drop the kept table (tests)."""
    with _who_lock:
        _who.clear()


# ---- the Orchestrators stream's stable labels (a name never changes over time; the plan at the time is apart)
PANE_ID_RE = re.compile(r"(.+)/p([0-9]{1,2})")
SHOWN_ID_RE = re.compile(r"t\d{4}-\d{6}-[a-z0-9-]+")
SYSTEM = "System"
OVERVIEW = ("overview", "Overview pane")  # `overview_relay.FROM` (= `orch_ident.OVERVIEW`) and its label


def stable_label(identity, system=False):
    """THE fixed label of a message's sender or recipient: `<repo>/p<N>` -> "<repo> · pane <N>", `<repo>/eureka` ->
    "Eureka · <repo>", `app:<name>` -> "app chat · <name>", a `repo:<name>` recipient -> "everyone on <name>", the
    Overview pane -> "Overview pane", the sender of an automatic notice (`system`) -> "System"; anything else as it
    is. Never a plan title."""
    if system:
        return SYSTEM
    if not isinstance(identity, str):
        return ""
    m = PANE_ID_RE.fullmatch(identity)
    if m:
        return f"{m.group(1)} · pane {int(m.group(2))}"
    if identity.endswith("/eureka") and len(identity) > 7:
        return "Eureka · " + identity[:-7]
    if identity.startswith("app:") and len(identity) > 4:
        return "app chat · " + identity[4:]
    if identity.startswith("repo:") and len(identity) > 5:
        return "everyone on " + identity[5:]
    return OVERVIEW[1] if identity == OVERVIEW[0] else identity


def when(ts):
    """An ISO time ("Z", "+07:00" or "+0700" as plans write it; naive = local) -> an aware datetime, or None."""
    if not isinstance(ts, str) or not ts:
        return None
    s = ts[:-1] + "+00:00" if ts.endswith("Z") else re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", ts)
    try:
        t = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    return t if t.tzinfo else t.astimezone()


def _spans(identity, cache):
    """-> [(from, until or None while open, "P3")] of the plans `identity` owned: created..finished, split at the last
    adopt (`adopted`: its `from` until `ts`, the owner after); `cache`: per request."""
    key = ("plans", identity)
    if key not in cache:
        out = []
        try:
            for tid, i in names._plans():
                d = names._dossier(tid)
                start, end, cut = when(d.get("created")), None, None
                final = d.get("status") in names.names_store.FINAL
                if final:
                    end = when(d.get("finished") or d.get("updated"))
                a = d.get("adopted")
                if isinstance(a, dict):           # the last hand-over: `from` held it until `ts`, the owner after
                    cut = when(a.get("ts"))
                    if cut is None:
                        continue                  # adopted at an unknown time: never claimed
                    prev = a.get("from") or d.get("owner_prev")
                    if prev == identity:
                        end, final = cut, True
                    elif d.get("owner") == identity:
                        start = cut
                    else:
                        continue
                elif d.get("owner") != identity:
                    continue
                if start is None or (final and end is None):
                    continue                      # created / finished at an unknown time: never claimed
                out.append((start, end, i["plan"]))
        except Exception:  # noqa: BLE001 - a broken names store: no plan known
            out = []
        cache[key] = out
    return cache[key]


def plan_at(identity, ts, cache):
    """The short name ("P56"; several: "P3 + P4") of the plan(s) `identity` owned when it sent at `ts`: created at or
    before `ts` and, once finished, finished at or after it (open: up to now); "" when none is known."""
    t = when(ts)
    if t is None or not isinstance(identity, str):
        return ""
    hits = {p for start, end, p in _spans(identity, cache) if start <= t and (end is None or t <= end)}
    return " + ".join(sorted(hits, key=lambda p: (len(p), p)))


def plans_named(ids, cache):
    """A message's stored `from_plans` (plan ids) -> their short names as `plan_at` writes them ("P3 + P4"); ids the
    names store does not know as plans are left out; none -> "". `cache`: per request."""
    if "plan-names" not in cache:
        try:
            cache["plan-names"] = {tid: i["plan"] for tid, i in names._plans()}
        except Exception:  # noqa: BLE001 - a broken names store: no plan known
            cache["plan-names"] = {}
    known = cache["plan-names"]
    return " + ".join(sorted({known[t] for t in ids if t in known}, key=lambda p: (len(p), p)))


def short_ids(text, cache):
    """Shown text with each raw task id the names store knows replaced by its short name ("P45 · T2"); unknown ids
    stay. Display only: the store is never rewritten. `cache`: per request."""
    if not isinstance(text, str) or "-" not in text:
        return text

    def one(m):
        raw = m.group(0)
        tid = raw.rstrip("-")
        if ("id", tid) not in cache:
            try:
                cache[("id", tid)] = names.label(tid, title=False) if names.number_of(tid) else None
            except Exception:  # noqa: BLE001 - a broken names store: the raw id
                cache[("id", tid)] = None
        got = cache[("id", tid)]
        return got + raw[len(tid):] if got else raw
    return SHOWN_ID_RE.sub(one, text)
