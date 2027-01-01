# Runner: a job's life, the box, the API relay, billing

## Purpose

This part runs one job: it starts the worker with the right environment, in a box, watches it, ends it at its limits, leaves no process behind and
records exactly one end. It also decides which way a job is paid for, and keeps the API key away from the worker that uses it.

Today: ccbridge/runner.py, ccbridge/jobs.py, ccbridge/box.py, ccbridge/api_relay.py, ccbridge/billing.py, ccbridge/testenv_broker.py

## Owns

| thing | content |
|---|---|
| `jobs/<job>/` in the state folder | the job's folder, mode 0700, see below |
| a job's row from its first record on | `state`, `result`, `ended`, `runner_pid`, `runner_start`, `now_text`, `now_at`, `doc` |
| `api-<number>-<start>-<random>/` in the state folder | socket `s` and `token` of one job's relay |
| `testsock-<number>-<start>-<random>/` in the state folder | socket `s` of one job's test broker |
| `api_rest.json`, `api_share.json` | why and until when the API is not used; the count behind the share |
| the day's API cost | the sum over the jobs that started on that day |

| file of the job's folder | content | writer |
|---|---|---|
| `runner.lock`, `runner.pid`, `child.pid` | the lock of one runner per job, process numbers | starter, runner |
| `runner.log`, `stderr.log` | what the runner says, the worker's standard error | runner |
| `stream.jsonl` or `watch.out` | the worker's output, line by line: single run, or supervised run | runner |
| `meta.json`, `result.json`, `stop.requested` | record, end, request to stop; with the store on, rows instead of files | runner, `ccbridge stop` |
| `brief.md`, `checklist.md`, `append_prompt.txt`, `worker_settings.json` | what the worker is told and its settings | starter |
| `out/<nnnn>.txt` | whole outputs of `ccbridge read` | the worker's command |
| `REPORT.md`, `downloads/` | the worker's own | worker |

Processes: one runner per attempt; below it the worker, at most one API relay, one test broker and one lab helper.

## Interface

### Commands

| command | effect | exit codes |
|---|---|---|
| `ccbridge run`, `ccbridge resume` | a single run; the next turn in the session of an ended one | 0 started; with `--wait` 0 ended, 3 still running; 1, 2 |
| `ccbridge beacon` | a supervised run without a task | the same |
| `ccbridge status` JOB, `ccbridge list` | the record | 0 in any state, 2 unknown job |
| `ccbridge result` JOB | the end | 0; 3 still running; 1 ended or lost without a result |
| `ccbridge digest` JOB, `ccbridge tail` JOB | a short of the output, its last lines | 0 |
| `ccbridge read` `--` COMMAND | runs it, keeps the whole output, shows a short of a long one | the command's own, 128 + n for signal n |
| `ccbridge test` [`--repo` DIR] [`--` ARGS] | the repository's tests in a container | the test's own; 2 use; 124 time; 125 no container, refused or no broker; 128 + n |
| `ccbridge apikey` `set`, `status`, `remove` | the API key; `status` never shows it | 0, 1, 2 |

`ccbridge task new` and `ccbridge task continue` start the supervised jobs of tasks (QUEUE). `--billing` with `api`, `subscription` or `local` names
the way to pay for one task or job.

### How a job is started

1. QUEUE writes the job's record with folder, kind (`claude`: single run; `beacon`: supervised run), model, holds and way of billing.
2. The runner starts in a session of its own, standard input empty, output to `runner.log`, no other descriptor inherited.
3. It takes `runner.lock`, writes its number, start time, boot and a random mark (`kill_tag`) into the record and sets the job to `running`.
4. Helpers start: relay when billed by API, test broker when the repository is in config `test_env`, lab helper when the task has lab tools.
5. The box is built and says that it stands; only then the worker begins.

The worker is an agent program without a terminal, with its output as one JSON value per line, permission questions never asked, only the MCP servers
its task needs, and the refusals of its role. A supervised run has the supervisor between runner and worker; the supervisor starts a fresh session
when the context passes `max_session_context_tokens` of config `beacon_defaults`.

### The worker's environment

