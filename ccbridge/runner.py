# -*- coding: utf-8 -*-
"""The detached runner: `python -m ccbridge _runner <job-dir>`.

Started by the CLI in a new session (so it outlives the CLI, Desktop Commander and the Claude app),
it starts the child (claude -p / beacon watch) in its own process group, copies the output to the
job directory as it arrives, and writes result.json and the final status when the child exits.
"""
import contextlib
import json
import os
import signal
import subprocess
import sys
import time

from . import (accounts, apiday, billing, box, card_slot, config, desk, find, jobkill, jobhand, jobs, jobsays, jobtokens, jobunit, jobversion, leanstart, localmodel,
               proctree, rustpath, store_freeze, stream, tasks, testenv_broker, traceon, worker_sandbox)
from .contract import CONTRACT, job_contract
from .ledgerio import PANE_VARS
from .termlaunch import API_KEYS, SESSION_MARKERS, no_screen


# beacon watch endings that mean the supervisor or the setup is broken, not that the work ran out
BEACON_FAILURES = ("integrity", "gate_integrity", "hooks_disabled", "no_gate", "too_many_failures")


# --- the worker's browser (Claude in Chrome) -----------------------------------------------------
# A worker with Chrome acts in Ve's real, signed-in browser: never for lab / Mast work, where text from a hostile
# sample could steer it. Decided once per job at its start (`chrome_fields`, kept in meta.json), argv follows meta.
LAB_HOLDS = frozenset(("windows-desktop", "utm", "kali", "ubuntu-desktop"))     # the lab VMs' resource names (`--hold`)


def _lab_reason(src):
    """Why `src` (task.json data or job fields) is lab work, else ""."""
    if src.get("mast"):
        return "a --mast task reads hostile samples"
    if src.get("allow_labhand") or src.get("had_labhand"):      # now, or before it gave the lab back
        return "--allow-labhand: lab work on hostile samples"
    if LAB_HOLDS & set(src.get("holds") or []):
        return "it holds a lab VM"
    return "it continues lab work" if src.get("chrome_lab") else ""


def chrome_fields(cfg, src):
    """The meta fields of a new job: `chrome` (it gets --chrome), `chrome_off` (why not, else ""), `chrome_lab`
    (off for lab work; sticky: a later job of the same beacon run reads what that one wrote into the ledger)."""
    lab, run, want = _lab_reason(src), src.get("beacon_run"), src.get("want_chrome")
    if not lab and run and any(_lab_reason(j.meta) for j in jobs.where("beacon_run", run)):
        lab = "an earlier job of this run did lab work"
    if lab:
        why = lab
    elif want is False:
        why = "task new --no-chrome"
    elif want is True or cfg.get("worker_chrome") is True:
        why = ""
    else:
        why = "not asked for (task new --chrome, or config worker_chrome)"
    return {"chrome": not why, "chrome_off": why, "chrome_lab": bool(lab)}


def chrome_flag(meta):
    """Always said, either way: without a flag Ve's own "Enabled by default" setting could turn Chrome on. A meta
    without the decision gets --no-chrome."""
    return "--chrome" if meta.get("chrome") is True else "--no-chrome"


def claude_command(meta, cfg, prompt):
    cmd = [meta["claude"], "-p", prompt, "--output-format", "stream-json", "--verbose",
           "--permission-prompts", "none"]
    if meta.get("permission_mode"):
        cmd += ["--permission-mode", meta["permission_mode"]]
    if meta.get("resume"):
        cmd += ["--resume", meta["session_id"]] + (["--fork-session"] if meta.get("fork") else [])
    else:
        cmd += ["--session-id", meta["session_id"]]
    if meta.get("model"):
        cmd += ["--model", meta["model"]]
    if meta.get("max_budget_usd"):
        cmd += ["--max-budget-usd", str(meta["max_budget_usd"])]
    for d in meta.get("add_dirs") or []:
        cmd += ["--add-dir", d]
    if meta.get("max_turns"):                   # the token audit's worker (`tokaudit_worker.start`)
        cmd += ["--max-turns", str(int(meta["max_turns"]))]
    if meta.get("strict_mcp"):
        cmd.append("--strict-mcp-config")       # no --mcp-config with it: no MCP server at all
    cmd += mcp_args(meta, cfg)
    if meta.get("setting_sources") is not None:  # "" = no user / project / local settings can widen the job
        cmd += ["--setting-sources", str(meta["setting_sources"])]
    if meta.get("allowed_tools"):
        cmd += ["--allowedTools", ",".join(meta["allowed_tools"])]
    cmd += leanstart.tool_args(meta, cfg)        # its own `disallowed_tools` and what its role never uses
    cmd.append(chrome_flag(meta))
    cmd += ["--settings", worker_sandbox.worker_settings(mcp_opt_in(meta), repo=meta.get("repo") or meta.get("cwd"),
                                                         api_helper=meta.get("api_key_helper"), meta=meta)]   # deny-only (+ helper, lean)
    if meta.get("contract", True):
        cmd += ["--append-system-prompt", job_contract()]
    return cmd


