# -*- coding: utf-8 -*-
"""A job's session files and Claude Code's transcripts, read for the job's usage (`jobtokens.measure`), and the price
table that prices what no `result` event covers.

`scan(path)` reads a JSONL file (a stream-json session file or a transcript) into a `Rec`: its first `session_id`, its
assistant messages by `message.id` (the last line of an id wins; first-seen order kept in `seq`; model, the four
counters, the 1-hour part of the cache writes (`usage.cache_creation.ephemeral_1h_input_tokens`), `speed`, a main
thread flag (no `parent_tool_use_id`), the line's time) and its last `result` (`total_cost_usd`, `modelUsage` summed
over models, `usage`, and how many message ids came before it). Each file is read once per change; a file that only
grew is read on from its last full line (unless the bytes before it changed: read anew; a last line without its newline is read now and again once complete: feeding
twice is a no-op); unreadable / malformed / over-long lines are skipped.

`transcripts(sid, cwd)`: the session's transcript `<config>/projects/<encoded cwd>/<sid>.jsonl` (else the same name in
any project folder: a renamed or removed worktree) and its subagents' `<sid>/subagents/*.jsonl`; config = env
`CLAUDE_CONFIG_DIR`, else `~/.claude` (the runner's env is the worker's).

`price(m)`: a message's cost in USD by `PRICES` (per million tokens: input, output, cache read, 5-minute cache write,
1-hour cache write; fast mode `speed == "fast"` at 2x; `LONG`: Haiku 5.5's rate card for a prompt over 100K tokens, 5x),
None for a model not in the table. Source and date: the Claude API model table (claude-api skill, cached 2026-11-03:
input / output, cache read where listed, else 0.1x input; cache writes 1.25x (5 min) and 2x (1 h) the input rate;
Haiku 5.5 checked 2026-12-10 in its migration notes: cache read 0.1x, $0.50 / $2.50 above 100K), and for Opus 5.5 / Sonnet 5.5 checked 2026-12-09 against Claude Code's own
`modelUsage.costUSD`: an exact fit (error < 1e-13 USD) over 352 sessions with 1-hour and 5-minute writes. Every row equals
agent-usage-coach's `prices.py` (the official pricing page, read 2026-12-03), checked 2026-12-10; from it: Fable / Mythos 5.1
cache read 0.25 (the skill lists none: 0.1x input was 1.0; no local session to fit) and Mythos 5, Opus 4.5 / 4.1 / 4,
Sonnet 4.5 / 4. Opus 5.6 / Sonnet 5.6: the official pricing page, read 2026-12-25."""
import glob
import json
import os
import re
import threading

from . import termctx

PRICES = {   # model id: (input, output, cache read, cache write 5 min, cache write 1 h), USD per million tokens
    "claude-opus-5-6": (4.0, 20.0, 0.20, 5.0, 8.0),
    "claude-sonnet-5-6": (2.0, 10.0, 0.10, 2.5, 4.0),
    "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0, 8.0),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.5, 4.0),
    "claude-fable-5-2": (8.0, 40.0, 0.20, 10.0, 16.0),
    "claude-mythos-5-2": (8.0, 40.0, 0.20, 10.0, 16.0),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125, 0.20),
    "claude-fable-5-1": (10.0, 50.0, 0.25, 12.5, 20.0),
    "claude-mythos-5-1": (10.0, 50.0, 0.25, 12.5, 20.0),
    "claude-fable-5": (10.0, 50.0, 1.0, 12.5, 20.0),
    "claude-mythos-5": (10.0, 50.0, 1.0, 12.5, 20.0),
    "claude-opus-5": (5.0, 25.0, 0.50, 6.25, 10.0),
    "claude-opus-4-8": (5.0, 25.0, 0.50, 6.25, 10.0),
    "claude-opus-4-7": (5.0, 25.0, 0.50, 6.25, 10.0),
    "claude-opus-4-6": (5.0, 25.0, 0.50, 6.25, 10.0),
    "claude-opus-4-5": (5.0, 25.0, 0.50, 6.25, 10.0),
    "claude-opus-4-1": (15.0, 75.0, 1.50, 18.75, 30.0),
    "claude-opus-4": (15.0, 75.0, 1.50, 18.75, 30.0),
    "claude-sonnet-5": (2.0, 10.0, 0.20, 2.5, 4.0),
    "claude-sonnet-4-6": (3.0, 15.0, 0.30, 3.75, 6.0),
    "claude-sonnet-4-5": (3.0, 15.0, 0.30, 3.75, 6.0),
    "claude-sonnet-4": (3.0, 15.0, 0.30, 3.75, 6.0),
    "claude-haiku-4-5": (1.0, 5.0, 0.10, 1.25, 2.0),
}
LONG = {"claude-haiku-5-5": (100000, 5.0)}   # model: (prompt tokens, factor): a longer prompt's rate card (all five)
FAST = 2.0
LINE_MAX = termctx.LINE_MAX
CHUNK = 1 << 20
MARK = 4096
SRC = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")  # in, cw, cr, out
MU = ("inputTokens", "cacheCreationInputTokens", "cacheReadInputTokens", "outputTokens")
_DATE = re.compile(r"-\d{8}$")
_cache = {}                 # path -> Rec
_lock = threading.Lock()


def _n(v):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else 0


