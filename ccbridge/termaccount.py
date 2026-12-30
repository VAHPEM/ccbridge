# -*- coding: utf-8 -*-
"""Terminal tab: a live pane goes over to the Claude account its repository uses now (`ccbridge account use`), as a restart of
`termrestart`'s round. This module says who is due, on which account the handoff is written, and what is shown; it only reads the choice.

- **Due** (`look`): the account of the running pane (`accounts.owner` of its started.json) is another than the choice of its repository
  (`accounts.for_repo`), told by the account's id. Panes 1-6 and Eureka panes; not a Eureka billed to the API (its next ordinary start takes
  the new folder). It comes before "waits for usage": the old account's limit no longer matters. Each guard of the round holds, and it
  waits for Pause and for the answer to an open question as well: the new conversation would not know what was asked.
- **Held**: the new account could not start (`unready`: a folder that is not as it should be, no sign-in, setup or trust, or a choice that
  cannot be told). Then the pane is not restarted for any reason, since its start would fail after the stop. The reason is in the pane's
  state, and once in `restarts.jsonl` (`kept`, no restart; `WAITS` in the term dir remembers it). Only files are looked at, so nothing is
  tried again until one of them or the choice has changed.
- **No loop**: a start writes the account it really has into started.json, so the pane is due once per choice. The pane can write that file:
  a forged label costs it one new conversation per start; which account starts is `accounts.pane_start`'s to say, never the label's.
- **Always a new conversation**, with a handoff when the old one has something to hand over. Its fork runs on the old account (`fork_on`: as
  ccbridge's own `talks` names it, not the pane) unless that is at its limit, else on the new one; when the old one's limit cut the fork
  itself, once more on the new one (`again`).
- With no second account nothing is looked at. No account name here is an email: names are checked by `accounts.valid_name`. Standard library only."""
import json
import os
import time
from pathlib import Path

from . import accounts, billing, ptyhost, termsess, termwait

WAITS = "account_waits.json"
CAUSE = "its repository uses another Claude account now"
NEW = "A conversation stays with its account, so this is a new one"
WORDS = (CAUSE, "account", CAUSE)                               # as `termasleep.words`
LOG_TAIL = 4096


def _json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _choice(rec):
    """-> (the name of the account the pane is to go to or None, whether it runs on another one now); AccountError when that is not certain."""
    if not accounts.several() or not isinstance(rec.get("repo"), str) or not isinstance(rec.get("key"), str):
        return None, False
    accounts.key(rec["repo"])                                   # AccountError while the list of repositories is away
    from . import termrepos
    if rec["key"] not in termrepos.pane_keys(os.path.realpath(rec["repo"])):
        return None, False                                      # the pane wrote another repository into its file: not that one's choice
    name = accounts.for_repo(rec["repo"])
    return name, accounts.owner(rec) != accounts.ident(name)


def unready(name, repo, headless=False):
    """Why Claude Code would not work on the account `name` in `repo`, else "". Nothing is started, and no login is read. `headless`: for a
    headless run (a handoff's fork, a job), which has no screen to stand at the Chrome notice on: that alone does not hold it."""
    from .cli_account import NOTICE, look
    try:
        accounts.ready(name)
        missing = look(name, accounts.state(), [])["missing"]
        missing = [m for m in missing if not (headless and m.startswith(NOTICE))]
        rows = _json(accounts.user_file(name)).get("projects")
    except accounts.AccountError as e:
        return str(e)
    if missing:
        return f"the Claude account {name!r} is not ready: {missing[0]}"
    rows, real = rows if isinstance(rows, dict) else {}, Path(os.path.realpath(repo))
    if any(isinstance(rows.get(str(p)), dict) and rows[str(p)].get("hasTrustDialogAccepted") is True for p in (real, *real.parents)):
        return ""                                               # Claude Code takes the trust of a folder above, too
    return f"the Claude account {name!r} is not ready: trust of {real}: start claude there once"


