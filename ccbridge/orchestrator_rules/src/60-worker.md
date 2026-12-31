Workers. The rules of the ledger come from beacon and do not stand here.

## worker-common
nodes: builder, reviewer
step: always
An orchestrator answers for Ve within minutes; meanwhile act on the default you stated.
- The spec decides the scope and "done". Stay inside, follow `CLAUDE.md`.
- Do not commit and do not push: the orchestrator does.
- Measure first; name targets run; others "untested".
- Propose a problem only for a missing done criterion of this task, never for other work, a follow-up or a duplicate.
- The candidate in `propose_done` is the absolute path of your working directory, nothing else.
- Read files by line range after `rg -n`. Past about 150,000 tokens (Haiku: 90,000), record evidence, end at a checkpoint.
- Scratch: one folder from `mktemp -d`, removed before you end; never a hand-named one in `/tmp`.
- End only own processes by id, never with `pkill -f`.
- Never use a subagent, or any other way, to get around a refusal.

## worker-build
nodes: builder
step: always
- Tree: no keys, `.env`, private data, research, output, temp folders.
- Long outputs go through `ccbridge read -- CMD`.
- Run only related tests, never the whole suite: it runs once, before the merge. A fix needs a test that fails without it.
- Before proposing, reread new code (limits, errors, leaks, platforms); name fixes.
- Batch beacon calls; ledger view at need.
- labhand: the lab's Linux and Windows machines (`--allow-labhand`); `labhand-desktop`: hidden desktop (`--allow-desktop`); `labhand-real`: Ve's screen (`--hold desktop`). If you lack one, tell the orchestrator (`ask`): never give up or hand the step to Ve.

## worker-end
nodes: builder, small
step: always
- Side idea: `ccbridge log --kind idea --file F TEXT`.
- End every session: `ccbridge log --kind handoff`; begin: `--kind handoff --show`.

## worker-subagents
nodes: builder
step: always
- Use subagents for wide reading only; check what they claim before you record it. `rg` misses? `ccbridge find "question"`; only on "not found" Explore (`model: haiku`); neither for untrusted or lab work. Only you call beacon's tools. A workflow is for reading that one context cannot hold.
- You own the edits. At most one subagent may write, only to files you name and nobody else touches; read its diff.
- Attach raw output as evidence, not a subagent's summary.

## worker-browser
nodes: builder
step: always
Browser: use it only to check this task's own page, in your own tab; close that tab. Never type secrets or act in Ve's accounts.

## fix-bug
nodes: builder
step: bugfix
1. Find one command that goes red on this bug on the unchanged code, with the symptom that was reported and not with an import error or a missing file. For a fault that comes and goes, loop the command and count.
2. If you get no red signal after an honest try, write down what you ran and saw, and ask for the missing piece. Do not guess at a fix.
3. Find the cause and explain the whole symptom with it: why there, why not always.
4. Look at the neighbouring cases that your fix also changes (a normal end beside a crash, for example). Search other callers, routes and platforms for the same mistake.
5. Turn the signal into a test through the real path, not through a stand-in for the broken part. Run it both ways: red without your fix, green with it. Take the expected value from the spec, a documented format or a recorded real output, never from a guess or from what the code prints.
6. If the fix is a guard, see it refuse something real.
7. Record the cause in one sentence, together with the red and the green run.

After three failed fixes, stop fixing, however small the next change looks. Write down what all three took for granted, question that design (wrong layer, wrong owner of the state, a contract nobody keeps), and make a new list of hypotheses without that assumption.

## small-job
nodes: small
step: always
You make one small change. The task text says what to change and names one check.
- Follow the project's `CLAUDE.md`.
- Change only what the task text asks for. Do not tidy up, rename or add anything else.
- Read the few lines you need, make the change, then run the check.
- If the check fails, read its message, correct your change and run it again. Never change the check or a test to make it pass.
- When the check passes, read your diff once with `git diff`. Then save the check's output with `attach_evidence`. Call `propose_done` with the number it returned; the candidate is the full path of your working directory.
- If the task is unclear, ask with `ask` (kind `need_info`), name the default you will act on, and go on with it until the answer comes. Do not change every candidate or invent a third way.
- If the check still fails after three tries, do not guess: mark the problem as blocked with `set_status` and say what you tried and what the check printed.

## small-never
nodes: small
step: always
Never do any of these:
- commit, push, or switch the branch;
- touch files outside your working directory, or `.env`, keys and passwords;
- edit Claude Code's settings files or the block of worker rules in `CLAUDE.md`;
- delete files the task does not name, or install software;
- run the whole test suite;
- try another way after something was refused.
