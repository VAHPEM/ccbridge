# -*- coding: utf-8 -*-
"""Which subagents of a pane still run. The hook (`termhook`) adds one at SubagentStart and removes it at SubagentStop, but
that event does not come for every subagent that was killed or failed (27 Dec 2026: four such ones kept a pane "busy" for
ever; the hooks reference names no event for them). Claude Code writes their end into the conversation itself, as a message
that starts with `<task-notification>`, `<task-id>` the subagent's id, `<status>` killed | stopped | failed | completed: a user
message, or a queued one (`queue-operation`, `attachment` with `commandMode` "task-notification").

`running(d, act)`: the ids of activity.json `act` without those. In doubt a subagent runs: no record, an unreadable
conversation, another form, or its own transcript (`subagents/agent-<id>.jsonl`) grew after that end (it was sent on).
A tool result or an answer that quotes such a message is none. Read-only; standard library only."""
import json
import os
import re

TAIL_MAX = 64 * 1024 * 1024         # bytes read from a transcript's end
SLACK = 5.0                         # seconds its own transcript may be younger than the notice of its end
MARK = b"<task-notification>"
_NOTE = re.compile(r"<task-notification>\n<task-id>([\w-]{1,128})</task-id>\n(?:<(tool-use-id|task-type|output-file)>[^<]*</\2>\n)*"
                   r"<status>(?:killed|stopped|failed|completed)</status>")
_cache = {}                         # transcript path -> ((size, mtime), {subagent id: its latest end})


def _texts(e):
    """The texts of the transcript entry `e` that Claude Code itself may have put there as a message."""
    if not isinstance(e, dict):
        return []
    body = None
    if e.get("type") == "user" and isinstance(e.get("message"), dict):
        body = e["message"].get("content")
    elif e.get("type") == "queue-operation" and e.get("operation") == "enqueue":
        body = e.get("content")
    elif e.get("type") == "attachment" and isinstance(e.get("attachment"), dict) \
            and e["attachment"].get("commandMode") == "task-notification":
        body = e["attachment"].get("prompt")
    if isinstance(body, list):
        return [b["text"] for b in body if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]
    return [body] if isinstance(body, str) else []


def _ended(path):
    """{subagent id: when its latest end was written} of one transcript."""
    from . import termctx
    st = os.stat(path)
    mark = (st.st_size, st.st_mtime_ns)
    if _cache.get(str(path), (None,))[0] == mark:
        return _cache[str(path)][1]
    out = {}
    with open(path, "rb") as fh:
        fh.seek(max(0, st.st_size - TAIL_MAX))
        for line in fh:
            if MARK not in line:
                continue
            try:
                e = json.loads(line)
            except (ValueError, RecursionError):            # also a line the seek cut
                continue
            for text in _texts(e):
                m, at = _NOTE.match(text), termctx.parse_ts(e.get("timestamp"))
                if m and at:
                    out[m.group(1)] = max(out.get(m.group(1), 0), at.timestamp())
    if len(_cache) > 64:
        _cache.clear()
    _cache[str(path)] = (mark, out)
    return out


def _over(main, aid, at):
    """Did the subagent `aid`, whose end was written at `at`, not go on after it?"""
    try:
        return os.stat(main.with_suffix("") / "subagents" / f"agent-{aid}.jsonl").st_mtime <= at + SLACK
    except FileNotFoundError:
        return True


def running(d, act):
    """[ids of the subagents of the pane in dir `d` that may still run] (`act`: its activity.json). Never raises."""
    from . import termctx
    ids = act.get("agents")
    if not ids or not isinstance(ids, list):
        return []
    try:
        with open(os.path.join(d, "started.json"), encoding="utf-8") as fh:
            rec = json.load(fh)
        sid = act.get("sid") or termctx.session_id(rec["repo"], rec["pane"])
        main = termctx.locate(rec["repo"], sid) if sid else None
        ends = {}
        for path in termctx.with_subagents(main) if main else ():   # a subagent's own subagents end in its transcript
            for aid, at in _ended(path).items():
                ends[aid] = max(ends.get(aid, 0), at)
        return [a for a in ids if a not in ends or not _over(main, a, ends[a])]
    except Exception:  # noqa: BLE001 - in doubt they run
        return ids