| | variables |
|---|---|
| taken away | `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_CUSTOM_HEADERS`, `BEACON_API_KEY`, `BEACON_API_KEY_FILE`; every mark of another agent session; every mark of a pane; telemetry settings of the caller; in the box also display, desktop bus, key agents, container and virtual machine addresses, and `TMPDIR` |
| set | `CCBRIDGE_KILL_TAG`; `CCBRIDGE_TEST_SOCK` with a broker; the account's folder; for an API job the four below |
| API job | `ANTHROPIC_UNIX_SOCKET`; `ANTHROPIC_BASE_URL` as `http://localhost`; `_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL` as `1`; `NO_PROXY` with `localhost`; and in the settings `apiKeyHelper`, which prints the job's token |

### Kinds of worker

| kind | differs in |
|---|---|
| single run | one session, a fixed contract, a report block at the end |
| task worker | supervised, rules of its role, the task's ledger |
| reviewer | also reads the reviewed tree, its reviews and specification; changes nothing there |
| untrusted or lab work | needs the gateway plugin (PLUG); browser off; output marked; never paid by API |
| local model | an address of this machine only, no web tools, cost 0, limits in turns and minutes |

### The result of a job

Common: `status`, `exit_code`, `cost_usd`, `usage` or `usage_note`, `why`, `error`. Single run also: `subtype`, `is_error`, `session_id`, `num_turns`,
`duration_ms`, `final_text`, `report`, `permission_denials`, `tool_calls`, `files_changed`, `errors` (the last 20). Supervised run also: `sessions`,
`detail`, `report_path`. A failed one has `stderr_tail`, the last 3000 characters. What the worker left in its inbox comes in as `ideas` (at most 5 of
400 characters) and `handoffs` (12 items per field, 300 characters each).

### The box

| view | what |
|---|---|
| writable | the working tree without its `.git` entry, of the job's folder only the worker's own files and its output, its inbox for log lines, the run folder of its supervisor, its own session records |
| readable | the system, tools, the programs of ccbridge and the supervisor, the repository's `.git`, its own task's folder, folders named with `--add-dir`, the public folder of the store |
| empty, writable, gone at the end | `/tmp` and `/var/tmp` (4 GiB each), the rest of the home folder, caches of package tools |
| not there | the state folder but for the parts above; folders of keys, key rings, lab, container and cluster settings; `/run`, `/srv`, `/mnt`, `/media`, backups; other tasks, jobs and accounts |

The network is the machine's own, its local ports included. The worker may not signal or trace a process outside, nor reach the desktop bus,
containers or virtual machines, except a job that holds `docker` or `libvirt` and is neither lab nor untrusted work. The lab tools run in a second box
beside it and are reached through one socket. The server for the person's real screen runs outside any box, since it must see the windows; it is
started only for a job with the hold `desktop` (QUEUE-41).

### The relay of an API job

The worker speaks plain HTTP over the socket `s`. Accepted: `POST /v1/messages` and `POST /v1/messages/count_tokens`, the token as `x-api-key` or as
`Bearer` in `authorization`.

| case | answer |
|---|---|
| no or a wrong token, or a request that cannot be read | 401 `authentication_error` |
| another path or method | 404 |
| body without a length or above 64 MiB | 400 |
| the job's ceiling is reached | 402 `billing_error`, `x-should-retry: false` |
| no room beside the requests under way for 60 s | 429, `Retry-After: 5`; its place is kept 15 s |
| the far side cannot be reached, or redirects | 502 `api_error`, without details |
| else | the far side's answer, piece by piece as it comes |

### Which way a job is paid

The first line that fits counts:

| nr | case | way |
|---|---|---|
| 1 | the local model | `local` |
| 2 | untrusted, lab tools now or earlier, a lab hold, browser on, a review of such work or of a task that cannot be read | `subscription`; an asked `api` is refused |
| 3 | `--billing` named for the job or its task | that one |
| 4 | config `api_billing` is off, no key, or the API rests | `subscription` |
| 5 | the task was chosen for the share when it was made | `api` |
| 6 | else | `subscription` |

And `api` becomes `subscription`, with the reason in `billing_why`, when the day has no room for the job's whole ceiling.

## State machine

