# -*- coding: utf-8 -*-
"""The ledger review: open questions, problems the workers proposed (accept / reject), and the
orchestrator's own problems and verify commands (a verify must fail on the current code)."""
import json
import os
import re
import shlex

from . import config, contract, handoff_wrap, ledgerio, merge_marks, plan_own, store_freeze, stream
from .orch_base import OperationFailed, OrchestratorError, beacon_paths, ledger_op, ledger_state, refuse_inside_worker


def questions_text(cfg, t):
    s = ledger_state(cfg, t)
    out = [f"task {t.id} · {t.data.get('title')}"]
    if not s["questions"] and not s["pending"]:
        out.append("  no open questions, nothing to verify")
    if s.get("proposed"):
        out.append(f"  {len(s['proposed'])} proposed problem(s) to review: `ccbridge problems {t.id}`")
    for q in s["questions"]:
        opts = json.loads(q.get("options") or "[]") if isinstance(q.get("options"), str) else (q.get("options") or [])
        out.append(f"  #{q['id']} [{q['kind']}] on {q.get('node_id') or '-'}: {q['question']}"
                   + (f"  options: {opts}" if opts else ""))
    for p in s["pending"]:
        out.append(f"  {p['id']} pending verification: {p['title']}\n    candidate: {p.get('candidate')}"
                   + (f"\n    verify: {shown_verify(t, p)}" if p.get("verify_cmd") else ""))
    return "\n".join(out)


def shown_verify(t, p):
    """Ledger problem `p`'s verify as ccbridge shows it: a handoff task's original, not the coach's wrapper."""
    orig, cmd = (t.data.get("handoff_verify") or {}).get(p["id"]), p.get("verify_cmd") or ""
    return f"{orig}  (A/B feature handoff: run through the coach)" if orig and handoff_wrap.is_wrapped(cmd) else cmd


def problems_text(cfg, t):
    """The problems the worker proposed, waiting for `ccbridge accept|reject`."""
    s = ledger_state(cfg, t)
    prop = s.get("proposed") or [p for p in s["problems"] if p["status"] == "proposed"]
    out = [f"task {t.id} · {t.data.get('title')}"]
    if not prop:
        out.append("  no proposed problems")
    for p in prop:
        out.append(f"  {p['id']} proposed by {p.get('source') or 'the worker'}: {p['title']}\n"
                   f"    rationale: {stream.one_line(p.get('rationale') or '(none given)', 1200)}")
    if prop:
        out.append(f"  decide: `ccbridge accept {t.id} P<n> --why ...` (it becomes part of the run) or "
                   f"`ccbridge reject {t.id} P<n> --why ...` (at least {MIN_REASON} characters)")
    return "\n".join(out)


def review_problem(cfg, t, problem, accept, why):
    """Accept or reject a problem the worker proposed, through beacon's accept_problem as `orchestrator`;
    logged in decisions.md. -> beacon's result."""
    refuse_inside_worker()
    why = (why or "").strip()
    if not why:
        raise OrchestratorError("--why must say why (spec section, Ve's answer, evidence)")
    if not accept and len(why) < MIN_REASON:
        raise OrchestratorError(f"a rejection needs a reason of at least {MIN_REASON} characters (beacon's MIN_REASON); "
                                f"--why {why!r} is too short: say why the problem is out of scope or not a problem")
    p = next((p for p in _state(cfg, t)["problems"] if p["id"] == problem), None)
    if p is None:
        raise OrchestratorError(f"task {t.id} has no problem {problem}")
    if p["status"] != "proposed":
        raise OrchestratorError(f"{problem} is not a proposed problem (it is {p['status']})")
    with store_freeze.write():      # the ledger and why: one write, an import waits for both
        r = ledger_op(cfg, t, "accept_problem", problem=problem, accept=accept, note=why)
        t.log_decision("accept problem" if accept else "reject problem", problem, f"{p['title']}\nRationale: {stream.one_line(p.get('rationale') or '', 1200)}", why)
    return r


