# -*- coding: utf-8 -*-
"""Settings: defaults, ~/.ccbridge/config.json, then CCBRIDGE_* environment overrides."""
import json
import os
import re
import sys
from pathlib import Path

from . import mergeq_guards, siblings

DEFAULTS = {       # a `~/<repo>` of siblings.REPOS: the folder beside the main checkout when it exists
    "permission_mode": "auto",          # how Claude Code starts; "auto" = its classifier reviews each action
    "worker_model": "",                 # --model for every new worker job ("" = Claude Code's own default)
    "model": "", "support_model_url": "", "support_model_name": "", "support_model_context": 131_072, "support_model_keeps": {}, "card_models": {}, "resources": {},   # model: older worker_model; support_*: `--model local` (localmodel)
    # beacon config every new run gets unless `--set` overrides it (docs/token-costs.md: why this value)
    "beacon_defaults": {"max_session_context_tokens": 150000},
    # the A/B experiment of goal G-4 on new tasks (docs/ab-experiment.md): OFF until Ve approves; user file: `_merge`d
    "ab_experiment": {"enabled": False, "name": "g4-1", "block_size": 6, "arms": {
        "control": {}, "sonnet": {"model": "sonnet"}, "rot100k": {"sets": ["max_session_context_tokens=100000"]}}},
    "ab_experiments": [],               # more experiments, each with its own draws (docs/ab-experiment.md); replaced whole
    # agent-usage-coach, which an arm's features `logfilter` / `handoff` call (docs/ab-experiment.md "Features")
    "coach_root": "~/agent-usage-coach",    # its checkout (holds agent_usage_coach/); coach_python "" = python3 / 3.1x >= 3.12 on PATH
    "coach_python": "", "coach_home": "~/.agent-usage-coach",   # logs/<task id> (logfilter), handoff/<task id> (handoff records)
    "handoff_verify_margin": 60,        # seconds added to a handoff task's verify_timeout (the coach's snapshot)
    "claude": "",                       # "" = `claude` on PATH, else ~/.local/bin/claude
    "beacon_home": "~/beacon-frozen",   # directory containing the beacon package to run
    "beacon_python": "~/beacon-frozen/py",  # python (with `mcp`) for beacon's CLI, hooks and MCP server
    "beacon_runs": "~/beacon-runs",     # where beacon runs are created
    "max_parallel": 3, "local_max_turns": 40, "local_max_minutes": 30,   # jobs at once (more: queued, `tick`); a local job's limits
    "arbiter": "priority", "arbiter_aging_min": 30,     # resources.arbiter_order; priority_rr / fifo: opt-ins
    "worktrees_dir": "~/.ccbridge/worktrees",   # git worktrees of tasks that need isolation
    # untracked files a worktree gets as symlinks to the main checkout (secrets, venvs: not in git)
    "worktree_links": [".env", ".ssh_keys", ".venv", "venv", "node_modules"],
    "git_name": "", "git_email": "", "people": {},   # commit identity for task commits ("" = git's own config); people: commit_author
    "commit_trailers": ["Co-Authored-By: Claude <noreply@anthropic.com>"],
    # other tools' untracked files (Codex, ...): never staged by a finish; root-relative, "dir/" = dir with no tracked file
    "finish_exclude": [".codex/", "AGENTS.md", ".agents/"], "trusted_filters": ["lfs"],     # gitsafe.py: git filters that may run on a worker's tree
    "frozen_source": "~/labhand",       # repo whose beacon/ and labhand/ `ccbridge refresh-frozen` copies
    "term_chrome": True, "pane_fullscreen": True, "pane_scroll_speed": 6,   # Claude panes start with `--chrome` (Claude in Chrome); in the fullscreen renderer (termlaunch.SCREEN); lines per wheel notch there (termscroll)
    "pane_auto_restart": True, "pane_usage_probe": True,   # a Claude pane whose rules changed restarts by itself once idle (termrestart); one at the usage limit: a small probe asks if usage is back (termlimit)
    "term_notify": True,                # a desktop notification when a Claude pane waits for Ve's answer (termnotify)
    "term_notify_idle": True,           # ... and when a repo has gone quiet (termidle); term_notify false: neither
    "pane_resume_max_tokens": 150_000,  # ... resuming its conversation below this context, else a handoff summary
    "pane_ctx_restart": {}, "pane_autocompact": "183k",   # REQ-22: repo / <repo>:<pane> -> tokens: idle summary restart (termctxrestart); the panes' `--autocompact`: they compact at about 150k (autocompact)
    "lean_starts": True, "worker_chrome": False, "api_billing": False, "api_share": 100, "api_day_usd_max": 50, "api_job_usd_max": 10,   # lean_starts: leave out what a role never uses (`leanstart.py`); workers' Chrome (never lab) / API billing (`billing.py`), its share in %, USD per day and per job (`apiday.py`)
    "worker_mcp_trim": True,            # workers load only the MCP servers their task needs, schemas deferred (runner)
    "worker_bash_max_output": {},        # repo name -> 4000..128000 chars: bashOutputMaxChars in that repo's workers
    "worker_claudeai_connectors": False,  # ... and claude.ai connectors (Gmail, Drive, ...) only when this is true
    "mast_bin": "",     # Mast (--mast): the gateway in front of a worker's lab tools. "" = `mast` on PATH, else ~/venvs/mast/bin/mast
    "mast_policy": "~/mast/examples/policy-labhand.toml",   # `--mast` without a value uses this policy
    "mast_timeout": 30, "lab_free_mode": True,   # seconds per `mast taint` call when digest / result mark a report; lab_free_mode: a worker acts freely in the lab machines its task holds while the lab is sealed (ccbridge-mast), false: strict
    # board token alerts (`webusage`): cache = 7 d hit / write share; burn = last usage_burn_hours vs prior 7 d average
    "usage_min_tokens": 5_000_000,      # a repo's 7 d tokens below this never raise the cache alert
    "usage_cache_hit_min": 0.90,        # cache_read / (input + cache_write + cache_read) below this: cache alert
    "usage_cache_write_max": 0.10,      # cache_write share above this: cache alert (restarts, idle past the TTL)
    "usage_burn_hours": 3,              # the burn window in hours (the alert clears that long after the work stops)
    "usage_burn_factor": 3,             # the window's tokens >= this x that average: burn alert
    "usage_burn_min": 15_000_000,       # ... and at least this many tokens in the window
    "usage_ctx_max": 250_000,           # a running job's context per turn (last 20 turns) above this: burn alert
    # Factory token alert (`jobtokens.alerts`): a 658k-context worker session cost ~37 USD-equivalent (2026-11-23)
    "usage_job_usd_max": 20.0,          # a job's cost equivalent above this (about half that runaway session)
    "usage_job_ctx_max": 300_000,       # a job's session context above this (2x beacon's 150k rotation limit)
    "usage_task_usd_max": 50.0,         # a task's jobs together above this (several continue rounds)
    "eureka_budget_sessions": 6,        # `req new` without --budget-sessions: beacon sessions an Eureka REQ may use
    "eureka_budget_usd": 20.0,          # `req new` without --budget-usd: its cost cap in USD
    "eureka_followups_max": 3, "eureka_fast_sessions": 2, "eureka_fast_usd": 5.0, "eureka_max": 6,   # follow-ups per chain w/o Ve's words; Eurekas per repo (1..6)
    # token audit (`tokaudit*`, README "Token audit"): held burn / cache alert -> $0 analysis, small worker, one task; caps
    "token_audit": True,                # off: no check, analysis, worker or follow-up at all
    "token_audit_sustain_min": 30,      # the alert in two checks at least this far apart (one spike never triggers)
    "token_audit_check_every_min": 15,  # tick recomputes the board's alerts at most this often
    "token_audit_analysis_every_min": 60,   # step 1 at most once per this per repo
    "token_audit_cooldown_h": 24,       # per repo at most one worker per this
    "token_audit_max_per_day": 3,       # audit workers started in any 24 h, all repos
    "token_audit_limit_hours": 5,       # no worker within this of a job's usage-limit stop
    "token_audit_measure_jobs": 5,      # after a follow-up: jobs that must run before the next audit (and measured)
    "token_audit_min_gain": 0.10,       # tokens per turn must drop at least this much, else the audit was fruitless
    "token_audit_max_fruitless": 2,     # that many fruitless audits: automatic audits off for the repo (`audit reset`)
    "token_audit_max_tokens": 2_000_000,    # ccbridge stops the audit worker past this
    "token_audit_max_turns": 12,        # the worker's --max-turns
    "token_audit_model": "sonnet",      # the worker's and the follow-up task's --model
    # the factory's log (`ccbridge log`, logs.py): lines / writer / min, bytes / day file and writer-day, days kept; lint (logs.lint)
    "log_max_per_min": 60, "log_max_day_bytes": 5_000_000, "log_keep_days": 14, "log_lint": True, "helpers_read": True,   # `ccbridge read` (cli_read.py)
    "approvals": {}, "approvals_host": [], "merge_queue": {},  # approvals*: `approvals`; the merge queue (`merge enqueue`, docs/ARCHITECTURE.md "Merge queue"), per repo: off unless true
    "merge_outside": {}, "merge_suite": {"ccbridge": "tests/run_suite.sh --"},   # merge_outside: mergeq_outside; repo name -> suite command (`--`: rerun_argv keeps the script)
    "merge_timeout": 3600, "suite_weight": 0, "front_weight": 1000, "stopall_grace_min": 5,  # s per suite run (group killed after); suite_scope: CPU weight of the queue's test runs, 1..10000 (0 = off); pane_scope: of the board and of the panes; safe Stop all's limit, min
    "pause_apps": [], "pause_app_quiet_min": 10, "pause_unload_models": True,   # pause.py: [{"name", "path"}]: no new work while one is open + min; pause_ollama.py
    "merge_shortlist": list(mergeq_guards.GUARDS), "merge_batch": 3, "mergeq_restore_wait_max_min": 20,   # tests run before a batch's whole suite (those the tree has); tasks per suite run; mergeq_yield: min a batch waits for panes
    "auto_round": {},                   # REQ-16's automatic round (`orch_auto`, every tick / watch), per repo: off unless true
    "heads_up": True, "heads_up_slot_wait_min": 20, "heads_up_overlap_min": 5, "helpers_quiet_min": 20,     # orch_headsup: who collides; helper_quiet: a running job without a record this long is marked (0 = off)
    "heads_up_reply_min": 15, "heads_up_reply_repeat_min": 60, "auto_round_grace": 120, "next_step": "review", "queue_round": "core",  # reminders; auto round; next_step.py: off | review | shadow | all
    "overview_batch_min": 15, "overview_event_hours": 24, "overview_events_max": 50, "overview_notify": True,  # docs/overview.md
    "overview_model": "sonnet", "overview_relay_max_age_min": 240,      # the Overview pane's model; a relay's max age
    # independent review (`review_need`): a task needs one at >= this many changed lines (*.md not counted) or when
    # it touches its repo's risk globs (repo name -> globs; a repo given here replaces only its own defaults); late: by severity left
    "small_max_lines": 40, "small_max_files": 3, "review_min_lines": 100, "review_late_rounds": True, "review_prompt_cache_ttl": "5m",   # REQ-51: review jobs' prompt cache TTL ("" = off)
    "review_risk_paths": {"ccbridge": [f"ccbridge/{g}" for g in (
        "orch_finish.py", "orch_trailers.py", "worktree.py", "mergeq*.py", "orch_merge.py", "resources.py", "tasks.py",
        "ledgerio.py", "orch_base.py", "**/mast*.py", "**/orch_mast.py", "worker_sandbox.py", "termauth.py", "pty*.py",
        "term*.py", "webterm*.py", "jobkill.py", "jobunit.py", "proctree.py", "untrusted.py", "ext.py")]
        + ["**/ccbridge_mast/**"], "ccbridge-mast": ["ccbridge_mast/**"],     # ccbridge-mast: the Mast plugin repo
        "mast": ["mast/gateway/*", "mast/policy.py", "mast/envelope.py", "mast/taint/*"],
        "labhand": ["labhand/remote.py", "labhand/jobs.py", "labhand/safety.py", "labhand/output.py", "beacon/gate.py", "beacon/hooks.py", "beacon/ledger.py"]},
    "orphan_app_silence_min": 60, "orphan_boot_grace_min": 45, "orphan_pane_silence_min": 120, "pane_next_plan": True, "next_plan_quiet_min": 30,  # orch_owner (REQ-35), orch_nextplan
    "recover_after_boot": True, "recover_max_in_row": 1, "recover_net_wait_s": 600,  # restart recovery: recover pass
    "recover_interrupt_window_s": 600, "hold_health": {}, "boot_min_gap_min": 30, "boot_crash_resume_max": 1,
    "boot_swap_free_min_mb": 2048, "boot_mem_free_min_pct": 15, "boot_start_spacing_s": 120, "boot_hold_min": 3, "restart_all_spacing_s": 10, "restart_all_mem_wait_s": 120,
    "plugins": {"mast": "~/ccbridge-mast", "tokaudit": "~/ccbridge-tokaudit"},   # dirs of ccbridge_<name>/ (ext.py); never env
    "person": "", "ask_queue": "off", "store": "off", "store_off": "", "door": "off", "core": "", "core_run": "/run/factory", "box": "off", "job_units": "off", "box_tools": [], "test_env": [], "ntfy_topic": "", "ntfy_server": "https://ntfy.sh", "prometheus_url": "http://127.0.0.1:9090", "people_page": True, "people_events": "", "person_home_metric": "person_home_bytes", "person_limit_metric": "", "person_limit_command": "", "support_model_url": "", "metrics_otlp_url": "", "traces_otlp_url": "", "traces_page_url": "",   # webmachine; store.py: on = PostgreSQL, off = files; store_off: written by `ccbridge store off` alone (store_back.last); the last three: `otlp` ("" = off, loopback only), the board's link; G-16 C ntfy ("" = off), Mac kept awake
}