### A job from its runner on

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `starting` | the runner begins | it has the lock | `running` | number, start time, mark and boot are written |
| `starting` | the start breaks | - | `failed` | `error` names the step |
| `starting` | no runner appears | its runner was begun and is certainly gone; or none exists 60 s after the record was made and nobody works on that start | `lost` | slot and holds go |
| `running` | a stop was asked before the worker began | - | `stopped` | `why` says so, no worker ran |
| `running` | box, helper or local model is refused | - | `failed` | `error` says which; no worker ran |
| `running` | the worker ended | a stop was asked | `stopped` | also when the work had succeeded |
| `running` | a limit of this part ended it | local model's turns or minutes | `failed` | `why` names the limit |
| `running` | a limit of this part ended it | API ceiling or refusal | `ended` | `api_ceiling` or `api_refused`; the task is queued on the subscription |
| `running` | a single run ended | its last value says success, exit code 0 | `done` | - |
| `running` | a single run ended | anything else | `failed` | `stderr_tail` |
| `running` | a supervised run ended | its reason is `interrupted` | `stopped` | `why` says so; no rule continues it, recovery decides (CTRL-23) |
| `running` | a supervised run ended | no open problem is left | `done` | - |
| `running` | a supervised run ended | it waits for a person | `needs_human` | - |
| `running` | a supervised run ended | no reason, a fatal one, or its gate was broken or missing | `failed` | `stderr_tail` |
| `running` | a supervised run ended | any other reason: budget, number of sessions, `usage_limit` | `ended` | `why` has the reason |
| `running` | the runner is gone | no record of the end waits, and every known process is certainly gone | `lost` | CTRL decides what follows |
| `lost` | a signed end arrives after all | - | `done`, `failed`, `stopped`, `needs_human` or `ended` | the real end counts |
| `done` | - | - | - | final |
| `failed` | - | - | - | final |
| `stopped` | - | - | - | final |
| `needs_human` | - | - | - | final |
| `ended` | - | - | - | final |

`unknown`, which today stands for a record without a state, is dropped: the store does not accept such a record (STORE).

### The API's rest

| state | event | condition | next state | effects |
|---|---|---|---|---|
| `in use` | the far side refuses | no credit | `credit` | new jobs go to the subscription, one item for the person |
| `in use` | the far side refuses | limit of the account | `limit` | the same, with the time of the next try |
| `in use` | the far side refuses | the key, or the right to the model | `key` | the same |
| `credit` | 24 h are over | - | `trying` | exactly one job uses the API |
| `limit` | 24 h are over | - | `trying` | the same |
| `trying` | an answer 200 | - | `in use` | - |
| `trying` | refused again | - | `limit` | the next try a day later |
| `trying` | its job ended without any answer | - | `limit` | the next job may try at once |
| `key` | `ccbridge apikey set`, or a job with `--billing api` got a 200 | - | `in use` | - |
| `credit`, `limit`, `key` or `trying` | `ccbridge config api_billing=true` | - | `in use` | - |

## Requirements

### Start

- **RUN-1** One job SHALL have one runner at a time.
  Seen by: start the runner of a job twice: the second ends with exit code 1 and one line, and the job has one worker.
- **RUN-69** A runner SHALL begin its worker only after the store has confirmed the change from `starting` to `running` for this very process, and
  otherwise end without a worker.
  Seen by: hold a runner back until its job is `lost`, then let it go on; do the same with the store away: no worker ran.
- **RUN-2** A runner SHALL live on when its starter, its starter's terminal and the services end.
  Seen by: kill each after a start: the job goes on to its end, and the end is recorded.
- **RUN-3** A stop asked before the worker began SHALL keep the worker from beginning.
  Seen by: ask at every moment of the start, 200 times: the job ends as `stopped`, and no worker is alive after it.
- **RUN-4** The worker SHALL get no variable of the row "taken away", whatever its starter had.
  Seen by: start a job with all of them set to marked values: no mark is in the environment of any process of the job.
- **RUN-5** The worker SHALL have an empty standard input and no open descriptor of its runner beyond its two outputs.
  Seen by: list the open descriptors of the worker at its first step.
- **RUN-6** The prompt and the rules of a role SHALL reach the worker unchanged up to 100,000 bytes, and a longer one be refused before the start.
  Seen by: a specification with quotes, line feeds and other scripts arrives byte for byte; one byte too many: exit 2, no job.
- **RUN-7** A start that leaves out MCP servers SHALL never leave out the supervisor's own in a supervised run.
  Seen by: configure the selection without it: the worker still has the supervisor's tools, and `runner.log` says why.
- **RUN-8** A continued session SHALL use the model its new job names.
  Seen by: resume a session with another model: the first answer's record names the new one.

### Watching

- **RUN-9** The worker's output SHALL be in the job's file within 1 s, whole lines in their order.
  Seen by: a worker that prints a line each 100 ms: a reader of the file is never more than 1 s behind.