# beacon's MIN_REASON: a rejected proposal needs a reason at least this long (checked before calling beacon).
MIN_REASON = 8


# --- problems of the orchestrator's own (a review round's findings) ---------------------------------------
MIN_TITLE = 8       # beacon's propose_problem: a title of at least 8 characters


BEACON_API_URL = "https://api.anthropic.com/v1/messages"   # beacon's MCP server default (beacon/project.py)


def check_env(cfg, t):
    """The environment beacon's verify command gets (beacon's run_verify: its own process's environment plus
    BEACON_CANDIDATE, which run_check adds, empty).
    - a task: beacon's MCP server runs it (the worker's propose_done). That server inherits Claude Code's
      environment = the runner's `child_env()` (ccbridge's checkout off PYTHONPATH, no API key) + what `beacon
      watch` adds for its session (BEACON_RUN, BEACON_WATCHDOG=1), then the `env` block beacon's setup-project
      writes into the MCP config (beacon/project.py merge_mcp: PYTHONPATH = beacon_home, BEACON_RUN,
      BEACON_API_KEY / BEACON_API_KEY_FILE expanded from that environment (so empty), BEACON_API_URL with its
      default). Not reproduced: whatever Claude Code itself adds to an MCP server's environment.
    - a plan: `ccbridge plan propose` runs it inside ledgerio's helper: ours with PYTHONPATH = beacon_home
      (`ledgerio.helper_env`, the helper's own environment)."""
    bhome, _bpy = beacon_paths(cfg)
    if t.data.get("mode") == "plan":
        return ledgerio.helper_env(bhome)
    from . import accounts, runner
    env = accounts.env_for(accounts.of(t.data.get("repo")), runner.child_env())
    run = t.data.get("beacon_run") or ""
    env.update(BEACON_RUN=run, BEACON_WATCHDOG="1")                      # beacon watch, for its session
    env.update(PYTHONPATH=os.path.abspath(bhome), BEACON_RUN=run,           # the MCP config's env block
               BEACON_API_KEY=env.get("BEACON_API_KEY") or "",
               BEACON_API_KEY_FILE=env.get("BEACON_API_KEY_FILE") or "",
               BEACON_API_URL=env.get("BEACON_API_URL") or BEACON_API_URL)
    return env


def _check_where(cfg, t):
    """-> (working directory the verify runs in, the run's verify_timeout), asked from the run itself: beacon
    runs a problem's verify in its ledger's `workdir` (Ledger.workdir(), set at beacon init; for an adopted plan
    it need not be the directory ccbridge recorded)."""
    run = t.data.get("beacon_run")
    if not run or not os.path.exists(os.path.join(run, "ledger.db")):
        raise OrchestratorError(f"task {t.id} has no beacon run yet")
    bhome, bpy = beacon_paths(cfg)
    try:
        wd, vt = ledgerio.check_context(bpy, bhome, run)
    except ledgerio.LedgerOpError as e:
        raise OrchestratorError(f"task {t.id}: could not ask the run where beacon runs a verify ({e}); nothing was changed")
    if not os.path.isdir(wd):
        raise OrchestratorError(f"the run's working directory {wd} does not exist: the verify command cannot be "
                                "checked on the current code; nothing was changed")
    return wd, vt


