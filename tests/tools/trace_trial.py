#!/usr/bin/env python3
"""One small real job, then its resume, sent the way every job is (`runner`, `otlp`'s relay), and four checks on what arrived:

    1 tokens arrive        2 a model step's cost 0 stays 0, the job's end carries the cost
    3 the tree hangs together over a resume        4 no e-mail address, id, text, command or path is stored

    tests/tools/trace_trial.py --traces http://127.0.0.1:4318 --page http://10.43.0.203/project/factory --key-file FILE
    tests/tools/trace_trial.py --plain          without Langfuse: what would be sent (says nothing about 2's "stays")

It starts Claude Code twice (`--model`, haiku), so a worker may not run it. FILE holds a key that may read the project:
`pk-lf-...:sk-lf-...`, or the secret key alone (sent with the project's name from --page). Everything lives in a scratch
CCBRIDGE_HOME, removed at the end; your own tasks and settings are not touched. The keys, the address and the ids that
are searched for are never printed. --record FILE keeps one span of each kind as Claude Code sent it, for the tests:
names, numbers and listed words only, any other text as "<text>". Exit 0: all four hold."""
import argparse
import base64
import http.client
import http.server
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
JOB_S, READ_S = 300, 90
USAGE = ("input", "output", "cache_read_input_tokens", "cache_creation_input_tokens")
# the runner itself, with a copy of what the session sent to its relay
RUN = """import os, sys
from ccbridge import otlp_traces, runner
take = otlp_traces.Spans.take
def keep(self, body):
    with open(os.path.join(os.environ["CCBRIDGE_HOME"], "raw.jsonl"), "ab") as fh:
        fh.write(body.replace(b"\\n", b" ") + b"\\n")
    take(self, body)
otlp_traces.Spans.take = keep
raise SystemExit(runner.main(sys.argv[1]))
"""


class Tee:
    """The receiver the jobs are given: keeps each body and passes it on to `to` ("" = nowhere), with `auth` on top."""

    def __init__(self, to, auth):
        me, self.to, self.auth, self.bodies, self.answers = self, to, auth, [], []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):      # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"]))
                me.bodies.append(body)
                status, answer = me.pass_on(body, self.headers.items()) if to else (200, b"{}")
                me.answers.append(status)
                self.send_response(status)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *a):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def pass_on(self, body, headers):
        u = urllib.parse.urlsplit(self.to)
        conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=20)
        try:
            conn.request("POST", u.path.rstrip("/") + "/v1/traces", body, {
                "Content-Type": "application/json", **self.auth,
                **{k: v for k, v in headers if k.lower().startswith("x-langfuse")}})
            r = conn.getresponse()
            return r.status, r.read()
        except (OSError, http.client.HTTPException) as e:
            print(f"       the receiver {self.to} did not answer: {type(e).__name__}")
            return 503, b"{}"
        finally:
            conn.close()


# --- the two jobs ----------------------------------------------------------------------------------------------------
def task(home):
    from ccbridge import jobs
    tid = time.strftime("t%m%d-%H%M%S") + "-planted-title"
    path = home / "tasks" / tid / "task.json"
    path.parent.mkdir(parents=True)
    jobs.write_json(path, {"id": tid, "title": "planted-title", "plan": time.strftime("t%m%d-%H%M%S") + "-planted-plan", "jobs": []})
    return tid, path