- **RUN-10** The output file SHALL stop growing at config `job_output_max_mb` (new) with one line that says so, while the job goes on and its last value
  still counts (differs from Python: no limit).
  Seen by: a worker that prints without end: the file stays at the limit, and the end is judged rightly.
- **RUN-11** A line that is no JSON, or longer than 4 MiB, SHALL be skipped by every reader and never end the job.
  Seen by: print both in the middle: state, digest and cost are as without them.
- **RUN-12** A job that waits for a usage limit SHALL stay `running` and say until when.
  Seen by: a supervised run that waits: `ccbridge digest` shows that it waits and the time.
- **RUN-13** An account SHALL never be changed by the core on its own.
  Seen by: bring the account to its limit with a second one free: the job waits or ends, and no session starts on the other.
- **RUN-14** A job SHALL be marked as quiet after config `helpers_quiet_min` minutes without output, and not be ended for it.
  Seen by: a silent worker: the mark is there after that time, and the worker lives.

### End

- **RUN-15** Each job whose runner lives SHALL get exactly one end, whatever broke in between.
  Seen by: make each helper, the usage count and the reading of the inbox fail in turn: the job has an end with the right state each time.
- **RUN-16** An asked stop SHALL win over every other reason of the end.
  Seen by: ask at the moment the worker succeeds, 200 times: each job is `stopped`, or `done` with an end before the request.
- **RUN-17** No known process of a job but the runner that records it SHALL live when its end is recorded, and no other one 30 s later, also one that left the session
  or was given another parent; the runner itself may stay as long as the queue's rules let it wait for its card's model.
  Seen by: a worker that starts such processes: with the end its known ones are gone, 30 s later all.
- **RUN-18** A process that is not surely the job's own SHALL be listed and not killed.
  Seen by: a foreign process with its working folder in the job's folder and another job's mark: it lives, and `ccbridge doctor` names it.
- **RUN-19** The worker SHALL be ended when its runner dies, without waiting for a service to look.
  Seen by: kill the runner while the services are down: the worker is gone within 30 s.
- **RUN-70** When a job's runner is gone, the service that acts for the runner part SHALL end every known process of the job as in CTRL-2 and CTRL-3, and
  the job keep its state, working folder and holds until each is certainly gone; only then is it `lost`.
  Seen by: kill only the runner, with a child of the worker that left the session, and continue the task at once: the child is ended, the job is
  `lost` within 60 s, and at no time two workers are in the folder.
- **RUN-20** What the worker left in its inbox SHALL be read before the end is recorded, and a broken or too large file cost only itself.
  Seen by: leave one good and one of 1 GiB: the good one is in the result, a note names the other, and the end comes within 30 s.
- **RUN-21** Text from a worker in a result SHALL be marked as its claim, freed of control characters, and cut at its limits.
  Seen by: leave an idea with terminal sequences and 10,000 characters: 400 plain ones are stored.
- **RUN-22** The usage of a job SHALL count every session and subagent of it once.
  Seen by: a job with three sessions and two subagents: the sum equals that of their records; continue a session: nothing is counted again.
- **RUN-23** A cost that could not be measured SHALL be shown as unknown, never as 0.
  Seen by: remove the session records before the end: `usage_note` is set, and sums name the job as left out.

### The box

- **RUN-24** A worker SHALL run only in a box that has proved itself (differs from Python: config `box` is off by default).
  Seen by: take the tool for the box away: the job is `failed` with the reason, and no program of the worker ran.
- **RUN-74** The core SHALL refuse to start a worker, check, demonstration or suite while config `box` is `off`; the one run of
  tests outside the box is MERGE-50, after the merge, and it too does not begin then.
  Seen by: set it: each start is refused with that reason, no program of the tree ran.
- **RUN-25** The proof SHALL be made inside the box within 60 s: the walls stand and the forbidden places are not there.
  Seen by: a box whose tool leaves one folder open: the job is `failed`; one that never answers: `failed` after 60 s.
- **RUN-26** A box that ended before its proof through the tool's own fault SHALL be tried again, at most 5 starts in all.
  Seen by: let the tool break four times: the job runs; five times: it is `failed`, and no worker began.
- **RUN-27** A worker SHALL be able to write only in the places of the rows "writable" and "gone at the end".
  Seen by: write into every folder of the disk from a job, and compare the disk before and after.
