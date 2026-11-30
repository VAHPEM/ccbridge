# Eureka rows: board (for the integrate task)

## CLAUDE.md map row
Replace the `webapi.py` row with:

| `ccbridge/webapi.py` / `webruns.py` / `webread.py` / `webusage.py` / `webeureka.py` | board read API + CSP / runs.json / cached reads / token usage + alerts / eureka.json (goals, REQs, ideas) |

## docs/ARCHITECTURE.md
File map row (after `ccbridge/webread.py`):

| `ccbridge/webeureka.py` | `GET /api/eureka.json`'s data (`eureka_doc(root)` -> `{generated, goals, reqs, ideas}`, fields in `docs/design/EUREKA.md` Board plan), newest id first. A goal also has `exit` (`research` / `build` / null); `ideas` (from `eureka/ideas/I-<n>/idea.json`, written elsewhere) are `{id, repo, project, text (cut 200), state parked/promoted/dropped, created, from_task, req}`. Plain reads of `~/.ccbridge/eureka/{goals,reqs,ideas}/*/*.json` and `tasks/*/task.json` (`webread`, cached per (mtime_ns, size)); no subprocess; a malformed, half-written or misnamed file (its `id` is not its folder's name) is skipped; non-finite numbers and lone surrogates never reach the answer. `needs_ack` = terminal state and no `ack`; `waiting_tasks` = `after_req` the REQ and status `waiting_req`; usage over the `req` tasks, counted like beacon's budget: sessions = their runs' session files except those whose result is a usage / rate-limit error; usd per run = its finished sessions' `total_cost_usd`, the largest per session id (a resume reports the running total), or its largest single job's `result.json` `cost_usd` when that is more (the jobs' sum only when no session file has a cost); session files are read on as they grow. Tests `tests/test_webeureka.py` |

Add to the existing rows:
- `webapi.py`: `/api/eureka.json` answers like runs.json (`_stable_body`: "generated" = when the content last changed, so the ETag holds; a failure is a JSON 500 naming only the exception type).
- `webruns.py`: run rows carry `req` / `after_req` (string or null); status `waiting_req` passes through (open, no needs of its own); problem status `inconclusive` counts as settled for the "finish" item, never as done.
- `web/board.js`: `eurekaPanel(project, doc)` on the repo page above the runs list (textContent only; "needs ack" is a quiet `chip ack`, never "Needs you"), `eurekaCount` on the home row, `statusWord` (`chờ REQ-<n>`), the "Eureka" label on `req` rows, `inconclusive` as icon `i-inc` (amber). eureka.json is fetched with runs.json each poll; 404 (older server) or a wrong shape hides the panel, an error keeps the last answer. The panel shows a goal's `exit` as a chip and lists ideas: parked and promoted (a promoted idea's REQ is a button that scrolls to its row), dropped ones behind "show N dropped"; the home count includes parked ideas. Tests `tests/test_web_eureka.py`.

## README paragraph (in the run board section)
**Eureka on the run board.** A repository's page shows its Eureka goals and requests (REQs) above the runs: state,
verdict, budget used (`3/6 · $4.10/$20`: sessions and dollars), the tasks waiting for the answer, and "needs ack" when
the orchestrator still has to acknowledge a finished request (that is its job, not yours). The home page counts them
per repository. A task waiting for a request reads `chờ REQ-<n>`, and a task working for one is labelled "Eureka". A
problem that ran out of budget shows as inconclusive (amber): settled, but not done. Restart the board server after
updating ccbridge, or the panel stays hidden. The panel also lists ideas parked for later (a promoted one points to its
REQ; dropped ones are hidden until you ask), and a goal shows whether it ends in research or in a build.
