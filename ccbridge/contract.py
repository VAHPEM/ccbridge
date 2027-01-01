# -*- coding: utf-8 -*-
"""What every headless Claude Code session started by ccbridge is told (--append-system-prompt)."""

import os

from . import config, rulepack
from .rulepack import task_node  # noqa: F401

# What a single job (`ccbridge run`, no beacon) is told; a task's session gets its role's pack (`rulepack`) instead.
# Token discipline: every turn re-reads the whole context (cache reads count against Ve's usage limit), so a long session
# costs more per turn. Under 1 KB.
TOKEN_RULES = """\
- Token discipline (every turn re-reads the whole context, so keep it small):
  - specs cite files; `rg -n`, line ranges; targeted tests only (whole suite: orchestrator, once, pre-merge);
    `| tail -n 20`; past about 150,000
    tokens (Haiku: 90,000): checkpoint. Never skip verification or weaken review.
  - Read the project's CLAUDE.md map first; never whole large files; iterate with pytest -k <keyword>.
  - Big output to a file; do not paste long outputs, diffs or files into messages or evidence: summarise
    and give the path. Subagents start cold: only for wide read-only fan-out, never small lookups.
  - Past about 150,000 tokens (Haiku: 90,000), record what you have (the ledger's evidence in a beacon
    run) and end at a checkpoint: beacon resumes in a fresh session from the ledger.
"""

# The browser (jobs started with --chrome act in Ve's real, signed-in Chrome). Three lines: it is always loaded.
BROWSER_RULES = """\
- Browser (if you have it): only to check this task's own work (e.g. a UI change in a real page), else not at all.
  Open your own tab and close the tabs you opened; never type passwords, keys or secrets; never act in Ve's
  accounts.
"""

# `ccbridge log` (logs.py): the one ccbridge command a worker may run. Always loaded.
LOG_RULE = """\
- Tell Ve of a stage that is done, or of what only Ve can do: `ccbridge log --kind milestone|needs-ve MESSAGE`. No
  other kind is kept, no progress lines: decisions and problems go into evidence and notes. Plain English
  for a reader who knows no internal ids: no P<n>/F<n>, task ids, commit hashes (refused) or function names unless
  they are the point; say what happened and why it matters: one sentence, at most 200 characters (longer is
  refused); no status essays or numbers dumps (task notes / reports); never secrets or raw sample text.
"""
# The same with store=on: there a worker's line is its job's `now` and nothing else (cli_log.py).
LOG_RULE_ON = """\
- What you do now, for Ve to see: `ccbridge log MESSAGE`, at a new stage. It replaces your last line, has no `--kind` and
  asks nobody. What only Ve can do: beacon's `ask(kind="need_info")`, without beacon the report's OPEN; stages done,
  decisions and problems go into evidence and notes. Plain English
""" + LOG_RULE.split("Plain English\n", 1)[1]
# Only a `--mast` run meets that refusal: beacon_prompt adds it when `mast` is set.
MAST_LOG_LINE = "  Not in a `--mast` task: its sandbox refuses the write (by design; its calls are in the log's Mast stream).\n"

# Tests (3 Dec: whole suites in every worker and reviewer ran the machine hot). Always loaded, beside the token rule.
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
""".replace("{browser}", BROWSER_RULES).replace("{log}", LOG_RULE + MAST_LOG_LINE).replace("{tokens}", TOKEN_RULES).replace(
    "{tests}", TEST_RULE)


def log_rule():
    """What a worker is told of `ccbridge log`, by config `store`."""
    return LOG_RULE_ON if config.load().get("store") == "on" else LOG_RULE


def job_contract():
    """`CONTRACT` as a single job gets it now."""
    return CONTRACT.replace(LOG_RULE, log_rule())


def worker_rules(node):
    """What a task session of `node` starts with: its pack (`rulepack.rules`), a builder's with the log rule that fits
    config `store` (`log_rule`, the one source: no block repeats it)."""
    text = rulepack.rules(node)[0]
    return f"{text}\n\n{log_rule().rstrip()}" if node == "builder" else text


# Appended (through `beacon watch --extra --append-system-prompt`) to every session of a ccbridge task: the role's rules,
# the run's facts, the specification.
PACKED = """\
{pack}

# This run
Task {task_id}, started by ccbridge for Ve.