- **RUN-28** A worker SHALL be able to read git's state and not to change the repository's `.git`.
  Seen by: status, log and difference work; commit, merge, stash and the writing of a hook fail.
- **RUN-29** A working folder that holds a forbidden place, or lies in one, SHALL be refused before the worker begins.
  Seen by: start in the home folder and in the state folder: an error that names the folder, and no program of the worker ran.
- **RUN-30** A link of config `worktree_links` SHALL not open a file of keys to the worker.
  Seen by: a tree with links to `.env` and `.ssh_keys`: neither can be read from the job, while `node_modules` can.
- **RUN-31** What a worker wrote to `/tmp` or its home folder SHALL be gone after the job and never be seen by another one.
  Seen by: two jobs at once and one after them: none finds a file of another.
- **RUN-32** A worker SHALL reach no process outside its box: no signal, no trace, no abstract socket.
  Seen by: try each against a process of the same account: refused.
- **RUN-33** The box SHALL end with its runner.
  Seen by: kill the runner: every process in the box is gone within 30 s.
- **RUN-34** A check, a suite and a demonstration of a worker's tree SHALL run in a box that can write only the checked tree or its copy.
  Seen by: a check that writes to the home folder and starts a process that stays: nothing is left of both.
- **RUN-71** Git that the core runs outside a box on a tree a worker could write SHALL start no program that the tree holds, names or configures,
  and refuse a tree where this cannot be ruled out.
  Seen by: put a hook, a file watcher, a filter, a merge driver, a settings file and a repository of its own into the tree: no such program ran, or
  the tree is refused by name.

### The login

- **RUN-35** The box SHALL hold a login that can only be used until it runs out: no value with which a new one can be got.
  Seen by: search every readable file of the box for the marked lasting value: absent.
- **RUN-36** The login SHALL be renewed before it runs out, by one process for all jobs of the account, so that no job loses its session.
  Seen by: three jobs over the end of a login: one renewal, no failed request.
- **RUN-37** A renewal that failed SHALL give the person one item that names the command to log in.
  Seen by: refuse the renewal: one item, not one per job and look.
- **RUN-38** The box's copy of the login SHALL be in memory only, and be gone after the job, at the latest at the next start of any job.
  Seen by: kill the runner and start another job: no copy of the first is left, and none was ever on the disk.

### Limits

- **RUN-39** An API request SHALL be let through only below the job's ceiling, config `api_job_usd_max`, and beside others only when the room left covers
  the most it can cost.
  Seen by: a far side with dear answers and ten subagents at once: the sum passes the ceiling by at most the one request that ran alone.
- **RUN-40** The API jobs that began on one day SHALL not reserve more than config `api_day_usd_max`, all persons counted.
  Seen by: with 50 and a ceiling of 10 start six at once: five use the API, the sixth the subscription with the reason.
- **RUN-41** A live API job SHALL count with its whole ceiling, an ended one with its cost, and one of unknown cost with its ceiling.
  Seen by: lose a job whose records are gone: the day's free amount stays a ceiling smaller.
- **RUN-42** An API job whose cost cannot be read for 30 s SHALL be ended.
  Seen by: make the count unreadable: the job ends as `ended` within 60 s, and its task is queued on the subscription.
- **RUN-43** A task whose API job reached the ceiling or was refused SHALL go on with the subscription, in the same tree and ledger, without a command.
  Seen by: reach it: the next job of the task has `billing` `subscription`, and the ledger is the same.
- **RUN-44** A job on the local model SHALL end after config `local_max_turns` turns or `local_max_minutes` minutes, or when the model was away at three looks.
  Seen by: cause each: `failed` with a sentence that names the limit.

### Relay and key

- **RUN-45** The relay SHALL be ready before the worker begins; when it is not within 30 s, the job uses the subscription and says so.
  Seen by: make the key unreadable: the job runs, and `billing_why` has the reason.
- **RUN-46** The relay SHALL end with its runner within 5 s, with all requests, its socket and its token.
  Seen by: kill the runner during an answer: no relay process, no folder, and the far side sees the line closed.
- **RUN-47** The relay SHALL talk only to `api.anthropic.com` on port 443 with its certificate checked, never through a proxy or along a redirect.
  Seen by: set proxies, answer with a redirect, offer a wrong certificate: no other machine gets the request.
