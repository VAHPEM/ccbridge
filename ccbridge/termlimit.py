# -*- coding: utf-8 -*-
"""A Claude pane whose last turn the usage limit cut (`termhook`: `failed`, error `rate_limit`) goes on by itself, once per
failure, when usage is back (27 Dec 2026: usage was bought back at 01:24, and nine panes stood on until Ve acted).

- **No start without usage** (`look`, asked by `termrestart.check_pane`): until usage is known to be back the pane gets no
  restart at all (rules, context, asleep: its first turn would fail at once). A start whose own first turn was cut there
  has reached nobody: what it was marked for (`termasleep.note`) is forgotten.
- **Usage is back** is a fact later than the failure: a turn of another pane that began after it and ended well, or the
  probe. Never the reset time a message names (it can come back earlier: bought credit). A proof lasts until usage is known
  to be gone again: a later failure at the limit of any pane, or a probe the limit answered. So a pane that a draft or a
  question held meanwhile waits for a new one.
- **Probe** (`step`, at each round of `termrestart`, config `pane_usage_probe`): the smallest Claude model says one word, in a
  headless Claude Code (`termhandoff.spawn`: a pane's environment, so no API key) with no tool, MCP server, setting or
  hook. Only while a pane stands at the limit that a start would help, at most one per `EVERY` s and one at a time over
  all panes, killed after `PROBE_S`. Its answer counts from when it was asked.
- **Once per failure** (`spend`): a pane whose turn fails again within `QUICK` s of such a start waits for a proof that is
  `AGAIN` s later than that failure, twice as long at each further one (at most `AGAIN_MAX`): the probe's small model may
  have usage while the pane's own has none.
- A Eureka pane billed to the API stands at another limit: not here.
- **Per Claude account** (`accountlimit.pane_on`): a failure, a good turn and a probe's answer count for the panes of that account only. The
  probe runs on the account it asks about, one at a time over all of them, `EVERY` for each; an account on which no pane stands is not asked.

State: `<home>/term/usage_limit.json` {"back": the latest proof, "gone": the latest cut, "probed": when, "probe": the running one's {"asked", "pid",
"tag"}, "panes": {pane dir's name: {"failed": the failure it was started for, "at", "n": starts in a row}}}: these are main's; "accounts": {account id: {"back", "gone", "probed"}}, `account` (the id) in "probe" and in a pane's
record, and "told" (`accountlimit.tell`) are there with a second account only. Written by the
terminal server's round only, read by the board (`termidle.stuck`). Standard library only."""
import json
import os
import sys
import time

from . import accountlimit, accounts, billing, ptyhost, termhandoff, termsess

STATE, OUT, KEY = "usage_limit.json", "usage_probe.log", "usage-probe"
TIMES = ("back", "gone", "probed")
EVERY = 300.0               # seconds from one probe to the next
PROBE_S = 60.0              # seconds a probe may take
AGAIN, AGAIN_MAX = 900.0, 4 * 3600.0
QUICK = 600.0               # a turn cut this soon after its start: that start did not help
APART = 3.0                 # seconds between two of these starts in one round
WAITS = "waits for usage"
WORDS = ("its last turn was cut by the usage limit and usage is back", "usage",
         "its last turn was cut by the usage limit and usage is back")      # as `termasleep.words`
_last_start = [None]
_sleep = time.sleep


def _json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _time(x):
    return x if type(x) in (int, float) and 0 < x < 4e9 else None         # not NaN, not absurd: a pane writes its own dir


def failed_at(d, act=None):
    """When the usage limit cut the last turn of the pane in dir `d` (idle since, no newer prompt), else None."""
    act = _json(os.path.join(d, "activity.json")) if act is None else act
    at, err = _time(act.get("failed")), act.get("failed_error")
    if at is None or act.get("state") != "idle" or not isinstance(err, str) or err.split(" ")[0] != "rate_limit" \
            or (_time(act.get("turn")) or 0) > at:
        return None
    return None if termsess.read_state(d).get("billing") == billing.API else at


def read():
    """The state file, its fields as far as they are right. Creates nothing."""
    from . import config
    doc = _json(config.home() / "term" / STATE)
    out = {k: doc[k] for k in TIMES if _time(doc.get(k))}
    more = doc.get("accounts") if isinstance(doc.get("accounts"), dict) else {}
    more = {a: {k: v[k] for k in TIMES if _time(v.get(k))} for a, v in more.items() if accounts.ID.fullmatch(a) and isinstance(v, dict)}
    if more:
        out["accounts"] = more
    if isinstance(doc.get("told"), dict):
        out["told"] = doc["told"]
    if isinstance(doc.get("probe"), dict) and _time(doc["probe"].get("asked")):
        out["probe"] = doc["probe"]
    panes = doc.get("panes") if isinstance(doc.get("panes"), dict) else {}
    out["panes"] = {k: v for k, v in panes.items() if isinstance(v, dict) and _time(v.get("failed")) and _time(v.get("at"))
                    and type(v.get("n")) is int and 0 < v["n"] < 100}
    return out


