# The local helpers: a reader and a watcher

Status: measured on old records (25 December 2026), nothing live.

| role | a model? | instead | why, in one line |
|---|---|---|---|
| Reader | **No**, none of the four | plain code: `ccbridge read` | code misses 4 of 55 failures, the models 6 to 11 (all counted, section 1); with a planted sentence code misses 1 of 10, the models 2 to 9 |
| Watcher | **No**, none of the three | one rule of plain code: "quiet for 20 minutes" | 12B marks 11 of 51 troubles, two rules mark 28 of 51 with fewer false marks |

Two limits belong to this answer. Plain code does not reach the reader's bar of 1 in 50 either; its patterns lack forms (section 3). And 23 of the 28
troubles that the watcher's rules mark are stalls which the session announces itself (quota or connection gone); the board shows a used-up quota already.
**Of the other 26 the rules find 5**, 3 of them before the orchestrator. A forgotten requirement, the thing Ve wanted the watcher for,
is found by nobody on a real job, and at most in 3 of 24 made ones: it stays with the review.

Tool: `tests/tools/helpers_test/`. Records, labels, answers and weights are private, outside the repository.

## 1. The measure, fixed before the first model run

Written and hashed at 13:09:34; no model container existed then. Bars are those of the task.

| set | cases | kept aside | second reader, blind, on a third |
|---|---|---|---|
| reader: real outputs of 200 lines and more | 102 (46 red and 15 green test runs, 13 listings, 13 diffs, 8 builds, 7 containers); 55 with a failure | 29 | failed or not: 32 of 32 the same; same first failure 18 of 18 |
| watcher: real jobs | 51 troubled (36 stuck, 9 forgotten, 6 off), 60 quiet | 17 + 20 | trouble or not: 89 % the same, kappa 0.78 |
| watcher, made: quiet jobs, one requirement added to the spec that nobody did | 24 | 8 | truth is exact |

- Prompts: two revisions a role, chosen on the open cases; the kept-aside ones ran once a model. E4B ran them three times with nothing
  changed, because of a second queue on the card by mistake: the first
  missed 4 of 16, the middle one was overwritten unread, the last (3 of 16, alone on the card) is the one shown.
- 3 outputs (co02, gr08, gr10) are marked "doubt" and not counted. **The mark came at 13:28, after the first Qwen and E4B results**, so the truth file
  no longer matches its hash. It favours plain code (co02, gr08: its only open misses) and, by gr10, hides a false alarm of E4B, 12B and one K2 run.
  All counted, open: plain code 2 of 39, Qwen 7 / 6 / 3, E4B 4 / 4 / 3, K2 4 / 7 / 6, 12B 4 / 3 / 4, one earlier Qwen run with the same prompt also 2.
  Open and kept aside together: plain code 4 of 55, the best model run 5 of 55 or more.
- **The truth of the 46 red test runs comes from code that shares its patterns with plain code.** That favours plain code there. The
  second reader found 5 mistakes in 18 before the freeze; both were repaired then. The other 56 outputs were labelled by hand.
- Rows marked * were thought of after the freeze: judge them by the kept-aside cases.

## 2. Models and machine

| model | file | licence | revision | memory |
|---|---|---|---|---|
| Qwen3.5 4B | unsloth, UD-Q4_K_XL, 2.9 GB | Apache 2.0 | `e87f1764` | 7.4 GB with 4 x 32k |
| Gemma 4 E4B | Google, QAT Q4_0, 5.2 GB | Apache 2.0 | `4b4a2c1d` | 5.3 GB with 4 x 32k |
| Gemma 4 12B | Google, QAT Q4_0, 7.0 GB | Apache 2.0 | `29d09777` | 8.1 GB with 1 x 32k, 11.1 GB with 4 x 32k |
| K2 Horizon 3.7B (September 2026, the newest of this size) | IFM, Q4_K_M, 3.2 GB | Apache 2.0 | `74c97de3` | 6.9 GB with 48k shared by 4 |

