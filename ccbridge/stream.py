# -*- coding: utf-8 -*-
"""Reading Claude Code's stream-json: events -> readable lines, a summary, the final report."""
import json
import re
from collections import Counter

from . import localmodel

REPORT_HEADER = "## CCBRIDGE REPORT"
REPORT_KEYS = ("STATUS", "SUMMARY", "CHANGES", "VERIFICATION", "DECISIONS", "OPEN", "NEXT")
# "STATUS: x", "- STATUS: x", "**STATUS**: x", "**STATUS:** x"
_KEY_RE = re.compile(r"^\s*(?:[-*]\s*)?\**(%s)\**\s*:\s*(?:\*\*)?\s*(.*)$" % "|".join(REPORT_KEYS))
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


def load_events(path):
    events = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                ev = parse_line(line)
                if ev is not None:
                    events.append(ev)
    except FileNotFoundError:
        pass
    return events


def parse_line(line):
    line = line.strip()
    if not line:
        return None
    try:
        ev = json.loads(line)
    except ValueError:
        return None
    return ev if isinstance(ev, dict) else None


def clip(text, n):
    text = "" if text is None else str(text)
    return text if len(text) <= n else text[: max(0, n - 1)] + "…"


def one_line(text, n=160):
    return clip(" ".join(str(text or "").split()), n)


def _content(ev):
    msg = ev.get("message")
    if isinstance(msg, dict):
        c = msg.get("content")
        if isinstance(c, str):
            return [{"type": "text", "text": c}]
        if isinstance(c, list):
            return [b for b in c if isinstance(b, dict)]
    return []


def tool_input_text(name, inp, n=200):
    """The part of a tool call's input worth showing: the command, the path, the pattern."""
    if not isinstance(inp, dict):
        return one_line(inp, n)
    for key in ("command", "file_path", "notebook_path", "pattern", "path", "url", "query",
                "description", "prompt", "skill"):
        if inp.get(key):
            val = one_line(inp[key], n)
            extra = ""
            if key == "pattern" and inp.get("path"):
                extra = f"  in {one_line(inp['path'], 60)}"
            return val + extra
    return one_line(json.dumps(inp, ensure_ascii=False), n)


def tool_result_text(block):
    c = block.get("content")
    if isinstance(c, list):
        parts = []
        for b in c:
            if isinstance(b, dict):
                if b.get("type") == "text":
                    parts.append(str(b.get("text", "")))
                elif b.get("type") == "image":
                    parts.append("[image]")
        c = "\n".join(parts)
    return "" if c is None else str(c)


def render(ev, width=160, full_text=False):
    """One event -> a list of display lines (no colour)."""
    t = ev.get("type")
    sub = "  │ " if ev.get("parent_tool_use_id") else ""
    out = []
    if t == "system":
        st = ev.get("subtype")
        if st == "init":
            out.append(f"▶ session {ev.get('session_id', '?')} · {ev.get('model', '?')} · "
                       f"mode {ev.get('permissionMode', '?')} · {ev.get('cwd', '')}")
            servers = [s for s in ev.get("mcp_servers") or [] if isinstance(s, dict)]
            up = [str(s.get("name")) for s in servers if s.get("status") == "connected"]
            if servers:
                out.append("  MCP connected: " + (", ".join(up) or "none")
                           + (f" · {len(servers) - len(up)} other(s) not connected" if len(servers) > len(up) else ""))
        elif st == "api_retry":
            out.append(f"⟳ API retry {ev.get('attempt')}/{ev.get('max_retries')} ({ev.get('error')}), "
                       f"next in {int(ev.get('retry_delay_ms') or 0) // 1000}s")
        elif st == "permission_denied":
            out.append("⛔ permission denied: " + one_line(ev.get("tool_name") or ev.get("message") or ev, width))
        elif st in ("informational", "warning"):
            out.append("ℹ " + one_line(ev.get("content") or ev.get("message") or "", width))
    elif t == "assistant":
        for b in _content(ev):
            if b.get("type") == "text" and str(b.get("text", "")).strip():
                txt = str(b["text"]).strip()
                if full_text:
                    out.append(f"{sub}Claude: " + txt.replace("\n", "\n" + sub + "        "))
                else:
                    out.append(f"{sub}Claude: " + one_line(txt, width))
            elif b.get("type") == "tool_use":
                out.append(f"{sub}⚙ {b.get('name')}: {tool_input_text(b.get('name'), b.get('input'), width)}")
    elif t == "user":
        if ev.get("beacon") == "prompt":
            out.append("▶ beacon prompt: " + one_line(_content(ev)[0].get("text") if _content(ev) else "", width))
        for b in _content(ev):
            if b.get("type") == "tool_result":
                txt = tool_result_text(b)
                lines = txt.count("\n") + 1 if txt else 0
                head = one_line(txt, width - 20)
                if b.get("is_error"):
                    out.append(f"{sub}  ↳ ERROR: {head}")
                else:
                    out.append(f"{sub}  ↳ ok ({lines} line{'s' if lines != 1 else ''}): {head}")
    elif t == "result":
        cost = localmodel.cost(ev)
        out.append(f"■ result: {ev.get('subtype')}{' (error)' if ev.get('is_error') else ''} · "
                   f"{ev.get('num_turns')} turns · {int(ev.get('duration_ms') or 0) / 1000:.0f}s"
                   + (f" · ${cost:.2f}" if isinstance(cost, (int, float)) else ""))
        denials = ev.get("permission_denials") or []
        if denials:
            out.append(f"  ⛔ {len(denials)} permission denial(s)")
    return out


