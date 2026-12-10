# -*- coding: utf-8 -*-
"""Token audit, steps 2 and 3: the audit worker and its follow-up task.

Step 2 (`start`): a bare headless `claude` job through ccbridge's job machinery (start lock, one job per working tree,
max_parallel), `--model sonnet --max-turns 12`, permission mode `dontAsk` (only the allowed rules run): Read inside the
repo and the audit dir, Grep, Glob, `Edit(//<audit dir>/audit.md)` only (Edit rules cover the Write tool); every
edit tool denied on the repo; `--setting-sources ""` (no user / project / local settings widen it); Bash, notebooks,
the web and subagents denied; `--strict-mcp-config` (no MCP server); cwd = the audit's own dir and the repo through `--add-dir`, so it is no
job in the repo's working tree. Its environment is every worker's (`runner.child_env`: no API key). `poll` stops it
past `token_audit_max_tokens` (measured like any job: `jobtokens.of_job`).

Step 3 (`followup`): `audit.md`'s `## Safe changes` become at most one task "Token audit: apply safe changes"
(`--worktree yes`, `--model sonnet`, one problem per change); a change whose Kind is not safe-auto or whose file is
not CLAUDE.md, `.claude/rules/`, docs / notes text (a ccbridge config change included) is moved to `## Ask Ve`;
a Verify becomes a checklist verify only in the narrow form `VERIFY`. A last problem runs the repo's
docs tests and the spec states their CLAUDE.md size limit (`tokaudit_docs`). Ask-Ve items wait for
Ve as one attention line (`ccbridge audit ack <repo>` clears it). Nothing is installed by this feature, ever."""
import os
import re
import uuid
from pathlib import Path

from ccbridge import config, jobs, jobtokens, resources, runner

from . import tokaudit_docs, tokaudit_state as state

TITLE = "Token audit: apply safe changes"
SECTIONS = ("Findings", "Safe changes", "Ask Ve", "Not worth it")
SAFE_FILE = re.compile(r"^(?:\./)?(?:(?:[\w.-]+/)*CLAUDE\.md|\.claude/rules/[\w./-]+\.md|docs/[\w./-]+|"
                       r"[\w.-]+\.md)$")
# ccbridge's own config is never changed by a worker (it lies outside the task's worktree, takes effect at once and
# holds the permission mode and this feature's own caps): any block that names it goes to `## Ask Ve`.
CONFIG = re.compile(r"\.ccbridge|ccbridge\s+config|config\.json|permission_mode|bypassPermissions|token_audit|"
                    r"problem_approval|budget|mast_", re.IGNORECASE)
# A worker-written Verify becomes a checklist verify (run by the supervisor with no review) only in this narrow form:
# `[! ]grep -q[F] '<literal>' <relative path>` or `test -f|-s <relative path>`; anything else is dropped.
_LIT = r"(?:'[^'\n-][^'\n]*'|\"[^\"\n$`\\!-][^\"\n$`\\!]*\"|[\w.:][\w.:-]*)"
_PATH = r"(?!.*\.\.)[\w.][\w./-]*"
VERIFY = re.compile(rf"^(?:!\s)?(?:grep\s-qF?\s{_LIT}\s{_PATH}|test\s-[fs]\s{_PATH})$")
INSTALL = re.compile(r"\b(install|brew|npm|pip3?|uv add|cargo add|mcp add|plugin|\.mcp\.json|settings\.json|"
                     r"hooks?)\b", re.IGNORECASE)
FORMAT = """Write your report to {out} (the Write tool; it is the only file you may write or edit) in exactly this format:

## Findings
- one line per fired signal: signal, value, evidence (path:line or run id)
## Safe changes
### <method>
Kind: safe-auto
File: <path inside the repo: CLAUDE.md, .claude/rules/<name>.md, docs/..., a notes .md>
Change: <the exact text to add / replace, or a diff hunk>
Verify: <grep -qF '<literal>' <path> | test -f <path>: fails before, passes after; or "none">
## Ask Ve
### <method>
Kind: ask-Ve
What: <tool / plugin / server / dependency>
Why: <signal + number>
Est. saving: <x%>
## Not worth it
- signals that fired but whose fix costs more than it saves, one line each
"""


