# -*- coding: utf-8 -*-
"""API billing for worker jobs and Eureka panes (Ve, 2026-12-12: "Bật/tắt bằng một lệnh"; the orchestrator decides).

Billing is "subscription" (Claude Code's login) or "api" (Claude Code's `apiKeyHelper` setting). The default for
new worker jobs and Eureka panes is config `api_billing` (`ccbridge config api_billing=true|false`, the one switch); a
task (`task new` / `task continue` / `review new --billing`) or a single job (`run --billing`) names its own. The key
lives only in the macOS login Keychain (generic password, service SERVICE), on Linux in a file that systemd-creds
encrypted (`apikey`). On Linux a job's runner (`runner.run_claude` / `run_beacon`: `helper_meta`) starts a relay that holds
the key and speaks to the API for the job (`api_relay`), with the box and without it; the child's `apiKeyHelper` prints a
token of this job only. On macOS, and for an Eureka pane on both (its PTY host, `ptyhost`: `pane_argv`), the starter only
checks that a key can be read; that child's Claude Code gets the read command (`key_helper`) as `apiKeyHelper` in the
`--settings` it already receives and runs it itself. The key is in no env (P59 T2: ANTHROPIC_API_KEY plus
CLAUDE_CODE_SUBPROCESS_ENV_SCRUB made Claude Code force permission mode default: a `-p` job could use no tool), file
(meta, task.json, spec.json, settings, logs), argv, output or the board; an inherited ANTHROPIC_API_KEY is still
stripped (`termlaunch.API_KEYS`). Never the API for lab / Mast / untrusted work or a worker with Chrome, never
orchestrator panes 0-6 or the Overview pane, never beacon's own API roles (budgets 0; its supervisor never holds it).
A worker's Bash reading the stored key itself is denied by command text (`worker_sandbox`), best effort: the OS boundaries
are the box, which does not show the stored key, and Mast's sandbox."""
import json
import os
import subprocess

from . import api_relay, api_rest, apiday, apikey, proctree, store_freeze
from .apiday import API, CHOICES, SUB
LOCAL = "local"         # a `--model local` job (`localmodel`): a label only, never a choice
SERVICE = apikey.NAME
SECURITY = "/usr/bin/security"
TEST_SECURITY = "CCBRIDGE_TEST_SECURITY"      # test seam: a fake `security` (tests never read the real Keychain)
KEY_VAR = "ANTHROPIC_API_KEY"                   # never set by ccbridge: only stripped (`termlaunch.API_KEYS`)
SCRUB_VAR = "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"  # never set either: it forces permission mode default (P59 T2)
MISSING = "api requested, key missing: subscription"
NO_CREDS = f"api requested, no systemd-creds of systemd {apikey.SINCE} or newer: subscription"
NO_INLINE ="api requested, --settings not inline JSON: subscription"
PANE_READ_TIMEOUT = 2   # F2: the PTY host reads before it binds its socket; the starter waits 10 s (termsess)
STORE_CMD = f'security add-generic-password -U -a "$USER" -s {SERVICE} -w'


class Refused(ValueError):
    """`--billing api` for work that may never get the key."""


def add_arg(p, what, choices=CHOICES):
    p.add_argument("--billing", choices=choices, help=f"bill {what} to the API key (`ccbridge apikey`) or the subscription "
                   "(default: config api_billing; of new tasks its share api_share, within api_day_usd_max; untrusted / Mast / --chrome work: subscription only)")


