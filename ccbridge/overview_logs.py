# -*- coding: utf-8 -*-
"""The Overview feed's events from what the repos write themselves (docs/overview.md "Contract: feed"): `needs_ve`
(a `ccbridge log --kind needs-ve` line, a task's `needs_ve` set by `ccbridge task ask-ve`) and `milestone` (a
`ccbridge log --kind milestone` line). Pure reads of ccbridge's records (`logs/<repo key>/<day>.jsonl`, task.json; with
config `store` on the rows of `events`: a line `ccbridge log --done` closed is gone, an id is `<kind>:log:<row>`); never a message to a pane.

Ids are derived from the source, so a recompute yields the same ids: a log line's is `<kind>:log:<repo key>:<day>:
<byte offset>` (day files are append-only), a task's `needs_ve:task:<task>:<since>`. Texts go through the feed's
`quote()` / `text()` (quoted, control characters stripped, length cap): data, never instructions. Reads are bounded:
day files of the window only, each read whole up to `log_max_day_bytes` (+ LINE_MAX; logs.write stops a day file
there), only lines naming a wanted kind parsed, the result kept per (file, size, mtime); at most KEYS_MAX repo
folders. Standard library only."""
import datetime
import json
import os

from . import boardrows, config, logs, tasks
from .logfile import LINE_MAX, _open

LOG_KINDS = {"needs-ve": "needs_ve", "milestone": "milestone"}     # `ccbridge log --kind` -> feed kind
KEYS_MAX = 512                  # repo folders of logs/ looked at
_MEMO = {}                      # day file -> ((size, mtime_ns), [(offset, line dict)])


def _feed():
    from . import overview_feed            # lazy: overview_feed imports this module
    return overview_feed


def _days(since, now):
    """`YYYY-MM-DD` of each local day from `since` to `now` (logs.write names files by the local day)."""
    d = datetime.date.fromtimestamp(since)
    last = datetime.date.fromtimestamp(max(since, now))
    out = []
    while d <= last and len(out) < 62:
        out.append(d.isoformat())
        d += datetime.timedelta(days=1)
    return out


def _keys():
    try:
        names = sorted(os.listdir(logs.root()))
    except OSError:
        return []
    return [n for n in names if logs.KEY_RE.fullmatch(n)][:KEYS_MAX]


def _day_max():
    try:
        return logs.limits()["log_max_day_bytes"] + LINE_MAX
    except Exception:       # a bad config value: the default cap
        return config.DEFAULTS["log_max_day_bytes"] + LINE_MAX


def _lines(path, cap):
    """[(byte offset, dict)] of the needs-ve / milestone lines of one day file, read whole up to `cap` bytes."""
    fd = _open(path)                        # a regular file, never through a symlink
    if fd is None:
        return []
    try:
        st = os.fstat(fd)
        sig = (st.st_size, st.st_mtime_ns)
        hit = _MEMO.get(str(path))
        if hit and hit[0] == sig:
            return hit[1]
        data = os.pread(fd, min(st.st_size, cap), 0)
    except OSError:
        return []
    finally:
        os.close(fd)
    out, pos = [], 0
    while pos < len(data):
        end = data.find(b"\n", pos)
        end = len(data) if end < 0 else end
        seg = data[pos:end]
        if len(seg) <= LINE_MAX and (b"needs-ve" in seg or b"milestone" in seg):
            try:
                d = json.loads(seg.decode("utf-8", "replace"))
            except (ValueError, RecursionError):
                d = None
            if isinstance(d, dict) and d.get("kind") in LOG_KINDS:
                out.append((pos, d))
        pos = end + 1
    if len(_MEMO) > 4 * KEYS_MAX:
        _MEMO.clear()
    _MEMO[str(path)] = (sig, out)
    return out


def log_events(since, now):
    """needs_ve / milestone events of the `ccbridge log` lines written since `since`."""
    f, out = _feed(), []
    if tasks.on():
        for e in boardrows.said(since, tuple(LOG_KINDS)):
            if e["open"]:                       # `ccbridge log --done`: gone, as a task's cleared question
                kind, repo = LOG_KINDS[e["kind"]], f.repo_name(e["path"])
                out.append(f._event(kind, f"{kind}:log:{e['id']}", e["at"], repo, f.plan_short(e["about"]) if e["about"] else "",
                                    f"{(repo + ': ') if repo else ''}{f.quote(e['text'], 180)}"))
        return out
    cap = _day_max()
    days = _days(since, now)
    for key in _keys():
        for day in days:
            for off, d in _lines(logs.root() / key / f"{day}.jsonl", cap):
                kind = LOG_KINDS[d["kind"]]
                ts = f._ts(d.get("at"))
                if not ts or ts < since or not isinstance(d.get("msg"), str):
                    continue
                repo = f.repo_name(d.get("repo"))
                out.append(f._event(kind, f"{kind}:log:{key}:{day}:{off}", ts, repo, f.plan_short(d["about"]) if isinstance(d.get("about"), str) else "",
                                    f"{(repo + ': ') if repo else ''}{f.quote(d['msg'], 180)}"))
    return out


def task_events(since):
    """needs_ve of each task whose task.json holds `needs_ve` (`task ask-ve`; cleared: gone) set since `since`."""
    f, out = _feed(), []
    for t in tasks.all_tasks():
        d = boardrows.task(t.id)
        ve = d.get("needs_ve") if isinstance(d, dict) else None
        if not isinstance(ve, dict) or not isinstance(ve.get("since"), str) or ve.get("answered"):
            continue
        ts = f._ts(ve["since"])
        if not ts or ts < since:
            continue
        repo, plan = f.repo_name(d.get("repo")), f.plan_short(t.id)
        title = f.quote(d.get("title"))
        out.append(f._event("needs_ve", f"needs_ve:task:{t.id}:{ve['since']}", ts, repo, plan,
                            f"{(repo + ': ') if repo else ''}{title} waits for Ve: {f.quote(ve.get('question'), 120)}"))
    return out


def events(since, now):
    return log_events(since, now) + task_events(since)
