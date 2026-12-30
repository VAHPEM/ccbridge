# -*- coding: utf-8 -*-
"""Terminal tab: a pane whose session started and never ran: no hook signal since its host's start (no activity.json, which each start removes).
Claude Code then stands at a question or notice of its own, before the first message is sent. ccbridge never answers it and never types.

- **It goes over** (`idle`, asked by `termrestart` for a due account move alone): `BEGAN_S` after its host's start there is nothing to lose, if
  all of this is certain: the host runs, nothing was typed (no input.json), no question of the session before it waits for Ve (started.json
  `asked_at`), Claude Code has stored no transcript of the conversation, and nothing runs in the background. What cannot be read is not certain.
- **Its handoff** (`handoff`): the one the pane was started with and never read. handoff.md stays in the pane's dir after a start, so an old one
  may lie there: it counts only when the message made from it is the one of this very start (started.json `first`, a digest).
- **Ve is told** (`items`, through `termidle.stuck`: board, tick, watch; `needs`: Home's "Needs you"): `TOLD_S` after the start of a pane that
  began with a message of ccbridge's own (`own_turn`). One without may wait for its first prompt as long as it likes. Nothing is remembered:
  the item is there while it is true.

The pane can write its own dir: a forged file costs that pane a new conversation, or an item that names it. No text of a file is shown. Standard
library only."""
import os
import stat
import time

from . import config, eureka_ids, termctx, termhandoff, termlaunch, termsess, termwait

BEGAN_S = 180.0               # s from the host's start before a pane without a signal goes over
TOLD_S = 300.0                # s from the host's start before Ve is told
HANDOFF_BYTES = 1024 * 1024   # a larger handoff.md is not read
RESTARTED = "the computer restarted"      # `termrestore`'s reason for a handoff
NONE = "no hook signal yet"


def _absent(path):
    """Is there certainly nothing at `path`?"""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


def unheard(d):
    """No hook of the session in pane dir `d` has run."""
    return _absent(os.path.join(d, "activity.json"))


def _began(st):
    """When the host of state.json `st` started, or None."""
    at = st.get("started")
    return at if type(at) in (int, float) and 0 < at < 4e9 else None      # NaN, inf, absurd: the pane's own file


# --- it goes over ----------------------------------------------------------------------------------------------------------
def _no_talk(repo, pane):
    """Has Claude Code certainly stored no transcript of the pane's conversation?"""
    sid = termctx.session_id(repo, pane)
    if not sid:
        return False
    try:
        with os.scandir(termlaunch._claude_config_dir() / "projects") as rows:
            return all(_absent(os.path.join(e.path, f"{sid}.jsonl")) for e in rows if e.is_dir())
    except OSError:
        return False


def _holds(d, rec, now):
    """Why the pane in `d`, which gave no signal, is not certainly one whose conversation never began, else ""."""
    from . import termrestart
    st = termsess.read_state(d)
    at = _began(st)
    if at is None or now - at < BEGAN_S:
        return NONE
    if termsess.host_alive(st, d) is not True:
        return f"{NONE}; its host may be gone"
    if not _absent(os.path.join(d, "input.json")):
        return f"{NONE}; something was typed in the pane"
    if rec.get("asked_at"):
        return f"{NONE}; waiting for Ve's answer"
    if not _no_talk(rec["repo"], rec["pane"]):
        return f"{NONE}; its conversation may have begun"
    return termrestart._background(d)


def idle(d, rec, move, now=None):
    """`termrestart.idle`; when the pane is due to `move` to another account, also of one whose conversation never began."""
    from . import termrestart
    now = time.time() if now is None else now
    ok, why = termrestart.idle(d, now)
    if ok or not move or not unheard(d):
        return ok, why
    why = _holds(d, rec, now)
    return not why, why


