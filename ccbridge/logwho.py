# -*- coding: utf-8 -*-
"""The Claude stream's readable rows (logread): `who` (a name Ve can read, built from the raw `by`) and the
default view's importance rule.

`who(by, cache)`: a task id `t<mmdd>-<hhmmss>-<slug>[/<job>]` -> "Worker · <task title>" (the dossier's
`task.json` or its row, `config.tasks_dir()`), "Reviewer · <title>" for a review task (`review_of` set, or a title starting
"review"), "Worker · <slug, dashes as spaces>" without a dossier; "pane 7" -> "Eureka"; "pane N" ->
"Orchestrator pane N"; "shell" -> "Shell"; anything else as is. Titles cut to TITLE_MAX characters with "…".
`cache` is per request: one dossier read per distinct task, whatever the number of rows.

`progress(row)`: True for a row hidden in the default ("important only") view: `kind` "progress" at level info.
Rows without `kind` (written before it existed) and warn / error rows always show."""
import json
import os
import re

from . import config, tasks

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
    if tasks.on():
        from . import store
        try:
            d = tasks.Task(task_id).data
        except store.StoreError:            # a server that is away: the name from the id
            d = None
    else:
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