def of(doc, acc):
    """The times of the account with the id `acc`, to read. None: of nobody's."""
    return doc if acc == accounts.MAIN else (doc.get("accounts") or {}).get(acc) or {}


def _put(doc, acc, k, v):
    (doc if acc == accounts.MAIN else doc.setdefault("accounts", {}).setdefault(acc, {}))[k] = v


def _on(d):
    return accountlimit.pane_on(_json(os.path.join(d, "started.json")))


def _write(doc):
    ptyhost.write_json(str(termsess.term_dir() / STATE), doc)


def _tries(doc, d, at):
    """How many starts in a row before the failure `at` of the pane in `d` did not help."""
    rec = doc["panes"].get(os.path.basename(str(d)))
    return rec["n"] if rec and 0 <= at - rec["at"] < QUICK and rec.get("account", accounts.MAIN) == _on(d) else 0


def _need(doc, d, at):
    """From when a proof counts for the pane in `d` that failed at `at`."""
    n = _tries(doc, d, at)
    return at + (min(AGAIN_MAX, AGAIN * 2 ** (n - 1)) if n else 0)


def spent(doc, d, at):
    """Was the pane in `d` started again for its failure `at` already?"""
    return (doc["panes"].get(os.path.basename(str(d))) or {}).get("failed") == at


def is_back(doc, d, at):
    """Is usage known to be back for the pane in `d` that failed at `at`?"""
    has = of(doc, _on(d))
    back = has.get("back")
    return back is not None and back > max(at, has.get("gone", 0)) and back >= _need(doc, d, at)


def look(d, key, pane, cfg):
    """-> (WAITS or "", the failure to start the pane in dir `d` again for now, or None) for `termrestart.check_pane`. The
    start waits for a pause's or Stop all's end and for the answer to an open question, as `termasleep.slept` does."""
    from . import termasleep, termwait
    act = _json(os.path.join(d, "activity.json"))
    at = failed_at(d, act)
    if at is None:
        return "", None
    doc = read()
    if spent(doc, d, at):                                   # its start brought no session that says so: not twice
        return "" if is_back(doc, d, at) else WAITS, None
    if act.get("turn") is not None and act["turn"] == act.get("first"):
        termasleep.forget(key, pane)
    if not is_back(doc, d, at):
        return WAITS, None
    return "", None if termwait.open_ask(str(d))[0] or termasleep._halted(cfg) else at


def spend(d, at):
    """The pane in dir `d` is started again now, for its failure `at` (None: for something else)."""
    if at is None:
        return
    try:
        doc, acc = read(), _on(d)
        doc["panes"][os.path.basename(str(d))] = {"failed": at, "at": time.time(), "n": min(_tries(doc, d, at) + 1, 99),
                                                  **({} if acc in (None, accounts.MAIN) else {"account": acc})}
        _write(doc)
    except Exception as e:  # noqa: BLE001 - never a restart's failure
        print(f"termlimit: spend: {type(e).__name__}: {e}", file=sys.stderr)


def apart():
    """Wait until `APART` s after the last of these starts: not all sessions at once."""
    if _last_start[0] is not None:
        _sleep(max(0.0, min(APART, _last_start[0] + APART - time.monotonic())))
    _last_start[0] = time.monotonic()


# --- is usage back? ------------------------------------------------------------------------------------------------
def probe_argv(program):
    """No session is kept, no tool, MCP server, skill, settings file or hook is loaded."""
    return [program, "-p", "--model", "haiku", "--no-session-persistence", "--permission-mode", "dontAsk", "--tools", "",
            "--strict-mcp-config", "--disable-slash-commands", "--max-turns", "1", "--setting-sources", "", "--settings",
            '{"disableAllHooks":true}', "--output-format", "json", "Say ok."]


def _answer():
    """What the probe that ended says (`--output-format json`: its last line): "back" (the model answered), "gone" (the usage
    limit did) or "" (anything else, such as no network: nothing known)."""
    from .tasks import LIMIT_TEXT
    try:
        with open(termsess.term_dir() / OUT, "rb") as fh:
            lines = fh.read(1 << 20).decode("utf-8", "replace").strip().splitlines()
        doc = json.loads(lines[-1]) if lines else {}
    except (OSError, ValueError, RecursionError):
        return ""
    if not isinstance(doc, dict) or doc.get("type") != "result":
        return ""
    if doc.get("subtype") == "success" and doc.get("is_error") is False:
        return "back"
    text = doc.get("result")
    limit = doc.get("api_error_status") == 429 or isinstance(text, str) and LIMIT_TEXT.search(text)
    return "gone" if doc.get("is_error") is True and limit else ""