def check_verify_fails(cfg, t, cmd, allow_passing=False):
    """Run CMD once on the current code, as beacon will (sh -c, from the run's working directory, the run's
    verify_timeout, its own process group killed on timeout). A verify that already passes cannot tell done
    from not done: refused unless allow_passing. A timeout counts as not passing (reported).
    -> (report lines, check result)."""
    cmd = (cmd or "").strip()
    if not cmd:
        raise OrchestratorError("the verify command is empty")
    wd, vt = _check_where(cfg, t)
    try:
        r = ledgerio.run_check(cmd, wd, vt, env=check_env(cfg, t), run=t.data.get("beacon_run"))
    except OSError as e:
        raise OrchestratorError(f"could not run the verify command in {wd}: {e}; nothing was changed")
    tail = "".join(f"\n    | {ln}" for ln in r["tail"].splitlines())
    if r["timed_out"]:
        return [f"verify checked in {wd}: did not finish within {vt:g} s (the run's verify_timeout); its process "
                f"group was killed. Counted as not passing, but beacon will time it out the same way: make it "
                f"faster or raise the limit (`ccbridge config {t.id} verify_timeout=<seconds>`)."
                + (f" Its output so far:{tail}" if tail else " It wrote no output.")], r
    if r["exit"] == 0:
        if not allow_passing:
            raise OrchestratorError(f"refused: this verify already passes on the current code (exit 0 in {wd}, "
                                    f"{r['seconds']:.1f} s): it cannot tell done from not done; pass "
                                    f"--allow-passing if that is intended. Nothing was changed.{tail}")
        return [f"verify checked in {wd}: exit 0, it already passes on the current code (--allow-passing){tail}"], r
    return [f"verify checked in {wd}: exit {r['exit']} in {r['seconds']:.1f} s: it fails on the current code, "
            f"as it should{tail}"], r


def _norm(title):
    """beacon's _norm_title (ledger.py): lowercase, every non-alphanumeric character dropped."""
    return re.sub(r"[^0-9a-z]+", "", (title or "").lower())


def _finish_hint(t, pid, status, verify, allow_passing):
    """The commands that finish a partly added problem: accept it if still proposed, set its verify if missing."""
    steps = []
    if status == "proposed":
        steps.append(f"ccbridge accept {t.id} {pid} --why '...'")
    if verify:
        steps.append(f"ccbridge problem set-verify {t.id} {pid} {shlex.quote(verify)}" + (" --allow-passing" if allow_passing else "") + " --why '...'")
    return " && ".join(steps)


def _state(cfg, t):
    try:
        return ledger_state(cfg, t)
    except ledgerio.LedgerOpError as e:
        raise OrchestratorError(f"task {t.id}: ledger not readable ({e})")


def add_problem(cfg, t, title, rationale, verify=None, allow_passing=False, why=""):
    """`ccbridge problem add`: a problem of the orchestrator's own (e.g. a review round's finding), with a verify
    command that fails on the current code. One helper call: beacon's propose_problem as orchestrator, its
    accept_problem when the run holds it `proposed` (problem_approval=human: the orchestrator is the approver),
    then set_verify_cmd. Logged in decisions.md. -> (beacon's result, report lines)."""
    refuse_inside_worker()
    why, title, rationale = (why or "").strip(), (title or "").strip(), (rationale or "").strip()
    if not why:
        raise OrchestratorError("--why must say why (the review finding, spec section, Ve's answer)")
    if len(title) < MIN_TITLE:
        raise OrchestratorError(f"the title must say what the problem is (at least {MIN_TITLE} characters)")
    if len(rationale) < MIN_REASON:
        raise OrchestratorError(f"--rationale must say why it is a problem of its own and how it was found (at least {MIN_REASON} characters)")
    if verify is not None and not verify.strip():
        raise OrchestratorError("the verify command is empty")
    _check_where(cfg, t)
    before = _state(cfg, t)["problems"]
    dup = next((p for p in before if _norm(p["title"]) == _norm(title)), None)
    if dup:
        raise OrchestratorError(f"refused: {dup['id']} is already that problem ({dup['status']}); nothing was added"
                                + (f" (`ccbridge problem set-verify {t.id} {dup['id']} ...` replaces its verify)"
                                   if dup["status"] not in ("done", "abandoned") else ""))
    lines = []
    if verify is not None:
        verify = verify.strip()
        lines, _ = check_verify_fails(cfg, t, verify, allow_passing)        # minutes: not under the lock of the freeze
    return _add_now(cfg, t, title, rationale, verify=verify, allow_passing=allow_passing, why=why, before=before, lines=lines)


