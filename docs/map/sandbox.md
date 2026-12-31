# sandbox

Rules and texts for each role, the sandbox, the box, plugins.

## `ccbridge/box.py` / `box_bind.py` / `box_check.py` / `box_job.py` / `box_login.py` / `box_seal.py` / `labside.py` / `lab_relay.py` / `realscreen.py` / `real_seal.py`

- the box (`docs/design/STORE.md`, section 3), unused while config `store` and `box` are both `off`: every process that runs what a worker wrote starts through `box.popen(box, cmd)`, bubblewrap with
  an allow-list;
- `box_seal.py` is its last step inside (two Landlock scopes) and reports on a socket pair, so a start returns only when the box stands, else `BoxError` and nothing ran (a bwrap that ended before
  that, because another program's mount went meanwhile, is started again: `reqbg_bwrap.STARTS`; the `BoxError` says bwrap's last line when the caller's stdout or stderr is a pipe, at most 300
  characters).
- `box_bind.places`: a path reached through a link is bound at its real place and at its other spelling;
- the second bind is left out where the binds so far show the link in the box and it leads to the real place (bwrap cannot mount on a link: a repository that is one of the tools, with `.venv` a link
  to a folder elsewhere);
- when that link ends at a name the box lacks (a second link), or where earlier binds put the same folder or only parts of it, the bind goes to that name;
- a `hide` folder is emptied at both spellings.
- Who gets which: `box.worker` (`runner.spawn_child` by `box_job.start`), `checked` (`ledgerio.run_check`: verify pre-check, lint, review demo), `helper` (`ledgerio._run`, an op that runs a verify),
  `suite` (`mergeq_patch.run_suite`), `reqbg` (`reqbg_proc.popen`, today's limits on top).
- `Popen.pid` is bwrap's, `box.pid(p)` the program's own: signal that one.
- Both are the machine's numbers;
- only a merge suite's box has a pid namespace of its own ("A merge suite's box ends whole").
- `box_login`: a worker's own `~/.claude`, the login as a copy with the access token alone, kept fresh by the runner;
- its folder is made, removed and its `<job>.lock` unlinked only by who holds the lock on the file at that path now, so a sweep takes nothing of a runner that starts, and a second runner of the job is
  refused.
- `labside`: the lab side of a `--mast` / `--allow-labhand` job in a box of its own, reached by `H/lab/<job>/mcp.sock` through `lab_relay.py`.
- `realscreen` (`Side`, a `labside.Lab`): the server of the user's real screen for a worker in the box (`desk.real_given`), outside it, by the same socket and relay; a request has at most `MOST`
  bytes; not started when the worker's box could write its code or a link on the way to it (`exposed`, `steps`); that code is found as Python
  finds it: `.pth` lines, setuptools' finder, links (`code_paths`); its environment is a short list (`env_of`).
- `real_seal.py`: its limits: no new privileges, unix sockets only, memory, files, no core, death with the runner. No namespace and no Landlock: under either the kernel refuses `/proc/PID/exe`, by
  which labhand's guard knows a terminal or a password manager. So the user's files are not hidden from it.
- `box_check`: `doctor`'s rows, `hidden()` for the Mast plugin's list.
- Config `box_tools`: more read-only paths, never one the box hides

## `~/ccbridge-tokaudit` (`ccbridge_tokaudit/`)

- the token audit plugin, its own repository (PRIVATE, local): hooks through `ext.py` (`ext.call("tokaudit", ...)`; absent: `audit` exits 2, no board block or tick line);
- its modules: its CLAUDE.md / README

## `ccbridge/rulepack.py` `ccbridge/cli_rules.py`

rule packs per role, their check and doctor row / `ccbridge rules`, a step's card printed by that step's command (section "Rule packs")

## `ccbridge/reader.py` `ccbridge/cli_reader.py`

- `ccbridge reader`: the session that only reads the web, for orchestrator panes and Eureka (docs/ARCHITECTURE.md, "The reader session").
- `argv`, `environment` (a list of what may go in), `system_prompt`; the limits `SECONDS`, `BUDGET_USD`, `TURNS`: constants.
- `run`: the ticket on stdin, an empty folder; `event` ends a session with another tool, an MCP server, an API key, or a request that is surely private; `noted`: the line about the doubtful ones.
- Tests `tests/test_reader_start.py`, with the stand-in of `tests/reader_world.py`

## `ccbridge/reader_text.py`

- `faults`: what a ticket must not hold; `answer_faults`: the form of an answer; `frame`: the first line, the check, the mark at the end.
- `private`: the kinds of private data in a ticket; `judge`: those in a running session's request, sure or doubtful; `local_page`: an address of this machine or a private network.
- `holds_account`: the account's mail address, also in common encodings. Tests `tests/test_reader_text.py`

## `ccbridge/contract.py`

- `CONTRACT` (single jobs, with `TOKEN_RULES`, `BROWSER_RULES`, `LOG_RULE`; `job_contract()`: with the log rule of config `store`, `log_rule()`: `LOG_RULE` or `LOG_RULE_ON`; tests
  `tests/test_token_discipline.py`) and `beacon_prompt(node=)` (task sessions: the pack of the role from `rulepack.rules`, a builder's with `log_rule()` after it (`worker_rules`), the task id, the
  spec, the `--mast` rules, the orchestrator's note under `NOTE_HEADING`).
- The rules for subagents are the block `worker-subagents` (facts in README 'Subagents and workflows in worker sessions')

## `ccbridge/handoff_wrap.py`

- the A/B `handoff` verify wrapper: the POSIX `sh` script written once per task under the task dossier, and the short verify that runs it only when its sha256 matches (else the original command as
  is);
- `orch_problems.wrap_verify` / `shown_verify` use it, old inline wrapped verifies still recognised;
- tests `tests/test_ab_features.py`

## `~/ccbridge-mast` (`ccbridge_mast/`)

- the Mast plugin, its own repository (PRIVATE, local): `mast`, `mast_taint`, `orch_mast`, `mast_sandbox`, `mast_protect`, `mast_guard`, `mast_policy`, `mast_repotest`, `logmast` (the Log tab's stream
  "Mast");
- hook API v1 through `ext.py`;
- their rows: its CLAUDE.md / README

## `ccbridge/worker_sandbox.py`

- the settings of EVERY worker, Mast or not (wave 1 of the Mast / token-audit split): `term_secret_rules`, `relay_rules` (no forged Overview relay: `overview_relay`), `worker_settings` /
  `write_worker_settings` (deny-only `--settings` JSON), `logfilter_file`, MCP trimming (`mcp_opt_in`, `mcp_trimmed`, `worker_mcp_servers`, `mcp_args`, `strips_beacon`, `mcp_env`) and the former
  `mast_protect` names `term_paths`, `term_bash_rules`, `worker_mcp_rules`, `CCB_NAMES`;
- imports only `config` and the standard library, never a `mast*` module;
- `mast_sandbox` / `mast_protect` re-export every moved name (old imports and test patches keep working) until the last split wave.
- Called by `runner` and `orch_problems`.
- Tests `tests/test_term_secret_deny.py`, `tests/test_worker_mcp.py`

## `ccbridge/ext.py`

- the plugin loader of the Mast / token-audit split (wave 1; wave 2: every Mast call of `orch_tasks`, `cli_tasks`, `cli_jobs`, `cli_ledger`, `cli_admin`, `runner` goes through it via `untrusted`):
  `mast()` / `tokaudit()` load `<plugins.<name>>/ccbridge_<name>/__init__.py` with `importlib.util.spec_from_file_location` once per process and cache the module or the load error (thread-safe);
- the path comes from the config file's `plugins` key only (default `{"mast": "~/ccbridge-mast", "tokaudit": "~/ccbridge-tokaudit"}`, `~` expanded, unknown keys ignored, checked by `validate_plugins`
  from `config.validate`), never from the environment;
- empty, missing or the default value = the default, the plugin repository `ccbridge-mast` / `ccbridge-tokaudit` beside the main checkout, else in `~` (`siblings.locate`, `config.DEFAULTS["plugins"]`,
  not "configured"; doctor's rows name the dir loaded from);
- a configured dir, package or `__init__.py` that resolves (realpath) under `worktrees_dir` is refused.
- `status(name) -> (ok, why)`: broken when the path is missing, the import raises, `API_VERSION != 1` or a required hook is missing (named in `why`).
- Hooks: mast
  `check held_by link_warning wire_task wire_bare direct_denied_warning strip_task strip_job cleanup accept_policy mark_job_text mark_task_text mark_result show repo_test_paragraph log_sources
  log_row log_parsed log_match log_text log_kept protect_targets`;
- tokaudit `tick_step items followup_items board_info excluded all_states follow add_parser`.
- `call(name, hook, *a, default=None, **kw)`: absent / broken -> `default`;
- a tokaudit hook exception -> `default` (never raises), a mast one propagates.
- `require_mast(reasons)` FAILS CLOSED with `MastUnavailable`, a subclass of `MastRefused` (defined here so `untrusted` imports ext, never the reverse; every caller refuses it with exit 2).
- `doctor_rows`: `doctor` shows a Mast row (FAIL when absent or broken, with `why`) and a token-audit row (INFO);
- a loaded plugin's optional `doctor_row() -> (OK / WARN / FAIL, detail)` (not a required hook, no API bump) sets its row: none = OK, an exception or another shape = WARN.
- Tests `tests/test_ext.py`

## `ccbridge/untrusted.py`

- the policy half of `--mast` that must work when the Mast plugin is absent or broken (wave 2 of the split; imports only `config`, `ext` and the standard library; `orch_mast` re-exports every moved
  name): `MIN_WHY`, `OPT_OUT`, `LAB_HOLDS` (= `runner.LAB_HOLDS`, a test keeps them equal: `kali`, `windows-desktop`, `ubuntu-desktop`, `utm`), `MastRefused` (from `ext`), `auto_args`, `auto_reasons`,
  `auto_decide` (its "can Mast be set up" probe is the plugin's `check(cfg, "", True, probe=True)`: tomllib too), `auto_log`, `auto_show`, `hold_check`, `kept_on_failure`, `--repo-test`'s
  `repo_test_args` / `repo_test_check` / `repo_test_fill` / `gate_options` / `held_hosts` / `common_git_dir` / `HOST_HOLDS`, `check_free` (after the wiring: free lab mode only on machines the job's
  own meta holds) (refusals: `MastRefused`, callers turn them into usage refusals).
- The gates: `hook(reasons, name, *a, keep=())` (plugin absent / broken: `ext.MastUnavailable`, text `Mast is required (<reasons>) but the ccbridge-mast plugin is not available (<why>): ...`, control
  characters escaped; a hook exception: `HookFailed`, a `MastRefused`, never "no Mast"), `check_mast`, `task_text` (`questions` / `problems`), `job_text` / `job_result` (`digest` / `result`;
  `job_tainted`: `mast` / `mast_dir` / `mast_wiring` in the meta or the task's `mast`), `direct_denied_warning` (no plugin: no warning), `strip_job` (a bare job's end, `runner._end_sweep`) and
  `cleanup(dry_run)` (`ccbridge cleanup`): never raise, absent / failing plugin: one line, nothing deleted.
- With the plugin present every gate calls the same Mast code as before.
- Tests `tests/test_mast_fail_closed.py`

## `ccbridge/orchestrator_rules/src/80-eureka.md`

- Eureka's rules (its pack and its cards).
- It talks only to its orchestrator (the Factory pane that owns the REQ; never asks Ve, never waits for him; `tests/test_eureka_asks_orch.py`).
- Identity and limits (its repo only, `--req` tasks only, `task finish --no-commit` only, never `req ack`, never goals / Factory tasks / plans);
- the loop (`req list --repo R --open`, oldest first, `req take`, `req ask`);
- evidence ladder (existing data, offline replay, live runs: cheapest tier that can decide);
- `rule.json` + `req rule` before any experiment task (locked);
- experiment tasks (`task new --req REQ --base`, same task set and commit, `min_runs_per_arm`, runs.jsonl written by a script, A/A check, independent reviewer task);
- `eureka analyze` then `req result` with the suggested verdict (override with a why);
- budget exhausted -> `inconclusive` or cancel, never more budget;
- discovery result.md = proposed product spec;
- `ccbridge watch` with Monitor, one REQ at a time.
- Round 2 (30 Nov): rule.json `method` / `max_runs_per_arm` / `looks` / `hypotheses`;
- the test that is enough to decide (arms may be own commits from the base);
- analysis only at declared looks (`continue`), judgment results with `req result --evidence`;
- discovery = survey -> >= 3 options incl. keep as is -> hypotheses kept / dropped with a why (`options.md`) -> lock -> test;
- not feasible returns where it arose.
- Tests: `tests/test_rule_texts.py`;
- cap `rulepack.PACK_MAX`.
