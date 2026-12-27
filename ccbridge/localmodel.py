# -*- coding: utf-8 -*-
"""`--model local`: one worker on the model server of this machine (vLLM's Anthropic Messages API).

Chosen by name only (`task new`, `task continue`, `run`), never by a default: config `worker_model`, `model` and the
A/B arms refuse it, a review refuses it. The address and the served name come from config `support_model_url` /
`support_model_name`, read by the runner at the job's start (`prepare`): nothing of them is taken from the caller's
environment. Only a loopback address is accepted. `termlaunch.API_KEYS` stays as it is; on top `child_env` drops every
`ANTHROPIC_*`, provider switch and login token a local child could inherit, then sets its own values, the token being
the fixed word TOKEN. The same values go into the job's `--settings` (`with_settings`): they outrank the `env` of Ve's
user settings and of the repository's, which could otherwise name another address or a real key.

What ends such a run: the server not answering (at the start at once; later `Guard`, DOWN_CHECKS looks in a row),
`local_max_minutes` (`Guard`), `local_max_turns` per session (Claude Code's --max-turns), beacon's own limits.

Usage: a local job's tokens sit under `local` of its usage, its other counters are 0 and its cost is 0 (`usage`), so
no sum of the plan's tokens ever holds them."""
import contextlib
import http.client
import ipaddress
import json
import os
import signal
import threading
import time
from urllib.parse import urlsplit

from . import model_table, store_freeze

NAME = "local"
TOKEN = "local"                     # the Authorization word: the server asks for none; never a key
CONNECT_S, ANSWER_S = 5, 30         # the start check: /v1/models, then a one-token request (a sleeping server hangs)
LOOK_EVERY_S, DOWN_CHECKS = 15, 3   # while it runs
GRACE_S = 20                        # SIGINT, then SIGTERM to the group, then SIGKILL
MIN_CONTEXT = 120_000               # Claude Code's smallest auto-compact window is 100,000, plus one answer
MAX_OUTPUT = 16_000
DENY = ("WebSearch", "WebFetch")    # the first runs on Anthropic's servers, the second asks them about each domain
DROP = ("ANTHROPIC_", "CLAUDE_CODE_USE_", "CLAUDE_CODE_OAUTH_", "CLAUDE_CODE_SKIP_", "AWS_BEARER_TOKEN_BEDROCK")
# named as empty in the job's settings: `child_env` cannot drop what another settings file's `env` sets. Another
# provider, another way to the server (socket, headers), a key or a login
EMPTY = tuple("CLAUDE_CODE_USE_" + k for k in ("BEDROCK", "VERTEX", "FOUNDRY", "MANTLE", "ANTHROPIC_AWS",
                                               "ANTHROPIC_GOOGLE_CLOUD", "GATEWAY")) + (
    "ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_UNIX_SOCKET", "ANTHROPIC_API_KEY", "ANTHROPIC_FOUNDRY_API_KEY",
    "ANTHROPIC_AWS_API_KEY", "AWS_BEARER_TOKEN_BEDROCK", "CLAUDE_CODE_OAUTH_TOKEN")
FIELDS = ("input", "output", "cache_read", "cache_write", "total")
CTX_KEY = "max_session_context_tokens"


class Refused(ValueError):
    """`local` cannot be used here: one sentence saying why."""


class NotSet(Refused):
    """No address or no name in the config: not ready, so a job takes the fallback (`model_table.away`)."""


def is_local(src):
    """A task's data or a job's meta that runs on this machine's model."""
    return (src or {}).get("model") == NAME


# --- config ------------------------------------------------------------------------------------------------------
def check_config(cfg):
    """config.validate: types, and `local` never as a default (nobody gets it without asking)."""
    for key in ("support_model_url", "support_model_name"):
        if not isinstance(cfg[key], str):
            raise SystemExit(f"ccbridge: {key} must be a string")
    for key, low in (("local_max_turns", 1), ("local_max_minutes", 1), ("support_model_context", MIN_CONTEXT)):
        if type(cfg[key]) is not int or cfg[key] < low:
            raise SystemExit(f"ccbridge: {key} must be a whole number >= {low}")
    arms = [a for ab in [cfg["ab_experiment"], *cfg["ab_experiments"]] for a in (ab.get("arms") or {}).values()]
    if NAME in [cfg["worker_model"], cfg["model"]] + [a.get("model") for a in arms]:
        raise SystemExit("ccbridge: the model `local` is chosen per task (--model local), never as a default")


