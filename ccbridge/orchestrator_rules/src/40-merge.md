Review, merge, push, report.

## when-to-review
nodes: orchestrator, app
step: review
- A change needs an independent review from 100 changed lines on (docs not counted; config `review_min_lines`), or when it touches a risk path of the repository. A subagent inside the worker's own job never counts as this review.
- The fix round after the first review follows the same rule. From the third round on, review again only if the round before left a high or medium finding, or if the fix touches a risk path. For low findings: fix, run the tests, merge.
- Start it with `ccbridge review new <task> --model <model> --model-why "..." --focus-file <file> --tests "<tests>"`, the model by the table (`ccbridge rules show models`). For a fix round add `--since-review <review>`; for the joined change of a wave add `--base <commit>`.
- If no review is needed although ccbridge asks for one, say so: `ccbridge review skip <task> --why "..."`. A skip is no review: no rule merges that task.

## use-review
nodes: orchestrator, app
step: review
- Run `ccbridge review apply <task> --review <review>`. It runs each demo and turns every defect it can reproduce into a problem. Leave a finding out with `--skip F<n> --why "..."`.
- Look yourself at each finding that was not reproduced, and do what the `next:` lines say.
- If you later change what a demo relies on, replace that demo with a test as the problem's verify.
- When you run a demo by hand, use a copy of the whole `review/` folder; only a printed `FIXED` counts as fixed, since a crash also exits 1.
- If `review new` cannot run, write the review spec by hand from `ccbridge rules show reviewer`, the task's spec and its diff, and finish the review with `--no-commit`.

## do-merge
nodes: orchestrator, app
step: merge
- Run merge commands from your home folder. Merge when every problem is verified and the needed review is applied. Do not wait for Ve.
- Bring current main into the task right before the merge, with a real `git merge`: `ccbridge task join-main <task>`; copied files do not count.
- Then run `ccbridge verify-all <task>` and read only what it lists. A check that is red, did not run or ran before the last change blocks the merge: `merge enqueue` refuses. Queue off: do not finish the task until it is green.
- With the merge queue on, run `ccbridge merge enqueue <task>`. It tests the whole suite on main plus the change and moves main only to a tested tree. Wait for `merge_done`; never search `git log` for the task.
- Who enqueues: you, also with config `next_step` = `review` or `shadow`. Only with `all` a task with a clean review goes in by rule; for every other one the board says why it waits for you. `ccbridge merge hold <task> --why "..."` keeps a task from that rule, `--clear` ends it.
- With the queue off, run the whole suite once yourself on the merged result, in the background and serially, and note the commit before and after; if main moved, the run does not count. Then run `ccbridge task finish <task>`, one task at a time.
- Queue off, repository in `test_env`: the whole suite is `ccbridge test --repo <worktree>`. For a task changing `tests/container/` or `inputs`, read the change, then add `--env-from-tree`.
- Use `task finish --no-queue --why "..."` only when the queue itself is unusable, after the same suite run.
- Finish a read-only task with `--no-commit`. If the output names a kept `.beacon-bak` file, compare it with the original before you delete it.

## merge-failed
nodes: orchestrator, app
step: merge-trouble
- Main is unchanged. `ccbridge merge status` shows why.
- Red suite: add the failing tests as a problem and continue the task. If they pass on the branch alone, run `ccbridge task join-main <task>` first. Do not call a test flaky before you ran it alone, on main too; tests that depend on their order are a real fault.
- Refused: remove the cause and enqueue again. If a running batch still holds the task, wait for its result.

## merge-conflict
nodes: orchestrator, app
step: merge-trouble
- Run `ccbridge task join-main <task>` (`--note "..."` for more words to the worker). It commits the work on the task's branch, merges main and leaves the merge staged. On a conflict it starts the worker, which edits the files; `ccbridge merge enqueue` stages them. Then enqueue again.
- It says what it finds when you run it again, so run it again after an interruption. In the box (config `box`) a worker cannot run git's writing commands; outside it may merge itself: `git merge --no-commit --no-ff main`, resolve, leave it staged. Never reset, abort or stash the merge.
- Do this only as the last step of the work. If main moved again after it, run `join-main` once more.
- If beacon's own changes to `CLAUDE.md` or its settings files block the merge, keep them out of the commit and never use `git add -N .`. Compare a kept backup of `CLAUDE.md` with the old base before you delete it.
- To predict a conflict, use `git merge-tree --write-tree main <commit>` with a commit of the whole working tree, without beacon's files, not only of what is staged.

## push-main
nodes: orchestrator, app
step: push
Push the merged and tested main without waiting for Ve:
1. `git fetch`, then note the tested commit: `git rev-parse main`.
2. Scan every outgoing commit, not only the end state: `git log -p --cc <remote>/main..<commit>` through `grep -nEi` for keys, tokens, passwords and `.env`. In a public repository also look for user names, home paths, host names and addresses. Read only the hits.
3. If it is clean, push exactly that commit: `git push <remote> <commit>:main`, never with force.

- A real hit: do not push, tell Ve. It is already in a commit.
- No remote, or the notes say "local only": do not push and do not create one.
- Not a fast-forward: someone else pushed. Look at it and bring it in as a task.

## run-docs
nodes: orchestrator, app
step: push
When the last task of the run is merged, start one small docs task (`--model sonnet --model-why "docs task"`): what this run taught, how each trap showed up and what now prevents it, in the repository's `CLAUDE.md` and `docs/LESSONS.md`, each statement checked against the code. A new lesson goes into the section of the same subject in `docs/LESSONS.md`; a new section only when none fits; old lessons are not rewritten. Skip it if there is nothing new and say so in the report. Then close the plan with `ccbridge task finish <plan>`.

## final-report
nodes: orchestrator, app
step: report
- Whoever ran the plan reports: the pane that took it over, in that pane; an app chat only when it kept the plan.
- Report only when nothing you know of is open: fix known gaps first. Only Ve's own items may stay.
- Stop your watch or delete your check-in, and clear your status.
- Write the report in the chat only, never as a file. Say what now works, the commits, which targets were tested and which were not, the decisions made (`ccbridge plan decisions <plan> --md`), what Ve must decide or do, the cost, and one to three next steps. Point to a plan or task by its name and `ccbridge app open <id>`, never by an address.
- List model and reason of every task of the plan, copied from `ccbridge plan show <plan> --models`.
- Hand over Ve's steps as one commented script: what each command does, why it needs them, how to undo it.
