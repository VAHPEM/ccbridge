# -*- coding: utf-8 -*-
"""API billing for worker jobs and Eureka panes (Ve, 2026-12-12: "Bật/tắt bằng một lệnh"; the orchestrator decides).

Billing is "subscription" (Claude Code's login) or "api" (Claude Code's `apiKeyHelper` setting). The default for
new worker jobs and Eureka panes is config `api_billing` (`ccbridge config api_billing=true|false`, the one switch); a
task (`task new` / `task continue` / `review new --billing`) or a single job (`run --billing`) names its own. The key
lives only in the macOS login Keychain (generic password, service SERVICE). When a job's runner (`runner.run_claude`
/ `run_beacon`: `helper_meta`) or an Eureka pane's PTY host (`ptyhost`: `pane_argv`) starts the child, it only checks
that the Keychain holds a key; that child's Claude Code gets the read command (`key_helper`) as `apiKeyHelper` in the
`--settings` it already receives and runs it itself. The key is in no env (P59 T2: ANTHROPIC_API_KEY plus
CLAUDE_CODE_SUBPROCESS_ENV_SCRUB made Claude Code force permission mode default: a `-p` job could use no tool), file
(meta, task.json, spec.json, settings, logs), argv, output or the board; an inherited ANTHROPIC_API_KEY is still
stripped (`termlaunch.API_KEYS`). Never the API for lab / Mast / untrusted work or a worker with Chrome, never
orchestrator panes 0-6 or the Overview pane, never beacon's own API roles (budgets 0; its supervisor never holds it).
A worker's Bash reading the Keychain item itself is denied by command text (`worker_sandbox`), best effort: the only OS
boundary is Mast's sandbox."""
import datetime
import json
import os
import subprocess

from . import store_freeze

API, SUB = "api", "subscription"
CHOICES = (API, SUB)
LOCAL = "local"         # a `--model local` job (`localmodel`): a label only, never a choice
SERVICE = "ccbridge-anthropic-api"
SECURITY = "/usr/bin/security"
TEST_SECURITY = "CCBRIDGE_TEST_SECURITY"      # test seam: a fake `security` (tests never read the real Keychain)
KEY_VAR = "ANTHROPIC_API_KEY"                   # never set by ccbridge: only stripped (`termlaunch.API_KEYS`)
SCRUB_VAR = "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"  # never set either: it forces permission mode default (P59 T2)
MISSING = "api requested, key missing: subscription"
NO_INLINE = "api requested, --settings not inline JSON: subscription"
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
    """Claude Code's `apiKeyHelper` for an API-billed job or Eureka pane: the Keychain read command (never the key).
    Claude Code runs it itself, so no env (beacon's supervisor, hooks, MCP servers, the worker's Bash) holds it."""
    import shlex
    return f"{shlex.quote(os.environ.get(TEST_SECURITY) or SECURITY)} find-generic-password -s {SERVICE} -w"


def helper_meta(job, meta):
    """`runner.run_claude` / `run_beacon`: meta with `api_key_helper` when the job bills the API and the Keychain holds
    a key (the read only checks; the key is dropped), else the fallback recorded and the meta on the subscription."""
    if meta.get("billing") != API:
        return meta
    if not read_key():
        job.update(billing=SUB, billing_why=MISSING)
        return dict(meta, billing=SUB, billing_why=MISSING)
    return dict(meta, api_key_helper=key_helper())


def key_present():
    """`doctor`: whether the Keychain holds a key (never the key)."""
    return read_key() is not None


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
    """The billing meta fields of a new job: `billing` api | subscription | local, `billing_why` (where the choice came from,
    or why API was not used). `src`: task.json data or a single job's fields (`billing`: its own choice);
    `chrome`: the job's `runner.chrome_fields`."""
    if src.get("model") == LOCAL:
        return {"billing": LOCAL, "billing_why": "this machine's model: cost 0"}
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


def task_check(t, choice):
    """Refuse `choice` for the task's next jobs (untrusted work never bills the API); writes nothing."""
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