def _abs(path):
    """A permission rule's absolute path: `//` + the path (a single leading `/` is relative to the settings source)."""
    return "//" + os.path.abspath(path).lstrip("/")


def _allow(adir, repo):
    """Allow rules. The report file needs `Edit(...)`: Claude Code applies Edit rules to every file-editing tool,
    a `Write(path)` allow rule does not let the Write tool write it (live check, Claude Code 2.1.334)."""
    a, r = _abs(adir), _abs(repo)
    return [f"Read({r}/**)", f"Read({a}/**)", "Grep", "Glob", f"Edit({a}/audit.md)"]


# Deny rules; `{repo}` is filled by `_deny`: every edit tool is denied on the repo explicitly, not only by `dontAsk`'s
# default (a deny on the repo does not touch the audit dir's `audit.md`, which lies outside it).
DENY = ["Bash", "NotebookEdit", "WebFetch", "WebSearch", "Agent", "Task",
        "Edit({repo}/**)", "Write({repo}/**)", "MultiEdit({repo}/**)"]


def _deny(repo):
    r = _abs(repo)
    return [d.replace("{repo}", r) for d in DENY]


def brief(repo, md_path, out):
    """The worker's brief: the analysis, the repo's CLAUDE.md, docs/LESSONS.md headings, the report format."""
    def read(p, cap=60000):
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                return f.read(cap)
        except OSError:
            return ""
    lessons = [ln.rstrip() for ln in read(os.path.join(repo, "docs", "LESSONS.md"), 400000).splitlines()
               if ln.startswith("#")]
    limit = tokaudit_docs.find(repo, [])["limit"]
    return (f"You audit the token use of the repo {repo} (read-only: you change nothing in it). Below: the "
            "deterministic analysis of its last 7 days, its CLAUDE.md and the headings of docs/LESSONS.md. Read only "
            "what you need, by line ranges (Read with offset / limit), at most a few files. For each fired signal "
            "propose the cheapest fix. Safe changes only touch CLAUDE.md, .claude/rules/, docs or the notes text; a "
            "ccbridge config change and installing anything (MCP server, plugin, dependency, tool) go to Ask Ve.\n\n"
            + (limit + "\n\n" if limit else "") + FORMAT.format(out=out) + "\n# analysis.md\n\n" + read(md_path)
            + "\n# CLAUDE.md\n\n"
            + (read(os.path.join(repo, "CLAUDE.md")) or "(none)\n") + "\n# docs/LESSONS.md headings\n\n"
            + ("\n".join(lessons[:80]) or "(none)") + "\n")


def start(cfg, st, now):
    """Step 2 for `st`'s pending analysis: the job, or None when the start lock found no free slot / a busy dir."""
    from ccbridge.cli_base import find_claude
    pw = st["pending_worker"]
    adir = str(state.root() / st["key"] / pw["stamp"])
    os.makedirs(adir, mode=0o700, exist_ok=True)
    out = os.path.join(adir, "audit.md")
    repo = st["repo"]
    prompt = brief(repo, pw["md"], out)
    claude = find_claude(cfg)
    with resources.lock():                       # every job start: checks and meta under the start lock
        if jobs.active_job_in(adir) or len(jobs.active_jobs()) >= int(cfg.get("max_parallel") or 1):
            return None
        me = os.getpid()
        job = jobs.new_job(f"token audit {os.path.basename(repo)}", "claude", cwd=adir, claude=claude,
                           permission_mode="dontAsk", model=str(cfg.get("token_audit_model") or "sonnet"),
                           session_id=str(uuid.uuid4()), resume=False, parent=None, max_budget_usd=None,
                           add_dirs=[repo], contract=True, chrome=False, starter_pid=me, starter_start=jobs.proc_start(me),
                           max_turns=int(cfg.get("token_audit_max_turns") or 12), strict_mcp=True,
                           allowed_tools=_allow(adir, repo), disallowed_tools=_deny(repo), setting_sources="",
                           token_audit=st["key"])
    job.p("brief.md").write_text(prompt, encoding="utf-8")
    job.update(command=runner.display_command(runner.claude_command(job.meta, cfg, prompt), prompt))
    jobs.spawn_runner(job)
    return job


