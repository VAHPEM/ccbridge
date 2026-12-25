# -*- coding: utf-8 -*-
"""Decision markers on plan steps (README "Decision markers"): which step a decision settles, and whether Eureka
settled it. A checklist line `decision: REQ-<n>` / `decision: no-req: <reason>` / `decision: build` under a step,
or `ccbridge plan decide`, sets the step's marker in the plan's `decisions.json` (dossier dir; atomic write under
its own flock). Warnings, never refusals: `unmarked` (the step's title or note has decision words and no marker),
`req_canceled` / `req_failed` (its REQ ended without a verdict), `req_follow_up` (inconclusive, next arms left:
`orch_reqchain.followup_line`). They show in `plan new`, `problem add`, `req cancel`, `tick` / `watch` (signal
`decision:<plan>:<step>:<warning>`, once each) and `board` (a count)."""
import re

from . import config, eureka_store, jobs, ledgerio, orch_reqchain, tasks
from .orch_base import OperationFailed, OrchestratorError, ledger_state, refuse_inside_worker
from .orch_problems import MIN_REASON

# the heuristic's words (title or note, never the verify command): whole words, case-insensitive
DECISION_WORDS = ("measure", "compare", "choose", "choice", "decide", "whether", "which", "faster", "slower",
                  "latency", "p95", "p99", "throughput", "benchmark", "cache", "lock", "background", "writer",
                  "daemon", "gate", "threshold", "trade-off", "tradeoff", "A/B", "ms", "KB", "MB")
_UNITS = ("ms", "KB", "MB")    # may be glued to a number ("50ms", "64KB"); every other word stays whole
_WORDS = re.compile("|".join((r"(?<![^\W\d])" if w in _UNITS else r"(?<!\w)") + re.escape(w) + r"(?!\w)"
                             for w in DECISION_WORDS), re.I)
KINDS = ("req", "no_req", "build")
_ITEM = re.compile(r"^[-*]\s+(?:\[( |x|X)\]\s+)?(.+)$")      # beacon/cli.py parse_checklist, the same rules
_INNER = re.compile(r"^\s+(verify|note|rationale|decision)\s*:\s*(.*)$", re.I)
_REQ = re.compile(r"REQ-([1-9][0-9]*)", re.I)
STEP = re.compile(r"P[1-9][0-9]{0,3}")
ENDED = ("canceled", "failed")


def decision_words(*texts):
    """The decision words in `texts`, in DECISION_WORDS' order, each once."""
    found = {m.group(0).lower() for t in texts if t for m in _WORDS.finditer(t)}
    return [w for w in DECISION_WORDS if w.lower() in found]


def parse_marker(text, where=""):
    """`REQ-12` / `no-req: <reason>` / `build` -> (kind, req, reason); OrchestratorError (exit 2) otherwise.
    The REQ's existence is the caller's check (`check_req`)."""
    s = " ".join((text or "").split())
    at = f" ({where})" if where else ""
    if s.lower() == "build":
        return "build", None, None
    m = re.fullmatch(r"no-req\s*:\s*(.*)", s, re.I)
    if m:
        return "no_req", None, check_reason(m.group(1), where)
    m = _REQ.fullmatch(s)
    if m:
        return "req", f"REQ-{int(m.group(1))}", None
    raise OrchestratorError(f"decision{at}: expected `REQ-<n>`, `no-req: <reason>` or `build`, got {s!r}")


def check_reason(reason, where=""):
    r = " ".join((reason or "").split())
    if len(r) < MIN_REASON:
        raise OrchestratorError(f"decision{' (' + where + ')' if where else ''}: a no-req reason must say why the "
                                f"decision needs no Eureka REQ in at least {MIN_REASON} characters")
    return r


def check_req(ref, where=""):
    """-> the canonical REQ id when it exists, else OrchestratorError naming it."""
    try:
        return eureka_store.resolve_req(ref)
    except LookupError:
        raise OrchestratorError(f"decision{' (' + where + ')' if where else ''}: {ref} does not exist "
                                "(`ccbridge req list`)")


