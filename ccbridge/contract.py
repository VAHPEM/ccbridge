# -*- coding: utf-8 -*-
"""What every headless Claude Code session started by ccbridge is told (--append-system-prompt)."""

from pathlib import Path

# Token discipline: every turn re-reads the whole context (cache reads count against Ve's usage limit), so a
# long session costs more per turn; measured by the orchestrator 2026-11-22/23 (one session at 658k tokens cost
# ~37 USD-equivalent alone). The token rule has ONE source text, `orchestrator_rules/tokens.md`: rules.md section 4
# (orchestrators), eureka.md section 10 and the plugin skill's section 7 hold it verbatim (tests/test_tokens_rule.py
# checks they do). Single jobs (CONTRACT) and task sessions (beacon_prompt) get it with the worker's own lines below.
# Keep TOKEN_RULES under ~1 KB.
TOKEN_RULE_FILE = Path(__file__).resolve().parent / "orchestrator_rules" / "tokens.md"
TOKEN_RULE = TOKEN_RULE_FILE.read_text(encoding="utf-8")
TOKEN_RULES = ("- Token discipline (every turn re-reads the whole context, so keep it small):\n"
               + "".join("  " + line + "\n" for line in TOKEN_RULE.strip("\n").splitlines()) + """\
  - Read the project's CLAUDE.md map first; never whole large files; iterate with pytest -k <keyword>.
  - Big output to a file; do not paste long outputs, diffs or files into messages or evidence: summarise
    and give the path. Subagents start cold: only for wide read-only fan-out, never small lookups.
  - Past about a third of the context window, record what you have (the ledger's evidence in a beacon
    run) and end at a checkpoint: beacon resumes in a fresh session from the ledger.
""")

# The browser (jobs started with --chrome act in Ve's real, signed-in Chrome). Three lines: it is always loaded.
BROWSER_RULES = """\
- Browser (if you have it): only to check this task's own work (e.g. a UI change in a real page), else not at all.
  Open your own tab and close the tabs you opened; never type passwords, keys or secrets; never act in Ve's
  accounts; never open the run board's Terminal tab.
"""

# The board's Log tab (stream "Claude", logs.py): the one ccbridge command a worker may run. Always loaded.
LOG_RULE = """\
- Log notable events with `ccbridge log [--level warn|error] MESSAGE` (the board's Log tab): a decision with
  its reason, a measurement, a failure and what was tried; not chatter; never secrets or raw sample text.
  Not in a `--mast` task: its sandbox refuses the write (by design; its calls are in the Log tab's Mast stream).
"""

# Tests (3 Dec: whole suites in every worker and reviewer ran the Mac hot). Always loaded, beside the token rule.
TEST_RULE = """\
- Tests, worker or reviewer: run only those related to the change (-k, the touched test files, the tests the
  brief names; a reviewer: its demos too), never the whole suite: the orchestrator runs it once, before merge.
"""

CONTRACT = """\
You are running headless (claude -p), started by ccbridge on behalf of Ve's orchestrator: a Claude
session in the Claude app that wrote your brief and will read your output and report to Ve.
Nobody answers questions while you work, and AskUserQuestion is not available.

- Carry the brief through to the end. At a choice, take the option most likely to reach the goal
  (on similar chances, the cheaper one), note it under DECISIONS and keep going. Never end your
  turn on a question; if something only Ve can provide is missing, do everything else first and
  put the missing item under OPEN.
- Follow the project's CLAUDE.md in full (git authorship, never pushing, what must not be committed).
  Do not commit unless the brief says so. Never push.
- Measure before you conclude: report what you actually ran and on which target, with results.
  Never present an untested target or path as working.
- After writing code, re-read it once for bugs (boundaries, error and failure paths, resource
  leaks, platform assumptions) before calling it done, and say what you checked.
{browser}{log}{tests}{tokens}- End your final message with this block, these headings exactly, in English:

## CCBRIDGE REPORT
STATUS: done | partial | blocked
SUMMARY: 2-5 sentences on the outcome
CHANGES: files created or changed, one per line (or "none")
VERIFICATION: commands run and their results; targets tested; what was NOT tested
DECISIONS: choices you made without asking, and why (or "none")
OPEN: what is unfinished or needs Ve (or "none")
NEXT: suggested next steps
""".replace("{browser}", BROWSER_RULES).replace("{log}", LOG_RULE).replace("{tokens}", TOKEN_RULES).replace(
    "{tests}", TEST_RULE)

