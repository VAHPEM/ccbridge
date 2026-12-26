# -*- coding: utf-8 -*-
"""When a pause begins and while an app of `pause_apps` is open, the models loaded in the local Ollama leave the memory
(config `pause_unload_models`). One detached round (`python -m ccbridge.pause_ollama`), one at a time (`pause-models.lock`, never
waited for), started by `pause.pause` and `pause_step.nudge`: a hanging Ollama delays only this process.

- **When**: when a pause begins, once (whoever loads a model during it is Ve, also before a second `pause on`), and while
  an app IS open: never in the quiet time after it. A new `ps` before each request says so; a failed one counts as closed.
- **It begins** (an app opened, also again in the quiet time: its `open_ts`; a pause: its `on_seq`): every model
  of `GET /api/ps` is asked to unload (`POST /api/generate {"model", "keep_alive": 0}`). Ollama answers at once and unloads
  when the model's last running request has ended (`expireRunner` in its `server/sched.go`), so "unloaded" is said only
  once `/api/ps` no longer lists it (by this round, or a later one while the app is open). A request without an answer (a
  model still loading?) does not spare the others; after `ASK_S` no more are asked: a pause says which, an app's go later.
- **Loaded again while the app is open**: asked again when `expires_at` stood still for `IDLE_S`. Ollama moves it only when a
  request ENDS, so one long request looks idle too: each time a model is asked again its wait doubles (1, 2, 4 ... min),
  and a job that still uses it reloads it a few times at most. An `expires_at` in the past: a request runs (or the model
  was asked and is about to go), never idle. ccbridge never loads a model.
- **State** `<home>/pause-models.json` (config `store` on: the document `pause.models`, the machine's; writer: the round): {"t", "holds": [key], "models": {name: {"exp", "since", "n"
  (times asked again), "asked": {"size"} (until it is gone or used again), "told" (the "still loaded" line)}}}.

Its answers are another program's output: types, sizes and names are checked. `http.client`: no proxy, no redirect; only a
loopback address (`CCBRIDGE_OLLAMA_URL`, "off" = none: the tests; else `health.OLLAMA_URL`'s). Standard library only."""
import datetime
import http.client
import json
import os
import re
import sys
import threading
import time
import urllib.parse

from . import config, health, pause, tasks

KEY, NAME, LOCK, VAR = "pause.models", "pause-models.json", "pause-models.lock", "CCBRIDGE_OLLAMA_URL"
LOOK_S, GAP_S, IDLE_S = 60.0, 15.0, 60.0        # s between two rounds of an open app / two one process starts / unused
TRIES, TRY_S = 3, 5.0                           # looks at the begin of a pause (no later round repeats it), s between
GET_S, POST_S, GONE_S = 3.0, 5.0, 20.0          # s for a whole answer; for a model to be gone after it was asked
ASK_S = 20.0                                    # s in which one round begins its unload requests
BODY_MAX, MODELS_MAX, KEPT_MAX, DOUBLE_MAX = 1_000_000, 16, 64, 6
SILENT = "it did not answer"
NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:/@+-]{0,254}")
TIME_RE = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)")     # Go's RFC 3339, nanoseconds
_now, _mono, _sleep = time.time, time.monotonic, time.sleep
_spawned, _kept = {"t": None}, {"doc": None}


# --- Ollama -------------------------------------------------------------------------------------------------------------
def address():
    """(host, port) of the local Ollama; None: none to ask."""
    try:
        u = urllib.parse.urlsplit(os.environ.get(VAR) or health.OLLAMA_URL)
        ok = u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1")
        return (u.hostname, u.port or 80) if ok else None
    except ValueError:
        return None