# `beacon watch` is started through this bootstrap, which puts beacon_home on sys.path inside the process,
# instead of `-m beacon` with PYTHONPATH=beacon_home: PYTHONPATH is inherited by claude and by every MCP
# server claude starts, so a user-scope `python3 -m labhand.mcp_server` imported the stale labhand copy
# that sits beside beacon in beacon_home (no .env there -> no hosts). beacon's own hooks and MCP server
# set PYTHONPATH in their commands; nothing it starts needs ours.
BEACON_BOOT = ("import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
               "runpy.run_module('beacon', run_name='__main__', alter_sys=True)")


# No --allowedTools / --dangerously-skip-permissions for the Agent or Workflow tool: both run headless in auto mode (2.1.325) under
# beacon's hooks and deny rules; an allow rule would only skip the auto-mode classifier. Another permission mode: contract, inline.
def beacon_command(meta, append_prompt=None, cfg=None):
    cmd = [meta["beacon_python"], "-c", BEACON_BOOT, meta["beacon_home"], "watch", "--run", meta["beacon_run"],
           "--cwd", meta["cwd"], "--no-prompts"]
    if meta.get("permission_mode"):
        cmd += ["--permission-mode", meta["permission_mode"]]
    if meta.get("model"):
        cmd += ["--model", meta["model"]]
    turns = ["--max-turns", str(int(meta["max_turns"]))] if meta.get("max_turns") else []    # localmodel.prepare
    # beacon passes everything after --extra to claude verbatim; it must come last. --settings: deny-only rules for
    # the Terminal secrets dir and desktop / file MCP tools (`worker_sandbox.worker_settings`); it passes none.
    # A task with the A/B feature `logfilter` has them in a file with its hook (`meta.settings_file`, orch_problems).
    cmd += ["--extra", "--settings", meta.get("settings_file") or
            worker_sandbox.worker_settings(mcp_opt_in(meta), repo=meta.get("repo") or meta.get("cwd"),
                                           api_helper=meta.get("api_key_helper"), meta=meta),
            *leanstart.tool_args(meta, cfg), chrome_flag(meta), *turns]
    cmd += watch_mcp(meta, cfg)[0]
    if append_prompt:
        cmd += ["--append-system-prompt", append_prompt]
    return cmd


mcp_opt_in = worker_sandbox.mcp_opt_in   # orch_problems calls it here


def mcp_args(meta, cfg=None):
    """The MCP part of a worker's argv (`worker_sandbox.mcp_args`, G-9 T4)."""
    return worker_sandbox.mcp_args(meta, config.load() if cfg is None else cfg)


def mcp_env(meta, cfg=None):
    """On top of child_env for a trimmed job (`worker_sandbox.mcp_env`)."""
    return worker_sandbox.mcp_env(meta, config.load() if cfg is None else cfg)


def watch_mcp(meta, cfg=None):
    """-> (argv part, env part, runner-log line or None) for `beacon watch`: never strict unless the MCP config
    holds `beacon` (else the worker has no ledger tools); then the untrimmed command (pre-T4 MCP argv and env)."""
    cfg = config.load() if cfg is None else cfg
    args = mcp_args(meta, cfg)
    if worker_sandbox.strips_beacon(args):
        return [], {}, desk.lost(meta, "its MCP list has no `beacon`") or "mcp: trimmed MCP config lacks beacon: started untrimmed (no --strict-mcp-config)"
    return args, mcp_env(meta, cfg), None


def append_prompt_of(job):
    try:
        return job.p("append_prompt.txt").read_text(encoding="utf-8")
    except OSError:
        return None