USAGE_KEYS = tuple(k for k in DEFAULTS if k.startswith("usage_"))
PERMISSION_MODES = ("default", "acceptEdits", "plan", "auto", "dontAsk", "bypassPermissions")
CTX_MIN = 50_000    # pane_ctx_restart's floor: above a fresh conversation with a handoff (termctxrestart, F1)
CTX_DAY_START_HOUR = 6    # a pane-day starts at 06:00 local; pane_ctx_restart schedules are keyed by its date (ctxsched)
COACH_MIN = (3, 12)     # agent-usage-coach's interpreter floor (`coach`)
_TOLD = []      # the line about ignored keys is said once a process
GONE = ("graph_port", "remote_host", "window", "notify", "keep_awake", "hold_health_vm", "stop_all_vms", "utmctl", "boot_panes_max", "boot_wake_plan_h")   # earlier versions' keys: ignored
_ENV = {
    "CCBRIDGE_CLAUDE": "claude", "CCBRIDGE_PERMISSION_MODE": "permission_mode", "CCBRIDGE_MODEL": "model", "CCBRIDGE_WORKER_MODEL": "worker_model",
    "CCBRIDGE_BEACON_HOME": "beacon_home", "CCBRIDGE_BEACON_PYTHON": "beacon_python", "CCBRIDGE_MAST_TIMEOUT": "mast_timeout",
    "CCBRIDGE_BEACON_RUNS": "beacon_runs", "CCBRIDGE_WORKTREES_DIR": "worktrees_dir", "CCBRIDGE_MAST_BIN": "mast_bin",
}
FORBID_VAR = "CCBRIDGE_TEST_FORBID_HOME"    # the test suite's real homes (os.pathsep list): tests/term_guard.py (L1)