def poll(cfg, st, a, now):
    """A running audit worker: stopped past the token cap; at its end, audit.md read. -> a line, or None."""
    job = jobs.Job(config.jobs_dir() / a["job"])
    if not job.p("meta.json").exists():
        a["status"] = "lost"
        return f"token audit {os.path.basename(st['repo'])}: worker job {a['job']} is gone"
    s = job.status()
    total = (jobtokens.of_job(job) or {}).get("total") or 0
    a["tokens"] = total
    cap = int(cfg.get("token_audit_max_tokens") or 2_000_000)
    if s in jobs.ACTIVE:
        if total <= cap:
            return None
        jobs.stop(job, grace_int=5, grace_term=5)
        a["stopped"] = f"tokens {total} over {cap}"
    return finish(st, a)


def finish(st, a):
    out = (Path(a["dir"]) if a.get("dir") else state.root() / st["key"] / a["stamp"]) / "audit.md"   # dir: renamed since
    name = os.path.basename(st["repo"])
    try:
        text = out.read_text(encoding="utf-8", errors="replace")
    except OSError:
        a["status"] = "no_report"
        return f"token audit {name}: the worker ended without audit.md" + (f" ({a['stopped']})" if a.get("stopped") else "")
    rep = parse(text)
    a.update(status="written", safe=rep["safe"], ask_ve=rep["ask"], findings=len(rep["findings"]))
    return (f"token audit {name}: audit.md written ({len(rep['safe'])} safe change(s), {len(rep['ask'])} to ask Ve)"
            + (f"; stopped: {a['stopped']}" if a.get("stopped") else ""))


def _blocks(body):
    out, cur = [], None
    for ln in body.splitlines():
        if ln.startswith("### "):
            cur = {"method": ln[4:].strip()[:120], "fields": {}, "text": [ln]}
            out.append(cur)
        elif cur is not None:
            cur["text"].append(ln)
            m = re.match(r"\s*([A-Za-z. ]+):\s*(.*)$", ln)
            if m and m.group(1).strip().lower() in ("kind", "file", "change", "verify", "what", "why", "est. saving"):
                cur["fields"][m.group(1).strip().lower()] = m.group(2).strip()
    return out


def safe_auto(b):
    f = b["fields"]
    path = f.get("file", "").strip("` ")
    text = "\n".join(b["text"])
    return (f.get("kind", "").strip("` ").lower() == "safe-auto" and bool(SAFE_FILE.match(path)) and ".." not in path
            and not INSTALL.search(text) and not CONFIG.search(text))


def safe_verify(v):
    """The Verify value if it has the narrow safe form (`VERIFY`), else ""."""
    v = (v or "").strip().strip("`").strip()
    return v if VERIFY.match(v) else ""