# Never inherited into a run (`termlaunch.API_KEYS`): Claude Code bills the API when ANTHROPIC_API_KEY is set, beacon's roles use
# BEACON_API_KEY. A billing-api job gets `apiKeyHelper` in its --settings instead (`billing.helper_meta`), run by Claude Code itself.
def child_env():
    """The environment for Claude Code / beacon: ours, minus any API key (the subscription login is
    used, no model calls are billed), minus the markers of a Claude Code session we run in (an orchestrator pane:
    `beacon watch` refuses to start with CLAUDECODE set, and a worker must not get the pane's messaging socket) and
    minus ccbridge's own checkout on PYTHONPATH (put there by bin/ccbridge and spawn_runner)."""
    env = rustpath.add(no_screen(traceon.clean(os.environ)))     # telemetry: only what traceon.start sets
    for key in API_KEYS + SESSION_MARKERS + PANE_VARS:      # nothing of a pane's reaches a worker
        env.pop(key, None)
    root = os.path.realpath(str(config.repo_root()))
    keep = [e for e in env.get("PYTHONPATH", "").split(os.pathsep) if e and os.path.realpath(e) != root]
    if keep:
        env["PYTHONPATH"] = os.pathsep.join(keep)
    else:
        env.pop("PYTHONPATH", None)
    return env


def beacon_env(meta):
    """For the short `-m beacon` steps (init, setup-project, graph, status, teardown): they start no claude."""
    env = child_env()
    env["PYTHONPATH"] = meta["beacon_home"] + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def display_command(cmd, prompt=None, append_prompt=None):
    """The command with the long prompt and contract replaced by placeholders (for meta.json)."""
    out = []
    for c in cmd:
        if prompt is not None and c == prompt:
            out.append("<brief.md>")
        elif c in (CONTRACT, job_contract()):
            out.append("<contract>")
        elif c == BEACON_BOOT:
            out.append("<beacon bootstrap>")
        elif append_prompt is not None and c == append_prompt:
            out.append("<append_prompt.txt>")
        else:
            out.append(c)
    return out


def last_json_object(text):
    """The last top-level JSON object printed at the start of a line (beacon watch's summary)."""
    starts = [i for i, ch in enumerate(text) if ch == "{" and (i == 0 or text[i - 1] == "\n")]
    dec = json.JSONDecoder()
    for i in reversed(starts):
        try:
            obj, _ = dec.raw_decode(text[i:])
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def notify(cfg, title, message):
    if not cfg.get("notify") or sys.platform != "darwin":
        return

    def q(s):
        return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'
    try:
        subprocess.run(["osascript", "-e", f"display notification {q(message[:200])} with title {q(title)}"],
                       capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def _tail(path, n=3000):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()[-n:]
    except OSError:
        return ""


def stop_requested(job):
    return job.stop_asked


TTL_VAR = "CLAUDE_CODE_PROMPT_CACHE_TTL"


def is_review_task(task_id):
    """REQ-51: a review task = its task.json has `review_of`, or its title starts with "review" / "independent review"."""
    try:
        d = tasks.Task(config.tasks_dir() / str(task_id)).data
        title = str(d.get("title") or "").strip().lower()
    except Exception:  # noqa: BLE001 - no such task, or the store does not answer
        return False
    return bool(d.get("review_of")) or title.startswith(("review", "independent review"))


def review_ttl_env(meta, env, cfg=None):
    """REQ-51: `{TTL_VAR: <review_prompt_cache_ttl>}` for a review task's job, else {}; Ve's own value stays; "" = off."""
    ttl, task = (config.load() if cfg is None else cfg).get("review_prompt_cache_ttl"), meta.get("task")
    if not isinstance(ttl, str) or not ttl.strip() or env.get(TTL_VAR) or not isinstance(task, str) or not task:
        return {}
    return {TTL_VAR: ttl.strip()} if is_review_task(task) else {}


def spawn_child(job, cmd, cwd, err, state, extra_env=None):
    """Start the child in its own session and record its pid. A stop that arrived meanwhile wins: `jobs.stop`
    writes its request and then reads that pid, this writes the pid and then reads the request, so one
    of the two sees the other; when it is this side, the child (seconds old, nothing to save) is killed at once."""
    env = accounts.env_start(job.meta, child_env())
    env = dict(proctree.tagged_env(env, state["tag"]) if state.get("tag") else env, **(extra_env or {}))     # mcp_env
    env.update(review_ttl_env(job.meta, env))
    job.update(instructions=jobversion.instructions(job, cwd))
    if local := localmodel.is_local(job.meta):      # last: nothing of the caller's names its server, model or key
        env, cmd = localmodel.child_env(state["cfg"], env), localmodel.with_settings(state["cfg"], cmd)
    # a local job sends no metrics: its tokens are not the plan's, its price is made up; Langfuse gets no price from a span
    env, state["relay"] = traceon.start(env, job, metered=not local)
    state["broker"] = testenv_broker.for_job(job, state, find.for_job(job, state, env))       # `ccbridge test`, `ccbridge find`: also take a stale address out of `env`
    env = state["api"].env(env) if state.get("api") else env        # billing api on Linux: the way to its relay
    kw = {"cwd": cwd, "env": env, "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": err, "text": True,
          "encoding": "utf-8", "errors": "replace", "start_new_session": True}
    if box.on(state.get("cfg")):
        from . import box_job
        child = box_job.start(job, cmd, state, **kw)        # the box, or no start at all
    else:
        child = subprocess.Popen(apiday.bound(job, cmd, env), **kw)     # billing api: it ends with this runner
    state["child"], pid = child, box.pid(child)
    state["watch"] = jobkill.Watch(pid, state.get("tag")).start()   # G1: the job's processes, seen
    job.child_pid = pid
    state["guard"] = localmodel.Guard(state["cfg"], child).start() if local else apiday.guard(job, state.get("cfg"), child, state.get("api"))
    state["noting"] = jobversion.Noting(job)    # version and model now: this runner may not live to the end
    state["noting"].start()
    if stop_requested(job) or state.get("stop"):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGKILL)
    return child