class Rec:
    """One file's parse state: `msgs` id -> [seq, model, (in, cw, cr, out), cw1h, speed, main, ts]; `result` the last
    result's (usd, modelUsage counters or None, usage counters, ids seen before it) or None; `costs` its modelUsage's
    {model: USD}, `models` {model: its counters}; `version` Claude Code's, from the session's first line."""
    __slots__ = ("ino", "size", "mtime", "offset", "mark", "sid", "msgs", "result", "costs", "models", "version")

    def __init__(self):
        self.ino = self.size = self.mtime = self.offset = 0
        self.mark = b""                     # the last `MARK` bytes before `offset`: a file rewritten in place is read anew
        self.sid, self.msgs, self.result, self.costs, self.models, self.version = None, {}, None, {}, {}, None

    def feed(self, line):
        if len(line) > LINE_MAX or b'"usage"' not in line and b'"session_id"' not in line:
            return
        try:
            e = json.loads(line)
        except (ValueError, UnicodeDecodeError, RecursionError):
            return
        if not isinstance(e, dict):
            return
        if self.sid is None and isinstance(e.get("session_id"), str):
            self.sid = e["session_id"]
        kind = e.get("type")
        if kind == "system" and isinstance(e.get("claude_code_version"), str):
            self.version = e["claude_code_version"][:40]
        elif kind == "result":
            mu = model_usage(e)
            u = e.get("usage") if isinstance(e.get("usage"), dict) else {}
            c = e.get("total_cost_usd")
            usd = float(c) if isinstance(c, (int, float)) and not isinstance(c, bool) and c >= 0 else 0.0
            self.costs = {str(k): float(v["costUSD"]) for k, v in (e["modelUsage"] if mu else {}).items()
                          if isinstance(v, dict) and type(v.get("costUSD")) in (int, float) and v["costUSD"] >= 0}
            self.models = {str(k): tuple(_n(v.get(x)) for x in MU) for k, v in (e["modelUsage"] if mu else {}).items() if isinstance(v, dict)}
            self.result = (usd, mu, tuple(_n(u.get(k)) for k in SRC), len(self.msgs))
        elif kind == "assistant" and isinstance(e.get("message"), dict):
            m = e["message"]
            u, mid = m.get("usage"), m.get("id")
            if not isinstance(u, dict) or not isinstance(mid, str):
                return
            cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
            c = tuple(_n(u.get(k)) for k in SRC)
            t = termctx.parse_ts(e.get("timestamp"))
            old = self.msgs.get(mid)
            self.msgs[mid] = [old[0] if old else len(self.msgs), m.get("model") if isinstance(m.get("model"), str)
                              else None, c, min(_n(cc.get("ephemeral_1h_input_tokens")), c[1]), u.get("speed"),
                              not e.get("parent_tool_use_id"), t.timestamp() if t else None]


def model_usage(e):
    """A `result` event's `modelUsage` summed over models (in, cw, cr, out): every turn and subagent; None without."""
    mu = e.get("modelUsage")
    return tuple(sum(_n(v.get(k)) for v in mu.values() if isinstance(v, dict)) for k in MU) \
        if isinstance(mu, dict) and mu else None


def scan(path):
    """The file's `Rec`, read only as far as it changed; None when it cannot be read."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    with _lock:
        r = _cache.get(path)
        if r is not None and (r.ino, r.size, r.mtime) == (st.st_ino, st.st_size, st.st_mtime_ns):
            return r
        if r is None or r.ino != st.st_ino or st.st_size < r.offset:
            r = Rec()
        try:
            with open(path, "rb") as f:
                if r.offset:
                    f.seek(r.offset - len(r.mark))
                    if f.read(len(r.mark)) != r.mark:
                        r = Rec()
                f.seek(r.offset)
                tail = last = b""
                while True:
                    buf = f.read(CHUNK)
                    if not buf:
                        break
                    lines = (tail + buf).split(b"\n")
                    tail = lines.pop()
                    for line in lines:
                        r.feed(line)
                        r.offset += len(line) + 1
                        last = (last + line + b"\n")[-MARK:]
                if tail.rstrip().endswith(b"}"):       # not finished yet: counted now, read again once it grows
                    r.feed(tail)
        except OSError:
            _cache.pop(path, None)
            return None
        r.mark = (r.mark + last)[-MARK:] if last else r.mark
        r.ino, r.size, r.mtime = st.st_ino, st.st_size, st.st_mtime_ns
        _cache[path] = r
        return r


def config_dir():
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")


def transcripts(sid, cwd):
    """[paths] of a session's Claude Code transcript and its subagents' ([] when none is found)."""
    if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,200}", sid) or sid.startswith("."):
        return []
    projects = os.path.join(config_dir(), "projects")
    main = os.path.join(str(termctx.project_dir(cwd, config_dir())), sid + ".jsonl") if cwd else ""
    if not main or not os.path.isfile(main):
        found = glob.glob(os.path.join(glob.escape(projects), "*", glob.escape(sid) + ".jsonl"))
        main = sorted(found)[0] if found else ""
    if not main:
        return []
    subs = glob.glob(os.path.join(glob.escape(main[:-len(".jsonl")]), "subagents", "*.jsonl"))
    return [main] + sorted(subs)


def _model_id(model):
    if not isinstance(model, str):
        return None
    m = model.split("[", 1)[0]
    return m if m in PRICES else _DATE.sub("", m)


def model_prices(model):
    return PRICES.get(_model_id(model))


def price(m):
    """USD of one message record (see `Rec`), None when its model has no price."""
    p = model_prices(m[1])
    if p is None:
        return None
    (inp, cw, cr, out), w1h = m[2], m[3]
    usd = (inp * p[0] + out * p[1] + cr * p[2] + (cw - w1h) * p[3] + w1h * p[4]) / 1e6
    lim, k = LONG.get(_model_id(m[1]), (None, 1.0))
    usd *= k if lim is not None and inp + cw + cr > lim else 1.0
    return usd * FAST if m[4] == "fast" else usd