def look(d, rec):
    """-> (the account the pane in dir `d` goes over to or "", why it is not to be restarted at all or "") for the round."""
    if termsess.status(rec["key"], rec["pane"])["state"] != "running":
        return "", ""
    try:
        name, other = _choice(rec)
        why = unready(name, rec["repo"]) if other else ""
    except accounts.AccountError as e:
        name, other, why = None, True, str(e)
    if why or not other:
        _told(d, rec, why)
        return "", f"stays on its account: {why}" if why else ""
    _told(d, rec, "")
    api = termsess.kind(rec["pane"]) == "eureka" and termsess.read_state(d).get("billing") == billing.API
    return "" if api else name, ""


def _told(d, rec, why):
    """The reason `why` a pane is held goes to the log once; "" forgets it. Never raises."""
    path, k = termsess.term_dir() / WAITS, os.path.basename(str(d))
    doc = _json(path)
    if (doc.get(k) or "") == why:
        return
    doc = {n: v for n, v in doc.items() if n != k and (termsess.term_dir() / n).is_dir()}
    try:
        ptyhost.write_json(str(path), {**doc, **({k: why} if why else {})})     # first: unwritten, it would be logged each round
        if why:
            from . import termrestart
            termrestart.log({"at": time.time(), "repo": rec["repo"], "pane": rec["pane"], "reason": f"account not changed: {why}",
                             "trigger": "account", "kept": True})
    except OSError:
        pass


def waits(d, cfg):
    """What an account's restart waits for beside the guards of every restart, else ""."""
    from . import termasleep
    if termasleep._halted(cfg):
        return "paused"
    return "waiting for Ve's answer" if termwait.open_ask(str(d))[0] else ""


def due(name, why):
    """The state `why` of a pane, with the account it is due to go over to, if any."""
    return f"changes account to {name} after its turn: {why}" if name else why


def moves(rec):
    """Would the pane's next start begin a new conversation, as its repository uses another account now? Also for a Eureka billed to the API."""
    try:
        return _choice(rec)[1]
    except accounts.AccountError:
        return False


def says(d, rec, last):
    """For the page's marker: the state of a pane that is due or held, else "". `last`: the last round's word on it."""
    if isinstance(last, str) and last.startswith("stays on its account: "):
        return last
    try:
        name, other = _choice(rec)
    except accounts.AccountError as e:
        return f"stays on its account: {e}"
    if not other or termsess.kind(rec["pane"]) == "eureka" and termsess.read_state(d).get("billing") == billing.API:
        return ""
    return last if isinstance(last, str) and last.startswith(f"changes account to {name} ") else f"changes account to {name} after its turn"


# --- the handoff ---------------------------------------------------------------------------------------------------------
def has_talk(sid, tokens):
    """Is there a conversation to hand over: Claude Code has it, and it has had an answer."""
    from . import termlaunch
    return bool(sid and tokens and termlaunch.conversation_exists(sid))


def fork_on(rec, sid, limited):
    """The record of the account the fork of conversation `sid` runs on (`accounts.of` reads it); None: the repository's new one."""
    was = accounts.talk(sid)
    if limited or was != accounts.owner(rec):                   # at its limit, or the pane's word and ccbridge's differ
        return None
    st = accounts.state()
    try:
        name = next(n for n in accounts.names(st) if accounts.ident(n) == was)
        return None if unready(name, rec["repo"], headless=True) else accounts.fields(name)
    except (StopIteration, accounts.AccountError):
        return None


def fork(d, rec, sid, now, turn, move, new):
    """Start the handoff's fork of conversation `sid` -> restart.json's record of it, or {"error"} / {}. `move`: for another account; then
    `new`: on that one, not the old one."""
    from . import termhandoff
    on = fork_on(rec, sid, new) if move and sid else None
    try:
        got = termhandoff.start(d, rec["repo"], sid, now, *([on] if on else [])) if sid else {}
    except OSError as e:
        return {"error": f"{type(e).__name__}: {e}"}
    return dict(got, rules=rec["rules"], turn=turn, **({"on": "old"} if on else {})) if got else {}


def again(d, ask):
    """Did the usage limit end the fork `ask` on the old account? Then it is tried once on the new one."""
    from .tasks import LIMIT_TEXT
    if ask.get("on") != "old":
        return False
    try:
        with open(Path(d) / "handoff.log", "rb") as fh:
            fh.seek(max(0, os.fstat(fh.fileno()).st_size - LOG_TAIL))
            return bool(LIMIT_TEXT.search(fh.read().decode("utf-8", "replace")))
    except OSError:
        return False