def home() -> Path:
    return Path(os.environ.get("CCBRIDGE_HOME") or "~/.ccbridge").expanduser()


def refuse_forbidden_home(what, err=RuntimeError, h=None):
    """`h` (default `home()`), unless FORBID_VAR lists it (realpaths equal): then `err`. Only the suite sets it: it never allows."""
    h = h or home()
    if any(os.path.realpath(h) == os.path.realpath(f) for f in os.environ.get(FORBID_VAR, "").split(os.pathsep) if f):
        raise err(f"refused: no {what} under {h} ({FORBID_VAR}: the test suite never uses the real home)")
    return h


def path() -> Path:
    return home() / "config.json"


def jobs_dir() -> Path:
    return home() / "jobs"


def tasks_dir() -> Path:
    return home() / "tasks"


def orch_dir() -> Path:         # orch_comm: messages, status lines, read marks
    return home() / "orch"


def repo_root() -> Path:
    """The checkout this package runs from (the directory that contains `ccbridge/`)."""
    return Path(__file__).resolve().parent.parent


def expand(p):
    return os.path.abspath(os.path.expanduser(p)) if p else p


def _file():
    p = path()
    try:
        with open(p, encoding="utf-8") as fh:
            user = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise SystemExit(f"ccbridge: cannot read {p}: {e}")
    if not isinstance(user, dict):
        raise SystemExit(f"ccbridge: {p} must hold a JSON object")
    gone = sorted(set(user) & set(GONE))
    if gone and not _TOLD:
        _TOLD.append(p)
        print(f"ccbridge: unknown key(s) in {p}, ignored: {', '.join(gone)}", file=sys.stderr)
    unknown = sorted(set(user) - set(DEFAULTS) - set(GONE))
    if unknown:
        raise SystemExit(f"ccbridge: unknown key(s) in {p}: {', '.join(unknown)}")
    return {k: v for k, v in user.items() if k not in GONE}