def run_claude(job, meta, cfg, state):
    prompt = job.p("brief.md").read_text(encoding="utf-8")
    meta = billing.helper_meta(job, meta, state)    # billing api + a key: apiKeyHelper in --settings (no key in env)
    cmd = claude_command(meta, cfg, prompt)
    last_result = None
    with open(job.p("stream.jsonl"), "a", encoding="utf-8") as out, \
            open(job.p("stderr.log"), "a", encoding="utf-8") as err:
        child = spawn_child(job, cmd, meta["cwd"], err, state, mcp_env(meta, cfg))
        for line in child.stdout:
            out.write(line)
            out.flush()
            ev = stream.parse_line(line)
            if ev and ev.get("type") == "result":
                last_result = ev
        code = child.wait()
    s = stream.summarize(stream.load_events(job.p("stream.jsonl")))
    res = last_result or {}
    if stop_requested(job):
        status = "stopped"
    elif res and not res.get("is_error") and res.get("subtype") == "success" and code == 0:
        status = "done"
    else:
        status = "failed"
    result = {
        "status": status, "exit_code": code, "subtype": res.get("subtype"), "is_error": res.get("is_error"),
        "session_id": res.get("session_id") or s["session_id"] or meta.get("session_id"),
        "cost_usd": res.get("total_cost_usd"), "num_turns": res.get("num_turns"),
        "duration_ms": res.get("duration_ms"), "final_text": s["final_text"], "report": s["report"],
        "permission_denials": res.get("permission_denials") or [], "tool_calls": s["tool_calls"],
        "files_changed": s["files_changed"], "errors": s["errors"][-20:],
    }
    if status != "done":
        result["stderr_tail"] = _tail(job.p("stderr.log"))
    return status, result


def fresh_settings(meta):
    """A/B logfilter: the job's settings file rewritten at its start (0600, its own path denied to Edit / Write /
    Bash), so an edit never carries over -> meta; when it cannot be written, meta without it (inline, no hook)."""
    if meta.get("settings_file"):
        try:
            worker_sandbox.write_worker_settings(meta["settings_file"], mcp_opt_in(meta), meta.get("settings_hook"),
                                                meta.get("repo") or meta.get("cwd"), meta.get("api_key_helper"), meta)
        except OSError:
            return dict(meta, settings_file=None)
    return meta


def run_beacon(job, meta, cfg, state):
    meta = fresh_settings(billing.helper_meta(job, meta, state))
    cmd = beacon_command(meta, append_prompt_of(job), cfg)
    env, note = watch_mcp(meta, cfg)[1:]
    if note:
        jobkill.log(job, [note])
    # the run's sessions so far: the ones added from now on are this job's (`jobtokens`: its token usage)
    job.update(**{jobtokens.BEFORE_KEY: jobtokens.session_names(meta.get("beacon_run"))})
    with open(job.p("watch.out"), "a", encoding="utf-8") as out, \
            open(job.p("stderr.log"), "a", encoding="utf-8") as err:
        child = spawn_child(job, cmd, meta["cwd"], err, state, env)
        for line in child.stdout:
            out.write(line)
            out.flush()
        code = child.wait()
    summary = last_json_object(_tail(job.p("watch.out"), 200000)) or {}
    why = str(summary.get("why") or "")
    if stop_requested(job) or why == "interrupted":
        status = "stopped"
    elif why.endswith("no_open_problems"):
        status = "done"
    elif "awaiting_human" in why:
        status = "needs_human"
    elif not why or why.startswith("fatal_") or why in BEACON_FAILURES:
        status = "failed"
    else:
        status = "ended"        # a budget, the lighthouse running dry, max sessions ...: read REPORT.md
    report_path = os.path.join(meta["beacon_run"], "REPORT.md")
    result = {"status": status, "exit_code": code, "why": why, "sessions": summary.get("sessions"),
              "cost_usd": summary.get("cost_usd"), "detail": summary.get("detail"),
              "report_path": report_path if os.path.exists(report_path) else None}
    if status == "failed":
        result["stderr_tail"] = _tail(job.p("stderr.log"))
    return status, result


