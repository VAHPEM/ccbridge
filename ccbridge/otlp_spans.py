# -*- coding: utf-8 -*-
"""The fixed list of what leaves this machine's jobs for Langfuse, and Langfuse's names for it (used by `otlp`'s relay).

Every span is built anew: what `SPANS` does not name goes nowhere, and neither does a value that does not have the form its
key asks for, so no e-mail, organisation id, text, command, path or title passes. A span that is not in the list passes with
name and times only. Links, events, status messages and resource attributes are never passed on.
The names are Claude Code's (its monitoring page, "Span attributes"; beta) and Langfuse's (4.105, `attributes.ts`)."""
import datetime
import json
import math
import re


def _number(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or not 0 <= v < 1e15:
        return None
    return int(v) if v == int(v) else v


def _flag(v):
    return {"true": "true", "false": "false"}.get(str(v).lower())


def _one_of(*words):
    return lambda v: v if v in words else "other"


def _like(pattern):
    rx = re.compile(pattern)
    return lambda v: v if isinstance(v, str) and rx.fullmatch(v) else None


def _source(v):
    """Who asked the model: `query_source_safe` may end in an agent's name, so only its kind passes."""
    v = str(v)
    return "main" if v.startswith("repl_main_thread") or v == "sdk" else "subagent" if v.startswith("agent.") else "other"


_MODEL = re.compile(r"claude-(?:\d(?:-\d)?-)?(?:fable|mythos|opus|sonnet|haiku)(?:-\d{1,8}){0,3}(?:\[1m\])?")


def model_name(v):
    return v if isinstance(v, str) and _MODEL.fullmatch(v) else "other"


_WORD = _like(r"[A-Za-z][A-Za-z0-9_]{0,47}")            # no space, no dot, no "@", no "/", no "-"
_TOOL = _like(r"[A-Z][A-Za-z]{1,31}|mcp_other|browser_[a-z_]{1,31}")
_AGENTS = {"agent_id": _like(r"[a-f0-9]{8,32}")}
SPANS = {       # Claude Code's span -> (Langfuse's type, {attribute: the check its value must pass})
    "claude_code.interaction": ("span", {"user_prompt_length": _number, "interaction.sequence": _number,
                                         "parent.source": _one_of("env", "none")}),
    "claude_code.llm_request": ("generation", {
        "duration_ms": _number, "ttft_ms": _number, "first_content_ms": _number, "attempt": _number, "success": _flag,
        "status_code": _number, "error_class": _WORD, "query_source_safe": _source,
        "speed": _one_of("fast", "normal"), "effort": _one_of("low", "medium", "high", "xhigh", "max"),
        "llm_request.context": _one_of("interaction", "tool", "standalone"),
        "stop_reason": _one_of("end_turn", "tool_use", "max_tokens", "stop_sequence", "pause_turn", "refusal"), **_AGENTS}),
    "claude_code.tool": ("tool", {"tool_name_safe": _TOOL, "duration_ms": _number,
                                  "bash_command_class": _like(r"[a-z][a-z_]{1,31}"), **_AGENTS}),
    "claude_code.tool.blocked_on_user": ("span", {
        "duration_ms": _number, "decision": _one_of("accept", "reject", "cancelled"),
        "source": _one_of("config", "hook", "user_permanent", "user_temporary", "user_abort", "user_reject")}),
    "claude_code.tool.execution": ("span", {"duration_ms": _number, "success": _flag, "error_class": _WORD}),
    "claude_code.hook": ("span", {"hook_event": _like(r"[A-Z][A-Za-z]{1,31}"), "num_hooks": _number, "duration_ms": _number,
                                  "num_success": _number, "num_blocking": _number}),
}
RENAMED = {"attempt": "request_attempt"}         # `attempt` is the job's, a label of ccbridge
TOKENS = (("input_tokens", "input"), ("output_tokens", "output"),       # Claude Code's count -> Langfuse's
          ("cache_read_tokens", "cache_read_input_tokens"), ("cache_creation_tokens", "cache_creation_input_tokens"))
_NAME = re.compile(r"claude_code\.[a-z_]{1,32}(?:\.[a-z_]{1,32}){0,2}")
_HEX16, _HEX32, _TIME = re.compile(r"[0-9a-f]{16}"), re.compile(r"[0-9a-f]{32}"), re.compile(r"[0-9]{1,19}")
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_VERSION = re.compile(r"\d{1,4}\.\d{1,4}\.\d{1,5}")


# --- one span --------------------------------------------------------------------------------------------------------
def items(d):
    """{key: value} -> OTLP/JSON attributes; None and "" are left out."""
    out = []
    for k, v in d.items():
        if v is None or v == "":
            continue
        kind = "boolValue" if isinstance(v, bool) else "intValue" if isinstance(v, int) else \
            "doubleValue" if isinstance(v, float) else "stringValue"
        out.append({"key": k, "value": {kind: str(v) if kind in ("intValue", "stringValue") else v}})
    return out


def attributes(rows):
    """OTLP/JSON attributes -> {key: value}; lists and nested values are left out."""
    out = {}
    for a in rows or ():
        v = a.get("value") or {}
        for kind in ("stringValue", "intValue", "doubleValue", "boolValue"):
            if kind in v:
                out[a.get("key")] = v[kind]
    return out


def translate(span, resource, place):
    """One span of Claude Code -> (the span passed on, its name when it is unknown) or None. `place` (`tracetree.Place`):
    the trace, the parent of a span that has none and the labels, all given by ccbridge, never read from a session."""
    sid, start, end = span.get("spanId"), str(span.get("startTimeUnixNano")), str(span.get("endTimeUnixNano"))
    trace = place.trace or span.get("traceId")
    if not (isinstance(sid, str) and _HEX16.fullmatch(sid) and isinstance(trace, str) and _HEX32.fullmatch(trace)
            and _TIME.fullmatch(start) and _TIME.fullmatch(end)):
        return None
    parent = span.get("parentSpanId")
    parent = parent if isinstance(parent, str) and _HEX16.fullmatch(parent) else place.job
    name = span.get("name") if isinstance(span.get("name"), str) else ""
    known, got = SPANS.get(name), attributes(span.get("attributes"))
    name = name if known or _NAME.fullmatch(name) else "other"
    out = dict(place.labels)
    session = got.get("session.id")
    if isinstance(session, str) and _UUID.fullmatch(session):
        out["langfuse.observation.metadata.session"] = session
        out.setdefault("session.id", session)           # a pane has no plan: its turns are joined by this
    out["langfuse.observation.type"] = known[0] if known else "span"
    for key, check in (known[1] if known else {}).items():
        if key in got:
            out["langfuse.observation.metadata." + RENAMED.get(key, key).replace(".", "_")] = check(got[key])
    if known:
        version = str(got.get("app.version") or resource.get("service.version") or "")
        out["langfuse.observation.metadata.claude_version"] = version if _VERSION.fullmatch(version) else None
    if name == "claude_code.llm_request":
        out["langfuse.observation.model.name"] = model_name(got.get("model") or got.get("gen_ai.request.model"))
        counts = {theirs: _number(got[ours]) for ours, theirs in TOKENS if ours in got}
        if any(v is not None for v in counts.values()):
            out["langfuse.observation.usage_details"] = json.dumps({k: v or 0 for k, v in counts.items()})
        out["langfuse.observation.cost_details"] = json.dumps({"total": 0})     # the cost comes once, at the job's end
        out["langfuse.observation.completion_start_time"] = _later(start, _number(got.get("ttft_ms")))
    failed = (span.get("status") or {}).get("code") in (2, "STATUS_CODE_ERROR")
    if failed and known:
        out["langfuse.observation.level"] = "ERROR"
    new = {"traceId": trace, "spanId": sid, "name": name, "kind": 1, "startTimeUnixNano": start, "endTimeUnixNano": end,
           "attributes": items(out), "status": {"code": 2} if failed else {}}
    if parent:
        new["parentSpanId"] = parent
    return new, None if known else name


def _later(start, ms):
    if not ms:
        return None
    t = datetime.datetime.fromtimestamp(int(start) / 1e9 + ms / 1000, datetime.timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"