def server(cfg):
    """(scheme, host, port, base url, model name) from the config, or Refused: not set (NotSet), or not a loopback address."""
    url, name = (cfg.get("support_model_url") or "").strip(), (cfg.get("support_model_name") or "").strip()
    if not url:
        raise NotSet("the model `local` is not set up: set config support_model_url and support_model_name")
    try:
        u = urlsplit(url)
        host, port = u.hostname or "", u.port or (443 if u.scheme == "https" else 80)
    except ValueError:
        raise Refused("config support_model_url is not an address")
    if u.scheme not in ("http", "https") or "@" in u.netloc or u.query or u.fragment:
        raise Refused("config support_model_url must be a plain http(s) address without a login or a query")
    if not _loopback(host):
        raise Refused("config support_model_url is not a loopback address (127.0.0.1, ::1, localhost): "
                      "the model `local` runs on this machine only")
    if not name:
        raise NotSet("the model `local` is not set up: set config support_model_name")
    if any(c.isspace() for c in name) or name.startswith("-") or "claude" in name.lower():
        raise Refused("config support_model_name must be one word, not starting with '-' and without \"claude\" in it "
                      "(the token count tells local work from the plan's by the name)")
    where = f"[{host}]" if ":" in host else host
    return u.scheme, host, port, f"{u.scheme}://{where}:{port}{u.path.rstrip('/')}", name


