Planning, brainstorm, spec.

## make-plan
nodes: orchestrator, app
step: plan
- Look for prior art first, here and outside, and reuse it or say why not.
- Write the steps to a new file in `~/.ccbridge/briefs/`, one per line: `- [ ] P<n>: wave <k>: <what must be true>`, each with `verify: <command>` or `note:` under it; a step that no task will do needs the `verify:`. The last step checks the whole.
- Run `ccbridge plan new --checklist <file> --workdir <repo> --title "<title>"` and give Ve the plan's name and the command it prints (`ccbridge app open <plan>`), never an address. A step added later also carries its wave. Then name the plan with `ccbridge rename <plan> "<at most 48 characters>"`.
- Create every task with `--plan <plan> --step P<n>`: the step closes by itself when its tasks are finished. A step without task and check: `ccbridge plan done <plan> P<n> --why "<what was checked>"`. Record your own work with `ccbridge plan add`, `start`, `evidence`, `close` and `propose`.
- A wave holds tasks that neither depend on each other nor write the same files. Give work on the same files to one worker. Ve allows up to 24 jobs at once; ccbridge queues what goes beyond its setting `max_parallel`. Put cheap end-to-end probes first; the last wave integrates and tests the whole without fakes.
- When tasks share names, formats or files, write them into one contract file first, and let every spec cite it.
- For a goal of more than one wave, let a reviewer check the specs against Ve's words before wave 1.

## mark-decisions
nodes: orchestrator, app
step: plan
Under each step that settles a decision write one line; later use `ccbridge plan decide`:
- `decision: REQ-<n>` sends it to Eureka. This is the default when success is a number, when several designs, libraries or settings compete, when a new mechanism is to cure a symptom, when security stands against ease, or when an earlier answer came with conditions.
- `decision: no-req: <reason>` is for a choice that is cheap to undo, has only one sensible option, or was made by Ve (quote them). "Faster to build" is no reason.
- `decision: build` marks a step that only looks like a decision.

The first two also settle it for the step's tasks of kind `measure` or `compare`. After `decision: build`, or without a mark, `task new` refuses these kinds unless they carry `--req` or `--no-req "<reason>"`.

Do not wait for Eureka: start its default and all independent work. Settle every decision warning before the tasks of that step start.

## brainstorm-goal
nodes: orchestrator, app
step: brainstorm
Use this when Ve names a new product or feature, or changes a goal, and no locked brief exists.
- Rate six categories as Clear, Partial or Missing: functional scope, data, interaction and UX, non-functional, integration, success measurement.
- Look facts up yourself; ask only for decisions, in rounds of at most 12 questions: Missing categories first, one decision per question, your recommended answer first. Settle the repository's name here too. Rate again after each round; stop when no category is Missing or Ve says "go".
- Record each question and Ve's answer word for word: `ccbridge goal note <goal> --q "..." --a "..."`. Never invent an answer; an unanswered question stays open.
- Write the brief with these sections: Problem, Users, Success criteria, Scope, Constraints, Budget, Risks and open assumptions, Coverage (one line per category), Exit. Store it with `ccbridge goal brief <goal> --file <file>`, show it to Ve and revise it.
- Exit `research`: the problem, users, priorities and limits are clear, the solution is open. Do not pick the solution yourself; file a discovery REQ. Exit `build`: the acceptance criteria can be tested; go straight to a plan.
- Lock it only after Ve's explicit yes, in their words: `ccbridge goal lock <goal> --approved-by ve --words "<words>" --exit research|build`. For a changed goal start a new one with `ccbridge goal new --supersedes <goal>`.
- Park an idea that is not worth testing now with `ccbridge idea park`. At the end of the milestone promote or drop each one.

## write-spec
nodes: orchestrator, app
step: spec
- The spec stands alone: the worker sees nothing of your chat. Save it under a new file name; a reused name has started a task with an old spec. Sections: Ve's request and answers in their words, goal, done criteria, scope in and out, constraints, context with ruled-out approaches.
- Point to files, never paste them. State the targets (system, architecture), files not to touch, related tests and any capped file's size limit. A load test must stop its load even when it fails.
- For another repository's tools, copy in what the worker needs from its notes (`~/.ccbridge/term/overrides/<repo>.md`) and `CLAUDE.md`: it cannot read the notes.
- Lab work: first `ccbridge rules step lab`. Bug fix: tell the worker to run `ccbridge rules step bugfix` first.

## write-checklist
nodes: orchestrator, app, eureka
step: spec
- Write `- [ ] P<n>: <what must be true>` with `verify: <command>` and `note:` lines, one per done criterion that can be checked alone, at least two unless a probe. No `verify:`: it waits for your check.
- A verify exits 0 when right and prints why not. It must fail on today's code for the right reason: a crash or missing file is no signal. Ask for a test the worker must add; run only targeted tests. An empty test list must fail, or pytest runs the whole suite.
- `$BEACON_CANDIDATE` starts empty: write `${BEACON_CANDIDATE:-$PWD}`. Never pipe pytest into `tail`: it hides the exit code. Use `grep`, not `rg`, and check behaviour or an anchored line, no broad pattern. Keep check scripts in `~/.ccbridge/briefs/checks/`; a verify that runs a worker's tests uses a temporary `HOME`.
- Make a repository's pre-merge check the last verify.
- In a `test_env` repository verifies use `ccbridge test -- ...`, a subset fitting `verify_timeout`.
- Limit 100 s; raise: `ccbridge config <full task id> verify_timeout=<s> --why "..."`.

## short-path
nodes: orchestrator, app
step: spec
- A very small change (one clear spot, one check) goes by `ccbridge task new --small --title "<title>" --do "<what to change>" --verify "<command>"`; the check must fail on today's code.
- By itself it takes the local model first, else sonnet, and retries once with sonnet. You check the result; no separate review, unless it outgrows `small_max_lines` or `small_max_files` or touches a risk path.
- Lab work, untrusted files and REQs take the normal path. There name `--model`, `--model-why` by the table (`ccbridge rules show models`). Opus: `--opus-for`; 2 failed sonnet rounds take it alone; a review in doubt is opus. In an A/B experiment give reviews, docs, research, design and security work `--no-ab`.
