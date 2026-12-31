# -*- coding: utf-8 -*-
"""GET /api/people.json?days=1|7|30: the People page (docs/design/APP-ONLY.md, "The People page"). There only while more than one person is known and config
`people_page` is on, else 404. The administrator gets everybody, any other person their own row alone: that is decided here, by the person of the
connection (`boardsock.person`), and no word of the request changes it.

It is made as Home and Plans are (`boardpages.ahead`): on the board's lane while a page asks, never else, and kept for when the store is away, per reader.
What asks the machine (Prometheus, `nvidia-smi`, cgroup files) runs on a thread of its own (`machine_local.Kept`), so it holds no page up."""
import json
import os
import re
import time
from urllib.parse import parse_qs

from . import boardpeople, config, corehome, machine_local, orch_ident, people_card, people_events, people_machine, people_tokens, tasks, usage_people

ADDRESS = "/api/people.json"
DAYS = (1, 7, 30)
WAIT = "being read: here in a few seconds"
PLACEHOLDER = re.compile(r"\{account\}")
MEASURED = ("Measured for each person: tokens and list price by repository, model and day; jobs; processor, memory, disk traffic, the size of the home and graphics "
            "memory; sign-ins and administrator grants. Only amounts are collected: no text of a prompt or an answer. This page looks back 30 days at most, the "
            f"results {people_card.DAYS} days. The records behind it are kept as long as the tasks and jobs they belong to; processor history and sign-ins as "
            "long as the host keeps them. You see your own numbers; the administrator sees everybody's.")
PRIVATE = "Repositories that somebody keeps private are not in the numbers that others see."
ELSEWHERE = "Conversations in this person's own terminals are not counted: their home is closed to this board."
CORE = ("Tokens, prices and results of changes are not known here, so a 0 or a gap is no measurement: this person's own program counts "
        "them in their home, which is closed to the core, and has not reported yet.")
LATE = 900.0                    # s without a word from a person's program before the page says how old its numbers are
_machine = {}                   # (((person, user id), ...), days) -> machine_local.Kept of `_measure`
MACHINES = 12


def _people(recs, home):
    """[{"id", "name", "account", "state", "slots"}], by name: the store's, without it who owns a task here and whose terminals there are."""
    if tasks.on():
        from . import store, store_people
        with store.reader() as r:
            rows = [{k: p[k] for k in ("id", "name", "account", "state", "slots")} for p in store_people.people(r)]
    else:
        from . import orch_owner
        ids = {home, *boardpeople.terminals()} | {orch_ident.person_of(o) for x in recs if isinstance(o := x["d"].get("owner"), str) and o not in ("", orch_owner.LEGACY)}
        rows = [{"id": i, "name": i, "account": None, "state": "active", "slots": None} for i in ids if orch_ident.valid_person(i)]
    return sorted(rows, key=lambda p: ((p["name"] or p["id"]).casefold(), p["id"]))


def _uid(p, home):
    """The user id whose slice is this person's: their account's; whose home this is, ours."""
    uid = people_machine.uid_of(p["account"])
    return os.getuid() if uid is None and p["id"] == home else uid


def _own(everybody, home):
    """(person, account) of the one whose home this is while no account of theirs is on record, else None: `_uid` for the names in the host's file."""
    if any(p["id"] == home and not p["account"] for p in everybody) and (name := people_machine.account_of(os.getuid())):
        return home, name
    return None


def _measure(who, days, cfg):
    prom, why = people_machine.ask(who, days * 86400, cfg)
    held, cards = people_machine.apps.get(), machine_local.cards.get() or []
    names, now = {c["uuid"]: (c["card"], c["name"]) for c in cards}, time.time()
    return {p: dict(people_machine.use(p, uid, days * 86400, cfg, prom, why, now), cards=people_machine.cards(uid, held, names)) for p, uid in who}


def _machines(who, days, cfg):
    """{person: figures} of the last reading, {} while the first one runs."""
    key = (tuple(who), days)
    kept = _machine.pop(key, None) or machine_local.Kept(lambda: _measure(who, days, config.load()), 10)
    _machine[key] = kept                                    # the one used last goes last
    for old in list(_machine)[:-MACHINES]:
        _machine.pop(old, None)
    return kept.get() or {}