def split_checklist(text):
    """A plan checklist -> (the text beacon gets: every `decision:` line under a step dropped, since beacon would
    append it to the step's note; [{"id", "title", "note", "marker"}] by beacon's numbering). Two `decision:` lines
    under one step, or a bad one: OrchestratorError (exit 2)."""
    out, steps, cur, title = [], [], None, None
    for raw in text.splitlines(keepends=True):
        line = raw.rstrip()
        if not line.strip():
            out.append(raw)
            continue
        if title is None and not steps and re.match(r"^#\s+(.+)$", line):
            title = line
            out.append(raw)
            continue
        m = _ITEM.match(line)
        if m:
            cur = {"id": f"P{len(steps) + 1}", "title": m.group(2).strip(), "note": "", "marker": None}
            steps.append(cur)
            out.append(raw)
            continue
        if cur is None or not raw[:1].isspace():
            out.append(raw)
            continue
        m = _INNER.match(line)
        if m and m.group(1).lower() == "decision":
            if cur["marker"]:
                raise OrchestratorError(f"{cur['id']} has two `decision:` lines: give at most one per step")
            cur["marker"] = parse_marker(m.group(2), cur["id"])
            continue
        if not (m and m.group(1).lower() == "verify"):
            txt = m.group(2).strip() if m else line.strip().lstrip("-* ").strip()
            cur["note"] = (cur["note"] + "\n" + txt).strip()
        out.append(raw)
    return "".join(out), steps


# --- the store ---------------------------------------------------------------------------------------------
def read(t):
    """{step: entry} of plan `t` (empty when it has no decisions.json)."""
    if tasks.on():
        from . import store_plans
        doc = {"steps": store_plans.marks(t)}
    else:
        doc = jobs.read_json(t.p("decisions.json"), {})
    steps = doc.get("steps") if isinstance(doc, dict) else None
    if not isinstance(steps, dict):
        return {}
    return {k: v for k, v in steps.items() if isinstance(k, str) and _well_formed(v)}


def _well_formed(v):
    """An entry ccbridge can read without surprises: a known kind, `req` / `reason` / `why` None or a str."""
    return (isinstance(v, dict) and v.get("kind") in KINDS
            and all(v.get(f) is None or isinstance(v.get(f), str) for f in ("req", "reason", "why", "at", "by")))


def write_markers(t, markers, why):
    """Set {step: (kind, req, reason)} in `t`'s decisions.json, under its flock (read-modify-write). -> the entries
    they replaced ({step: entry})."""
    now = jobs.now_iso()
    new = {sid: {"kind": kind, "req": req, "reason": reason, "by": "orchestrator", "at": now, "why": why}
           for sid, (kind, req, reason) in markers.items()}
    if tasks.on():
        from . import store_plans
        return store_plans.mark(t, new)
    with jobs.locked(t.p("decisions.lock")):
        doc = jobs.read_json(t.p("decisions.json"), {})
        doc = doc if isinstance(doc, dict) and isinstance(doc.get("steps"), dict) else {"v": 1, "steps": {}}
        old = {sid: doc["steps"].get(sid) for sid in new}
        doc["steps"].update(new)
        doc["v"] = 1
        jobs.write_json(t.p("decisions.json"), doc)
    return old


def marker_text(e):
    return "-" if not e else (e.get("req") or "-") if e["kind"] == "req" else e["kind"].replace("_", "-")


def checklist_markers(t, steps):
    """`plan new`: the checklist's markers into the store (REQs checked first), logged. -> {step: marker}."""
    marks = {s["id"]: s["marker"] for s in steps if s["marker"]}
    for sid, (kind, req, reason) in marks.items():
        if kind == "req":
            marks[sid] = (kind, check_req(req, sid), reason)
    if marks:
        write_markers(t, marks, "checklist line")
        t.log_decision("plan decide", t.id, "\n".join(f"{sid}: {k if k != 'req' else r}"
                                                      + (f" ({why})" if why else "")
                                                      for sid, (k, r, why) in marks.items()), "checklist lines")
    return marks