def _loopback(host):
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host) in (ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1"))
    except ValueError:
        return False


def checked(cfg, model, billing=None):
    """`model` for a new job; `local` only when the config allows it (Refused otherwise). Not set up is only not ready."""
    if model == NAME:
        with contextlib.suppress(NotSet):
            server(cfg)
        _pair(model, billing)
    return model


def _pair(model, billing):
    if model == NAME and billing == "api":
        raise Refused("--billing api and --model local exclude each other: a local run bills nothing")


def not_for_review(model):
    if model == NAME:
        raise Refused("a review never runs on the model `local`: name a Claude model")


# --- the server --------------------------------------------------------------------------------------------------
def _send(cfg, method, path, body=None, timeout=CONNECT_S):
    """The connection with the request sent, straight to the server: no proxy, no redirect followed. The caller closes it."""
    scheme, host, port, base, _ = server(cfg)
    kind = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    c = kind(host, port, timeout=timeout)
    try:
        c.request(method, urlsplit(base).path + path, None if body is None else json.dumps(body),
                  {"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"})
    except BaseException:
        c.close()
        raise
    return c


def _ask(cfg, method, path, body=None, timeout=CONNECT_S):
    """(status, bytes) of the server's answer."""
    c = _send(cfg, method, path, body, timeout)
    try:
        r = c.getresponse()
        return r.status, r.read(1 << 20)
    finally:
        c.close()


def down(cfg, answer=True):
    """Why the server cannot take a job now (one sentence), or "". `answer`: also ask it for one token, which a
    server that is asleep does not give although it still accepts connections."""
    name = server(cfg)[4]
    try:
        status, raw = _ask(cfg, "GET", "/v1/models")
        if status != 200:
            return f"the local model server is not ready (HTTP {status})"
        if not answer:
            return ""
        if name not in [m.get("id") for m in json.loads(raw)["data"]]:
            return f"the local model server does not serve {name} (config support_model_name)"
        status, _ = _ask(cfg, "POST", "/v1/messages", {"model": name, "max_tokens": 1, "messages": [
            {"role": "user", "content": "hi"}]}, ANSWER_S)
        return "" if status == 200 else f"the local model server is asleep or broken (HTTP {status} to a short request)"
    except (OSError, http.client.HTTPException):
        return "the local model server does not answer: it is away or asleep"
    except (ValueError, KeyError, TypeError, AttributeError):
        return "the local model server gave an answer that is not a model server's"


def why_not(cfg):
    """`down`, a refused address or name included."""
    try:
        return down(cfg)
    except Refused as e:
        return str(e)


def require_up(t, job, cfg):
    """A task's start on `local` with a refused address ends here, `failed_to_start` with the sentence. A server that is
    away gave the task another model before the job was made (`model_table.away`)."""
    try:
        checked(cfg, job.meta.get("model"))
    except Refused as e:
        why = str(e)
        from .orch_base import OrchestratorError, fail_job
        fail_job(job, why, cost_usd=0.0)
        t.update(status="failed_to_start", error=why, queued_reason=None, waiting_for=None)
        raise OrchestratorError(why)


# --- the job's limits, environment and command -------------------------------------------------------------------
def session_context(cfg):
    """beacon's session limit: below the auto-compact window, itself below the model's context less one answer."""
    return cfg["support_model_context"] * 7 // 10


def sets(cfg, d):
    """`--set` items of the run's init step: a local task's session limit fits the model (a smaller own one stays);
    haiku: `model_table.marks`."""
    given = model_table.marks(d.get("model"), d.get("sets"))
    if not is_local(d):
        return given
    own, top = [kv.partition("=")[2] for kv in given if kv.partition("=")[0] == CTX_KEY], session_context(cfg)
    if own and own[-1].isdigit() and 0 < int(own[-1]) <= top:
        return given
    return [kv for kv in given if kv.partition("=")[0] != CTX_KEY] + [f"{CTX_KEY}={top}"]


def context_of(cfg, d):
    """The session limit a task's run should have (`task continue --model`), None: nothing names one."""
    every = [(k, v) for k, v in (cfg.get("beacon_defaults") or {}).items()]
    every += [kv.partition("=")[::2] for kv in sets(cfg, d)]
    return next((str(v) for k, v in reversed(every) if k == CTX_KEY), None)


def change(t, cfg, model=None, choice=None, rule=None, why=""):
    """`task continue --model / --billing`: checks what the task would have after both (Refused, billing.Refused,
    ValueError) and writes nothing. -> a function for `continue_task(apply=)`, which writes both once nothing refuses
    the continue any more, -> lines. `rule`: why no person chose the model (the short path); `why`:
    the person's reason."""
    from . import apiday, billing, config, jobs
    from .orch_base import OrchestratorError
    d = t.data
    if choice:
        billing.task_check(t, choice)
    if model:
        checked(cfg, config.check_model(model), choice or apiday.named(d))
        model_table.on_review(cfg, d, model) if d.get("review_of") else model_table.allow(model, d)
    elif choice:
        _pair(d.get("model"), choice)

    def apply():
        if (model or choice) and (busy := jobs.active_job_in(d["workdir"])):       # the start would refuse it
            raise OrchestratorError(f"job {busy.id} already runs in {d['workdir']}")
        lines = [set_model(t, cfg, model, choice, rule, why)] if model else []       # first: its ledger write can fail
        return ([billing.task_set(t, choice)] if choice else []) + lines
    return apply


def fit(t, cfg, model):
    """beacon's session limit in the task's run as `model` needs it (the ledger write can fail). -> what puts the old one back."""
    from .orch_base import ledger_op
    d = t.data
    if not os.path.exists(os.path.join(d.get("beacon_run") or "", "ledger.db")):
        return lambda: None
    old = context_of(cfg, d)
    size = context_of(cfg, dict(d, model=model)) or (old and str(model_table.CONTEXT))
    if not size or size == old:
        return lambda: None
    has = ((ledger_op(cfg, t, "config") or {}).get("config") or {}).get(CTX_KEY)      # `ccbridge config TASK` sets it only there
    back = str(has) if has is not None else old or str(model_table.CONTEXT)
    ledger_op(cfg, t, "set_config", pairs=[(CTX_KEY, size)])
    return lambda: ledger_op(cfg, t, "set_config", pairs=[(CTX_KEY, back)])


@store_freeze.whole
def set_model(t, cfg, model, choice=None, rule=None, why="", failed=None, fitted=False):
    """The model of the task's next jobs (`choice`: their new billing), with the session limit that fits it. -> a line.
    `failed`: the attempt before did not pass (None: a `rule` says so). `fitted`: the run has the limit already (`fit`)."""
    from . import apiday, config, store_routes, tasks
    d = t.data
    if d.get("review_of"):
        not_for_review(model)
    model = checked(cfg, config.check_model(model), choice or apiday.named(d))
    if not fitted:
        fit(t, cfg, model)
    what = store_routes.facts(t) if tasks.on() else None        # files and maybe a `ps`: never inside the transaction
    with tasks.together([t]):
        store_routes.again(t, model, rule, what, why, failed)
        t.log_decision("task model", t.id, f"model={model}", rule or why or "task continue --model")
    return f"model: {model} for the next jobs"


def env_values(cfg):
    """What a local job's Claude Code gets, in its environment and in its settings."""
    base, name = server(cfg)[3:]
    size = cfg["support_model_context"]
    out = {"ANTHROPIC_BASE_URL": base, "ANTHROPIC_AUTH_TOKEN": TOKEN, "CLAUDE_CODE_SUBAGENT_MODEL": name,
           "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(size), "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(MAX_OUTPUT),
           "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(size - MAX_OUTPUT - 4000),
           "CLAUDE_CODE_MAX_RETRIES": "2", "API_TIMEOUT_MS": "300000",
           # no telemetry, updates, connectors; the server knows no beta fields, server tools or tool search
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_TELEMETRY": "1", "DISABLE_ERROR_REPORTING": "1",
           "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": "1", "ENABLE_TOOL_SEARCH": "false",
           "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
           "CLAUDE_CODE_ATTRIBUTION_HEADER": "0"}      # changes with every request: defeats the prefix cache
    out.update({f"ANTHROPIC_{k}MODEL": name for k in ("", "SMALL_FAST_", "DEFAULT_OPUS_", "DEFAULT_SONNET_",
                                                      "DEFAULT_HAIKU_", "DEFAULT_FABLE_")})
    return out


def child_env(cfg, env):
    """`env` (already without API keys, `runner.child_env`) for a local child."""
    out = {k: v for k, v in env.items() if not k.startswith(DROP)}
    out.update(env_values(cfg))
    for k in ("NO_PROXY", "no_proxy"):          # a proxy of the caller's never sees the requests
        out[k] = ",".join(x for x in (env.get(k), "127.0.0.1,localhost,::1") if x)
    return out


def with_settings(cfg, argv):
    """argv with the same values in its inline `--settings` JSON (EMPTY named as empty) and the tools
    that need Anthropic's servers denied."""
    argv = list(argv)
    i = max(i for i, a in enumerate(argv[:-1]) if a == "--settings") + 1
    obj = json.loads(argv[i])
    obj["env"] = dict(obj.get("env") or {}, **dict.fromkeys(EMPTY, ""), **env_values(cfg))
    perms = obj.setdefault("permissions", {})
    perms["deny"] = list(perms.get("deny") or []) + list(DENY)
    argv[i] = json.dumps(obj, separators=(",", ":"))
    return argv


def prepare(cfg, meta):
    """The runner, before it builds the command: meta with the served name, the turn limit and inline settings;
    Refused when the address is not loopback or the server cannot take the job. Another model: meta as it is."""
    if not is_local(meta):
        return meta
    if why := down(cfg):
        raise Refused(why)
    turns = min(cfg["local_max_turns"], int(meta.get("max_turns") or cfg["local_max_turns"]))
    return dict(meta, model=server(cfg)[4], max_turns=turns, settings_file=None, local=True)


# --- while it runs ------------------------------------------------------------------------------------------------
class Guard:
    """Ends a local job's child at its time limit, or when the server stopped answering. `why`: the sentence."""

    def __init__(self, cfg, child):
        self.cfg, self.child, self.why = cfg, child, ""
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._done.set()
        self._thread.join(GRACE_S)
        return self.why

    def _run(self):
        end, missed = time.monotonic() + self.cfg["local_max_minutes"] * 60, 0
        while not self._done.wait(max(0.01, min(LOOK_EVERY_S, end - time.monotonic()))):
            if time.monotonic() >= end:
                return self._end(f"stopped at the time limit of a local run ({self.cfg['local_max_minutes']} min, "
                                 "config local_max_minutes)")
            missed = missed + 1 if down(self.cfg, answer=False) else 0
            if missed >= DOWN_CHECKS:
                return self._end("the local model server stopped answering while the job ran")

    def _end(self, why):
        if self._done.is_set() or self.child.poll() is not None:
            return
        from . import box
        self.why = why
        for sig, group in ((signal.SIGINT, False), (signal.SIGTERM, True), (signal.SIGKILL, True)):
            try:
                (os.killpg if group else os.kill)(box.pid(self.child), sig)
            except (ProcessLookupError, PermissionError):
                return
            if self._done.wait(GRACE_S):
                return


def finish(meta, why, status, result):
    """(status, result) of an ended job: a local one costs 0; `why`: the guard ended it, so it failed."""
    if not meta.get("local"):
        return status, result
    result = dict(result, cost_usd=0.0)
    if why:
        status = "failed"
        result.update(status=status, error=why, why=why)
    return status, result


# --- usage: beside the plan's tokens, never in them ---------------------------------------------------------------
def local_event(e):
    """A session event (`assistant` / `result`) whose every named model is a local one (`server`: no "claude")."""
    if e.get("type") == "result":
        names = list(e["modelUsage"]) if isinstance(e.get("modelUsage"), dict) else []
    else:
        names = [e["message"].get("model")] if isinstance(e.get("message"), dict) else []
    names = [n for n in names if isinstance(n, str) and n and n != "<synthetic>"]
    return bool(names) and not any("claude" in n.lower() for n in names)


def cost(e):
    """A result event's `total_cost_usd`; 0 when a local model made it (Claude Code prices a name it does not know)."""
    return 0.0 if local_event(e) else e.get("total_cost_usd")


def usage(m, u):
    """A measured usage as a local job's: its counters under `local`, the plan's at 0, cost 0."""
    if u is None or not is_local(m):
        return u
    out = dict(u, usd=0.0, local={k: u[k] for k in FIELDS}, **{k: 0 for k in FIELDS})
    out.pop("usd_note", None)
    for k in ("usd_by_session", "usd_own_by_session"):
        out[k] = {s: 0.0 for s in u.get(k) or {}}
    return out


def keep(u, out):
    """`jobtokens.clean`: the `local` part of a stored usage, made safe."""
    part = u.get("local")
    if isinstance(part, dict):
        got = {k: part[k] if type(part.get(k)) is int and part[k] >= 0 else 0 for k in FIELDS[:-1]}
        out["local"] = dict(got, total=sum(got.values()))
    return out


def merged(a, b, out):
    """`jobtokens.add`: local parts add up apart; a purely local side leaves the other's cost as it is."""
    parts = [x["local"] for x in (a, b) if x.get("local")]
    if parts:
        out["local"] = {k: sum(p[k] for p in parts) for k in FIELDS}
        for x, y in ((a, b), (b, a)):
            if x.get("local") and not x["total"]:
                out["usd"] = y["usd"]
    return out


def text(u, plan, full=False):
    """`plan` (the usage line without local tokens) with the local ones named."""
    part = (u or {}).get("local")
    if not part or not part["total"]:
        return plan
    from .websums import compact as c
    more = f" (in {c(part['input'])} · out {c(part['output'])} · cost 0)" if full else ""
    return " · ".join(x for x in (plan, f"local {c(part['total'])}{more}") if x)
