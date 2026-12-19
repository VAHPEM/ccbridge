# -*- coding: utf-8 -*-
"""Terminal: which Claude panes wait for Ve's answer (the repo list's marker, the pane header, the tab title, and
`termnotify`'s macOS notification).

A pane waits when its `activity.json` (written by `termhook`) has an `ask`: "question" (an AskUserQuestion dialog
is open), "permission" (a permission prompt), "elicitation" (an MCP input dialog) or "asked" (the turn ended with
a question to Ve in its last paragraph), its host still runs (`alive`: `state.json` alone outlives a reboot), and Ve
has not answered since (`ANSWERS`: which keys in `input.json`, newer than `ask_at`, end which kind; moving the
selection or typing answers nothing, and an open question ends only by its hooks). Panes started before these hooks
have no `ask`: they show nothing. Reads a few small files per pane, never Claude's text; one `ps` a minute for a pane
that waits (none with `ps=False`: runs.json starts no process). Standard library only."""
import json
import os
import time

from . import eureka_ids, proctree, ptyhost, termsess

ANSWERS = {"question": (), "permission": ("sent", "esc", "digit"), "elicitation": ("sent", "esc"), "asked": ("sent",)}
EUREKA_OWN = ("question", "asked")      # a Eureka pane's kinds that are its orchestrator's (`req ask`), never Ve's
VERIFIED = 60.0                 # seconds a host's checked identity (pid + start time) is trusted while the pid lives
_ids = {}                       # (pid, host_start) -> (same process?, when checked)


def _json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _time(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def alive(st, ps=True):
    """Does the host that state.json `st` names still run: the same pid, started at `host_start`? `ps` false: the pid
    and the last check only (no process started)."""
    pid, start = st.get("host_pid"), st.get("host_start")
    if st.get("state") != "running" or not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
        return False
    try:
        proctree.probe(pid)
    except (OSError, OverflowError):                  # gone, or another user's process
        _ids.pop((pid, start), None)
        return False
    if not isinstance(start, str) or not start:
        return True
    same, when = _ids.get((pid, start), (True, 0.0))
    if ps and not 0 <= time.time() - when < VERIFIED:
        info = ptyhost.proc_info(pid)
        if info is not None:                          # None: ps failed, unknown: the pid lives
            same = info[0] == start
            if len(_ids) > 256:
                _ids.clear()
            _ids[(pid, start)] = (same, time.time())
    return same


def open_ask(d):
    """(kind, at) of the answer pane dir `d` last waited for and did not get, whether or not its host runs; else
    (None, None)."""
    act = _json(os.path.join(d, "activity.json"))
    kind, at = act.get("ask"), _time(act.get("ask_at"))
    if not isinstance(kind, str) or kind not in ANSWERS or at is None:
        return None, None
    typed = _json(os.path.join(d, "input.json"))
    if any((_time(typed.get(k)) or 0) > at for k in ANSWERS[kind]):
        return None, None
    return kind, at


def pane_ask(d, ps=True):
    """The kind of answer pane dir `d` waits for, with the time it began: (kind, at) or (None, None)."""
    kind, at = open_ask(d)
    if kind is None or not alive(_json(os.path.join(d, "state.json")), ps):
        return None, None
    return kind, at


def for_ve(pane, kind):
    """Does `kind` of pane id `pane` wait for Ve? A Eureka's question goes to its orchestrator; a permission / trust /
    MCP prompt of any pane is his (only he can answer it)."""
    return kind not in EUREKA_OWN or eureka_ids.kind(pane) != "eureka"


def repo_count():
    """How many repos wait for Ve (runs.json `terminal_waiting`: the tab title); starts no process, never raises."""
    return len(all_waiting(ps=False))


def all_waiting(names=False, ps=True):
    """{repo key: [{"pane": N, "kind": K, "at": T}, ...] (by pane)} of every pane that waits for Ve (`for_ve`:
    not a Eureka's question); N: an int, or a per-owner Eureka's "e:<owner>" (after the ints). `names`: + "name", the
    repo folder's name, for `termnotify`. Never raises."""
    out = {}
    try:
        subs = sorted(os.scandir(termsess.term_dir()), key=lambda e: e.name)
    except (OSError, termsess.TermError):
        return out
    for e in subs:
        try:
            if not e.is_dir():
                continue
        except OSError:
            continue
        rec = _json(os.path.join(e.path, "started.json"))
        key, pane = rec.get("key"), rec.get("pane")
        if not isinstance(key, str) or not (type(pane) is int or eureka_ids.is_owned(pane)):
            continue
        kind, at = pane_ask(e.path, ps)
        if kind and for_ve(pane, kind):
            w = {"pane": pane, "kind": kind, "at": at}
            if names:
                w["name"] = os.path.basename(str(rec.get("repo") or "").rstrip("/")) or key
            out.setdefault(key, []).append(w)
    for v in out.values():
        v.sort(key=lambda w: (type(w["pane"]) is not int, w["pane"]))
    return out