def decide(cfg, plan_ref, step, req=None, no_req=None, build=False, why=""):
    """`ccbridge plan decide PLAN P<n> (--req REQ | --no-req REASON | --build) --why WHY`: set or replace one step's
    marker; the step must be one of the plan's ledger problems. Logged in decisions.md. -> the line to print."""
    refuse_inside_worker()
    from .orch_plans import plan_of
    p = plan_of(plan_ref)
    why = " ".join((why or "").split())
    if not why:
        raise OrchestratorError("--why must say why (Ve's answer, the REQ's verdict, the spec section)")
    if sum(x is not None and x is not False for x in (req, no_req, build or None)) != 1:
        raise OrchestratorError("give exactly one of --req, --no-req, --build")
    if not STEP.fullmatch(step or ""):
        raise OrchestratorError(f"{step!r} is not a plan step: expected P<n> (P1, P2, ...)")
    if step not in {q["id"] for q in _problems(cfg, p)}:
        raise OrchestratorError(f"plan {p.id} has no step {step}")
    mark = (("req", check_req(req, step), None) if req is not None else
            ("no_req", None, check_reason(no_req, step)) if no_req is not None else ("build", None, None))
    with tasks.together([p]):
        before = write_markers(p, {step: mark}, why).get(step)
        before = before if _well_formed(before) else None
        text = marker_text({"kind": mark[0], "req": mark[1]})
        p.log_decision("plan decide", f"{p.id} {step}", f"{step}: {text}" + (f" ({mark[2]})" if mark[2] else "")
                       + (f" (was {marker_text(before)})" if before else ""), why)
    return f"plan {p.id}: {step} -> {text}" + (f" (was {marker_text(before)})" if before else "")


def _problems(cfg, p):
    """The plan's ledger rows; a helper failure is OperationFailed (exit 1), a refusal OrchestratorError."""
    try:
        return ledger_state(cfg, p)["problems"]
    except ledgerio.LedgerOpError as e:
        raise OperationFailed(f"could not read plan {p.id}'s ledger: {e}")


# --- warnings ------------------------------------------------------------------------------------------------
def load_reqs(cache=None):
    """{REQ id: req.json}; read once per `cache` dict; nothing read or created without an eureka dir."""
    if cache is not None and "reqs" in cache:
        return cache["reqs"]
    reqs = {}
    if (config.home() / "eureka").is_dir():
        reqs = {r["id"]: r for r in eureka_store.all_reqs(dirs_only=True)}
    if cache is not None:
        cache["reqs"] = reqs
    return reqs


def ended_why(r):
    """The cancel / fail reason of REQ `r` (its last history entry into its state)."""
    h = [e for e in r.get("history") or () if isinstance(e, dict) and e.get("to") == r.get("state")]
    return (h[-1].get("why") or "").strip() if h else ""


def step_warnings(plan_id, sid, title, note, entry, reqs):
    """[(code, line)] of one step: `unmarked` / `req_canceled` / `req_failed`."""
    if not entry:
        words = decision_words(title, note)
        if not words:
            return []
        return [("unmarked", f"decision {plan_id}: {sid} looks like a decision ({', '.join(words)}) and has no "
                             f"marker: file a REQ (ccbridge req new) or ccbridge plan decide {plan_id} {sid} "
                             f"--no-req \"<reason>\" | --build")]
    r = reqs.get(entry.get("req")) if entry["kind"] == "req" else None
    if r and r.get("state") in ENDED:
        st, why = r["state"], ended_why(r)
        return [(f"req_{st}", f"decision {plan_id}: {sid} is marked {entry['req']}, now {st}"
                              + (f" ({why})" if why else "") + f": file a new REQ and ccbridge plan decide "
                              f"{plan_id} {sid} --req REQ-<n>, or --no-req \"<reason>\"")]
    line = orch_reqchain.followup_line(r, reqs) if r else None      # inconclusive with next arms, no follow-up
    return [("req_follow_up", f"decision {plan_id}: {sid} is marked {line}")] if line else []


def _needs_reqs(marks):
    return any(e["kind"] == "req" for e in marks.values())