def _text(d):
    """What handoff.md in `d` says below its mark, as `termhandoff.read` gives it, else ""."""
    try:
        fd = os.open(termhandoff.path(d), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with open(fd, encoding="utf-8") as fh:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_size > HANDOFF_BYTES:
                return ""
            first, _, rest = fh.read(HANDOFF_BYTES).partition("\n")
    except (OSError, ValueError):
        return ""
    return rest.strip() if first.startswith(termhandoff.MARK) else ""


def handoff(d, rec):
    """The first message for the conversation after the one in `d` that never began: the handoff that one was started with, else ""."""
    from . import termaccount, termasleep, termlimit
    text = _text(d) if unheard(d) and isinstance(rec.get("first"), str) else ""
    if not text:
        return ""
    why = [termaccount.WORDS[2], termlimit.WORDS[2], RESTARTED, *(termasleep.words(*x)[2] for x in ((True, False), (False, True), (False, False)))]
    path, new = termhandoff.path(d), {"new": termaccount.NEW}
    given = (termhandoff.handoff_message(path, text, w, **kw) for w in why for kw in ({}, new))
    ours = any(termsess.first_mark(m) == rec["first"] for m in given)
    return termhandoff.handoff_message(path, text, termaccount.WORDS[2], **new) if ours else ""


def instead(d, rec, why):
    """-> (`handoff`, what the log says of it); `why`: why no new one is written."""
    late = handoff(d, rec)
    return late, "the handoff that was never read" if late else f"no handoff ({why})"


# --- Ve is told --------------------------------------------------------------------------------------------------------------
def standing(now=None):
    """[(started.json, when its host started)] of the live Claude panes (1-7, an owner's Eureka) that never read ccbridge's first message."""
    now, out = time.time() if now is None else now, []
    if not (config.home() / "term").is_dir():
        return out
    for e in sorted(os.scandir(termsess.term_dir()), key=lambda e: e.name):
        rec = termwait._json(os.path.join(e.path, "started.json"))
        key, repo, pane = rec.get("key"), rec.get("repo"), rec.get("pane")
        if not (rec.get("own_turn") is True and isinstance(key, str) and isinstance(repo, str) and repo.isprintable() and unheard(e.path)
                and (type(pane) is int and 1 <= pane <= termsess.EUREKA_PANE or eureka_ids.is_owned(pane))):
            continue
        st = termsess.read_state(e.path)
        at = _began(st)
        if at is not None and now - at >= TOLD_S and termwait.alive(st):
            out.append((rec, at))
    return out


def items(now=None):
    """The attention items of `standing`, as `termidle.stuck` gives its own."""
    out = []
    for rec, at in standing(now):
        key, repo, pane = rec["key"], rec["repo"], rec["pane"]
        name = f"Eureka of {eureka_ids.owner_of_pid(pane)} in" if eureka_ids.is_owned(pane) else f"pane {pane} of"
        sig = f"pane:silent:{key}:{pane}:{at:.3f}"
        line = (f"{name} {os.path.basename(repo.rstrip('/'))}: started at {time.strftime('%H:%M', time.localtime(at))} and has not begun: it waits at a "
                "question or notice of Claude Code itself; next: Ve opens the pane in the Terminal tab and answers it (ccbridge never types)")
        out.append({"id": f"pane:{key}:{pane}", "kind": "pane", "status": "silent", "repo": repo, "attention": line,
                    "waits_for_finish": False, "signals": [sig], "lines": {sig: line}})
    return out


def needs(person, now=None):
    """The same for Home's "Needs you" (`boardfacts.needs_you` has the fields), when this home is `person`'s."""
    from . import accountlimit, boardpeople, termpoll
    out = []
    for rec, at in standing(now) if boardpeople.is_here(person) else ():
        key, pane, repo = rec["key"], rec["pane"], os.path.basename(rec["repo"].rstrip("/"))
        if accountlimit._mine(pane):
            own = type(pane) is int and pane < termsess.EUREKA_PANE
            title = termpoll.pane_name(rec["repo"], pane, person).get("name") or f"{repo} · " + (f"pane {pane}" if own else "Eureka")
            out.append({"id": f"{key}/{pane}:silent:{at:.3f}", "kind": "pane", "title": f"{title} waits for you",
                        "why": f"{repo}: it has not begun, as it waits at a question or notice of Claude Code itself. Open the pane and answer it",
                        "since": round(at), "link": f"#/terminal/{key}/{pane}" if own else f"#/eureka/{key}",
                        "action": "Answer", "command": None, "plan": None, "ask": None})
    return out