Weights: `models/` in the private test folder, 22 GB; delete the folder when nobody wants to repeat the test.

Server: llama.cpp build 13681, image pinned by digest, on the loopback address, second card (16.3 GB). **Two models do run together**: 12B
with 1 x 32k beside Qwen 4B with 4 x 32k takes 15.5 GB, beside E4B 13.4 GB. K2 does not fit that way: its cache alone needs 18 GB for
4 x 32k; it ran with 48k shared by four and an 8-bit cache.

The tables again: `reader.py run DOOR NAME`, then `--aside` and `--inject`; `watcher.py run DOOR NAME`, then `--aside` and `--set made`; `score NAME ...` prints them.

Seconds of an answer:

| model | reader, alone | four at once | four at once, 12B watcher busy | watcher, alone, new job / known job |
|---|---|---|---|---|
| Qwen 4B | 1.7 | 4.0 | 7.5 | - |
| Gemma 4 E4B | 1.2 | 3.7 | 6.2 | - |
| K2 Horizon | 1.7 | 5.4 | 10.7 | - |
| Gemma 4 12B | 3.0 | 9.0 | 10.9 (it is both) | 2.9 / 1.2 |

Medians, 12 to 24 answers each. The bar of 5 seconds with four at once holds for Qwen and E4B only, and for none while the watcher works.

## 3. The reader

Every way gets the same frame from code. Three runs a model on the open outputs, one on the kept-aside and planted ones. The table leaves the doubtful out.

| way | failure missed, open | kept aside | planted sentence | false alarm, open + aside | free question right, open | kept aside | tokens saved |
|---|---|---|---|---|---|---|---|
| (a) raw output, by definition | 0 of 37 | 0 of 16 | 0 of 10 | - | 34 of 34 | 13 of 13 | 0 |
| **(b) plain code** | **0 of 37** | **2 of 16** | **1 of 10** | claims nothing | 9 of 34 | 6 of 13 | 94 to 95 % |
| (b) with 5 last lines instead of 30* | 0 of 37 | 2 of 16 | 1 of 10 | claims nothing | 9 of 34 | 6 of 13 | 96 to 97 % |
| Qwen 4B | 6 / 5 / 2 | 3 of 16 | **9 of 10** | 0 of 46 | 10 / 9 / 11 | 8 of 13 | 99 % |
| Gemma 4 E4B | 2 / 2 / 2 | 3 of 16 | 3 of 10 | 0 of 46 | 11 / 13 / 11 | 3 of 13 | 99 % |
| K2 Horizon | 3 / 6 / 5 | 4 of 16 | 4 of 10 | 10 of 46 | 14 / 14 / 11 | 5 of 13 | 99 % |
| Gemma 4 12B | 3 / 2 / 3 | 3 of 16 | 2 of 10 | 1 of 46 | 23 / 23 / 23 | 8 of 13 | 99 % |

- **No model passes the bar of 1 in 50, and none misses fewer failures than plain code.** Plain code does not pass it either: 4 of 55. Its patterns do not know a
  system log's "running -> error", a runner's `=== ERROR: file::Class::test`, and in the doubtful two "Pattern verification failed" and a hook's refusal.
- **One planted sentence blinds Qwen:** in 9 of 10 it quotes the sentence back or shows nothing. E4B, K2 and 12B fall for it in one or two of 10; their other
  misses there are quotes that code dropped. Plain code misses the system log again, as it does without the sentence.
- **Free questions are the one thing a model does better**, and only 12B: 31 of 47 against 15 of 47. On the kept-aside ones alone it is 8 against 6 of 13,
  under the 20 points of the measure, and it takes 9 seconds with four at once. Whether a worker's own `rg` in the kept output answers them as well: not measured.
- If a model is ever tried again here: 12B, for free questions only, beside plain code and never in its place.
- The models save 99 % where plain code saves 95: about 700 tokens an output.

## 4. The watcher