def read_key(timeout=10):
    """The API key from the Keychain (Linux: `apikey.read`), else None (no item, a locked Keychain, no `security`, a
    timeout). Never logged, never raised with: the caller falls back to the subscription."""
    if not keychain():
        return apikey.read(timeout)
    try:
        r = subprocess.run([os.environ.get(TEST_SECURITY) or SECURITY, "find-generic-password", "-s", SERVICE, "-w"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    key = (r.stdout or "").strip() if r.returncode == 0 else ""
    return key if key and "\n" not in key and "\0" not in key else None


def key_helper():
    """Claude Code's `apiKeyHelper` for an API-billed Eureka pane, on macOS for a job too: the Keychain read command, on
    Linux the decrypt command (never the key). Claude Code runs it itself, so no env (beacon's supervisor, hooks, MCP servers, the
    worker's Bash) holds it."""
    import shlex
    if not keychain():
        return apikey.helper()
    return f"{shlex.quote(os.environ.get(TEST_SECURITY) or SECURITY)} find-generic-password -s {SERVICE} -w"


def helper_meta(job, meta, state):
    """`runner.run_claude` / `run_beacon`: meta with `api_key_helper` when the job bills the API and its relay stands
    (Linux; `state["api"]`, for the runner to stop) or a key can be read (macOS: the read only checks), else the fallback
    recorded and the meta on the subscription."""
    if meta.get("billing") != API:
        return meta
    why = ""
    if keychain():
        why = "" if read_key() else MISSING
    else:
        try:
            relay = state["api"] = api_relay.Relay(job).start(apiday._ceiling(state["cfg"], meta))
            return dict(meta, api_key_helper=relay.helper())
        except api_relay.Trouble as e:
            why = f"the API relay did not start ({e}): subscription"
            if str(e) == api_relay.NO_KEY:
                why = NO_CREDS if apikey.trouble() else MISSING
    if why:
        job.update(billing=SUB, billing_why=why)
        return dict(meta, billing=SUB, billing_why=why)
    return dict(meta, api_key_helper=key_helper())


def key_present():
    """`doctor`, `apikey status`: whether a key can be read (never the key)."""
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


def lab(d):
    """Task data `d` has lab access, or had it (`task hold --clear --no-lab`): what its worker read there stays read."""
    return bool(d.get("allow_labhand") or d.get("had_labhand"))


def untrusted(d):
    """Task data `d` is untrusted work: Mast / --untrusted, --allow-labhand (now or before) or a lab hold."""
    from .runner import LAB_HOLDS
    return bool(d.get("mast") or lab(d) or LAB_HOLDS & set(d.get("holds") or ()))


def keychain():
    """The Keychain keeps the key: macOS, or a test with a fake `security`."""
    return not proctree._linux() or TEST_SECURITY in os.environ


def barred(cfg, src, chrome=None):
    """Why work with the data `src` (task.json's or a job's own names) never bills the API, or "". `chrome`: the job's
    `runner.chrome_fields`, None: what the config and `want_chrome` will make of it."""
    if src.get("model") == LOCAL:
        return "this machine's model: cost 0"
    if (chrome or {}).get("chrome_lab") or untrusted(src):
        return "untrusted: subscription"
    want = src.get("want_chrome")
    if chrome.get("chrome") if chrome is not None else want is True or (want is None and cfg.get("worker_chrome") is True):
        return "chrome: subscription"
    if src.get("review_of"):                          # a review reads its implementer's output
        from . import tasks
        try:
            of = tasks.resolve(src["review_of"]).data
        except Exception:  # noqa: BLE001 - could not look, so no API
            return "the reviewed task could not be read: subscription"
        if untrusted(of):
            return "review of untrusted work: subscription"
    return ""


def fields(cfg, src, chrome):
    """The billing meta fields of a new job: `billing` api | subscription | local, `billing_why` (where the choice came
    from, or why API was not used) and, for the API, its place in the day's limit (`apiday.reserve`: the caller holds
    the start lock). `src`: task.json data or a single job's fields (`billing`: its own choice, `billing_why` SHARE:
    the share's); `chrome`: the job's `runner.chrome_fields`."""
    if src.get("model") == LOCAL:
        return {"billing": LOCAL, "billing_why": "this machine's model: cost 0"}
    own = src.get("billing") if src.get("billing") in CHOICES else None
    want = own or (API if apiday.by_default(cfg) else SUB)
    given = src.get("billing_why") if own and src.get("billing_why") in (apiday.SHARE, apiday.CEILING, *api_rest.WHY.values()) else None
    why = given or ("task" if "workdir" in src else "job") if own else "config"      # task.json has a workdir, a job none
    if want == SUB:
        return {"billing": SUB, "billing_why": why}
    if given and cfg.get("api_billing") is not True:        # the switch ends what it began; a named choice stays
        return {"billing": SUB, "billing_why": apiday.OFF}
    if no := barred(cfg, src, chrome):
        return {"billing": SUB, "billing_why": no}
    rest = api_rest.read()
    if rest and (given or not own) and api_rest.closed(rest):       # a choice somebody named is tried all the same
        return {"billing": SUB, "billing_why": api_rest.WHY[rest["kind"]]}
    room = apiday.reserve(cfg)
    room = dict(room, api_try=rest["at"]) if room and rest else room     # its first answer decides (`api_rest.heard`)
    return dict({"billing": API, "billing_why": why}, **room) if room else {"billing": SUB, "billing_why": apiday.FULL}


def for_job(cfg, src):
    """`with_chrome` for a job that starts now (the caller holds the start lock): first ends the API jobs whose runner died."""
    apiday.end_orphans()
    return with_chrome(cfg, src)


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
    check(choice, mast=bool(d.get("mast")), labhand=lab(d), holds=d.get("holds") or (),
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
    if t.data.get("billing") == choice and not t.data.get("billing_why"):
        return "\n".join(filter(None, (f"billing stays {choice}", api_rest.known(choice))))
    t.update(billing=choice, billing_why=None)          # named now: no longer the share's
    t.log_decision("task billing", t.id, f"billing={choice}", why or "task continue --billing")
    return "\n".join(filter(None, (f"billing: {choice} for the next jobs", api_rest.known(choice))))


def tell(choice):
    """`--billing api` at a command that starts something: what is known while the API rests, one line."""
    if said := api_rest.known(choice):
        print(said)


# --- the Eureka pane ---------------------------------------------------------------------------------------------
def _store():
    from . import config
    return config.home() / "eureka_billing.json"


def _pane_key(repo, pane):
    from . import eureka_ids
    return f"{os.path.realpath(str(repo))}|{eureka_ids.norm(pane)}"


def eureka_billing(repo, pane, cfg):
    """An Eureka pane's billing at its (re)start: its own `eureka open --billing`, else config `api_billing` when
    `api_share` is 100. Never the API with a day limit of 0; no other limit counts a pane's cost (`apiday`)."""
    from . import eureka_docs, tasks
    if tasks.on():
        own = eureka_docs.billing(repo, pane, unknown=SUB)      # no answer of the store: never the API unasked
    else:
        try:
            with open(_store(), encoding="utf-8") as f:
                own = json.load(f).get(_pane_key(repo, pane))
        except (OSError, ValueError, AttributeError):
            own = None
    want = own if own in CHOICES else API if apiday.by_default(cfg) else SUB
    return want if apiday.setting(cfg, "api_day_usd_max") > 0 else SUB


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
    (`termlaunch.describe`); with a readable key its Claude Code gets `apiKeyHelper` via `--settings` (the read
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
spend = apiday.spend


def summary(cfg, days=7):
    """{"on", "today_jobs", "today_usd", "week_usd", "days", "share", "limit"}, while the API rests "rest": the sentence: `board` and the run board (no key)."""
    rows, rest = spend(days), api_rest.line()
    return {**({"rest": rest} if rest else {}),"on": cfg.get("api_billing") is True, "today_jobs": rows[0][1], "today_usd": rows[0][2],
            "week_usd": round(sum(r[2] for r in rows), 4), "days": [list(r) for r in rows],
            "share": apiday.setting(cfg, "api_share"), "limit": apiday.setting(cfg, "api_day_usd_max")}


def line(cfg):
    s = summary(cfg)
    return (f"API billing {'on' if s['on'] else 'off'} (`ccbridge config api_billing=true|false`) · {s['share']} % "
            f"of new tasks · today {s['today_jobs']} API job(s) ${s['today_usd']:.2f} of ${s['limit']:g} · 7 days "
            f"${s['week_usd']:.2f}" + (f" · {s['rest']}" if s.get("rest") else ""))


def doctor_row(cfg):
    """("OK" | "WARN" | "INFO", "API billing", detail): on/off, whether a key can be read (never the key), today's jobs."""
    s = summary(cfg, 1)
    if not keychain():
        has, line = apikey.state()
        rest = api_rest.read()
        bad = not has or (rest and rest["kind"] not in api_rest.DAILY)      # those come back by themselves
        line += " (a relay beside each job uses it; no worker gets it)" if has else ""
        return "OK" if not bad else "WARN" if s["on"] else "INFO", "API billing", (
            f"{'on' if s['on'] else 'off'} (config api_billing) · {line} · today {s['today_jobs']} API job(s), ${s['today_usd']:.2f}"
            + (f" · {s['rest']}" if s.get("rest") else ""))
    has = key_present()
    detail = (f"{'on' if s['on'] else 'off'} (config api_billing) · key in Keychain ({SERVICE}): "
              f"{'yes' if has else 'no'} · today {s['today_jobs']} API job(s), ${s['today_usd']:.2f}")
    if not has:
        detail += f" · store it: {STORE_CMD}"
    return ("WARN" if s["on"] and not has else "OK"), "API billing", detail


def board(cfg):
    """runs.json `usage.api`: on or off, share, today's jobs and USD, the day's limit, `rest` while the API rests (a failed read: zeros, never an
    error, never a key)."""
    try:
        s = summary(cfg, 1)
    except Exception:  # noqa: BLE001 - the board never fails for its spend line
        s = {"on": cfg.get("api_billing") is True, "today_jobs": 0, "today_usd": 0.0,
             "share": apiday.setting(cfg, "api_share"), "limit": apiday.setting(cfg, "api_day_usd_max")}
    return {k: s[k] for k in ("on", "today_jobs", "today_usd", "share", "limit", "rest") if k in s}