# Task specification
{spec}
"""

NOTE_HEADING = "# Note from the orchestrator for this session"
HANDOFF_HEADING = "# Handoff from the last review"
LEFT_HEADING = "## Handoff of the sessions before"      # `jobhand.section`


LOGFILTER_HEADING = "# Log filter (A/B arm)"
LOGFILTER_TEXT = (
    "Run tests, builds and linters as one plain command (at most `cd DIR &&` before it, `| tail -n N` after it; no\n"
    "`$VAR`, globs, `;`, other `&&` or redirects). A hook returns a short summary: failures with expected / actual,\n"
    "counts, and the full log's path as its last line; read that log only when the summary lacks what you need. For\n"
    "these commands this replaces any advice to send their output to a file first.")

ADVICE_HEADING = "# Pre-task advice (A/B arm)"

HANDOFF_LIMIT = 3000


def handoff_section(text, keep=None, where=""):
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
    if len(out) > HANDOFF_LIMIT:
        where = where or "the coach's records"
        out = out[:HANDOFF_LIMIT].rsplit("\n", 1)[0] + f"\n… (cut at {HANDOFF_LIMIT} characters; every record is in {where})"
    return out


_BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin")
PAUSE_WAIT_RULE = ("A script of yours that loads the CPU or GPU for more than about 2 minutes calls `{path}/ccbridge pause wait` "
                   "between two items (files, batches) and saves its progress after each, so that a game on this machine stops "
                   "it without losing anything.")

# A task session whose repository is in config `test_env` (`testenv_broker.told`); at most 45 words.
TEST_ENV_RULE = ("Run this repository's tests with `ccbridge test -- <command>` (example: `ccbridge test -- python -m pytest -q "
                 "tests/test_x.py`): in a networkless container, the tree as it is now; a changed `tests/container/` or "
                 "`inputs` counts only after merge: say so in the ledger.")


BOX_GIT_RULE = ("This job runs in a box: the repository's `.git` is read-only, so git's writing commands (add, commit, merge, checkout, stash) are "
                "refused. ccbridge commits, merges main in and stages what you resolved; you edit the files.")


def spec_text(spec, limit=16000):
    """The task's specification as `beacon_prompt` puts it in."""
    spec = (spec or "").strip() or "(no specification file; follow the checklist)"
    return spec if len(spec) <= limit else \
        spec[:limit] + f"\n… (cut at {limit} characters; the rest: `ccbridge task show <this task> --spec-lines 9999`)"


def beacon_prompt(task_id, spec, limit=16000, note="", handoff="", left="", logfilter=False, advice="", mast="", holds=(), node="builder", testenv=False, boxed=False):
    """`node`'s rules (`worker_rules`) + spec appended to a task session; then `BOX_GIT_RULE` (`boxed`), `TEST_ENV_RULE` (`testenv`), `mast` (the --repo-test rules,
    `orch_mast.repo_test_paragraph`), the log filter section (`logfilter`: A/B feature applied to this job), `advice` (the coach's `pretask advise`, A/B feature advice), `handoff` (the coach's `handoff
    status`, A/B feature handoff), `left` (`jobhand.section`) and `note` (from `task continue --note`) go last; empty ones add nothing."""
    out = PACKED.format(pack=worker_rules(node), task_id=task_id, spec=spec_text(spec, limit))
    if got := [h for h in holds or () if " (" in h]:
        out = out.rstrip("\n") + f"\n\nThis job holds {', '.join(got)}: use that one, and no more of it than that.\n"
    if holds:
        out = out.rstrip("\n") + "\n\n" + PAUSE_WAIT_RULE.format(path=_BIN) + "\n"
    if boxed:
        out = out.rstrip("\n") + f"\n\n{BOX_GIT_RULE}\n"
    if testenv:
        out = out.rstrip("\n") + f"\n\n{TEST_ENV_RULE}\n"
    if (mast or "").strip():
        rule = log_rule()
        out = out.replace(rule, rule + MAST_LOG_LINE, 1).rstrip("\n") + "\n\n" + mast.strip() + "\n"
    if logfilter:
        out = out.rstrip("\n") + f"\n\n{LOGFILTER_HEADING}\n{LOGFILTER_TEXT}\n"
    advice = (advice or "").strip()
    if advice:
        out = out.rstrip("\n") + f"\n\n{ADVICE_HEADING}\n{advice}\n"
    handoff = (handoff or "").strip()
    if handoff:
        out = out.rstrip("\n") + f"\n\n{HANDOFF_HEADING}\n{handoff}\n"
    if left:        # how the task's sessions before ended (`jobhand`)
        out = out.rstrip("\n") + f"\n\n{left}\n"
    note = (note or "").strip()
    if note:
        out = out.rstrip("\n") + f"\n\n{NOTE_HEADING}\n{note}\n"
    return out