def _merge(cfg, more):
    """cfg.update(more), but `ab_experiment` and `review_risk_paths` are merged key by key (into a new dict: never into DEFAULTS), so
    `{"enabled": true}` alone keeps the name and the arms."""
    olds = {k: cfg.get(k) for k in ("ab_experiment", "review_risk_paths")}
    cfg.update(more)
    for k, old in olds.items():
        if isinstance(old, dict) and isinstance(more.get(k), dict):
            cfg[k] = {**old, **more[k]}
    return cfg


GOOD = {}       # path -> `store` as this process's last good `load` had it, or an "on" seen since (`tasks.on`)
AB_FEATURES = ("logfilter", "handoff", "advice")     # what an arm's `features` may name (wired by task T2b)


def check_ab(ab, listed=False):
    """ValueError unless `ab` is a usable experiment (its names become a file name and task.json ids): the object of
    `ab_experiment`, or (`listed`) an item of `ab_experiments`, which may also have `repos`."""
    def name_ok(x):
        return isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,59}", x)
    keys = set(DEFAULTS["ab_experiment"])
    if not isinstance(ab, dict) or not keys <= set(ab) <= keys | ({"repos"} if listed else set()):
        raise ValueError("must be an object with the keys " + ", ".join(DEFAULTS["ab_experiment"])
                         + (" (and optionally repos)" if listed else ""))
    if not isinstance(ab["enabled"], bool):
        raise ValueError("enabled must be true or false")
    if not name_ok(ab["name"]):
        raise ValueError("name must be letters, digits, '.', '_' or '-' (at most 60)")
    repos = ab.get("repos", [])
    if not isinstance(repos, list) or not all(isinstance(r, str) and r and "/" not in r for r in repos):
        raise ValueError(f"{ab['name']}: repos must be a list of repository names (folder names, no '/')")
    arms, size = ab["arms"], ab["block_size"]
    if not isinstance(arms, dict) or not arms or not all(name_ok(a) for a in arms):
        raise ValueError(f"{ab['name']}: arms must be an object of named arms")
    for arm, what in arms.items():
        if not isinstance(what, dict) or not set(what) <= {"model", "sets", "features"}:
            raise ValueError(f"{ab['name']}: arm {arm} must be an object with model, sets and / or features")
        check_model(what.get("model", ""))
        sets = what.get("sets", [])
        if not isinstance(sets, list) or not all(isinstance(s, str) and s.partition("=")[0].strip() and "=" in s
                                                 for s in sets):
            raise ValueError(f"{ab['name']}: arm {arm}: sets must be a list of KEY=VALUE strings")
        feats = what.get("features", [])
        if not isinstance(feats, list) or not all(isinstance(f, str) and f in AB_FEATURES for f in feats):
            raise ValueError(f"{ab['name']}: arm {arm}: features must be a list of " + ", ".join(AB_FEATURES))
    if isinstance(size, bool) or not isinstance(size, int) or size < 1 or size % len(arms):
        raise ValueError(f"{ab['name']}: block_size must be a multiple of the number of arms ({len(arms)})")