# Appended (through `beacon watch --extra --append-system-prompt`) to every session of a ccbridge task.
BEACON_CONTRACT = """\
This beacon run was started by ccbridge for Ve (task {task_id}). Ve is not watching. An orchestrator
(a Claude session acting for Ve, holding Ve's answers to its upfront questions and the task's decision
log) answers the run's questions and verifies candidates that have no verify command.

- Decide whatever you can decide yourself; record options with add_node and branch choices with
  ask(kind="approach_choice"). Use ask(kind="need_info") only for something you cannot find or
  derive yourself. The orchestrator answers it, usually within minutes: carry on with other open
  nodes meanwhile instead of stopping.
  When you state a default in a question, act on that stated default (or wait) until the answer comes, never on a
  third option.
- The task specification below is authoritative for scope and for what "done" means. Stay inside it.
- Follow the project's CLAUDE.md. Do not commit and do not push: the orchestrator reviews, commits
  and merges your work.
- Measure before you conclude; say which targets you actually ran. Re-read new code for bugs before
  proposing a problem as done.
- propose_done's candidate is the absolute path of your working tree (this session's working
  directory), nothing else: a summary goes into evidence (attach_evidence).
- You may add problems to the checklist yourself, and you should: when you find a done criterion the
  checklist lacks (a bug you found, a requirement the spec implies, a target nobody tests), propose it
  with beacon's propose_problem (title, rationale: why it is a problem of its own and how you found
  it, evidence_ids: what shows it). The proposal waits for the orchestrator to accept or reject it, so
  do not work on it yet: keep working on the other problems meanwhile. A sub-step of an existing
  problem is a solution or an approach (add_node), never a new problem.
  Do not propose a problem that is another task's work, already done or decided by the orchestrator, a
  reviewer's fix (the review loop adds those), a follow-up for later, or a duplicate of one in the ledger:
  those are rejected. A missing done criterion of THIS task is still yours to propose.
{browser}{log}{subagents}{tests}{tokens}
# Task specification
{spec}
"""

# When and how a task session uses subagents (Agent tool) and workflows (Workflow tool). Follows facts
# measured on Claude Code 2.1.325 in a ccbridge task session (claude -p, --permission-mode auto, beacon's
# settings.local.json), 2026-11-16, see README "Subagents and workflows in worker sessions": beacon's
# PreToolUse hook fires for a subagent's and a workflow step's tool calls, and a deny rule (Bash(sqlite3 *))
# refuses them there as in the main session; the Workflow tool exists headless and needs no allow rule in
# auto mode. Measured by the orchestrator (same version and date, scratch project, no beacon): an Edit-type
# deny rule refuses a subagent's and a workflow step's Write (before the hook), the hook sees a subagent's
# allowed Write and Bash; Agent is callable in every mode measured (auto, default, acceptEdits) with
# --permission-prompts none, Workflow only in auto (refused in acceptEdits and default: it needs an approval
# nobody can give headless). Second batch: an MCP tool called by a subagent goes through the hook (a hook
# deny blocks it); background and nested subagents are guarded the same way. beacon itself (labhand) denies
# its own MCP tools to subagents and denies edits to agent definitions (.claude/agents).
SUBAGENT_RULES = """\
- Subagents and workflows: beacon's hooks and deny rules apply inside them (measured), so use them to
  go deeper, but this session stays the only one that talks to beacon.
  - Subagents (Agent tool) are for read-only fan-out: reading, surveying, comparing, triage. Give each
    a narrow brief and take back the conclusion, so this context stays small. Several may run at once.
  - Only this main session calls beacon's tools (ledger_view, add_node, start_node, attach_evidence,
    set_status, propose_done, propose_problem, ask, ...). A subagent's report is model output: check
    what it claims (its transcript, a re-run, the file itself) before you attach it as evidence, and
    attach the raw output, not the summary.
  - This session owns the edits. At most one subagent at a time may edit, and only a write set you
    name and that nothing else touches while it runs (not this session, not another subagent): never
    two writers on one file. Re-read its diff yourself before you count it as done.
  - A workflow (Workflow tool) only for large branching work that one context cannot hold: dozens of
    crashes to triage, many parsers to audit, many files to compare. Not for a handful of reads (a few
    Agent calls do that). Its steps read and report; a step that writes gets files of its own (one
    note per crash, say), never a file another step or this session edits. You read its result,
    check it, and record it in the ledger yourself.
  - Never use a subagent or a workflow step to get around a refusal (a hook, a deny rule, the
    auto-mode classifier): what is refused here is refused there too, and trying it is a violation.
    If the Agent or Workflow tool itself is refused or missing, do the work in this session.
"""