def _end_sweep(job, state, status):
    """G1: no process of the job outlives it (`jobkill`); a bare --mast job's wiring stripped (pol-rev3 F9)."""
    seen = state["watch"].stop() if state.get("watch") else {}
    for part in filter(None, map(state.get, ("broker", "beside", "api"))):      # tests in a container; the lab side, the login; the API
        part.stop()
    jobkill.sweep(job, seen, why=f"job {status}")
    if job.meta.get("mast_wiring") and not job.meta.get("task"):
        from . import untrusted
        jobkill.log(job, untrusted.strip_job(job, f"bare --mast job {status}"))     # never raises: cleanup retries


@store_freeze.runner         # its writes wait for the end of an import, they are not refused
@jobkill.alone
def main(job_dir):
    job, state = jobs.Job(job_dir), {"child": None}

    def forward(signum, _frame):
        # The runner itself was signalled: pass it on so the child ends its turn / writes its report.
        state["stop"] = True    # before the child exists: spawn_child kills it, or main never starts it
        child = state.get("child")
        if child and child.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(box.pid(child), signal.SIGINT if signum == signal.SIGINT else signal.SIGTERM)

    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)
    if not job.own():           # store on: its row does not name this process, or the job is over
        return 1
    meta, cfg = job.meta, config.load()
    state.update(cfg=cfg, tag=meta.get("kill_tag") or proctree.new_tag())
    job.update(status="running", runner_pid=os.getpid(), started=jobs.now_iso(), started_ts=time.time(),
               kill_tag=state["tag"], **jobkill.adopter(), **jobkill.began(), **jobunit.fields(job.id))
    try:
        meta = localmodel.prepare(cfg, meta)    # `--model local`: refused here, before any child
        card_slot.enter(job, cfg, lambda: stop_requested(job) or state.get("stop"))     # a time slot: the card's model stops for it
        if stop_requested(job) or state.get("stop"):     # stopped before its child started: never start it
            status, result = "stopped", {"status": "stopped", "exit_code": None, "stopped_before_start": True,
                                         "why": "stopped before the child started"}
        elif meta.get("kind") == "beacon":
            status, result = run_beacon(job, meta, cfg, state)
        else:
            status, result = run_claude(job, meta, cfg, state)
        guard = state.get("guard")
        status, result = apiday.finish(job, *localmodel.finish(meta, guard.stop() if guard else "", status, result), guard)
    except localmodel.Refused as e:
        status, result = "failed", {"status": "failed", "error": str(e), "why": str(e), "cost_usd": 0.0}
    except Exception as e:  # noqa: BLE001 - always record an end, whatever went wrong
        status, result = "failed", {"status": "failed", "error": f"{type(e).__name__}: {e}"}
    _end_sweep(job, state, status)
    jobsays.take(job, meta, result), jobhand.take(job, job.meta, result)     # before `job.end`: store on, an ended job's inbox is cleared
    try:                        # the job's token usage, kept with it (`task show`, the board, the token alert)
        result.update(jobtokens.stored(job))
    except Exception as e:   # noqa: BLE001 - a usage never costs the job its end
        result["usage_note"] = f"usage not measured: {type(e).__name__}: {e}"[:300]
    if state.get("noting"):
        state["noting"].stop()
    ran = dict(jobversion.ran(job), **apiday.closing(job, result))
    job.end(status, result, exit_code=result.get("exit_code"), session_id=result.get("session_id") or meta.get("session_id"), **ran)
    apiday.go_on(job, result)       # at its API ceiling: the task goes on with the subscription
    cost = result.get("cost_usd")
    notify(cfg, f"ccbridge: {status}", f"{meta.get('title', job.id)}" + (f" (${cost:.2f})" if isinstance(cost, (int, float)) else ""))
    traceon.end_job(state.get("relay"), job, status)       # nothing waits for Prometheus or Langfuse
    card_slot.leave(job, cfg)       # last: the job has its result, the card's model comes back
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
