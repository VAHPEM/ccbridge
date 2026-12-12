# -*- coding: utf-8 -*-
"""API billing for worker jobs and Eureka panes (Ve, 2026-12-12: "Bật/tắt bằng một lệnh"; the orchestrator decides).

Billing is "subscription" (Claude Code's login) or "api" (ANTHROPIC_API_KEY in that one child's environment). The
default for new worker jobs and Eureka panes is config `api_billing` (`ccbridge config api_billing=true|false`, the
one switch); a task (`task new` / `task continue` / `review new --billing`) or a single job (`run --billing`) names
its own. The key lives only in the macOS login Keychain (generic password, service SERVICE); `child_key` reads it
when a job's runner (`runner.spawn_child`) or an Eureka pane's PTY host (`ptyhost`) starts the child, and it goes
only into that child's environment: never into a file (meta, task.json, spec.json, logs), argv, output or the board.
Never the API for lab / Mast / untrusted work or a worker with Chrome (its env could leak), never orchestrator panes
0-6 (`termlaunch.pane_env` strips the keys), never beacon's own API roles (their budgets stay 0; with the key the
child also gets CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1, so hooks, MCP servers and the worker's Bash never see it; a beacon
job's child is beacon's supervisor, so its Claude Code gets the read command as `apiKeyHelper` instead: `helper_meta`).
A worker's Bash reading the Keychain item itself is denied by command text (`worker_sandbox`), best effort: the only OS
boundary is Mast's sandbox."""
import datetime
import json
import os
import subprocess

API, SUB = "api", "subscription"
CHOICES = (API, SUB)
SERVICE = "ccbridge-anthropic-api"
SECURITY = "/usr/bin/security"
TEST_SECURITY = "CCBRIDGE_TEST_SECURITY"      # test seam: a fake `security` (tests never read the real Keychain)
KEY_VAR = "ANTHROPIC_API_KEY"
SCRUB_VAR = "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"
MISSING = "api requested, key missing: subscription"
PANE_READ_TIMEOUT = 2   # F2: the PTY host reads before it binds its socket; the starter waits 10 s (termsess)
STORE_CMD = f'security add-generic-password -U -a "$USER" -s {SERVICE} -w'


class Refused(ValueError):
    """`--billing api` for work that may never get the key."""


def add_arg(p, what, choices=CHOICES):
    p.add_argument("--billing", choices=choices, help=f"bill {what} to the API key (Keychain) or the subscription "
                   "(default: config api_billing; untrusted / Mast / --chrome work: subscription only)")