def run(a, program, work, tid, path, prompt, before=None):
    from ccbridge import jobs
    sid = before.result["session_id"] if before else str(uuid.uuid4())
    job = jobs.new_job("planted job title", "claude", task=tid, cwd=str(work), repo="/trace-trial", claude=program, permission_mode="auto",
                       model=a.model, session_id=sid, resume=bool(before), parent=before.id if before else None,
                       max_budget_usd=1.0, billing=None, add_dirs=[], contract=False)
    data = jobs.read_json(path)
    jobs.write_json(path, dict(data, jobs=data["jobs"] + [job.id]))
    job.p("brief.md").write_text(prompt, encoding="utf-8")
    with open(job.p("runner.log"), "ab") as log:
        subprocess.run([sys.executable, "-c", RUN, str(job.dir)], cwd=str(work), env=dict(os.environ, PYTHONPATH=str(ROOT)),
                       stdin=subprocess.DEVNULL, stdout=log, stderr=log, timeout=JOB_S)
    job = jobs.Job(job.dir)
    if job.meta.get("status") != "done" or not job.result:
        logs = "\n".join(job.p(n).read_text(errors="replace")[-1500:] for n in ("stderr.log", "runner.log") if job.p(n).exists())
        raise SystemExit(f"trace_trial: the job ended as {job.meta.get('status')}: {json.dumps(job.result)[:600]}\n{logs}")
    return job


# --- what arrived ----------------------------------------------------------------------------------------------------
def sent_rows(bodies):
    """The spans that left the relay: {id: {id, parent, trace, name, type, usage, cost}}."""
    from ccbridge.otlp_spans import attributes
    rows = {}
    for body in bodies:
        for rs in json.loads(body)["resourceSpans"]:
            for s in rs["scopeSpans"][0]["spans"]:
                at = attributes(s["attributes"])
                rows[s["spanId"]] = {
                    "id": s["spanId"], "parent": s.get("parentSpanId"), "trace": s["traceId"], "name": s["name"],
                    "type": at.get("langfuse.observation.type", ""),
                    "usage": json.loads(at.get("langfuse.observation.usage_details") or "{}"),
                    "cost": json.loads(at.get("langfuse.observation.cost_details") or "{}").get("total")}
    return rows


class Langfuse:
    def __init__(self, page, key):
        self.base, _, project = page.rstrip("/").partition("/project/")
        self.head = {"Authorization": "Basic " + base64.b64encode(key.encode()).decode()} if ":" in key else \
            {"Authorization": "Bearer " + key, "langfuse-project-id": project}

    def get(self, path):
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                urllib.request.Request(self.base + path, headers=self.head), timeout=20) as r:
            return json.loads(r.read())

    def once(self, trace):
        got, texts, cursor = {}, [], None
        while True:
            q = {"traceId": trace, "limit": 100, "fields": "core,basic,time,io,metadata,model,usage,prompt,metrics,trace_context"}
            doc = self.get("/api/public/v2/observations?" + urllib.parse.urlencode(dict(q, cursor=cursor) if cursor else q))
            texts.append(json.dumps(doc))
            for o in doc["data"]:
                got[o["id"]] = {
                    "id": o["id"], "parent": o.get("parentObservationId"), "trace": o["traceId"], "name": o["name"],
                    "type": o["type"].lower(), "usage": o.get("usageDetails") or {}, "cost": (o.get("costDetails") or {}).get("total")}
            cursor = (doc.get("meta") or {}).get("cursor")
            if not cursor:
                return got, texts

    def rows(self, trace, want):
        """Waits until as many observations are there as were sent -> (rows, everything Langfuse says about the trace)."""
        until = time.monotonic() + READ_S
        got, texts = self.once(trace)
        while len(got) < want and time.monotonic() < until:
            time.sleep(2)
            got, texts = self.once(trace)
        return got, "\n".join(texts)