def _age(s):
    k, unit = next((k, u) for k, u in ((86400, "day"), (3600, "hour"), (60, "minute")) if s >= k)
    n = int(s // k)
    return f"{n} {unit}{'' if n == 1 else 's'}"


def _late(told, days):
    """[the note about how old the numbers of `told` are]; None: nothing was told, or all of it is older than the window."""
    if told is None or told["age"] > days * 86400:
        return None
    return [f"Tokens, prices and results are {_age(told['age'])} old: this person's own program has not reported since."] if told["age"] > LATE else []


def build(root, person, days, now=None, page=None):
    """The document for `person`, None: there is no such page for them."""
    now, cfg = time.time() if now is None else now, config.load()
    if not cfg["people_page"]:
        return None
    home = boardpeople.own()
    into, recs, root = people_tokens.gather(now, max(days, 1), home)
    everybody, admin = _people(recs, home), boardpeople.admin(person)
    if sum(p["state"] != "left" for p in everybody) < 2:
        return None
    whose = usage_people._Whose(recs)
    of = {r["id"]: whose.of(r["id"]) for r in recs}
    used, jobs = people_tokens.tokens(into, now, days), people_tokens.jobs_of(home, of, now, days)
    told = {}
    if corehome.is_core():                                  # the homes are closed to it: what each person's program counted there (`people_sums`)
        from . import store_sums
        told = {p: x for p, x in store_sums.read("use", person).items() if _late(x, days) is not None}
        used.update({p: people_tokens.reported(x["doc"]["rows"][str(days)], x["doc"]["at"], days) for p, x in told.items()})
    results = people_card.cards(recs, root, of.get, now, {p: x["doc"]["changes"] for p, x in told.items()})
    rows = [p for p in everybody if admin or p["id"] == person]
    rows = [p for p in rows if p["state"] != "left" or p["id"] in used]
    machine = _machines([(p["id"], _uid(p, home)) for p in rows if p["state"] != "left"], days, cfg)
    events, bad, why = people_events.read(cfg["people_events"], people_events.names(everybody, _own(everybody, home)), now, days)
    empty, out = people_tokens._Person().doc(people_tokens.day_windows(now, days)), []
    for p in rows:
        i = p["id"]
        notes = [] if i == home or not tasks.on() and i in boardpeople.terminals() and boardpeople.is_here(i) else [ELSEWHERE]
        if corehome.is_core():
            notes = _late(told.get(i), days)
            notes = [CORE] if notes is None else notes
        out.append({"id": i, "name": p["name"] or i, "state": p["state"], "slots": p["slots"], "tokens": used.get(i, empty), "notes": notes,
                    "jobs": jobs.get(i, {"ran": 0, "failed": 0, "running": 0, "waiting": 0}), "machine": machine.get(i) or {"why": WAIT},
                    "events": events.get(i, []), "results": results.get(i, []),
                    **({"limit_command": PLACEHOLDER.sub(lambda _: p["account"] or "", cfg["person_limit_command"])} if admin and cfg["person_limit_command"] and p["account"] else {})})
    if admin and usage_people.UNKNOWN in used:
        out.append({"id": "", "name": "Nobody on record", "state": "none", "slots": None, "tokens": used[usage_people.UNKNOWN], "notes": [], "jobs": None,
                    "machine": None, "events": [], "results": []})
    return {"me": person, "admin": admin, "acts": person == orch_ident.FIRST and tasks.on(), "days": days, "result_days": people_card.DAYS,
            "least": people_card.LEAST, "measured": MEASURED, "private": PRIVATE if tasks.on() else None, "people": out,
            "events": {"why": why, "bad": bad if admin else 0}}


def days_of(query):
    """The days a request asks for, None: not one of `DAYS`."""
    v = parse_qs(query, keep_blank_values=True).get("days", ["7"])[-1]
    return next((d for d in DAYS if str(d) == v), None)


def page(root, person, query, make_page):
    """(status, body, more headers); `make_page`: `webapi._page`."""
    days = days_of(query)
    if days is None:
        return 400, b'{"error": "days must be 1, 7 or 30"}', ()

    def make():
        doc = build(root, person, days)
        if doc is None:
            return 404, b'{"error": "no people page: one person is known, or people_page is off"}'
        return 200, json.dumps(doc, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return make_page(root, f"{ADDRESS}?days={days}", make, person)