def ab_sets_what(ab):
    """What an experiment's arms set: {"model"} if any arm sets one, "set KEY" per `sets` key, "feature F"."""
    out = set()
    for what in ab["arms"].values():
        out |= ({"model"} if what.get("model") else set()) | {f"feature {f}" for f in what.get("features") or ()}
        out |= {"set " + s.partition("=")[0].strip() for s in what.get("sets") or ()}
    return out


def check_abs(cfg):
    """ValueError unless `ab_experiment` and the list `ab_experiments` are usable together: each one valid, no name
    twice, and no two enabled experiments whose arms set the same thing (one task could not be in both)."""
    check_ab(cfg["ab_experiment"])
    more = cfg["ab_experiments"]
    if not isinstance(more, list):
        raise ValueError("ab_experiments must be a list of experiments")
    for ab in more:
        check_ab(ab, listed=True)
    every = [cfg["ab_experiment"]] + more
    names = [ab["name"] for ab in every]
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise ValueError("experiment name(s) used twice: " + ", ".join(twice))
    on = [ab for ab in every if ab["enabled"]]
    for i, a in enumerate(on):
        for b in on[i + 1:]:
            both = sorted(ab_sets_what(a) & ab_sets_what(b))
            if both:
                raise ValueError(f"enabled experiments {a['name']} and {b['name']} both set {', '.join(both)}: "
                                 "one task could not be in both")