@store_freeze.whole
@merge_marks.adding
def _add_now(cfg, t, title, rationale, verify, allow_passing, why, before, lines):
    """The writes of `add_problem`: the ledger, the task's marks and decisions.md."""
    try:
        r = ledger_op(cfg, t, "add_problem", title=title, rationale=rationale, verify=verify or "",
                      note=f"added by the orchestrator: {why}")
    except OrchestratorError as e:
        if not str(e).startswith("ledger op '"):        # beacon refused propose_problem: nothing exists
            raise OrchestratorError("\n".join(lines + [f"problem add refused by beacon: {str(e).partition('refused: ')[2] or e}; nothing was added"]))
        # a helper crash or timeout: the write may or may not have been made. Say what exists now.
        try:
            s = ledger_state(cfg, t)
        except (ledgerio.LedgerOpError, OrchestratorError) as e2:
            raise OperationFailed(f"{e}\nThe ledger could not be read afterwards ({e2}): look at it (`ccbridge board`, the run board) before retrying.")
        old = {p["id"] for p in before}
        p = next((p for p in s["problems"] if p["id"] not in old and _norm(p["title"]) == _norm(title)), None)
        if p is None:
            raise OperationFailed(f"{e}\nNothing was added (no new problem titled {title!r} in the ledger).")
        have = p.get("verify_cmd") or None
        hint = _finish_hint(t, p["id"], p["status"], verify if verify and have != verify else None, allow_passing)
        t.log_decision("problem add (partial)", p["id"], f"{title}\nRationale: {rationale}\nExists now: {p['status']}, verify {have or '(none)'}\nError: {e}", why)
        raise OperationFailed(f"{e}\nNow: {p['id']} exists ({p['status']}, verify {have or '(none)'})." + (f" To finish it: {hint}" if hint else ""))
    pid, status, verify_now = r["id"], r["status"], r.get("verify_cmd")
    t.log_decision("problem add", pid, f"{title}\nRationale: {rationale}\nVerify: {verify_now or '(none)'}"
                   + (f"\n{lines[0].splitlines()[0]}" if lines else "")
                   + (f"\nFAILED at {r['failed_step']}: {r['error']}" if r.get("failed_step") else ""), why)
    if r.get("failed_step"):
        hint = _finish_hint(t, pid, status, verify if verify and not verify_now else None, allow_passing)
        raise OperationFailed("\n".join(lines + [     # P exists: an attempted step failed (exit 1)
            f"{pid} was added but {r['failed_step']} failed: {r['error']}",
            f"Now: {pid} exists ({status}, verify {verify_now or '(none)'})." + (f" To finish it: {hint}" if hint else "")]))
    accepted = " (accepted at once: the run has problem_approval=human)" if r.get("proposed") else ""
    more = maybe_wrap(cfg, t, pid, verify_now)[1] if verify_now else []     # check_verify_fails ran the original
    return r, lines + [f"added {pid} [{status}]{accepted}: {title}", f"  verify: {verify_now or '(none)'}"] + more