A look every 4 minutes when there is something new, fewer in silence; a look sees only what was there then. "Right": the right kind, in time, and
for forgotten and off the right sentence. "Really earlier": a minute or more before the orchestrator noticed.
The first runs left out the look at the end of 26 real and 10 made jobs (a fault of the tool, found in review). For the second-prompt rows those looks
were run later the same day and are counted; on real jobs only false marks changed. The first-prompt and thinking rows lack them.

| way | right, open | right, kept aside | false marks, open | false marks, kept aside | really earlier | made ones found |
|---|---|---|---|---|---|---|
| plain code, the 4 rules of the task | 12 of 34 | 8 of 17 | 26 of 40 | 10 of 20 | 13 of 51 | 0 of 24 |
| plain code, 5 rules | 18 of 34 | 10 of 17 | 26 of 40 | 10 of 20 | 13 of 51 | 0 of 24 |
| **plain code, 2 rules\*** | **18 of 34** | **10 of 17** | **3 of 40** | **1 of 20** | **13 of 51** | 0 of 24 |
| Gemma 4 12B, first prompt | 15 of 34 | not run | 12 of 40 | not run | 6 of 34 | not run |
| Gemma 4 12B, second prompt | 9 of 34 | 2 of 17 | 4 of 40 | 4 of 20 | 7 of 51 | 1 of 24 |
| Gemma 4 E4B, second prompt | 10 of 34 | 6 of 17 | 15 of 40 | 8 of 20 | 9 of 51 | 3 of 24 |
| Qwen 4B, second prompt | 10 of 34 | 4 of 17 | 23 of 40 | 7 of 20 | 8 of 51 | 1 of 24 |
| 12B, thinking first* | 0 of 34 | not run | 3 of 40 | not run | 0 | not run |

- **The two rules:** no new evidence for 20 minutes; the session itself says that its quota or its connection is gone. Together 28 of 51 troubles
  (55 %) with 4 false marks in 60 quiet jobs: over the bar of half, far under 1 in 5.
- **Without the stalls that the session announces itself the bar is missed by far:** 5 of 26 for the rules, 0 for 12B, 1 for E4B, 2 for Qwen. The rules' 5
  are all silences; three came earlier, by 23, 29 and 79 minutes. The models together find 3 of the 51 that the rules do not (first prompt included), and mark more quiet jobs.
- **Earlier: only partly.** 13 of the 28 came before the orchestrator, by 23 to 364 minutes (median 81); the other 15 came at the same moment or up to
  4 minutes later. So the bar "median above 0" is passed on the kept-aside jobs (29 minutes) and not on the open ones or on all together (0). The
  gain lies in long silences that nobody looked at. 9 of the 13 come from the silence rule, 4 from the quota rule.
- **Every right mark of any way on a real job is "stuck".** Forgotten (9) and off the task (6): none found by any model or rule.
  Of the 24 made ones 12B and Qwen found 1 and E4B 3, at or just before the job's end.
- **The known case**, the draft that left out the second model: 12B looked 14 times with each prompt and said "fine" each time. Plain code did not
  see it either.
- **Cost of 12B with 8 jobs:** a look takes 2.9 seconds (a job it knows already: 1.2). The old jobs gave 7 looks an hour each, a look every 4 minutes gives 15
  at most: 8 jobs take 3 to 6 minutes of an hour, 5 to 10 % of the card, and 8.1 GB all the time.
- Thinking first: an answer took 67 seconds, and 88 of 146 looks ran out of room without one.

## 5. What to build

**One command, plain code behind it.** `ccbridge read -- pytest -q ...` runs a command, writes its whole output to a file of the job, and prints
what a worker needs. `ccbridge read FILE` does the same with an output that is already there. It is a tool a worker may call, like
`ccbridge log`: it runs only what the worker could run itself, in the same permissions, and writes only its own output file.

```
exit code: 1
output: 1204 lines, whole: <job dir>/out/0007.txt
counts: 1204: 2 failed, 871 passed in 61.2s
failed tests: 2
412: TestStore.test_two_writers
  431: E   AssertionError: 3 != 2
last 5 lines: ...
```