def _ask(method, path, body, limit):
    """-> (HTTP status, bytes), "refused" (nothing listens there) or None (no usable answer within `limit` s, counted over
    the whole answer: a thread, because a socket's timeout starts again with every byte)."""
    addr, got = address(), []
    if addr is None:
        return "refused"

    def run():
        c = http.client.HTTPConnection(addr[0], addr[1], timeout=limit)
        try:
            c.request(method, path, body=body, headers={"Content-Type": "application/json"} if body else {})
            r = c.getresponse()
            data = r.read(BODY_MAX + 1)
            got.append((r.status, data) if len(data) <= BODY_MAX else None)
        except ConnectionRefusedError:
            got.append("refused")
        except Exception:  # noqa: BLE001 - a timeout, a cut or nonsense answer
            got.append(None)
        finally:
            c.close()
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(limit)
    return got[0] if got else None


def _bytes(v):
    return v if type(v) is int and 0 <= v < 1 << 50 else None


def _ts(v):
    """`expires_at` as seconds since 1970, or None."""
    m = TIME_RE.fullmatch(v) if isinstance(v, str) and len(v) <= 64 else None
    try:
        return datetime.datetime.fromisoformat(m[1] + m[2].replace("Z", "+00:00")).timestamp() if m else None
    except (ValueError, OverflowError):
        return None


def look():
    """The loaded models {name: {"size", "exp"}}; {}: none, or Ollama is not running; None: could not tell."""
    r = _ask("GET", "/api/ps", None, GET_S)
    if r == "refused":
        return {}
    try:
        rows = json.loads(r[1].decode("utf-8"))["models"] if r and r[0] == 200 else None
    except Exception:  # noqa: BLE001 - not Ollama's answer
        return None
    if not isinstance(rows, list):
        return None
    out = {}
    for x in rows[:MODELS_MAX]:
        name = x.get("name") if isinstance(x, dict) else None
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            continue
        out.setdefault(name, {"size": _bytes(x.get("size")) or _bytes(x.get("size_vram")),
                              "exp": x["expires_at"] if _ts(x.get("expires_at")) is not None else None})
    return out


def _unload(name):
    """Ask. -> None: accepted, else why not (never Ollama's own words)."""
    r = _ask("POST", "/api/generate", json.dumps({"model": name, "keep_alive": 0}).encode("utf-8"), POST_S)
    if r is None or r == "refused":
        return SILENT
    return None if r[0] == 200 else f"it answered HTTP {r[0]}"


# --- the hold -----------------------------------------------------------------------------------------------------------
def on(cfg):
    return bool(cfg.get("pause_unload_models", True)) and address() is not None


def _holds(app, d):
    """{key: for what}: an app that is open (each opening is a new one) and a pause (a `pause on` during it is not). With the store
    the models are the machine's and a pause a person's: its key has the person."""
    who = ""
    if tasks.on():
        try:
            who = store_kv().me() + ":"
        except Exception:  # noqa: BLE001 - a server that is away: this home's own
            who = "?:"
    out = {f"app:{who}{app.get('open_ts', app.get('since_ts'))}": str(app.get("name"))} if app and app.get("open") else {}
    return dict(out, **({f"pause:{who}{d.get('on_seq', d.get('since_ts'))}": "the pause"} if d["paused"] else {}))


def _held(cfg):
    """`_holds` by a new look at the processes, not one up to `pause.LOOK_S` old; a look that failed: no app is open."""
    pause._last["t"] = None
    app = pause.app_hold(cfg)
    return _holds(app if pause._last["comms"] is not None else None, pause.read())


def _may(cfg, fresh, due):
    """Does the reason to ask for a model still hold: the begin itself, or for an idle one the open app?"""
    held = set(_held(cfg))
    return bool(fresh & held) or (due and any(k.startswith("app:") for k in held))


def _num(v):
    return type(v) in (int, float) and abs(v) < 1e12        # NaN: False


def _entry(name, m):
    """Is it an entry of `models` as a round writes it?"""
    a = m.get("asked", {"size": None}) if isinstance(m, dict) else None
    return (isinstance(a, dict) and (a.get("size") is None or _bytes(a["size"]) is not None) and _num(m.get("since"))
            and type(m.get("n")) is int and m["n"] >= 0 and bool(NAME_RE.fullmatch(name)))