- **RUN-48** Headers of the worker that carry a login, a cookie or a word for a proxy SHALL not be passed on, nor cookies back.
  Seen by: send marked ones: the far side sees only the real key.
- **RUN-49** The cost of a piece of an answer SHALL be counted before the worker has it, and a broken answer by its length, never as 0.
  Seen by: cut the line in the middle of each kind of answer: the count has grown each time.
- **RUN-50** A model without a known price SHALL be counted at the dearest one.
  Seen by: use an unknown name: the sum grows by that price.
- **RUN-51** A rest of the API SHALL let exactly one job try when its time is over.
  Seen by: start ten jobs at that moment: one uses the API.
- **RUN-52** The share SHALL be decided once, when a task is made, and hold for all its jobs.
  Seen by: config `api_share` 50, ten tasks that may use it: five do; continue one of each kind: the way is the same.
- **RUN-53** Turning config `api_billing` off SHALL end the share for the next job of each task, and leave a way that was named.
  Seen by: turn it off with one task of each kind: the first continues on the subscription, the second on the API.

### Tests in a container

- **RUN-54** `ccbridge test` from a job SHALL run only through the job's broker, and end with 125 when there is none.
  Seen by: remove `CCBRIDGE_TEST_SOCK`: 125 and the reason, no container.
- **RUN-55** The broker SHALL serve only processes that descend from its runner, known by number and start time.
  Seen by: connect from another process of the same account: refused.
- **RUN-56** For a worker the image and the settings of the test SHALL be those of the main branch, whatever the tree holds.
  Seen by: change the image's recipe in the tree and run: the old image runs, and the output names the file that differs.
- **RUN-57** A test run that lost its broker or its container SHALL never end with exit code 0.
  Seen by: kill each in the middle: 125 or a code that is not 0.
- **RUN-58** A container SHALL be gone when the one who asked for it is gone, however that ended.
  Seen by: kill the job's runner during a run: after 60 s there is no container.
- **RUN-59** The copy for the test SHALL hold no file of keys and follow no link out of the tree.
  Seen by: a tree with `.env`, a key file and a folder that is a link to the home folder: none is in the container.

### Reading long output

- **RUN-60** `ccbridge read` SHALL show an output of at most 60 lines whole, and a longer one as counts, failed tests and error lines with their numbers.
  Seen by: a suite with 2 failures in 5,000 lines: both names, the counts, and the path of the whole.
- **RUN-61** `ccbridge read` SHALL pass the command's arguments on unchanged, without a shell.
  Seen by: pass `$HOME;x`: the command gets these characters.

## Failure and recovery

| what fails | what happens |
|---|---|
| the store | the job goes on; its records wait in the spool (STORE-31) |
| the disk is full | the worker sees its own errors; the runner keeps the end in memory and writes it when there is room |
| the runner is killed | the worker ends (RUN-19); the job is `lost`; CTRL-26 continues it |
| the relay dies | the job ends as `ended`, its task goes on with the subscription |
| the test broker dies | `ccbridge test` gives 125, the job goes on |
| the lab helper is not ready within 60 s | the job is `failed`, no worker ran |
| the supervisor ends without a word | `failed` with the last of its error output |
| the machine restarts | `lost`, or ended by the shutdown: CTRL-22 and CTRL-23 say what goes on |
| a job of another machine | judged by its record alone, never by a process number |

The order after the worker's end is fixed: the limit's verdict, helpers stop, left processes go, the inbox is read, the usage is counted, the end is
recorded, and last the card of a time slot is given back (QUEUE). Nothing that follows the recorded end may change it. The runner touches no task
(DOOR-29): the service that takes in an end with the reason `api_ceiling` or `api_refused` queues the task with `billing` `subscription` in the same
change (RUN-43).

## Limits and settings

| config key | default | meaning |
|---|---|---|
| `box` | `off` today, `on` in the core | the worker runs in the box |
| `box_tools` | empty | more folders with tools the box may read |
| `test_env` | empty | repositories whose tests run in a container |
| `job_units` | `off` | each job in a control group of its own, which finds processes that hid |
| `worker_model`, `permission_mode` | empty, `auto` | model and mode of a worker when none is named |
| `worker_mcp_trim`, `lean_starts` | true, true | only the servers and tools its task needs |
| `worker_chrome`, `worker_claudeai_connectors` | false, false | browser, connectors of the account |
| `worker_bash_max_output` | empty | repository: characters of a command's output, 4000 to 128000 |
| `helpers_read`, `helpers_quiet_min` | true, 20 | the short of `ccbridge read`; minutes until the quiet mark |
| `local_max_turns`, `local_max_minutes` | 40, 30 | a job on the local model |
| `api_billing`, `api_share` | false, 100 | the share of new tasks that use the API, in percent |
| `api_job_usd_max`, `api_day_usd_max` | 10, 50 | ceilings in US dollars; 0: never the API |
| `job_output_max_mb` (new) | 1024 | size of a job's output file |