def validate(cfg):
    if cfg["permission_mode"] and cfg["permission_mode"] not in PERMISSION_MODES:
        raise SystemExit(f"ccbridge: permission_mode must be one of {', '.join(PERMISSION_MODES)}")
    try:
        cfg["max_parallel"] = max(1, int(cfg["max_parallel"]))
        cfg["mast_timeout"] = max(1.0, float(cfg["mast_timeout"]))
        cfg["handoff_verify_margin"] = max(0.0, float(cfg["handoff_verify_margin"]))
        for key in USAGE_KEYS:
            cfg[key] = float(cfg[key])
    except (TypeError, ValueError):
        raise SystemExit("ccbridge: max_parallel, mast_timeout, handoff_verify_margin, usage_* must be numbers")
    try:
        sessions, usd = cfg["eureka_budget_sessions"], float(cfg["eureka_budget_usd"])
        if isinstance(sessions, bool) or float(sessions) != int(sessions) or int(sessions) < 1 or not usd > 0 \
                or usd == float("inf"):
            raise ValueError
        cfg["eureka_budget_sessions"], cfg["eureka_budget_usd"] = int(sessions), usd
    except (TypeError, ValueError, OverflowError):
        raise SystemExit("ccbridge: eureka_budget_sessions must be a whole number >= 1 and eureka_budget_usd above 0")
    if not 0 < cfg["usage_burn_hours"] <= 168:                  # also refuses nan
        raise SystemExit("ccbridge: usage_burn_hours must be a number of hours above 0, at most 168")
    n = cfg["pane_resume_max_tokens"]
    if isinstance(n, bool) or not isinstance(n, (int, float)) or not 1 <= n < float("inf") or n != int(n):
        raise SystemExit("ccbridge: pane_resume_max_tokens must be a whole number of tokens above 0")
    cfg["pane_resume_max_tokens"] = int(n)
    pc = cfg["pane_ctx_restart"]                # REQ-22: false or whole tokens >= CTX_MIN (termctxrestart.valid)
    from . import ctxsched
    bad = ctxsched.bad_key(pc, CTX_MIN) if isinstance(pc, dict) else ""
    if bad is not None:
        raise SystemExit(f"ccbridge: pane_ctx_restart{' key ' + repr(bad) if bad else ''} must be an object: repo or "
                         f"<repo>:<pane> -> tokens >= {CTX_MIN} | false | a non-empty {{\"YYYY-MM-DD\": tokens | false}}")
    for key in ("term_chrome", "pane_fullscreen", "worker_chrome", "pane_auto_restart", "pane_usage_probe", "term_notify", "term_notify_idle", "review_late_rounds",
                "worker_mcp_trim", "worker_claudeai_connectors", "log_lint", "helpers_read", "api_billing", "lab_free_mode", "lean_starts", "pane_next_plan"):
        if not isinstance(cfg[key], bool):
            raise SystemExit(f"ccbridge: {key} must be true or false")
    for key in ("frozen_source", "mast_bin", "mast_policy", "coach_root", "coach_python", "coach_home", "ntfy_topic", "ntfy_server"):
        if not isinstance(cfg[key], str):
            raise SystemExit(f"ccbridge: {key} must be a string (a path for files)")
    for key in ("worker_model", "model"):
        try:
            check_model(cfg[key])
        except ValueError as e:
            raise SystemExit(f"ccbridge: {key}: {e}")
    try:
        check_ab(cfg["ab_experiment"])
    except ValueError as e:
        raise SystemExit(f"ccbridge: ab_experiment: {e}")
    try:
        check_abs(cfg)
    except ValueError as e:
        raise SystemExit(f"ccbridge: ab_experiments: {e}")
    bd = cfg["beacon_defaults"]
    if not isinstance(bd, dict) or not all(isinstance(k, str) and k and "=" not in k for k in bd): raise SystemExit("ccbridge: beacon_defaults must be an object of beacon config keys")
    for key in ("merge_queue", "merge_suite", "merge_outside", "auto_round", "approvals"):
        if not isinstance(cfg[key], dict) or not all(isinstance(v, (bool, str)) for v in cfg[key].values()):
            raise SystemExit(f"ccbridge: {key} must be an object: repo name -> true / false (or a command)")
    if not isinstance(bm := cfg["worker_bash_max_output"], dict) or any(type(v) is not int or not 4000 <= v <= 128000 for v in bm.values()): raise SystemExit("ccbridge: worker_bash_max_output must be an object: repo name -> 4000..128000")
    if not all(isinstance(v, bool) for v in cfg["approvals"].values()): raise SystemExit("ccbridge: approvals must be an object: repo name -> true / false")      # "yes" is no silent off
    if not isinstance(ah := cfg["approvals_host"], list) or not all(isinstance(x, str) and x for x in ah): raise SystemExit("ccbridge: approvals_host must be a list of repo names")
    if cfg["next_step"] not in ("off", "review", "shadow", "all"): raise SystemExit("ccbridge: next_step must be off, review, shadow or all")
    if bad := [k for k in ("auto_round_grace", "restart_all_spacing_s", "restart_all_mem_wait_s") if isinstance(g := cfg[k], bool) or not isinstance(g, (int, float)) or g < 0 or k[0] == "r" and not g < float("inf")]: raise SystemExit(f"ccbridge: {bad[0]} must be a number of seconds >= 0")
    if cfg["queue_round"] not in ("off", "core", "on"): raise SystemExit("ccbridge: queue_round must be off, core or on")
    if type(cfg["merge_batch"]) is not int or cfg["merge_batch"] < 1: raise SystemExit("ccbridge: merge_batch must be a whole number >= 1")
    rl, rp = cfg["review_min_lines"], cfg["review_risk_paths"]
    if isinstance(rl, bool) or not isinstance(rl, int) or rl < 1 or not isinstance(rp, dict) or not all(
            isinstance(v, list) and all(isinstance(g, str) and g for g in v) for v in rp.values()):
        raise SystemExit("ccbridge: review_min_lines must be a whole number >= 1, review_risk_paths an object: repo name -> a list of path globs")
    from . import apiday, askq_phase, autocompact, box, commit_author, corehome, ext, helper_quiet, jobunit, localmodel, orch_headsup, overview_watch, pane_scope, people_config, resources, small_path, store, store_door_switch, suite_scope, termscroll, traceon, webmachine        # late: they import config
    ext.validate_plugins(cfg)
    for m in (people_config, resources, orch_headsup, overview_watch, traceon, store, store_door_switch, corehome, box, commit_author, helper_quiet, jobunit, localmodel, small_path, pane_scope, suite_scope, termscroll, webmachine, apiday, autocompact, askq_phase):
        m.check_config(cfg)
    for key in ("worktree_links", "commit_trailers", "finish_exclude", "merge_shortlist", "test_env", "trusted_filters"):
        if not isinstance(cfg[key], list) or not all(isinstance(x, str) for x in cfg[key]):
            raise SystemExit(f"ccbridge: {key} must be a list of strings")
    from . import orch_ident
    return orch_ident.check_config(cfg)