def read_key(timeout=10):
    """The API key from the Keychain, else None (no item, a locked Keychain, no `security`, a timeout). Never logged,
    never raised with: the caller falls back to the subscription."""
    try:
        r = subprocess.run([os.environ.get(TEST_SECURITY) or SECURITY, "find-generic-password", "-s", SERVICE, "-w"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    key = (r.stdout or "").strip() if r.returncode == 0 else ""
    return key if key and "\n" not in key and "\0" not in key else None


def key_helper():
    """Claude Code's `apiKeyHelper` for a beacon-kind job (F1): the Keychain read command (never the key). Claude Code
    runs it itself, so beacon's supervisor (`watch`: lighthouse, notify_cmd), its hooks and MCP servers never hold it."""
    import shlex
    return f"{shlex.quote(os.environ.get(TEST_SECURITY) or SECURITY)} find-generic-password -s {SERVICE} -w"


def helper_meta(job, meta):
    """`runner.run_beacon`: meta with `api_key_helper` when the job bills the API and the Keychain holds a key (the
    read only checks; the key is dropped), else the fallback recorded and the meta on the subscription."""
    if meta.get("billing") != API:
        return meta
    if not read_key():
        job.update(billing=SUB, billing_why=MISSING)
        return dict(meta, billing=SUB, billing_why=MISSING)
    return dict(meta, api_key_helper=key_helper())


def key_present():
    """`doctor`: whether the Keychain holds a key (never the key)."""
    return read_key() is not None


def child_key(billing, timeout=10):
    """-> (extra env, fields): for billing API with a key, the child's env gets it (and the subprocess scrub);
    without one the fields say the job runs on the subscription and why. Nothing else is touched."""
    if billing != API:
        return {}, {}
    key = read_key(timeout)
    if not key:
        return {}, {"billing": SUB, "billing_why": MISSING}
    return {KEY_VAR: key, SCRUB_VAR: "1"}, {}


def check(choice, *, mast=False, labhand=False, holds=(), chrome=None, what="--billing api", cfg=None):
    """Refuse `choice` API for untrusted work: Mast / --untrusted, --allow-labhand, a lab hold, Chrome (`chrome`: the
    task's --chrome / --no-chrome, None: config `worker_chrome` decides, as `runner.chrome_fields` will: F4)."""
    if choice != API:
        return
    if chrome is None and (cfg or {}).get("worker_chrome") is True:
        chrome = "config worker_chrome=true (a browser in Ve's account; --no-chrome for this task)"
    from .runner import LAB_HOLDS
    why = ("--mast / untrusted work" if mast else "--allow-labhand (lab work)" if labhand else
           "a lab hold" if LAB_HOLDS & set(holds or ()) else
           (chrome if isinstance(chrome, str) else "--chrome (a browser in Ve's account)") if chrome else "")
    if why:
        raise Refused(f"refused: {what} for {why}: untrusted work runs on the subscription only (a worker that reads "
                      "untrusted content could leak its environment)")


def untrusted(d):
    """Task data `d` is untrusted work: Mast / --untrusted, --allow-labhand or a lab hold."""
    from .runner import LAB_HOLDS
    return bool(d.get("mast") or d.get("allow_labhand") or LAB_HOLDS & set(d.get("holds") or ()))


def fields(cfg, src, chrome):
    """The billing meta fields of a new job: `billing` api | subscription, `billing_why` (where the choice came from,
    or why API was not used). `src`: task.json data or a single job's fields (`billing`: its own choice);
    `chrome`: the job's `runner.chrome_fields`."""
    own = src.get("billing") if src.get("billing") in CHOICES else None
    want = own or (API if cfg.get("api_billing") is True else SUB)
    why = ("task" if "workdir" in src else "job") if own else "config"      # task.json has a workdir, a job none
    if want == SUB:
        return {"billing": SUB, "billing_why": why}
    if chrome.get("chrome_lab") or src.get("mast") or src.get("allow_labhand"):
        return {"billing": SUB, "billing_why": "untrusted: subscription"}
    if chrome.get("chrome"):
        return {"billing": SUB, "billing_why": "chrome: subscription"}
    return {"billing": API, "billing_why": why}


def with_chrome(cfg, src):
    """`runner.chrome_fields` plus `fields`: what a new job's meta gets for its browser and its billing."""
    from .runner import chrome_fields
    ch = chrome_fields(cfg, src)
    return dict(ch, **fields(cfg, src, ch))


def label(m):
    """`api` / `subscription` plus why, for `task show`, the board and the run board's job row."""
    b = m.get("billing") or SUB
    why = m.get("billing_why") or ""
    return f"{b} ({why})" if why else b


def task_set(t, choice, why=""):
    """`task continue --billing`: the task's next jobs bill `choice` (refused for untrusted work). -> a line."""
    from . import config, tasks
    d = t.data
    check(choice, mast=bool(d.get("mast")), labhand=bool(d.get("allow_labhand")), holds=d.get("holds") or (),
          chrome=d.get("want_chrome"), cfg=config.load())
    if choice == API and d.get("review_of"):          # a review reads its implementer's output: round 5 review F1
        try:
            of = tasks.resolve(d["review_of"]).data
        except Exception:                             # implementer unreadable: could not look, so no API
            raise Refused(f"refused: --billing api: the reviewed task {d['review_of']} could not be read")
        if untrusted(of):
            raise Refused("refused: --billing api for a review of untrusted work: it runs on the subscription only")
    if d.get("billing") == choice:
        return f"billing stays {choice}"
    t.update(billing=choice)
    t.log_decision("task billing", t.id, f"billing={choice}", why or "task continue --billing")
    return f"billing: {choice} for the next jobs"


# --- the Eureka pane ---------------------------------------------------------------------------------------------
def _store():
    from . import config
    return config.home() / "eureka_billing.json"


def _pane_key(repo, pane):
    from . import eureka_ids
    return f"{os.path.realpath(str(repo))}|{eureka_ids.norm(pane)}"


def eureka_billing(repo, pane, cfg):
    """An Eureka pane's billing at its (re)start: its own `eureka open --billing`, else config `api_billing`."""
    try:
        with open(_store(), encoding="utf-8") as f:
            own = json.load(f).get(_pane_key(repo, pane))
    except (OSError, ValueError, AttributeError):
        own = None
    return own if own in CHOICES else API if cfg.get("api_billing") is True else SUB


def eureka_set(repo, pane, choice):
    """`eureka open --billing api|subscription|config` (config: forget the pane's own choice). Read-modify-write
    under the file's flock, written atomically. -> the pane's choice before (None: none), to undo a refused open."""
    import fcntl
    path = _store()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path) + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            data = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            data = {}
        k = _pane_key(repo, pane)
        old = data.get(k)
        if choice in CHOICES:
            data[k] = choice
        else:
            data.pop(k, None)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, sort_keys=True)
        os.replace(tmp, path)
    return old if old in CHOICES else None