def parse_report(text):
    """The CCBRIDGE REPORT block of a final message -> {KEY: value}; {} when absent."""
    if not text or REPORT_HEADER not in text:
        return {}
    body = text[text.rindex(REPORT_HEADER) + len(REPORT_HEADER):]
    report, key = {}, None
    for line in body.splitlines():
        m = _KEY_RE.match(line)
        if m:
            key = m.group(1)
            report[key] = m.group(2).strip()
        elif key:
            if line.startswith("## ") and line.strip() != REPORT_HEADER:
                break
            report[key] = (report[key] + "\n" + line.rstrip()).strip("\n")
    return {k: v.strip() for k, v in report.items()}


def summarize(events):
    """Facts about a session: ids, tools used, files edited, commands, errors, final text."""
    s = {"session_id": "", "model": "", "permission_mode": "", "cwd": "", "tool_calls": 0,
         "tools": Counter(), "files_changed": [], "commands": [], "errors": [], "api_retries": 0,
         "last_text": "", "result": None, "subagent_events": 0, "context_tokens": 0}
    pending = {}
    for ev in events:
        t = ev.get("type")
        if ev.get("session_id") and not s["session_id"]:
            s["session_id"] = ev["session_id"]
        if ev.get("parent_tool_use_id"):
            s["subagent_events"] += 1
        if t == "system" and ev.get("subtype") == "init":
            s.update(model=ev.get("model", ""), permission_mode=ev.get("permissionMode", ""), cwd=ev.get("cwd", ""))
            s["session_id"] = ev.get("session_id") or s["session_id"]
        elif t == "system" and ev.get("subtype") == "api_retry":
            s["api_retries"] += 1
        elif t == "assistant":
            usage = (ev.get("message") or {}).get("usage") if isinstance(ev.get("message"), dict) else None
            if isinstance(usage, dict) and not ev.get("parent_tool_use_id"):
                # what the model read for this turn = the session's current context size
                ctx = sum(int(usage.get(k) or 0) for k in
                          ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                if ctx:
                    s["context_tokens"] = ctx
            for b in _content(ev):
                if b.get("type") == "tool_use":
                    name, inp = b.get("name") or "?", b.get("input") or {}
                    s["tool_calls"] += 1
                    s["tools"][name] += 1
                    pending[b.get("id")] = (name, inp)
                    if name in EDIT_TOOLS and isinstance(inp, dict):
                        path = inp.get("file_path") or inp.get("notebook_path")
                        if path and path not in s["files_changed"]:
                            s["files_changed"].append(path)
                    elif name == "Bash" and isinstance(inp, dict) and inp.get("command"):
                        s["commands"].append(one_line(inp["command"], 200))
                elif b.get("type") == "text" and str(b.get("text", "")).strip() and not ev.get("parent_tool_use_id"):
                    s["last_text"] = str(b["text"]).strip()
        elif t == "user":
            for b in _content(ev):
                if b.get("type") == "tool_result" and b.get("is_error"):
                    name, inp = pending.get(b.get("tool_use_id"), ("?", {}))
                    s["errors"].append(f"{name}: {tool_input_text(name, inp, 80)} -> "
                                       f"{one_line(tool_result_text(b), 160)}")
        elif t == "result":
            s["result"] = ev
    final = (s["result"] or {}).get("result") or s["last_text"]
    s["final_text"] = final or ""
    s["report"] = parse_report(final)
    s["tools"] = dict(s["tools"].most_common())
    return s


def timeline(events, width=150, last=None):
    lines = []
    for ev in events:
        lines.extend(render(ev, width=width))
    if last and len(lines) > last:
        lines = [f"… ({len(lines) - last} earlier lines; --full shows them)"] + lines[-last:]
    return lines
