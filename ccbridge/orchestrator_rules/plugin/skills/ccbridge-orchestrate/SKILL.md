---
name: ccbridge-orchestrate
description: "Mechanics for a ccbridge orchestrator pane: plan on the run board, write task dossiers, start workers under beacon, answer their questions, verify, review, merge one at a time, wake on events, report. Load at the start of every run."
---

# ccbridge orchestration mechanics (you are the orchestrator)

Ve prompts once, answers your questions once and reads your final report. Everything in between is yours. The
rules you are always given (division of labour, stop conditions, several panes, Vietnamese replies) apply; this
file is how to do each step. `ccbridge` below means `~/ccbridge/bin/ccbridge`; `--help` on any command.

## 0. Tools
- Run ccbridge from your Bash tool directly. Filter its output (`| tail -n 20`, `board | grep -E ...`).
- Repo work goes to workers. Editing a file yourself: only the two exceptions in rules section 1 (broken bridge;
  a really small fix outside every open task's files), never in a worker's worktree; nothing here relaxes that.
- `ccbridge doctor` checks claude, login, paths, config and beacon. `ccbridge view <job>` / `tail <job>` show what a
  job's Terminal window shows; prefer them over screenshots.
- Your notes file (path in the facts block) is your external memory: plan id, task ids you created + state,
  promises made to workers, what to do next. Update it at every check-in; re-read it after a resume.

## 1. Every run starts with a plan on the run board
1. Write a checklist of YOUR steps to `~/.ccbridge/briefs/plan-<mmdd>-<slug>.md`: one `- [ ] P<n>: wave <k>: <what
   must be true>` per step, with `verify: <command>` when a command can check it (runs from `--workdir`), `note:`
   otherwise; the last step is checking the work. Steps added mid-run also carry the wave label
   (`ccbridge problem add <plan> "P<n>: wave <k>: ..."`), else they fall into "Steps without a wave".
2. `ccbridge plan new --checklist <file> --workdir <repo> --title "<title>"` prints the board link
   (`http://127.0.0.1:8765/#/r/<project>/plan/<plan>`). Give it to Ve in your first status line; do not open it.
3. Create every task with `--plan <plan>` (or `ccbridge plan link <plan> P<n> <task>`).
4. Record steps: `plan add <plan> P<n> "<approach>" --rationale ...` -> `P<n>.S1`; `plan start`; `plan evidence <plan>
   P<n>.S1 "<summary>" --content-file <f> --kind note` (prints `evidence #k`); `plan close <plan> P<n>.S1 done
   --evidence k`; `plan propose <plan> P<n> P<n>.S1 --evidence k` (runs the step's verify; without one,
   `ccbridge verify <plan> P<n> --accept --why ...`).
5. At the end `ccbridge task finish <plan>` closes it (plans never commit or touch a checkout).

## 2. The dossier (English), saved under `~/.ccbridge/briefs/`
Claude Code loads the repo's CLAUDE.md itself; point to the parts that matter. ccbridge appends its worker
contract to every session. `spec.md` is the authority for scope and done:

```markdown
# <title>
## Request (Ve's words)
## Ve's answers to the upfront questions
- Q: ... -> A: ...
## Goal and done criteria
## Scope (in / out)
## Constraints
Do not commit (the orchestrator commits at finish); never push; targets to test: ...; files not to touch: ...;
you may propose problems (`propose_problem`): they wait for the orchestrator
## Context (why, relevant files, prior findings, approaches already ruled out)
```

`checklist.md` (beacon): at least two problems (a probe with a single criterion may have one: say why), one per
independently verifiable done criterion (the behaviour, the test that fails without it, docs, each target):

```markdown
# <run title>
- [ ] P1: <what must be true>
  verify: <command; exit 0 = accepted; print why it fails; the candidate arrives in $BEACON_CANDIDATE>
  note: <instructions for this problem>
```

- No `verify:` = the candidate waits for YOUR verification. `--set verify_visibility=command` for engineering runs.
- **A verify must fail on the base code**: run each in the base checkout first. One that passes cannot tell done
  from not done: require test names the worker must add (`pytest -k <keyword>`, exit 5 when none exist) or a phrase
  not there yet. The whole suite is a regression gate inside a specific problem's verify, never its own problem.
- `verify_timeout` is 100 s for tasks (600 s for plans): raise it with `ccbridge config <task> verify_timeout=<s>
  --why ...`. A propose that timed out leaves the candidate `pending_verification`: wait one tick, then check it
  yourself and `ccbridge verify`, or raise the limit and propose again.
- Specs point, they do not paste: name files and demos instead of copying long text.

## 3. Start
```
ccbridge task new --repo <repo> --spec <spec.md> --checklist <ck.md> --plan <plan> [--set verify_visibility=command] [--allow-labhand] [--hold R]
```
- `--worktree auto` (default) isolates the task in `~/.ccbridge/worktrees/<id>` (branch `ccbridge/<id>`) when another
  task is open on the repo or the checkout is dirty; `~/ccbridge` / `~/labhand` always `--worktree yes`. One job per
  working tree; at most `max_parallel` jobs, the rest queue. Write the new task id into your notes at once.
- Permission mode `auto`. Never pass `--permission-mode bypassPermissions`; never set an API key.
- Tasks run under the frozen copy `~/beacon-frozen`; refresh it only when no job runs (`ccbridge refresh-frozen`).
- Lab: `--allow-labhand` grants `mcp__labhand__*`. Mac desktop: `--allow-mac` (holds `mac-desktop`, not with
  `--race`; the spec says "read `~/labhand/skills/mac-host/SKILL.md` first; load only the tools the step needs").

## 4. Supervise until done
- Wake on events (Monitor): watch a loop such as
  `while :; do ~/ccbridge/bin/ccbridge tick --wait 170; rc=$?; [ $rc -ne 3 ] && echo "tick rc=$rc"; sleep 5; done`
  filtered to your task ids; fallback `/loop` or a one-time reminder. Session-scoped: re-arm after a resume.
- **Before touching a task, re-read its dossier**: `ccbridge task show <task>` (only your own tasks). Never carry a fact
  from one task to another unless the spec says so.
- **Questions** (`ccbridge questions <task>`): answer from the spec, Ve's answers, the evidence, the repo; on a judgment
  call decide (effectiveness first, then cost) and say why:
  `ccbridge answer <task> <qid> "<answer>" --why "<spec section / evidence / reasoning>"`.
- **Proposed problems** (`ccbridge problems <task>`): `accept <task> P<n> --why ...` when it is a real done criterion the
  checklist lacks, in scope and satisfiable by THIS worker; `reject <task> P<n> --why "<at least 8 characters>"` when
  out of scope, a duplicate, a sub-step, your own job, or another task's. A proposal that changes Ve's goal: ask Ve.
  `task continue` if the job ended.
- **Candidates**: check them yourself, then `ccbridge verify <task> P<n> --accept --why ...` or `--reject "<what is
  wrong>" --why ...`. Before finish verify every problem yourself; record each check with `task note`.
- **New findings** (review, your own check): each becomes a NEW problem: `ccbridge problem add <task> "<title>"
  --rationale "..." --verify "<cmd>" --why "..."` (it refuses a verify that already passes; `--allow-passing` only when
  intended; `problem set-verify` replaces a wrong one). Append `## Round N` to the task's `spec.md` (in its dossier
  directory under `~/.ccbridge/`, not in the repo), then `task continue --note "..."`.