def store_kv():
    from . import store_kv as kv
    return kv


def _read():
    """The state, well-formed: what is not as a round writes it counts as missing. Config `store` on: the document `pause.models`; a
    server that is away: what this process wrote last."""
    from .jobs import read_json
    try:
        d = store_kv().read(KEY, {}) if tasks.on() else read_json(config.home() / NAME, {})
    except Exception:  # noqa: BLE001 - unreadable: as a missing one
        d = (_kept["doc"] or {}) if tasks.on() else {}
    d = d if isinstance(d, dict) else {}
    ms = d.get("models") if isinstance(d.get("models"), dict) else {}
    return {"t": d["t"] if _num(d.get("t")) else None,
            "holds": [k for k in d["holds"] if isinstance(k, str)] if isinstance(d.get("holds"), list) else [],
            "models": {k: m for k, m in ms.items() if _entry(k, m)}}


def _write(st):
    from .stopall_bg import write_private
    if tasks.on():
        _kept["doc"] = json.loads(json.dumps(st))
        try:
            store_kv().change(KEY, lambda _d: st)       # the only writer: a round, under LOCK
        except Exception as e:  # noqa: BLE001 - the memory is freed without the store too; a later round may ask once more
            print(f"pause models: not saved: {e}", file=sys.stderr)
        return
    write_private(config.home() / NAME, st)


def nudge(cfg, app, d, begin=False):
    """Start a round when one is due: a pause just began (`begin`), or an app is open. Cheap, never raises.
    -> was one started."""
    try:
        keys = _holds(app, d if begin else {"paused": False})
        if not keys or not on(cfg):
            return False
        t = _mono()
        if not begin:
            if _spawned["t"] is not None and t - _spawned["t"] < GAP_S:
                return False
            st = _read()
            if not set(keys) - set(st["holds"]) and st["t"] is not None and 0 <= _now() - st["t"] < LOOK_S:
                return False
        _spawned["t"] = t
        _spawn()
        return True
    except (Exception, SystemExit) as e:  # noqa: BLE001 - the hold does not depend on it
        print(f"pause models: {type(e).__name__}: {e}", file=sys.stderr)
        return False


def _spawn():
    from . import pause_step
    pause_step.detach("ccbridge.pause_ollama", "pause-models")


# --- one round ----------------------------------------------------------------------------------------------------------
def size_text(n):
    return "an unknown amount of memory" if n is None else f"{n / 1e9:.1f} GB"


def _short(name):
    return name if len(name) <= 100 else name[:99] + "…"


def _busy(x, t):
    """Its end is unknown or over and it is still there: a request runs, or it is about to go."""
    ts = _ts(x["exp"])
    return ts is None or ts <= t


def _due(m, x, t):
    """Note what this look says of a model; -> was it unused long enough to be asked (again)?"""
    if _busy(x, t) or m.get("exp") != x["exp"] or m["since"] > t:
        m.update(exp=x["exp"], since=t)
        return False
    return t - m["since"] >= IDLE_S * 2 ** min(m["n"], DOUBLE_MAX)


def _settle(cfg, models, now, what, errors, out):
    """A Log line for each asked model that is gone, or (once per hold) that is still there."""
    for name, m in models.items():
        a = m.get("asked")
        if not a:
            continue
        shown = f"{_short(name)} ({size_text(a['size'])})"
        if name not in now:
            del m["asked"]
            out.append(f"Memory freed for {what}: Ollama unloaded the model {shown}; its next request loads it again")
            pause._log(cfg, out[-1])
            continue
        a_busy = _busy(now[name], _now())
        if not a_busy:                          # the request failed, or the model was used since: it counts as loaded again
            del m["asked"]
        if not m.get("told"):
            m["told"] = True
            out.append(f"Asked to free memory for {what}, Ollama still has the model {shown} loaded: "
                       + errors.get(name, "a program uses it" + (", it goes when that request ends" if a_busy else "")))
            pause._log(cfg, out[-1], "warn" if name in errors else "info")