def check_model(name):
    """A model name for the worker's --model: a string, no whitespace, not starting with "-" (never a flag)."""
    if not isinstance(name, str) or (name and (name.startswith("-") or any(c.isspace() for c in name))):
        raise ValueError(f"model name {name!r} must be one word not starting with '-'")
    return name


def worker_model(cfg, explicit=""):
    """The model a new worker job starts with: `explicit` (--model), else worker_model, else model, else ""."""
    return check_model(explicit or cfg.get("worker_model") or cfg.get("model") or "")


def beacon_default_sets(cfg):
    """`beacon_defaults` as KEY=VALUE items for a new run's init step (`orch_base.init_steps(defaults=)`, where
    the run's own `--set` of the same key wins). Non-string values as JSON (beacon parses them the same)."""
    return tuple(f"{k}={v if isinstance(v, str) else json.dumps(v)}"
                 for k, v in (cfg.get("beacon_defaults") or {}).items())


def _py_version(py):
    """(major, minor) of interpreter `py`, None when it does not answer."""
    import subprocess
    try:
        r = subprocess.run([py, "-c", "import sys; print('%d %d' % sys.version_info[:2])"], capture_output=True,
                           text=True, timeout=15, stdin=subprocess.DEVNULL)
        return tuple(int(x) for x in r.stdout.split()) if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def coach(cfg):
    """agent-usage-coach as configured -> {python, root, home, pkg, main, version, problem}: `problem` is why it
    cannot be used (None: interpreter >= 3.12 and `<root>/agent_usage_coach/__main__.py` present)."""
    import shutil
    root = expand(cfg.get("coach_root") or siblings.locate(DEFAULTS["coach_root"]))
    home = expand(cfg.get("coach_home") or DEFAULTS["coach_home"])
    pkg = os.path.join(root, "agent_usage_coach")
    out = {"root": root, "home": home, "pkg": pkg, "main": os.path.join(pkg, "__main__.py"), "python": "",
           "version": None, "problem": None}
    given = cfg.get("coach_python") or ""
    want = [expand(given) if "/" in given else shutil.which(given)] if given else \
        [shutil.which(n) for n in ("python3",) + tuple(f"python3.{m}" for m in range(20, COACH_MIN[1] - 1, -1))]
    tried = []
    for py in dict.fromkeys(p for p in want if p):
        v = _py_version(py)
        if v and v >= COACH_MIN:
            out.update(python=py, version=v)
            break
        tried.append(f"{py} " + (".".join(map(str, v)) if v else "(not answering)"))
    if not out["python"]:
        out["problem"] = ("no python 3.12 or later: " + ", ".join(tried) if tried else "no python3 on PATH") + \
            " (config coach_python)"
    elif not os.path.isfile(out["main"]):
        out["problem"] = f"{out['main']} is missing (config coach_root)"
    return out