def set_verify(cfg, t, problem, cmd, allow_passing=False, why=""):
    """`ccbridge problem set-verify`: replace a problem's verify command (beacon's set_verify_cmd as orchestrator)
    with one that fails on the current code; logged in decisions.md. -> report lines."""
    refuse_inside_worker()
    why, cmd = (why or "").strip(), (cmd or "").strip()
    if not why:
        raise OrchestratorError("--why must say why (the review finding, spec section, Ve's answer)")
    if not cmd:
        raise OrchestratorError("the verify command is empty")
    _check_where(cfg, t)
    p = next((p for p in _state(cfg, t)["problems"] if p["id"] == problem), None)
    if p is None:     # checked before the verify runs: no need to wait for a long verify to learn this
        raise OrchestratorError(f"set-verify refused: task {t.id} has no problem {problem}; nothing was changed")
    if p["status"] in ("done", "abandoned"):    # beacon refuses these: say so before the verify runs
        raise OrchestratorError(f"set-verify refused: {problem} is {p['status']}; reopen it first (`ccbridge "
                                f"reopen {t.id} {problem} --note '...' --why '...'`) or add the finding as a new problem (`ccbridge "
                                f"problem add {t.id} TITLE --rationale ... --verify CMD --why ...`); nothing was changed, the verify was not run")
    lines, _ = check_verify_fails(cfg, t, cmd, allow_passing)       # the original, never the handoff wrapper; not under the freeze's lock
    return plan_own.checked(t, problem, _set_now(cfg, t, problem, cmd, allow_passing=allow_passing, why=why, p=p, lines=lines))


@store_freeze.whole
@merge_marks.setting
def _set_now(cfg, t, problem, cmd, allow_passing, why, p, lines):
    """The writes of `set_verify`: the ledger, task.json and decisions.md."""
    co, off = _handoff(cfg, t)
    try:
        _margin(cfg, t) if co else None
        ledger_op(cfg, t, "set_verify", problem=problem, verify=wrap_verify(co, t, problem, cmd) if co else cmd)
    except OrchestratorError as e:
        kind = OperationFailed if isinstance(e, OperationFailed) else OrchestratorError   # helper crash: exit 1
        raise kind("\n".join(lines + [f"{e}; {problem}'s verify is unchanged ({shown_verify(t, p) or '(none)'})"
                                      if not str(e).startswith("ledger op '") else str(e)]))
    old = (t.data.get("handoff_verify") or {}).get(problem) or p.get("verify_cmd")
    t.update(lambda d: d.setdefault("handoff_verify", {}).update({problem: cmd}) if co else
             (d.get("handoff_verify") or {}).pop(problem, None))
    t.log_decision("set verify", problem, f"{p['title']}\nOld verify: {old or '(none)'}\nNew verify: {cmd}\n"
                   f"{lines[0].splitlines()[0]}" + ("\n" + WRAP_LINE.strip() if co else ""), why)
    more = [WRAP_LINE] if co else _not_applied(t, "handoff", off) if off else []
    return lines + [f"{problem} verify set (was {old or '(none)'})", f"  verify: {cmd}"] + more

# --- A/B features `logfilter` / `handoff` (docs/ab-experiment.md "Features") ---------------------------------------
MAST_WHY = ("a --mast worker's Bash sandbox lets commands write only in its working tree, and the coach's logs and "
            "records live under coach_home outside it")


def _not_applied(t, name, why):
    t.note(f"A/B feature {name} not applied: {why}")
    t.log_decision("feature not applied", name, why, "")
    return [f"A/B feature {name} not applied: {why}"]


def _handoff(cfg, t):
    """-> (coach, why): coach (`config.coach`) when task `t`'s arm has `handoff` and it applies, else None with why
    it does not ("" when the task has no such feature)."""
    d = t.data
    if "handoff" not in (d.get("features") or []):
        return None, ""
    if d.get("mast") or not d.get("base_commit"):
        return None, MAST_WHY if d.get("mast") else "the task has no base commit (not a git checkout)"
    co = config.coach(cfg)
    why = co["problem"] or config.coach_lacks(co, "handoff")      # an older coach: no `handoff` command
    return (None, why) if why else (co, "")


def _hdir(co, t):
    return os.path.join(co["home"], "handoff", t.id)


def wrap_verify(co, t, pid, cmd):
    """A handoff task's verify (`handoff_wrap.wrap`: never changes its outcome; its script in the task dossier)."""
    return handoff_wrap.wrap(co, _hdir(co, t), t, pid, cmd)


