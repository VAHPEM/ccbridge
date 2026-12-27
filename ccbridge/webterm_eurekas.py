# -*- coding: utf-8 -*-
"""GET /api/term/eurekas[?repo=K] (G-13 design "Eureka tab"): the Eureka tab's rows, and the WebSocket's Eureka pane
check. `webterm.route` calls `route` after the same checks as `/api/term/panes`: a live login. With `repo` (a key of the Terminal repo list, else 404):
{"repo": K, "max", "memory": {"ok": bool|null, "why"}, "eurekas": [row], "v"}; without: the same rows for every
Terminal repo plus every repo with a live Eureka or open REQs (an app-owned Eureka of a repo never opened in the
Terminal tab), "repo": null. Row: {"repo": key, "pid": 7|"e:<owner>", "owner", "label", "state": running | exited |
stopped | waiting, "waiting": reason|null, "asleep": true only where "waiting" is `_asleep`'s reason (every open REQ of the
owner sleeps; the state stays "waiting"; the page never parses the reason), "mark" (a row with no pane: working | queued |
waiting | asleep by `req_live`: a sleeping Eureka whose `--req` task or `req bg` run runs is "working", only queued
jobs "queued", nothing running "asleep", an awake one "waiting"; several REQs: working > queued > waiting > asleep; null
with a pane), "running" (names of what runs: "REQ-57 · T2", "REQ-57 · run <name>"), "moves": its next start begins a new conversation (`termaccount.moves`), "launched", "turn" (epochs|null), "reqs": [{"id", "state", "question"
(60 chars, after `eureka_sleep.text` of one that sleeps), "title", "created", "plan": `req_plan` short name ("P21", a goal id) or null, "asleep_until": while it sleeps, when it wakes at the latest, else null}] (the owner's open REQs of that repo, oldest first), "current": the REQ working /
input_required and not asleep, or null, "name": the card's title (`eureka_names.name`), "current_label": "P21: REQ-<n>: <title>" of
`current` (no "P21: " without a plan or goal), or null}. Rows: every live Eureka pid (`eureka_ids.live`: role.json identity, dir named by it) plus
every owner with open REQs and no live pid (state "waiting", reason `eureka_sched.why(cfg, repo, owner)`; that
module is wave 2's: until it lands the reason is null). "v": a hash of the rows (the page skips an equal re-render).

Strictly read-only: no open / close / restart, no directory or file created (pane dirs via `pane_path` only after
`live` found them; REQs read straight from `<home>/eureka/reqs/*/req.json`, never through `eureka_store.root`,
which creates its dir). Standard library only."""
import hashlib
import json
import os
from urllib.parse import parse_qs, urlsplit

from . import boardpages, config, eureka_ids, eureka_names, eureka_sleep, repoid_now, req_live, req_plan, req_titles, tasks, termaccount, termsess

try:
    from . import eureka_sched                     # G-13 wave 2 (the scheduler); absent: no wait reason yet
except ImportError:                                # pragma: no cover - depends on the merge order
    eureka_sched = None

MAX = 6                                            # Ve's "6 (= số pane)": the ceiling of `eureka_max`
OPEN = ("submitted", "working", "input_required")
CURRENT = ("working", "input_required")
QUESTION_MAX = 60