def coach_run(co, args, cwd=None, timeout=120):
    """`<coach_python> <coach_root>/agent_usage_coach ARGS...` -> CompletedProcess, None when it could not run."""
    import subprocess
    from . import accounts, runner
    try:
        return subprocess.run([co["python"], co["pkg"]] + list(args), capture_output=True, text=True, cwd=cwd,
                              timeout=timeout, env=accounts.env_for(accounts.MAIN, runner.child_env()), stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None


def coach_failed(what, r):
    """Why coach call `what` (its CompletedProcess `r`, None: could not run) failed, in one line."""
    if r is None:
        return f"`{what}` could not run"
    err = (r.stderr or r.stdout or "").strip().splitlines()
    return f"`{what}` exited {r.returncode}" + (f": {err[-1][:300]}" if err else "")


def coach_lacks(co, sub):
    """None when coach `co` answers `<sub> --help` (e.g. "handoff": an older coach has no such command), else why."""
    r = coach_run(co, sub.split() + ["--help"], timeout=30)
    return None if r is not None and r.returncode == 0 else coach_failed(f"{sub} --help", r) + \
        f" ({co['pkg']} has no usable `{sub}`)"


def load() -> dict:
    cfg = siblings.apply(_merge(dict(DEFAULTS), _file()), DEFAULTS)
    cfg.update({key: os.environ[var] for var, key in _ENV.items() if os.environ.get(var)})
    cfg["max_parallel"] = os.environ.get("CCBRIDGE_MAX_PARALLEL") or cfg["max_parallel"]
    GOOD[str(path())] = validate(cfg)["store"]
    return cfg


def save(updates, defaults=True):
    """Write `updates` into config.json, with every default it lacks (`defaults=False`: only what it already has).
    Under the flock `config.lock` from the read to the replace: two writers never drop each other's keys. `updates` may
    be a function of the current settings (before the environment) returning them: a read-modify-write under that lock
    (`ab on --name`, `ab define`). A home FORBID_VAR lists (the suite's real ones) is refused before anything is made."""
    from . import jobs                  # jobs imports this module
    p = refuse_forbidden_home("config writes", h=path().parent) / "config.json"
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with jobs.locked(p.with_name("config.lock")):
        user = _file()
        if callable(updates):
            updates = updates(_merge(dict(DEFAULTS), user))
        updates = dict({"store_off": ""} if updates.get("store", user.get("store", "off")) != user.get("store", "off") and "store_off" in user else {}, **updates)    # until it is on again
        validate(_merge(_merge(dict(DEFAULTS), user), updates))
        cur = _merge(_merge(dict(DEFAULTS), user) if defaults else user, updates)
        jobs.write_json(p, cur)         # its temp file is this process's own
    return cur