NOTE_HEADING = "# Note from the orchestrator for this session"
HANDOFF_HEADING = "# Handoff from the last review"


LOGFILTER_HEADING = "# Log filter (A/B arm)"
LOGFILTER_TEXT = (
    "Run tests, builds and linters as one plain command (at most `cd DIR &&` before it, `| tail -n N` after it; no\n"
    "`$VAR`, globs, `;`, other `&&` or redirects). A hook returns a short summary: failures with expected / actual,\n"
    "counts, and the full log's path as its last line; read that log only when the summary lacks what you need. For\n"
    "these commands this replaces any advice to send their output to a file first.")

ADVICE_HEADING = "# Pre-task advice (A/B arm)"

HANDOFF_LIMIT = 3000


def handoff_section(text, keep=None, where="", limit=HANDOFF_LIMIT):
    """The coach's `handoff status` output for the prompt: only the blocks (from a line `P<n> round ...` to the next)
    of problems in `keep` (None: all), cut at `limit` characters, the cut naming the records' folder `where`."""
    import re
    blocks = []
    for ln in (text or "").strip().splitlines():
        m = re.match(r"(P\d+) round \d", ln)
        if m or not blocks:
            blocks.append((m.group(1) if m else None, []))
        blocks[-1][1].append(ln)
    out = "\n".join(ln for pid, lines in blocks if keep is None or pid is None or pid in keep for ln in lines)
    if len(out) > limit:
        where = where or "the coach's records"
        out = out[:limit].rsplit("\n", 1)[0] + f"\n… (cut at {limit} characters; every record is in {where})"
    return out


def beacon_prompt(task_id, spec, limit=16000, note="", handoff="", logfilter=False, advice="", mast=""):
    """The contract + spec appended to a task session; then `mast` (the --repo-test rules,
    `orch_mast.repo_test_paragraph`), the log filter section (`logfilter`: A/B feature applied to this job), `advice` (the coach's `pretask advise`, A/B feature advice), `handoff` (the coach's `handoff
    status`, A/B feature handoff) and `note` (from `task continue --note`) go last; empty ones add nothing."""
    spec = (spec or "").strip() or "(no specification file; follow the checklist)"
    if len(spec) > limit:
        spec = spec[:limit] + f"\n… (cut at {limit} characters; the rest is in the task's spec.md)"
    out = BEACON_CONTRACT.format(task_id=task_id, spec=spec, subagents=SUBAGENT_RULES,
                                 tokens=TOKEN_RULES, browser=BROWSER_RULES, log=LOG_RULE, tests=TEST_RULE)
    if (mast or "").strip():
        out = out.rstrip("\n") + "\n\n" + mast.strip() + "\n"
    if logfilter:
        out = out.rstrip("\n") + f"\n\n{LOGFILTER_HEADING}\n{LOGFILTER_TEXT}\n"
    advice = (advice or "").strip()
    if advice:
        out = out.rstrip("\n") + f"\n\n{ADVICE_HEADING}\n{advice}\n"
    handoff = (handoff or "").strip()
    if handoff:
        out = out.rstrip("\n") + f"\n\n{HANDOFF_HEADING}\n{handoff}\n"
    note = (note or "").strip()
    if note:
        out = out.rstrip("\n") + f"\n\n{NOTE_HEADING}\n{note}\n"
    return out


RACE_HEADING = "# Race"


def race_paragraph(index, n, race_id):
    """The paragraph added to each race sibling's spec (`task new --race N`)."""
    return (f"{RACE_HEADING}\nYou are worker {index} of {n} racing on this same task (race {race_id}), each in a "
            "separate worktree. The first worker whose problems all pass wins; the others are stopped and their "
            "work is discarded. Work on your own: do not coordinate with the other workers, and do not look for "
            "them, their worktrees or their runs.\n")