def _others(st, held):
    """Store on: the last holds of other people (one of each kind), which this round's do not replace."""
    if not tasks.on():
        return []
    who = {k.split(":")[1] for k in held}
    last = {tuple(k.split(":")[:2]): k for k in st["holds"] if k.count(":") == 2 and k.split(":")[1] not in who}
    return list(last.values())


def one_round(cfg=None):
    """-> the lines it logged."""
    from . import stopall
    cfg = config.load() if cfg is None else cfg
    with stopall._flock(LOCK, block=False) as mine:
        held = _held(cfg) if mine and on(cfg) else {}
        st, t, out, errors, asked = _read(), _now(), [], {}, []
        fresh, app = set(held) - set(st["holds"]), any(k.startswith("app:") for k in held)
        if not (fresh or app):                  # a pause that has asked already
            return []
        now, what = look(), next(iter(held.values()))
        for _ in range(0 if app else TRIES - 1):
            if now is None:
                _sleep(TRY_S)
                now = look()
        st["t"] = t
        if now is None:                         # no usable answer: an open app's begin is tried again, a pause's is over
            st["holds"] = _others(st, held) + [k for k in held if k not in fresh or k.startswith("pause:")]
            _write(st)
            return out
        st["holds"] = _others(st, held) + list(held)
        if fresh:
            st["models"] = {}
        models = st["models"]
        _settle(cfg, models, now, what, errors, out)
        end, left = _mono() + ASK_S, []
        for name, x in now.items():
            m = models.setdefault(name, {"n": 0, "since": t})
            due = _due(m, x, t)
            if not (fresh or due):
                continue                        # also one asked before: busy until its request ends, then it goes
            if _mono() >= end:                  # an idle one stays due: the next round asks it
                left.append(f"{_short(name)} ({size_text(x['size'])})")
                continue
            if not _may(cfg, fresh, due):
                break
            m["asked"] = {"size": x["size"]}
            m.update(n=m["n"] + (0 if fresh else 1), since=t)       # a refused one waits its doubled time from here
            asked.append(name)
            _write(st)                          # before the request: a round that is cut off does not ask twice
            err = _unload(name)
            if err:
                errors[name] = err
        if left and not app:                    # a pause has no later round
            out.append(f"Ollama is too slow: not asked to free memory for {what}: the model " + ", ".join(left[:3])
                       + (f" and {len(left) - 3} more" if len(left) > 3 else ""))
            pause._log(cfg, out[-1], "warn")
        for name in [n for n in models if n not in now][:max(0, len(models) - KEPT_MAX)]:
            del models[name]
        last = _wait_gone(asked)
        if last is None:                        # no look since: only what failed is told, the rest by the next round
            models, last = {n: models[n] for n in errors}, now
        _settle(cfg, models, last, what, errors, out)
        _write(st)
        return out


def _wait_gone(asked):
    """Look until the asked models are gone, at most `GONE_S`. -> the last usable look, or None."""
    last, end = None, _mono() + GONE_S
    while asked and _mono() < end:
        got = look()
        last = last if got is None else got
        if got is not None and not set(asked) & set(got):
            break
        _sleep(1.0)
    return last


# --- shown --------------------------------------------------------------------------------------------------------------
def lines(cfg, text):
    """`text` + model + size for each loaded model, for a human at the command line (it asks Ollama: never for the board)."""
    if not on(cfg):
        return []
    now = look()
    if now is None:
        return ["Ollama does not answer: its loaded models are not known"]
    return [f"{text} {_short(n)} ({size_text(x['size'])})" for n, x in now.items()]


def main():
    out, cfg = one_round(), config.load()
    for _ in range(3):                          # a pause that began during a round found the lock taken
        if not on(cfg) or not set(_held(cfg)) - set(_read()["holds"]):
            break
        out += one_round()
    print("\n".join(out) or "pause models: nothing to do", flush=True)
    return 0


if __name__ == "__main__":
    from ccbridge import pause_ollama as _me
    raise SystemExit(_me.main())