def task_set(t, choice, why=""):
    """`task continue --billing`: the task's next jobs bill `choice` (`task_check` first). -> a line."""
    task_check(t, choice)
    if t.data.get("billing") == choice:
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
    from . import eureka_docs, tasks
    if tasks.on():                                # no answer of the store: never the API unasked
        own = eureka_docs.billing(repo, pane, unknown=SUB)
        return own if own in CHOICES else API if cfg.get("api_billing") is True else SUB
    try:
        with open(_store(), encoding="utf-8") as f:
            own = json.load(f).get(_pane_key(repo, pane))
    except (OSError, ValueError, AttributeError):
        own = None
    return own if own in CHOICES else API if cfg.get("api_billing") is True else SUB


def eureka_set(repo, pane, choice):
    """`eureka open --billing api|subscription|config` (config: forget the pane's own choice). Read-modify-write
    under the file's flock, written atomically. -> the pane's choice before (None: none), to undo a refused open.
    Config `store` on: the document `billing.eureka` under its row's lock (`eureka_docs`)."""
    from . import eureka_docs, tasks
    if tasks.on():
        old = eureka_docs.set_billing(repo, pane, choice if choice in CHOICES else None)
        return old if old in CHOICES else None
    import fcntl
    path = _store()
    path.parent.mkdir(parents=True, exist_ok=True)
    with store_freeze.write(path), open(str(path) + ".lock", "a") as lk:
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


def with_helper(argv):
    """argv with `apiKeyHelper` = `key_helper()` in its last inline `--settings` JSON object (`--settings V` or
    `--settings=V`); no `--settings`: one holding only it; a `--settings` that is no inline object (a file) or has no
    value: None (a second one could replace its rules)."""
    argv = list(argv)
    eq = "--settings="
    at = [i for i, a in enumerate(argv) if a == "--settings" or a.startswith(eq)]
    if not at:
        return argv + ["--settings", json.dumps({"apiKeyHelper": key_helper()}, separators=(",", ":"))]
    i = at[-1]
    if argv[i] == "--settings":
        if i + 1 >= len(argv):
            return None
        i, raw, pre = i + 1, argv[i + 1], ""
    else:
        raw, pre = argv[i][len(eq):], eq
    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    argv[i] = pre + json.dumps(dict(obj, apiKeyHelper=key_helper()), separators=(",", ":"))
    return argv


def pane_argv(spec):
    """The PTY host, at its child's start: (argv, state fields). Only an Eureka pane's spec may ask for the API
    (`termlaunch.describe`); with a key in the Keychain its Claude Code gets `apiKeyHelper` via `--settings` (the read
    command: no key in env or argv). Panes 0-6 and the Overview pane keep their argv whatever their spec says."""
    argv = [str(a) for a in spec["argv"]]
    if spec.get("role") != "eureka" or spec.get("billing") not in CHOICES:
        return argv, {}
    if spec["billing"] != API:
        return argv, {"billing": SUB}
    if not read_key(PANE_READ_TIMEOUT):
        return argv, {"billing": SUB, "billing_why": MISSING}
    out = with_helper(argv)
    return (out, {"billing": API}) if out else (argv, {"billing": SUB, "billing_why": NO_INLINE})


# --- spend ---------------------------------------------------------------------------------------
def spend(days=1, now=None):
    """API jobs per day: [(YYYY-MM-DD, jobs, usd)] for the last `days` days, today first. A job counts on the day it
    was created (its id's date), its cost from its result (Claude Code's `total_cost_usd`, beacon's sum of them)."""
    from . import jobs, tasks
    today = (now or datetime.datetime.now()).date()
    want = [(today - datetime.timedelta(days=i)).strftime("%Y%m%d") for i in range(days)]
    out = {d: [0, 0.0] for d in want}
    root = jobs.config.jobs_dir()
    if tasks.on():
        names = [j.id for j in jobs.all_jobs()]
    else:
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
    from . import proctree
    s, has = summary(cfg, 1), key_present()
    if proctree._linux() and not has:
        return ("WARN" if s["on"] else "INFO"), "API billing", ("Mac only (the key is read from the Keychain)"
                                                                + (": jobs use the subscription" if s["on"] else ""))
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
