#!/usr/bin/env python3
"""A stand-in for Claude Code's print mode with stream-json that also sends its spans, as Claude Code writes them (names and
attributes: its monitoring page, "Span attributes"): used by test_traces_out, also to try `tests/tools/trace_trial.py`.

It obeys its environment only: no OTEL_EXPORTER_OTLP_TRACES_ENDPOINT, no spans; TRACEPARENT is the parent of its turn. Every
span and the resource carry `PRIVATE`, the values that must never leave the machine. A resumed session's result holds the
running total, like the real one's."""
import json
import os
import sys
import time
import urllib.request
import uuid

PRIVATE = {"user.email": "someone@example.com", "user.id": "c0ffee" * 8, "organization.id": "11111111-2222-3333-4444-555555555555",
           "user.account_uuid": "99999999-0000-4000-8000-000000000000", "user.account_id": "user_01PLANTEDACCOUNT",
           "terminal.type": "planted-terminal", "host.name": "planted-host", "user_prompt": "planted-prompt text",
           "new_context": "planted-context", "response.model_output": "planted-answer", "full_command": "cat planted-command",
           "file_path": "/home/someone/planted-path.txt", "error": "planted-error in /home/someone", "tool_input": "planted-input",
           "skill.name": "planted-skill", "title": "planted-title", "tool_name": "mcp__planted__tool", "agent.name": "planted-agent"}
OPUS, HAIKU, VERSION = "claude-opus-5-6", "claude-haiku-5-5", "2.9.41"
# (model, main thread, (input, cache write, cache read, output), USD) of one turn
CALLS = ((OPUS, True, (100, 200, 5000, 40), 0.25), (HAIKU, False, (7, 0, 30, 9), 0.05))
TURN_USD = sum(c[3] for c in CALLS)
TURN_TOKENS = sum(sum(c[2]) for c in CALLS)


def attrs(d):
    kind = {str: "stringValue", int: "intValue", bool: "boolValue", float: "doubleValue"}
    return [{"key": k, "value": {kind[type(v)]: v}} for k, v in d.items()]


def span(trace, sid, parent, name, start, ms, **a):
    s = {"traceId": trace, "spanId": sid, "name": name, "kind": 1, "startTimeUnixNano": str(start),
         "endTimeUnixNano": str(start + ms * 1000000), "attributes": attrs({**PRIVATE, **a}), "status": {"code": 0},
         "events": [{"name": "tool.output", "timeUnixNano": str(start), "attributes": attrs({"output": "planted-output"})}]}
    return dict(s, parentSpanId=parent) if parent else s


def turn(session, parent=None, start=None):
    """The spans of one turn: the interaction, its two model steps, one tool with its parts and a kind nobody knows."""
    trace, up = parent.split("-")[1:3] if parent else (uuid.uuid4().hex, None)
    start = start or time.time_ns()
    ids = [uuid.uuid4().hex[:16] for _ in range(7)]
    both = {"session.id": session, "app.version": VERSION}
    out = [span(trace, ids[0], up, "claude_code.interaction", start, 900, user_prompt_length=19, **{
        "interaction.sequence": 1, "parent.source": "env" if parent else "none"}, **both)]
    for i, (model, main, (inp, cw, cr, outp), usd) in enumerate(CALLS):
        out.append(span(trace, ids[1 + i], ids[0], "claude_code.llm_request", start + 1000, 300, model=model, duration_ms=300,
                        ttft_ms=120, input_tokens=inp, output_tokens=outp, cache_read_tokens=cr, cache_creation_tokens=cw,
                        attempt=1, success=True, cost_usd=usd, stop_reason="end_turn", effort="medium", speed="normal",
                        query_source_safe="repl_main_thread" if main else "agent.planted-agent", **both))
    out += [span(trace, ids[3], ids[0], "claude_code.tool", start + 2000, 200, tool_name_safe="Bash", duration_ms=200, **both),
            span(trace, ids[4], ids[3], "claude_code.tool.blocked_on_user", start + 2100, 10, decision="accept", source="config", **both),
            span(trace, ids[5], ids[3], "claude_code.tool.execution", start + 2200, 100, success=True, duration_ms=100, **both),
            span(trace, ids[6], ids[0], "claude_code.brand_new_kind", start + 2300, 5, **both)]
    return out


def export(spans):
    """An OTLP/JSON export as Claude Code writes it."""
    return {"resourceSpans": [{"resource": {"attributes": attrs({"service.name": "claude-code", **PRIVATE})},
                               "scopeSpans": [{"scope": {"name": "com.anthropic.claude_code.tracing"}, "spans": spans}]}]}


def post(endpoint, doc):
    req = urllib.request.Request(endpoint, json.dumps(doc).encode(), {"Content-Type": "application/json"})
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10).status


def main():
    argv = sys.argv[1:]
    resumed = "--resume" in argv
    sid = argv[argv.index("--resume" if resumed else "--session-id") + 1] if len(argv) > 1 else str(uuid.uuid4())

    def say(**o):
        print(json.dumps(dict(o, session_id=sid)), flush=True)
    say(type="system", subtype="init", model=OPUS, claude_code_version=VERSION, cwd=os.getcwd())
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    if endpoint:
        post(endpoint, export(turn(sid, os.environ.get("TRACEPARENT"))))
    for model, is_main, (inp, cw, cr, out), _usd in CALLS:
        say(type="assistant", parent_tool_use_id=None if is_main else "t1", message={
            "id": "msg_" + uuid.uuid4().hex, "model": model, "content": [{"type": "text", "text": "ok"}],
            "usage": {"input_tokens": inp, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr, "output_tokens": out}})
    n = 2 if resumed else 1
    say(type="result", subtype="success", is_error=False, result="done", num_turns=1, duration_ms=900,
        total_cost_usd=n * TURN_USD, usage={}, modelUsage={
            model: {"inputTokens": n * inp, "outputTokens": n * out, "cacheReadInputTokens": n * cr,
                    "cacheCreationInputTokens": n * cw, "costUSD": n * usd} for model, _m, (inp, cw, cr, out), usd in CALLS})


if __name__ == "__main__":
    main()
