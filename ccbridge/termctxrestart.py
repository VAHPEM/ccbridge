# -*- coding: utf-8 -*-
"""Terminal tab: a Claude pane (1-6, Overview "ov"; never the shell pane 0, never Eureka's pane 7) restarts at a
context threshold (REQ-22's A/B switch; config `pane_ctx_restart`, `{}` = off everywhere).

- **Schedule**: a key's value may be `{"YYYY-MM-DD": tokens | false}` keyed by pane-day (06:00 local boundary,
  `config.CTX_DAY_START_HOUR`); a date not listed is off.
- **Config**: an object, key `<repo name>:<pane>` (checked first) or `<repo name>` (the Overview pane "ov": key
  `overview`), value a context size in tokens (a whole number > 0) or false (off; a pane key's false beats its
  repo's number). `threshold` reads it.
- **Trigger**: `termrestart.check_pane` lets a pane whose rules are current through when it has a threshold, then
  runs the same checks as a rules-change restart (running, auto restart on, no worker wiring, idle: no turn, no
  prompt, nothing typed, no background command) and reads the conversation's context (`termctx.usage`). At or above
  the threshold the pane restarts in mode summary: the handoff fork, a new conversation whose first message is the
  handoff, `watch` re-armed. One rules-change machinery, nothing typed into a pane; logged in
  `term/restarts.jsonl` with reason `context >= N`, `trigger: "context"` and the old conversation id (`session`).
  A stale pane over the threshold restarts once, in mode summary, for both reasons.
- **No loop** (`mark` / `marked`): a summary restart that fell back to `--resume` (fork failed, timed out, no valid
  handoff) keeps the same conversation (`sessions.json` keeps its id) and its big context. Its id is marked in
  `term/ctx_marks.json` {"<key>:<pane>": [ids, last `KEEP`]} and the trigger never fires again for that conversation;
  a new conversation (a summary restart, Ve's New conversation) has a new id and is eligible again. A mark, not a
  cooldown: a cooldown would fire again on the same big conversation once it expired, and hold off a new small one.
  A rules change still restarts a marked pane as today. Writer: the board server's round (`termrestart._round`).
- **Floor and handoff guard** (review F1): a threshold is at least `MIN` (`config.CTX_MIN`, 50000 tokens), above a
  fresh conversation's own size (system prompt, tools, rules, a handoff of up to 40000 characters). And a successful
  context restart records the old id (`started`, key `<key>:<pane>:from`); the first new id measured after it is
  marked when its context is already at or above the threshold (it did not grow past it by itself), so a handoff's
  own conversation never restarts again: no endless summary restarts.
  Standard library only."""
import json

from . import config, ctxsched, ptyhost, repoid, termsess

MARKS = "ctx_marks.json"
KEEP = 20
MIN = config.CTX_MIN


def valid(v):
    """A config value: false, or a whole number of tokens, at least `MIN`."""
    return v is False or (type(v) is int and v >= MIN)


def threshold(cfg, repo, pane, now=None):
    """Tokens at or above which pane `pane` of `repo` restarts, None when off (or pane 0 / 7). The Overview pane "ov"
    reads key "overview" only (never its home's basename, which a repo may share). A value may be a
    schedule {"YYYY-MM-DD": tokens | false} by the pane-day of `now` (epoch seconds or a naive local datetime;
    default the current time; see `ctxsched.pane_day`); a date not in it is off."""
    table = cfg.get("pane_ctx_restart") or {}
    if (pane not in range(1, 7) and pane != "ov") or not isinstance(table, dict) or not repo:
        return None
    ids = () if pane == "ov" else (repoid.key(repo), repoid.name(repo))        # by id for two repos of one name
    for k in ("overview",) if pane == "ov" else [f"{n}:{pane}" for n in ids] + list(ids):
        if k in table:
            v = table[k]
            if isinstance(v, dict):
                v = v.get(ctxsched.pane_day(now, config.CTX_DAY_START_HOUR))
            return v if valid(v) and v is not False else None
    return None


def _path():
    return termsess.term_dir() / MARKS


def _read():
    try:
        with open(_path()) as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def marked(key, pane, sid):
    """The context trigger already fell back to `--resume` in conversation `sid` of this pane."""
    got = _read().get(f"{key}:{pane}")
    return bool(sid) and isinstance(got, list) and sid in got


def mark(key, pane, sid):
    if not sid:
        return
    doc, k = _read(), f"{key}:{pane}"
    old = [s for s in (doc.get(k) if isinstance(doc.get(k), list) else []) if s != sid]
    doc[k] = old[-(KEEP - 1):] + [sid]
    ptyhost.write_json(str(_path()), doc)


def started(key, pane, sid):
    """A context restart left conversation `sid` for a new one (summary): its first new id gets checked by `due`."""
    if sid:
        doc = _read()
        doc[f"{key}:{pane}:from"] = sid
        ptyhost.write_json(str(_path()), doc)


def _settle(key, pane, sid, over):
    """The first new conversation after a context restart: marked when it already starts at or above the limit."""
    doc, k = _read(), f"{key}:{pane}"
    old = doc.get(k + ":from")
    if old is None or not sid or sid == old:
        return
    del doc[k + ":from"]
    ptyhost.write_json(str(_path()), doc)
    if over:
        mark(key, pane, sid)


def due(limit, tokens, key, pane, sid):
    """The context trigger fires: a threshold, the context at or above it, the conversation not marked (nor a
    context restart's own new conversation that started over the limit)."""
    over = bool(limit) and isinstance(tokens, (int, float)) and tokens >= limit
    if limit:
        _settle(key, pane, sid, over)
    return over and not marked(key, pane, sid)