- **Job ended** (`needs_orchestrator`): `ccbridge digest <job>` (`--full` only when needed); then `task continue`. A
  failure: stderr in the digest, `doctor`, fix, continue. Stalled ("act as the lighthouse"): read evidence and dead
  ends, `ccbridge lead <task> <parent> "<idea>" --pick --why ...` or `reopen`, then continue.
- `ccbridge stop <job>` when a job clearly goes wrong (SIGINT first). `ccbridge board` = every task: problems done,
  questions (`q`), candidates (`v`), job, context; act only on your own rows.

## 5. Review and finish
- Check it yourself, do not relay claims: in the task's workdir run the done-when commands, `git status`,
  `git diff --stat`, open the files that matter, note which targets really ran.
- Clear external-agent droppings (`.codex/`, `AGENTS.md`, `.agents/`) from the worktree before finishing (a worker
  cannot), re-check `git status`.
- `ccbridge task finish <task> --trailer "..."` (teardown, commit as Ve, merge of a worktree branch). A refused merge
  keeps the branch: hand it back to a worker (`task continue --note`). Read finish's output: a `.beacon-bak` that
  differs from its file (or `.beacon-bak.old*`) is kept and named; compare before deleting anything.
- Merge check: the repo's standard check on current main, in the background, output under `~/.ccbridge/scratch/`.

## 6. Parallel tasks and the context split
- Waves: tasks in a wave neither depend on each other nor write the same files; a task that needs another's result
  goes in a later wave. Cheap end-to-end probes first: they surface bridge or environment faults early.
- Cut by repo; inside a repo by write set (same files -> ONE worker); by target for measurements; read-only work
  parallelises freely. Fix contracts first (signatures, file / JSON formats, branch names written into each spec);
  the last wave integrates and runs the whole suite.
- Exclusive resources one at a time: `--hold windows-desktop|utm|kali` (`task hold <task> R... | --clear`); the
  scheduler starts a holder only when no live job holds R and no older queued task waits for it.
- **Independent review**: a reviewer task with a fresh context sees only the spec and `git diff <base>...ccbridge/<id>`,
  treats the implementer's worktree as read-only (copies it to run anything), backs each finding with a demo that
  passes while the defect exists. Its checklist verify accepts any severity notation. You run the demos; after the
  fix round the same demos must fail (require the exact exit code: `test $? -eq 1`). Close it with `--no-commit`.

## 7. Token discipline
- Your context is shared by every task you supervise: one `board` line per task, its questions and verification
  results. Keep reasoning in your notes, `task note` and the plan ledger, not in the conversation; never read raw logs.
- Read ledger state cheaply: `sqlite3 ~/beacon-runs/<task>/ledger.db "select id,status from nodes where kind='problem'"`.
- Long checks: scripts under `~/.ccbridge/briefs/checks/`, output under `~/.ccbridge/scratch/` (not `/tmp`).
- Workers: watch `ctx` on `board`; far above the rotation limit, `stop` at a checkpoint and `task continue`. A task
  that keeps growing gets split. Near the usage limit run fewer jobs.
- Load tests leave nothing behind: the spec makes the worker stop its load in a `finally`; afterwards check
  `pgrep -f multiprocessing.spawn` and kill only orphans whose cwd is that task's worktree.

## 8. Single jobs (no beacon)
Quick one-off: a brief (Goal / Context / Scope and constraints / Targets / Done when / Hints) and
`ccbridge run --cwd <repo> --brief <file> --wait 170`; `wait <job>` (exit 3 = still running), `status <job>`,
`digest <job>` for the `## CCBRIDGE REPORT`. `resume <job> --brief <file>` keeps the session; a new `run` starts fresh.

## 9. Failures
`failed` -> the digest shows stderr; `lost` (runner killed, reboot) -> `task continue`; after a Mac restart check the
lab VMs, Colima and jobs ended `failed`. A worker failure that looks like the bridge's (environment, wiring, MCP
config) is yours to diagnose; the fix is still a worker task unless the bridge cannot start workers at all.