def pane_env(spec):
    """The PTY host, at its child's start: (extra env, state fields). Only an Eureka pane's spec may ask for the API
    (`termlaunch.describe`); panes 0-6 never get a key whatever their spec says."""
    if spec.get("role") != "eureka" or spec.get("billing") not in CHOICES:
        return {}, {}
    env, fallback = child_key(spec["billing"], PANE_READ_TIMEOUT)
    return env, fallback or {"billing": spec["billing"]}


# --- spend ---------------------------------------------------------------------------------------
def spend(days=1, now=None):
    """API jobs per day: [(YYYY-MM-DD, jobs, usd)] for the last `days` days, today first. A job counts on the day it
    was created (its id's date), its cost from its result (Claude Code's `total_cost_usd`, beacon's sum of them)."""
    from . import jobs
    today = (now or datetime.datetime.now()).date()
    want = [(today - datetime.timedelta(days=i)).strftime("%Y%m%d") for i in range(days)]
    out = {d: [0, 0.0] for d in want}
    root = jobs.config.jobs_dir()
    names = os.listdir(root) if root.is_dir() else []
    for name in names:
        day = name[:8]
        if day not in out:
            continue
        j = jobs.Job(root / name)
        if j.meta.get("billing") != API:
            continue
        out[day][0] += 1
        cost = (j.result or {}).get("cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            out[day][1] += float(cost)
    return [(f"{d[:4]}-{d[4:6]}-{d[6:]}", out[d][0], round(out[d][1], 4)) for d in want]


def summary(cfg, days=7):
    """{"on", "today_jobs", "today_usd", "week_usd", "days"}: the board's usage box and `board` (never the key)."""
    rows = spend(days)
    return {"on": cfg.get("api_billing") is True, "today_jobs": rows[0][1], "today_usd": rows[0][2],
            "week_usd": round(sum(r[2] for r in rows), 4), "days": [list(r) for r in rows]}


def line(cfg):
    s = summary(cfg)
    return (f"API billing {'on' if s['on'] else 'off'} (`ccbridge config api_billing=true|false`) · today "
            f"{s['today_jobs']} API job(s) ${s['today_usd']:.2f} · 7 days ${s['week_usd']:.2f}")


def doctor_row(cfg):
    """("OK" | "WARN", "API billing", detail): on/off, whether the Keychain holds a key (never the key), today's jobs."""
    s, has = summary(cfg, 1), key_present()
    detail = (f"{'on' if s['on'] else 'off'} (config api_billing) · key in Keychain ({SERVICE}): "
              f"{'yes' if has else 'no'} · today {s['today_jobs']} API job(s), ${s['today_usd']:.2f}")
    if not has:
        detail += f" · store it: {STORE_CMD}"
    return ("WARN" if s["on"] and not has else "OK"), "API billing", detail


def board(cfg):
    """runs.json `usage.api`: {"on", "today_jobs", "today_usd"} (a failed read: zeros, never an error, never a key)."""
    try:
        s = summary(cfg, 1)
    except Exception:  # noqa: BLE001 - the board never fails for its spend line
        s = {"on": cfg.get("api_billing") is True, "today_jobs": 0, "today_usd": 0.0}
    return {"on": s["on"], "today_jobs": s["today_jobs"], "today_usd": s["today_usd"]}