def _wrap_set(cfg, t, co, pid, cmd):
    """Set problem `pid`'s verify to the wrapped `cmd` and remember the original in task.json `handoff_verify`."""
    _margin(cfg, t)
    ledger_op(cfg, t, "set_verify", problem=pid, verify=wrap_verify(co, t, pid, cmd))
    t.update(lambda d: d.setdefault("handoff_verify", {}).update({pid: cmd}))


def _margin(cfg, t):
    """Once per task, before its first wrapped verify: the run's verify_timeout + `handoff_verify_margin` (the coach's
    snapshot of the worktree runs inside it; propose's ledger-op timeout follows the run's verify_timeout)."""
    m = float(cfg.get("handoff_verify_margin", 60))
    if t.data.get("handoff_margin") or m <= 0:
        return
    vt = ((ledger_op(cfg, t, "config") or {}).get("config") or {}).get("verify_timeout")
    vt = float(vt) if isinstance(vt, (int, float)) or str(vt or "").replace(".", "", 1).isdigit() else 100.0
    ledger_op(cfg, t, "set_config", pairs=[("verify_timeout", f"{vt + m:g}")])
    t.update(handoff_margin={"base": vt, "margin": m})
    t.log_decision("config", t.id, f"verify_timeout={vt + m:g} (was {vt:g})",
                   f"A/B feature handoff: +{m:g} s for the coach's snapshot of the worktree (config handoff_verify_margin)")


WRAP_LINE = "  run through the coach's `handoff verify` (A/B feature handoff; the line above is the original)"


def maybe_wrap(cfg, t, pid, cmd):
    """`problem add --verify` / `set-verify`: for a handoff task, set the wrapped verify -> (done, lines)."""
    co, why = _handoff(cfg, t)
    if co is None:
        return False, (_not_applied(t, "handoff", why) if why else [])
    try:
        _wrap_set(cfg, t, co, pid, cmd)
    except OrchestratorError as e:
        return False, _not_applied(t, "handoff", f"{pid}'s verify stays unwrapped: {e}")
    t.log_decision("handoff verify", pid, f"Run through the coach's `handoff verify`; the original: {cmd}", "A/B feature handoff")
    return True, [WRAP_LINE]


def features_start(cfg, t, job, first):
    """At a task job's start (`orch_tasks.start_task`, after beacon init): `logfilter` puts the coach's PreToolUse
    hook into the worker's settings file, `handoff` wraps the checklist's verify commands (each start until task.json
    `handoff_wrapped`). What did not apply is said in progress.md and decisions.md (`task show`). -> report lines."""
    feats = [f for f in ("logfilter", "handoff") if f in (t.data.get("features") or [])]
    if not feats:
        return []
    if t.data.get("mast"):
        return _not_applied(t, ", ".join(feats), MAST_WHY) if first else []
    out = []
    if "logfilter" in feats:
        out += _logfilter(cfg, t, job)
    if "handoff" in feats and not t.data.get("handoff_wrapped"):
        out += _handoff_checklist(cfg, t)
    return out


def _logfilter(cfg, t, job):
    from . import runner, worker_sandbox
    co = config.coach(cfg)
    if co["problem"]:
        return _not_applied(t, "logfilter", co["problem"])
    path, logs = str(job.p("worker_settings.json")), os.path.join(co["home"], "logs", t.id)
    line, why = worker_sandbox.logfilter_file(co, path, logs, runner.mcp_opt_in(job.meta))
    if line is None:
        return _not_applied(t, "logfilter", why)
    job.update(settings_file=path, settings_hook=line)     # the runner rewrites the file from these at its start
    t.note(f"A/B feature logfilter: job {job.id} has the coach's PreToolUse Bash hook ({path}); full logs in {logs}")
    return [f"A/B feature logfilter: Bash hook in {path}; full logs in {logs}"]