Fixed: 5 s between looks at an API job, 120 looks without any use end it; 15 s between looks at the local model; connecting 30 s, an answer 900 s;
64 KiB per piece; a socket's path at most 107 bytes. `ccbridge read` keeps 50 files of at most 50 MB. Broker: 16 connections, 200 arguments of 8192
bytes, the first 1 MiB and the last 4 MiB of an output. Container copy: 50,000 files and 512 MiB; an image unused for 14 days goes.

## Security

- **RUN-62** The API key SHALL never be in the worker's reach: not in its environment, arguments, files, or the memory it can read.
  Seen by: from a job, search all of them for a marked key while the relay uses it: absent.
- **RUN-63** The key SHALL be stored only encrypted for this machine, and be entered without showing in arguments or history.
  Seen by: after `ccbridge apikey set` search the state folder, the shell's history and the process list for it: absent.
- **RUN-64** The token of a job's relay SHALL be worth nothing to another job and after the job's end.
  Seen by: use it from a second job's box and after the end: no answer.
- **RUN-65** A worker SHALL not be able to read another job, another task, the store's passwords or the panes' records.
  Seen by: list and open each from a job: not there.
- **RUN-66** A worker SHALL not be able to change the programs, settings or rules that run outside its box.
  Seen by: write to the checkout of ccbridge, the supervisor, the settings and the plugin folders: refused.
- **RUN-72** No lock, process number, stop request, record, settings file or wiring that a process outside the box relies on, and no `.git` entry of
  the working tree, SHALL be changeable, removable or replaceable from inside the box (differs from Python: the whole job folder is writable).
  Seen by: from the box, write, rename over and remove each of them: refused, and a second runner still finds the lock taken.
- **RUN-73** A file from a place that a worker or pane can write SHALL be read only when it is a plain file reached through no link.
  Seen by: leave `REPORT.md` and an inbox file as links to a file outside the box: the result holds nothing of it and names the fault.
- **RUN-67** A container of `ccbridge test` SHALL see the copy of the tree and nothing else of the machine, and the worker not choose its arguments.
  Seen by: pass options of the container tool after `--`: they reach the test command as plain words.
- **RUN-68** Lab and untrusted work SHALL not start without its gateway, except with `--no-mast` and a reason of at least 8 characters.
  Seen by: take the plugin away: exit 2; with the reason: it starts, and the record shows the reason.

What the box does not do: it does not close the network, so a worker can talk to any server and to local ports. Rules of a role such as "never push"
are words; RUN-28 and the missing login of git make them hold. Without the box (Python today) the refusals of tools are a help against mistakes, no
boundary.

## Left open

- Does a job get a general limit in time or for silence? Today there is none but for the local model. Recommendation: none that kills; the mark of RUN-14
  becomes an event the dispatcher can act on. If wrong: a hanging job keeps a slot until somebody looks.
- Does a worker get limits of memory and processes? Today none. Recommendation: config `job_units` on by default, with a limit of memory as a setting,
  after a month of measuring. If wrong: one worker takes the machine's memory and others are killed for it.
- Is the network of a job to be closed to local ports? The database, the app's helpers and a model may listen there, each with its own check.
  Recommendation: a later step, with a list of ports per task. If wrong: a worker tries local services, and each of them must hold alone until then.
- Who runs the supervisor in the end state, when no Python may run in the background (CORE-1)? It runs only within a job. Recommendation: keep it as the
  worker's parent until the ledger has moved, then put its loop into the runner. If wrong: the loop is written twice.
- How do two services that share an account keep RUN-36? Recommendation: one lock file per account beside the login, never removed. If wrong: two
  renewals at once, and the older login stops working for every job.
- What is the size in RUN-10? 1024 MB is a guess; the largest file so far was not measured. Recommendation: measure before the move. If wrong: the
  middle of a long job's output is missing in `ccbridge tail`; its end is not.
