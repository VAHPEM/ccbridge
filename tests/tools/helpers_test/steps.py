"""The steps of a job as short lines, from the stream its worker left (one JSON object a line). Used by the watcher and by its baseline.

A step: {'t': seconds since the job's start, 'kind': 'say' | 'tool' | 'result' | 'ask' | 'evidence', 'name', 'text', 'full'}"""
import calendar
import glob
import json
import os
import re
import time

SHORT = {"say": 260, "tool": 200, "result": 130, "told": 1500}


def when(d):
    """The time a line was written, or None (the older streams have it on some kinds of line only)."""
    s = d.get("written_at") or d.get("timestamp")
    if not isinstance(s, str) or len(s) < 19:
        return None
    try:
        return calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None


def tool_text(name, given):
    if name == "Bash":
        return given.get("command") or ""
    if name in ("Edit", "Write", "Read", "NotebookEdit"):
        return "%s %s" % (given.get("file_path") or "", (given.get("new_string") or given.get("content") or "")[:120])
    return json.dumps(given, ensure_ascii=False)


def flat(content):
    if isinstance(content, list):
        content = "\n".join(x.get("text", "") for x in content if isinstance(x, dict))
    return content if isinstance(content, str) else ""


def read(files, start, end=None):
    """All steps of one job, in order, with the last known time carried on."""
    out, names, now = [], {}, start
    for f in sorted(files, key=lambda p: os.path.basename(p)):
        with open(f, encoding="utf-8", errors="replace") as h:
            for line in h:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                now = max(now, when(d) or now)
                if d.get("parent_tool_use_id"):
                    continue                                            # a helper's own steps: not the job's
                content = (d.get("message") or {}).get("content") if isinstance(d.get("message"), dict) else None
                if d.get("type") not in ("assistant", "user") or not isinstance(content, list):
                    continue
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text" and d["type"] == "assistant":
                        out.append({"t": now - start, "kind": "say", "name": "", "full": b.get("text") or ""})
                    elif b.get("type") == "tool_use":
                        name = (b.get("name") or "").replace("mcp__beacon__", "beacon.")
                        names[b.get("id")] = name
                        out.append({"t": now - start, "kind": "tool", "name": name, "full": tool_text(name, b.get("input") or {})})
                    elif b.get("type") == "tool_result":
                        out.append({"t": now - start, "kind": "result", "name": names.get(b.get("tool_use_id"), ""),
                                    "full": flat(b.get("content")), "bad": bool(b.get("is_error"))})
    return [s for s in out if end is None or s["t"] <= end - start + 60]


def of_run(folder, start, end):
    """The streams of one job: those of its run that were begun while it ran."""
    got = []
    for f in glob.glob(os.path.join(folder, "sessions", "*.jsonl")):
        m = re.match(r"(\d{8}-\d{6})-", os.path.basename(f))
        if m and os.path.getsize(f):
            try:
                begun = time.mktime(time.strptime(m.group(1), "%Y%m%d-%H%M%S"))
            except ValueError:
                continue
            if start - 90 <= begun <= end + 5:
                got.append(f)
    return got


def show(steps, first=1):
    """Numbered lines for a reader: '12 [31 min] tool Bash: ...'."""
    out = []
    for n, s in enumerate(steps, first):
        text = re.sub(r"\s+", " ", s["full"]).strip()
        k = SHORT.get(s["kind"], 160)
        if s["kind"] == "result" and len(text) > k:
            text = text[:50] + " ... " + text[-(k - 55):]
        out.append("%d [%d min] %s%s: %s" % (n, s["t"] // 60, s["kind"] + ("!" if s.get("bad") else ""),
                                             " " + s["name"] if s["name"] and s["kind"] == "tool" else "", text[:k]))
    return out