@store_freeze.whole
def _handoff_checklist(cfg, t):
    """Wrap the open problems' verify commands not yet wrapped (`handoff_verify`; `_margin` first);
    `handoff_wrapped` once nothing is left to retry."""
    co, why = _handoff(cfg, t)
    if co is None:
        if not t.data.get("base_commit"):
            t.update(handoff_wrapped=True)            # for good; a coach that is not usable now is retried
        return _not_applied(t, "handoff", why)
    try:
        hv = t.data.get("handoff_verify") or {}
        probs = [p for p in ledger_state(cfg, t)["problems"] if p.get("verify_cmd") and p["id"] not in hv
                 and p.get("status") not in ("done", "abandoned")]
    except (ledgerio.LedgerOpError, OrchestratorError) as e:
        return _not_applied(t, "handoff", f"the ledger could not be read (retried at the next start): {e}")
    done, failed = [], []
    for p in probs:
        try:
            _wrap_set(cfg, t, co, p["id"], p["verify_cmd"])
            done.append(f"{p['id']}: {p['verify_cmd']}")
        except OrchestratorError as e:
            failed.append(f"{p['id']}: {e}")
    if done:
        t.log_decision("handoff verify", ", ".join(x.partition(":")[0] for x in done),
                       f"Verify commands run through the coach's `handoff verify` (records in {_hdir(co, t)}); the originals:\n" + "\n".join(done), "A/B feature handoff")
    if not failed:
        t.update(handoff_wrapped=True)
    return ([f"A/B feature handoff: {len(done)} verify command(s) run through `handoff verify`"] if done else []) \
        + (_not_applied(t, "handoff", "these verify commands stay unwrapped: " + "; ".join(failed)) if failed else [])


def reject_note(cfg, t, problem, reason, args):
    """`ccbridge verify T P --reject R [--failing-test T]... [--expected E] [--actual A] [--repro CMD]` -> (note,
    report lines): for a handoff task the coach's `handoff reject` text, else (or when it fails) the reason with those
    values on lines of their own."""
    refuse_inside_worker()                   # before the coach writes a record, not only at the ledger write
    fts = getattr(args, "failing_test", None)
    fts = [fts] if isinstance(fts, str) else [x for x in fts or () if x]
    vals = [(n, getattr(args, n)) for n in ("expected", "actual", "repro") if getattr(args, n, None)]
    plain = "\n".join([reason] + [f"failing test: {x}" for x in fts]
                      + [f"{'reproduce' if n == 'repro' else n}: {v}" for n, v in vals])
    co, why = _handoff(cfg, t)
    if co is None:
        return plain, (_not_applied(t, "handoff", why) if why else [])
    wd = t.data.get("workdir")
    kv = [("dir", _hdir(co, t)), ("base", t.data["base_commit"]), ("problem", problem), ("reason", reason)] + \
        [("failing-test", x) for x in fts] + vals + [("workdir", wd)]      # --name=value: a value may begin with -
    r = config.coach_run(co, ["handoff", "reject"] + [f"--{n}={v}" for n, v in kv], cwd=wd)
    text = (r.stdout or "").strip() if r is not None and r.returncode == 0 else ""
    return (text, []) if text else (plain, _not_applied(t, "handoff", config.coach_failed("handoff reject", r)
                                                         + "; the note is the plain reason"))


def handoff_status(cfg, t):
    """`task continue` of a handoff task: the coach's `handoff status`, problems not settled, capped ("" if none)."""
    co, _ = _handoff(cfg, t)
    if co is None or not os.path.isdir(_hdir(co, t)):
        return ""
    wd = t.data.get("workdir")
    r = config.coach_run(co, ["handoff", "status", f"--dir={_hdir(co, t)}", f"--workdir={wd}"], cwd=wd)
    try:
        keep = {p["id"] for p in ledger_state(cfg, t)["problems"] if p.get("status") not in ("done", "abandoned")}
    except Exception:  # noqa: BLE001 - the ledger unreadable: every block, as the coach printed it
        keep = None
    return contract.handoff_section(r.stdout if r is not None and r.returncode == 0 else "", keep, _hdir(co, t))