# --- the four checks -------------------------------------------------------------------------------------------------
def private(home, work, words):
    """What must not be stored: {what it is: the values}. Read from the machine, never printed."""
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    try:
        doc = json.loads((Path(base) if base else Path.home()).joinpath(".claude.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = {}
    who = doc.get("oauthAccount") or {}
    out = {"e-mail address": [who.get("emailAddress")], "organisation": [who.get("organizationUuid"), who.get("organizationName")],
           "account id": [who.get("accountUuid"), doc.get("userID")], "path": [str(home), work.name, str(Path.home()) + "/"],
           "text, command, title": list(words)}
    return {k: [x for x in v if isinstance(x, str) and len(x) > 3] for k, v in out.items()}


def claude_cost(raw):
    """What Claude Code itself said its requests cost, summed over what it gave the relay."""
    from ccbridge.otlp_spans import attributes
    return sum(attributes(s["attributes"]).get("cost_usd") or 0 for line in raw.splitlines()
               for rs in json.loads(line).get("resourceSpans") or () for ss in rs["scopeSpans"] for s in ss["spans"]
               if s["name"] == "claude_code.llm_request")


def check(rows, text, jobs_, trace, needles, raw, say):
    """The four, each as one line. `rows`, `text`: what is stored; `raw`: what Claude Code gave the relay."""
    from ccbridge import tracetree
    usages = [j.result.get("usage") or {} for j in jobs_]
    steps = [r for r in rows.values() if r["type"] == "generation"]
    ours = sum(u.get("total") or 0 for u in usages)
    theirs = sum(r["usage"].get(k) or 0 for r in steps for k in USAGE)
    say(bool(steps) and ours > 0 and abs(theirs - ours) <= 0.02 * ours, "1 tokens arrive",
        f"{len(steps)} model steps, {theirs} tokens; the jobs' own count {ours} (may differ by 2 %)")
    wrong = [r["cost"] for r in steps if r["cost"] != 0]
    paid = sum(r["cost"] or 0 for r in rows.values() if r["name"] == "cost")
    usd = sum(sum((u.get("usd_own_by_session") or {}).values()) for u in usages)
    told = claude_cost(raw)                 # not from ccbridge's own count: that one may be wrong too
    say(bool(steps) and not wrong and usd > 0 and abs(paid - usd) < 0.0001 and abs(paid - told) <= 0.02 * told, "2 cost 0 stays 0",
        f"model steps with another cost: {len(wrong)} {wrong[:3]}; cost entries ${paid:.4f}, the jobs' own ${usd:.4f}, "
        f"Claude Code's own per request ${told:.4f} (may differ by 2 %)")
    tops = {tracetree.span_id("job:" + j.id) for j in jobs_}
    lost = [r["name"] for r in rows.values() if r["parent"] and r["parent"] not in rows]
    loose = [r["name"] for r in rows.values() if not r["parent"] and r["id"] not in tops]
    turns = {r["parent"] for r in rows.values() if r["name"] == "claude_code.interaction"}
    say(all(r["trace"] == trace for r in rows.values()) and not lost and not loose and turns == tops and tops <= set(rows),
        "3 one tree over the resume", f"{len(rows)} spans in one trace, {len(turns & tops)} of {len(tops)} jobs with a turn "
        f"below them; without their parent: {lost[:5]}, loose: {loose[:5]}")
    low, given = text.lower(), raw.lower()
    found = [k for k, vs in needles.items() if any(v.lower() in low for v in vs)]
    came = [k for k, vs in needles.items() if any(v.lower() in given for v in vs)]
    say(bool(rows) and not found and "e-mail address" in came, "4 nothing private stored",
        f"searched for {', '.join(f'{len(v)} x {k}' for k, v in needles.items())}; found: {', '.join(found) or 'none'}. "
        f"Claude Code had given the relay: {', '.join(came) or 'none of them'}"
        + ("" if "e-mail address" in came else " (without the e-mail address there this proves nothing)"))


def record(raw, path, version):
    """One span of each kind, for a test: a text stays only when `otlp_spans` would let it pass unchanged."""
    from ccbridge.otlp_spans import _NAME, SPANS, TOKENS, attributes, model_name
    out = {}
    for line in raw.splitlines():
        for s in (s for rs in json.loads(line).get("resourceSpans") or () for ss in rs["scopeSpans"] for s in ss["spans"]):
            if not _NAME.fullmatch(s["name"]) or s["name"] in out:
                continue
            known, out[s["name"]] = SPANS.get(s["name"], (None, {}))[1], {}
            for k, v in attributes(s["attributes"]).items():
                passes = k in dict(TOKENS) or k in known and known[k](v) == v or k == "model" and model_name(v) == v
                out[s["name"]][k] = v if passes or isinstance(v, (bool, int, float)) else "<text>"
    Path(path).write_text(json.dumps({"claude_version": version, "spans": out}, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"       {len(out)} kinds of span kept in {path}")


def trial(a, program, home):
    from ccbridge import tracetree
    lf, bad = None if a.plain else Langfuse(a.page, Path(a.key_file).read_text(encoding="utf-8").strip()), []

    def say(ok, what, detail):
        bad.extend([] if ok else [what])
        print(f"{'PASS' if ok else 'FAIL'}  {what}: {detail}", flush=True)
    word = "planted-word-" + secrets.token_hex(4)
    work = home / f"planted-dir-{secrets.token_hex(4)}"
    work.mkdir()
    (work / f"{word}.txt").write_text("a small file\n")
    tee = Tee(a.traces, lf.head if lf and a.key_traces else {})
    (home / "config.json").write_text(json.dumps({"traces_otlp_url": tee.url, "traces_page_url": a.page, "notify": False}))
    tid, path = task(home)
    print("two small jobs run, about a minute ...", flush=True)
    one = run(a, program, work, tid, path, f"Run this one shell command and nothing else, then answer with one word: cat {word}.txt")
    two = run(a, program, work, tid, path, "Answer with one word: which kind of file was it?", before=one)
    raw = (home / "raw.jsonl").read_text(encoding="utf-8") if (home / "raw.jsonl").exists() else ""
    for j in (one, two):
        m = j.meta
        print(f"       {j.id[:15]}: Claude Code {m.get('claude_version')}, {m.get('model_ran')}, instructions "
              f"{(m.get('instructions') or '-')[:12]}, dropped {m.get('trace_dropped')}, unknown {m.get('trace_unknown')}")
    trace, sent = tracetree.trace_id("task:" + tid), sent_rows(tee.bodies)
    rows, text = lf.rows(trace, len(sent)) if lf else (sent, b"\n".join(tee.bodies).decode())
    if lf:
        print(f"       {len(sent)} spans sent, {len(rows)} in Langfuse: {a.page.rstrip('/')}/traces/{trace}")
        if len(rows) != len(sent) or any(s >= 300 for s in tee.answers):
            say(False, "0 all spans stored", f"{len(rows)} of {len(sent)}, the receiver's answers {sorted(set(tee.answers))}")
    check(rows, text, (one, two), trace, private(home, work, (word, "planted")), raw, say)
    if a.record:
        record(raw, a.record, two.meta.get("claude_version"))
    return 1 if bad else 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--traces", default="", help="where jobs send their spans (config traces_otlp_url)")
    p.add_argument("--page", default="", help="the project's pages (config traces_page_url)")
    p.add_argument("--key-file", help="the key that may read the project")
    p.add_argument("--key-traces", action="store_true", help="send with the key too: --traces is Langfuse itself (.../api/public/otel)")
    p.add_argument("--plain", action="store_true", help="no Langfuse: check what is sent")
    p.add_argument("--program", help="a stand-in to start instead of ccbridge's Claude Code")
    p.add_argument("--model", default="haiku")
    p.add_argument("--record", help="keep one span of each kind in this file")
    a = p.parse_args()
    if not a.plain and not (a.traces and a.page and a.key_file):
        p.error("--traces, --page and --key-file, or --plain")
    from ccbridge import config
    from ccbridge.cli_base import find_claude
    program, home = a.program or find_claude(config.load()), Path(tempfile.mkdtemp(prefix="trace-trial-"))
    try:
        os.environ["CCBRIDGE_HOME"] = str(home)
        return trial(a, program, home)
    finally:
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