def _turn_began(d, now):
    """When the last turn of the pane in `d` began, if it ended well (a Stop, no error) on this account, else 0."""
    act = _json(os.path.join(d, "activity.json"))
    turn = _time(act.get("turn"))
    good = turn and turn <= now and act.get("event") == "stop" and act.get("state") == "idle" and "failed" not in act
    return turn if good and termsess.read_state(d).get("billing") != billing.API else 0


def step(cfg, now=None):
    """One round, before the panes are looked at: take the proofs there are, end or start the probe. Never raises."""
    try:
        _step(cfg, time.time() if now is None else now)
    except Exception as e:  # noqa: BLE001 - the panes' round goes on: without a proof nothing is started
        print(f"termlimit: {type(e).__name__}: {e}", file=sys.stderr)


def _step(cfg, now):
    from . import eureka_ids, termasleep
    from .cli_base import find_claude
    root, doc = termsess.term_dir(), read()
    was, key, dirs, stand, waits = json.dumps(doc, sort_keys=True), root / KEY, [], [], []
    for acc in (accounts.MAIN, *doc.get("accounts", ())):
        for k in ("back", "gone"):
            if of(doc, acc).get(k, 0) > now:                # the clock was set back: it would win for as long
                del of(doc, acc)[k]
    for sub in sorted(root.iterdir()):
        rec = _json(sub / "started.json") if sub.is_dir() else {}
        pane = rec.get("pane")
        if not isinstance(rec.get("key"), str) or not eureka_ids.valid(pane) or termsess.kind(pane) not in ("claude", "eureka") \
                or sub != termsess.pane_path(rec["key"], pane):
            continue
        acc = accountlimit.pane_on(rec)
        if acc is None:                                     # another account than its repository's, or not known: its word counts for nobody
            continue
        dirs.append((sub, acc))
        at = failed_at(sub)
        if at is not None and at <= now:                    # also of a pane that is stopped or was started again
            _put(doc, acc, "gone", max(of(doc, acc).get("gone", 0), at))
        if at is not None and termsess.status(rec["key"], pane)["state"] == "running":
            waits.append((sub, at, acc, rec))
            if not spent(doc, sub, at):
                stand.append((sub, at, acc))
    doc["panes"] = {k: v for k, v in doc["panes"].items() if (root / k).is_dir()}
    on = bool(cfg.get("pane_usage_probe", True) and cfg.get("pane_auto_restart", True))
    ask = doc.get("probe")
    if ask:
        state = "off" if not on else termhandoff.poll(key, ask, now, PROBE_S)
        if state == "off":
            termhandoff.cancel(key, ask)
        if state != "running":
            del doc["probe"]
        said, acc = _answer() if state == "done" else "", ask.get("account", accounts.MAIN)
        if said and (acc == accounts.MAIN or isinstance(acc, str) and accounts.ID.fullmatch(acc)):
            _put(doc, acc, said, max(of(doc, acc).get(said, 0), ask["asked"]))
    for acc in {a for _d, a in dirs} if stand or accountlimit.second() else ():     # with a second account the board shows it too (`at_limit`)
        began = max(_turn_began(d, now) for d, a in dirs if a == acc)
        if began > of(doc, acc).get("back", 0):
            _put(doc, acc, "back", began)
    ready = [acc for d, at, acc in stand if not is_back(doc, d, at) and now > _need(doc, d, at)
             and not 0 <= now - of(doc, acc).get("probed", 0) < EVERY]
    if on and ready and "probe" not in doc and not termasleep._halted(cfg):
        acc = min(ready, key=lambda a: of(doc, a).get("probed", 0))         # each account's turn comes
        _put(doc, acc, "probed", now)
        try:
            name = accountlimit.ids()[acc]
            doc["probe"] = termhandoff.spawn(key, probe_argv(find_claude(cfg)), root, root / OUT, now, "wb", repo=accounts.fields(name))
            if acc != accounts.MAIN:
                doc["probe"]["account"] = acc
        except (OSError, KeyError) as e:
            print(f"termlimit: no probe: {type(e).__name__}: {e}", file=sys.stderr)
    _others(doc, [(acc, rec) for d, at, acc, rec in waits if not is_back(doc, d, at)], now)
    if json.dumps(doc, sort_keys=True) != was:
        _write(doc)


def _others(doc, waits, now):
    """With a second account: forget those that are gone, and keep what the board says of all of them."""
    try:
        known, told = accountlimit.ids(), accountlimit.tell(waits, now)
    except accounts.AccountError:
        return                                              # the board says that itself
    except Exception as e:  # noqa: BLE001 - the list of repositories is away: the proofs are kept all the same
        print(f"termlimit: nothing told: {type(e).__name__}: {e}", file=sys.stderr)
        return
    more = {a: v for a, v in doc.pop("accounts", {}).items() if a in known and v}
    doc.pop("told", None)
    doc.update({k: v for k, v in (("accounts", more), ("told", told)) if v})