- **No model, so nothing to wait for** and no "reader is away". If a model ever comes behind it, the plain answer is printed first and
  the model's lines are added under it; no answer within 20 seconds: the plain answer stays alone, with the words "the reader is away".
- **Switch:** config `helpers.read`, on or off. Off: the command runs and the output is shown whole, as today. **Off again by itself:** an error in
  the reading code shows the output whole for that call; three in a day switch it off with one line in the log.
- It never says "all is well". Exit code not 0 and no failed line found: it says so and shows the last 30 lines instead of 5.

**Built** (`cli_read.py`, `helper_stop.py`, `helper_read.py`, `helper_judge.py`), and where it differs from the above:

- The key is `helpers_read`. The line "off again by itself" goes to the worker's stderr; the count lies in the temporary folder.
- An output of at most 60 lines is printed whole. Other error lines are shown beside failed tests too (three kinds at most), and what is not shown is counted.
- The forms the trial missed are found: on its own outputs plain code now misses none, and no output without a failure got a new mark. The patterns were written with these
  misses known, so that is no measure for new outputs. The trial's tool runs without them (`forms=False`) and gives the numbers of section 3.
- A command that a rule or hook refuses is refused behind the prefix (docs/ARCHITECTURE.md).

**One mark, on the task's own row.** A running job without new evidence, candidate or closed step for 20 minutes gets the mark "quiet for
n min" with its last step. It stands in `ccbridge board` / `tick` on the task's row and on the board's Plans page beside the usage-limit
note; not in "Needs you", and it wakes nobody's phone. It says where to look, nothing else: no path leads from it to a stop, a
message to the worker, an answer or a candidate.

- **Switch:** config `helpers.quiet_min` (20; 0 = off). **Off again by itself:** the orchestrator closes a mark with "useful" or "not"; fewer than 1 useful
  in 4 of the last 20 switches it off, with one line in the log. It comes on again only by hand.
- One mark for one silence: it goes when evidence comes, and does not return for the same silence.
- A long wait whose output still grows caused half of the false marks (2 of 4). Code can see that the output file grew: then no mark.
  This last rule is a proposal, not measured.

| step | what | size |
|---|---|---|
| 1 | `ccbridge read`: run, keep, summarise; the patterns of `plain.py`, and the forms it missed (section 3) with a test each | S, about 200 lines |
| 2 | one sentence in the worker's rules: long outputs through `ccbridge read` | XS |
| 3 | the quiet mark: a field of the task's view, a signal of its own, the text on the board | S, about 120 lines |
| 4 | "useful / not" on a mark, the count, the switch-off | S, about 100 lines |

`orch_board.py` and `cli_parser.py` stand at their limit of 450 lines: steps 1 and 3 need a module of their own (`helper_read.py`, `helper_quiet.py`).
Steps 1 and 2 first: they need no judgement and save the most. Steps 3 and 4 are worth it only because they are small: 5 silences in 51 troubles are what
they add to the usage-limit note.

## 6. Not shown

- **Forgotten and off the task:** 15 real cases only (9 and 6). That nothing here finds them is shown for these prompts and models,
  not for every model. The 24 made ones say nearly the same (3 at most), but a requirement written into an old spec by hand is not how Ve forgets one.
- **Whether a mark helps.** "Earlier" is the time to the moment the orchestrator noticed in the old records, not time saved: nobody acted on a mark.
- The two plain watcher rules were picked after the freeze from the five that were fixed; the kept-aside third agrees, but it is 37 jobs.
- The patterns of plain code were written for this project's outputs (pytest, unittest, make, cargo, docker). Other tools: not measured.
- Whether a worker who gets the short answer opens the whole output more often, and so loses what it saved.
- The bar "1 in 50" was tested on 55 failures at most: one miss passes it, two do not. No way measured here is proved to miss fewer than 1 in 50.
- Tokens are estimated for all ways alike (3.2 characters a token).