def _json(path):
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def _time(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def max_of(cfg):
    """`eureka_sched.max_of(cfg)` once it exists, else config `eureka_max` (1..6), default 6."""
    if eureka_sched is not None and hasattr(eureka_sched, "max_of"):
        return eureka_sched.max_of(cfg)
    v = cfg.get("eureka_max", MAX) if isinstance(cfg, dict) else MAX
    return v if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= MAX else MAX


def why(cfg, rp, owner):
    """Why the owner's Eureka of repo `rp` waits (`eureka_sched.why`, read-only), or None (no scheduler yet)."""
    if eureka_sched is None or not hasattr(eureka_sched, "why"):
        return None
    try:
        r = eureka_sched.why(cfg, rp, owner)
    except Exception:  # noqa: BLE001 - a GET never fails on the scheduler
        return None
    return r if isinstance(r, str) else None


def memory(cfg):
    from . import bootinfo
    try:
        ok, text = bootinfo.memory_ok(cfg)
    except Exception as e:  # noqa: BLE001 - could not look
        return {"ok": None, "why": f"{type(e).__name__}"}
    return {"ok": ok if ok in (True, False) else None, "why": str(text)}


def label(owner, me=None):
    """None -> "shared"; `<repo-name>/p2` -> "pane 2"; `app:ve-chat` -> "app: ve-chat"."""
    if owner is None:
        return "shared"
    from . import orch_ident
    if orch_ident.is_app(owner):
        return orch_ident.shown(owner, "app: " + orch_ident.bare(owner)[4:], me)
    return orch_ident.shown(owner, "pane " + owner.rsplit("/p", 1)[1], me)


def open_reqs():
    """{real repo path: {owner|None: [open REQ docs, oldest first]}}; read-only (a missing tree is no REQ)."""
    if tasks.on():
        docs = eureka_names.all_reqs()
    else:
        base = config.home() / "eureka" / "reqs"
        try:
            names = os.listdir(base)
        except OSError:
            return {}
        docs = (_json(base / name / "req.json") for name in names)
    out = {}
    for d in docs:
        rid, repo, owner = d.get("id"), d.get("repo"), d.get("owner") or None
        if d.get("state") not in OPEN or not isinstance(rid, str) or not isinstance(repo, str) or not repo:
            continue
        if owner is not None and not eureka_ids.valid_owner(owner):
            continue                               # no pane id could serve it
        out.setdefault(repoid_now.of(d), {}).setdefault(owner, []).append(d)
    for owners in out.values():
        for rs in owners.values():
            rs.sort(key=lambda r: (_time(r.get("created_ts")) or 0, _num(r.get("id"))))
    return out


def _num(rid):
    tail = rid.rsplit("-", 1)[-1] if isinstance(rid, str) else ""
    return int(tail) if tail.isdigit() else 0


def _req_row(r, plans=None):
    q = (r.get("question") if isinstance(r.get("question"), str) else "")[:QUESTION_MAX]
    sleep = eureka_sleep.text(r)
    return {"id": r["id"], "state": r["state"], "question": f"{sleep} · {q}" if sleep else q,
            "title": req_titles.req_title(r), "created": r.get("created") if isinstance(r.get("created"), str) else None,
            "plan": plans.name(r) if plans else None, "asleep_until": eureka_sleep.until(r)}


def _state(d):
    """running / exited / stopped of a live pane dir `d`, without creating or writing anything. "stopped": its host
    is gone after a stop (Stop all, a stop); a close forgets the dir in the same call, so no row waits "closing"."""
    s = termsess.connect(d)
    if s is not None:
        s.close()
        return "running"
    st = termsess.read_state(d)
    if termsess._lives(termsess._host(st), d) is not False:
        return "running"
    return "stopped" if st.get("state") == "stopped" else "exited"


def rows(cfg, key, rp, reqs, found=None, me=None):
    """The rows of one repo (key, path); `reqs` = `open_reqs()`; the scheduler gets the real path (as REQs hold);
    `found` = `req_live.scan` of the open REQs (one per answer; None: scanned here)."""
    real, out = os.path.realpath(rp), []
    mine = reqs.get(real, {})
    try:
        rs_all = eureka_names.all_reqs()           # the names' REQs (finished ones too), each read once per change
    except Exception:  # noqa: BLE001 - names then fall back to the labels
        rs_all = []
    plans = req_plan.Plans(rs_all)                 # one per view: the plan of a REQ (`req_plan`)
    live = eureka_ids.live(key, rp)
    for pid in sorted(live, key=lambda p: (p != eureka_ids.SHARED, str(p))):
        owner = eureka_ids.owner_of_pid(pid)
        d = termsess.pane_path(key, pid)
        role, act = (d / "role.json"), _json(d / "activity.json")
        try:
            launched = _time(termsess.read_state(d).get("started")) or os.stat(role).st_mtime
        except OSError:
            launched = None
        row = _row(key, pid, owner, _state(d), None, launched, _time(act.get("turn")), mine.get(owner, []), plans, me)
        row["moves"] = termaccount.moves(_json(d / "started.json"))
        out.append(_named(row, real, owner, rs_all, plans, found, me))
    for owner, rs in sorted(mine.items(), key=lambda kv: (kv[0] is not None, kv[0] or "")):
        if eureka_ids.of_owner(owner) not in live:
            sl = _asleep(rs)
            row = _row(key, eureka_ids.of_owner(owner), owner, "waiting", sl or why(cfg, real, owner), None, None, rs,
                       plans, me)
            row["asleep"] = bool(sl)
            if found is None:
                found = req_live.scan([r for o in mine.values() for r in o])
            row["mark"], row["running"] = req_live.owner_mark(rs, found)
            out.append(_named(row, real, owner, rs_all, plans, found, me))
    return out


def _asleep(rs):
    """Why no Eureka runs for an owner whose open REQs all sleep, else None."""
    if not all(eureka_sleep.asleep(r) for r in rs):
        return None
    return "; ".join(f"{r['id']} {eureka_sleep.text(r)}" for r in rs)


def _row(key, pid, owner, state, waiting, launched, turn, rs, plans=None, me=None):
    cur = next((r["id"] for r in rs if r.get("state") in CURRENT and not eureka_sleep.waits(r)), None)
    return {"repo": key, "pid": pid, "owner": owner, "label": label(owner, me), "state": state, "waiting": waiting,
            "launched": launched, "turn": turn, "reqs": [_req_row(r, plans) for r in rs], "current": cur,
            "asleep": False, "mark": None, "running": [], "moves": False}


def _named(row, real, owner, rs_all, plans=None, found=None, me=None):
    """+ "name" (`eureka_names.name`: the card's title) and "current_label" ("P21: REQ-<n>: <title>" of `current`, or
    null); a names failure: the label and no current label (the page then words it itself)."""
    try:
        row["name"] = eureka_names.name(real, owner, rs_all, found, plans, me)
        work = next((r for r in rs_all if r.get("id") == row["current"]), None) if row["current"] else None
        row["current_label"] = req_plan.label(work, plans) if work else None
    except Exception:  # noqa: BLE001 - a GET never fails on a name
        row.setdefault("name", row["label"])
        row["current_label"] = None
    return row


def _all_repos(listed, reqs):
    """The Terminal repos, then every other repo with a live Eureka (`open_pids`) or open REQs (existing folders)."""
    from . import webterm
    out, seen = [(r["key"], r["path"]) for r in listed], {os.path.realpath(r["path"]) for r in listed}
    more = [rp for rp, _, _ in eureka_ids.open_pids()] + sorted(reqs)
    for rp in more:
        real = os.path.realpath(rp)
        if real not in seen and os.path.isdir(real):
            seen.add(real)
            out.append((webterm.repo_key(real), real))
    return out


def answer(cfg, key, listed, me=None):
    """(status, doc) of the GET; `listed` = `webterm.repos(...)` rows; `me`: whom it is for."""
    reqs = open_reqs()
    if key is None:
        repos, repo = _all_repos(listed, reqs), None
    else:
        rp = next((r["path"] for r in listed if r["key"] == key), None)
        if rp is None:
            return 404, {"error": "unknown repo"}
        repos, repo = [(key, rp)], key
    found = req_live.scan([r for owners in reqs.values() for rs in owners.values() for r in rs])
    out = [row for k, rp in repos for row in rows(cfg, k, rp, reqs, found, me)]
    v = hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()[:16]
    return 200, {"repo": repo, "max": max_of(cfg), "memory": memory(cfg), "eurekas": out, "v": v}


def route(h, method, person):
    from . import webterm
    key = (parse_qs(urlsplit(h.path).query).get("repo") or [None])[-1]
    try:
        cfg = config.load()
    except (Exception, SystemExit):  # noqa: BLE001 - a broken config: the defaults
        cfg = dict(config.DEFAULTS)
    try:
        st, doc, more = boardpages.answer(("eurekas", str(h.directory), person, key), lambda: boardpages.run(
            lambda: answer(cfg, key, webterm.repos(h.directory), person), lane=boardpages.PANES))
        webterm.send_json(h, st, doc, store=True, more=more)
    except Exception as e:  # noqa: BLE001 - never a traceback page
        webterm.send_json(h, 500, {"error": f"eurekas failed: {type(e).__name__}"}, store=True)
    return True


def ws_pane(h, key, pane_s):
    """The WebSocket's pane: `webterm.pane_of` (digits 0..7) or an `e:<owner>` pid that is valid and listed by
    `eureka_ids.live(key, its repo path)`; None otherwise (400)."""
    from . import webterm
    if not eureka_ids.is_owned(pane_s):
        return webterm.pane_of(pane_s)
    rp = webterm.repo_path(h, key)
    return pane_s if rp is not None and pane_s in eureka_ids.live(key, rp) else None