def plan_warnings(t, problems, cache=None, only_open=True):
    """tick / watch / board: [(signal, line)] of plan `t`'s steps (`problems`: the ledger rows the board already
    read; done / abandoned steps left out when `only_open`). Reads decisions.json and, only when a step names a
    REQ, the REQ store (once per `cache`)."""
    marks = read(t)
    reqs = load_reqs(cache) if _needs_reqs(marks) else {}
    out = []
    for q in problems or ():
        if only_open and q.get("status") in tasks.FINAL:
            continue
        for code, line in step_warnings(t.id, q["id"], q.get("title"), q.get("rationale"), marks.get(q["id"]), reqs):
            out.append((f"decision:{t.id}:{q['id']}:{code}", line))
    return out


def new_step_lines(t, steps):
    """`plan new` / `problem add`: the warning lines of the new steps ([{"id", "title", "note"}])."""
    marks = read(t)
    reqs = load_reqs() if _needs_reqs(marks) else {}
    return [line for s in steps for _c, line in step_warnings(t.id, s["id"], s.get("title"), s.get("note"),
                                                             marks.get(s["id"]), reqs)]


def req_cancel_lines(rid):
    """`req cancel`: a line per open plan step marked with REQ `rid`, now canceled / failed."""
    reqs = load_reqs()
    out = []
    for t in tasks.all_tasks():
        if t.data.get("mode") != "plan" or t.status() in tasks.FINAL:
            continue
        for sid, e in sorted(read(t).items(), key=lambda kv: int(kv[0][1:]) if kv[0][1:].isdigit() else 0):
            if e.get("req") == rid:
                out += [line for _c, line in step_warnings(t.id, sid, "", "", e, reqs)]
    return out


# --- `plan decisions` -----------------------------------------------------------------------------------------
def rows(cfg, plan_ref):
    """`ccbridge plan decisions PLAN`: one row per plan step (done ones too): {"id", "title", "status", "marker",
    "req_state", "verdict", "reason", "warnings": [code]}. Read-only."""
    from .orch_plans import plan_of
    p = plan_of(plan_ref)
    problems = _problems(cfg, p)
    marks = read(p)
    reqs = load_reqs() if _needs_reqs(marks) else {}
    out = []
    for q in problems:
        e = marks.get(q["id"])
        r = reqs.get(e.get("req")) if e and e["kind"] == "req" else None
        warns = step_warnings(p.id, q["id"], q.get("title"), q.get("rationale"), e, reqs)
        if not e:
            warns = [(c, ", ".join(decision_words(q.get("title"), q.get("rationale")))) for c, _l in warns]
        else:
            warns = [(c, ended_why(r)) for c, _l in warns]
        out.append({"id": q["id"], "title": q.get("title") or "", "status": q.get("status"), "marker": marker_text(e),
                    "req_state": (r.get("state") if r else ("not found" if e and e["kind"] == "req" else "")),
                    "verdict": (r.get("verdict") or "") if r else "", "reason": (e or {}).get("reason") or "",
                    "warnings": [c + (f" ({d})" if d else "") for c, d in warns]})
    return p, out


def _cut(s, n=60):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n - 3] + "..."


def table(cfg, plan_ref, md=False):
    """The rows as text (`--md`: a Markdown table for the orchestrator's final report)."""
    p, rs = rows(cfg, plan_ref)
    head = ("step", "title", "status", "marker", "REQ state", "verdict", "reason", "warnings")
    from . import names
    body = [(names.step_label(r["id"]), _cut(r["title"]), r["status"] or "", r["marker"], r["req_state"], r["verdict"],
             _cut(r["reason"], 80), "; ".join(r["warnings"])) for r in rs]
    if md:
        esc = lambda c: str(c).replace("|", "\\|") or " "      # noqa: E731
        return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
                         + ["| " + " | ".join(esc(c) for c in row) + " |" for row in body])
    n = sum(1 for r in rs if r["warnings"])
    w = [max(len(str(x[i])) for x in [head] + body) for i in range(len(head))]
    lines = [f"plan {p.id} · {len(rs)} step(s) · {n} with warnings"]
    lines += ["  " + "  ".join(str(c).ljust(w[i]) for i, c in enumerate(row)).rstrip() for row in [head] + body]
    return "\n".join(lines)