def parse(text):
    """{"findings": [lines], "safe": [block], "ask": [block], "not": [lines]}; a Safe change that is not safe-auto
    is moved to "ask" (with `moved: True`)."""
    sec, cur = {}, None
    for ln in text.splitlines():
        m = re.match(r"##\s+(.+?)\s*$", ln)
        if m and not ln.startswith("###") and m.group(1) in SECTIONS:
            cur = m.group(1)
            sec[cur] = []
        elif cur:
            sec[cur].append(ln)
    safe, ask = [], [dict(b, moved=False) for b in _blocks("\n".join(sec.get("Ask Ve", [])))]
    for b in _blocks("\n".join(sec.get("Safe changes", []))):
        (safe if safe_auto(b) else ask).append(b if safe_auto(b) else dict(b, moved=True))
    lines = lambda k: [ln.strip()[:300] for ln in sec.get(k, []) if ln.strip().startswith("-")]  # noqa: E731
    return {"findings": lines("Findings"), "safe": safe, "ask": ask, "not": lines("Not worth it")}


def followup_docs(repo, safe, found=None):
    """(spec, checklist) of the follow-up task: the Safe changes verbatim, one problem per change, then one for the
    repo's docs tests (`found`: `tokaudit_docs.find` of the changed files)."""
    if found is None:
        found = tokaudit_docs.find(repo, [b["fields"].get("file", "").strip("` ") for b in safe])
    spec = (f"# {TITLE}\n\nApply exactly these changes to {repo} (from a token audit's `## Safe changes`; nothing "
            "else, nothing installed, no dependency, MCP server or plugin):\n\n"
            + "\n\n".join("\n".join(b["text"]).strip() for b in safe) + "\n"
            + (f"\n## Size limit\n\n{found['limit']}\n" if found["limit"] else "")
            + (f"\n## Docs tests\n\nAfter the changes, these must pass: `{found['command']}`\n"
               if found["command"] else ""))
    rows = [f"# {TITLE}"]
    for i, b in enumerate(safe, 1):
        f = b["fields"]
        rows.append(f"- [ ] P{i}: {b['method']}: change {f.get('file', '?')} as the spec says")
        v = safe_verify(f.get("verify", ""))
        if v:
            rows.append(f"  verify: {v}")
    if found["command"]:
        rows += [f"- [ ] P{len(safe) + 1}: the repo's docs tests pass (check after every other change)",
                 f"  verify: {found['command']}"]
    return spec, "\n".join(rows) + "\n"


def followup(cfg, st, a, orchestrator):
    """Step 3: at most one task per audit; None of them when there is no safe change. -> a line. The task is created
    `held`: its repo's orchestrator starts it (`tokaudit_tick.followup_items`)."""
    name = os.path.basename(st["repo"])
    if not a.get("safe"):
        a["status"] = "closed"
        return f"token audit {name}: no safe change to apply" + (
            f"; {len(a.get('ask_ve') or [])} item(s) wait for Ve" if a.get("ask_ve") else "")
    found = tokaudit_docs.find(st["repo"], [b["fields"].get("file", "").strip("` ") for b in a["safe"]])
    spec, checklist = followup_docs(st["repo"], a["safe"], found)
    from ccbridge import tasks
    tid = tasks.new_id_base(TITLE)
    a["task"] = tid                              # excluded from the repo's alerts before its job starts
    state.save(st)
    try:
        t, lines = orchestrator.create_task(cfg, st["repo"], TITLE, spec, checklist, worktree_mode="yes",
                                            model=str(cfg.get("token_audit_model") or "sonnet"), window=False,
                                            task_id=tid, start=False,
                                            extra={"token_audit": st["key"], "docs_tests": len(found["tests"])},
                                            sets=["verify_timeout=600"] if found["command"] else [])
    except Exception as e:                       # noqa: BLE001 - recorded, never fatal for tick
        a.update(task=None, followup_error=str(e)[:300], status="closed")
        return f"token audit {name}: could not create the follow-up task: {str(e)[:200]}"
    a.update(task=t.id, run=os.path.basename(t.data.get("beacon_run") or t.id))
    return (f"token audit {name}: follow-up task {t.id} created ({len(a['safe'])} change(s)); " + "; ".join(lines[-1:])
            + ("" if found["tests"] else "; no docs test found: the checklist has no docs-tests problem"))
