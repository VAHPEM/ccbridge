# -*- coding: utf-8 -*-
"""One notice when a plan begins to need Ve and one when it finishes (screen and phone, `termnotify.post`), once each:
what was told is kept in `~/.ccbridge/plan-notices.json` (single writer: the board server's notification thread), so a
reload of the page, a restart of the board or a second look never repeats one. Config `store` "on": a row of `cursors` (`<person>/plan-notices`).

- **Begins to need Ve**: a plan, or an open task of it, carries a question flagged with `ccbridge task ask-ve`
  (`webask.question`). A second question while an earlier told one is still open is not a new beginning;
  one asked after the earlier ones were cleared is. A waiting pane has its own notice (`termnotify.Notifier`).
- **A change of a host waits for the administrator's approval** (`approvals.hosts_new`): once per commit. A task's notice comes from the merge queue;
  from here (`merges_new`) when the core has an account of its own.
- **Finishes**: a plan's dossier is done, within the last day. An abandoned plan says nothing.
- The first round ever, and every round while `term_notify` is off, only marks what is there: it is never told later.
A click on the first kind opens the plans dialog of the question's repository (`question_route`), on the second the plan.
The text goes to the phone too, so it holds the repository's folder name, the plan's short name and a fixed phrase, no
task text. Standard library only."""
import re
import sys
import time

from . import approvals, config, jobs, names, plan_links, webparts

EVERY = 10.0                    # seconds between two looks (the loop ticks every 5 s)
KEEP = 500                      # told ids kept
ROW = "plan-notices"            # store on: the reader's name
_PLAN = re.compile(r"P\d+")


def _rows():
    """Store on: the module `store_kv`; off: None."""
    from . import tasks
    if tasks.on():
        from . import store_kv
        return store_kv


def path():
    return config.refuse_forbidden_home("plan notices") / "plan-notices.json"


def _read(p):
    d = _rows().cursor(_rows().mine(ROW))["doc"] if _rows() else jobs.read_json(p, None)
    return d if isinstance(d, dict) and d.get("v") == 1 and isinstance(d.get("told"), list) else None


def look(root=None, now=None):
    """[(plan's task id, run, {id of an open question: its repository's folder}, id of its finish or None)] of every plan, from the dossiers
    alone (a `stat` each while nothing changed): this runs without a board tab, so it never builds runs.json."""
    from . import boardfacts, webask
    now = time.time() if now is None else now
    recs = [r for r in webparts.records(boardfacts.board_root(root), webparts.Reals()) if r["run"]]
    plans = {r["id"]: r for r in recs if r["run"]["kind"] == "plan"}
    linked = {tid: p for p, r in plans.items() for tid in plan_links.ids(r["run"]["links"])}
    asks = {}
    for r in recs:
        q = webask.question(r["d"]) if r["run"]["open"] else None
        plan = r["id"] if r["id"] in plans else r["run"]["plan"] or linked.get(r["id"])
        if q and plan in plans and plans[plan]["run"]["open"]:
            asks.setdefault(plan, {})[f"ask:{plan}:{r['id']}:{round(q[1] or 0)}"] = r["run"]["repo"]
    out = []
    for tid, r in plans.items():
        at = r["h"]["finished"] if r["d"].get("status") == "done" else None
        out.append((tid, r["run"], asks.get(tid, {}), f"done:{tid}" if at and at >= now - boardfacts.DAY else None))
    return out


def question_route(repo):
    """The app's page for a click on the notice of a question about the folder `repo`: the Terminal with that repository's plans dialog
    open, a route that selects no repository and so starts no pane; Home when the Terminal does not list the folder."""
    from . import termguard
    try:
        return f"#/terminal/{termguard.repo_key(repo)}/plans" if repo and termguard.listable(repo) else "#/"
    except Exception:  # noqa: BLE001 - the repositories cannot be read now: the notice still comes
        return "#/"


def texts(plans, told):
    """-> ([(text, run, the folder of its oldest question or None: it is no question)], ids to keep as told)."""
    out, ids = [], []
    for tid, run, asks, done in plans:
        try:
            ref = names.ref(tid) or ""
        except Exception:  # noqa: BLE001 - a broken names store: the notice still comes
            ref = ""
        name = f"plan {ref}" if _PLAN.fullmatch(ref) else "a plan"
        if asks and not asks.keys() & told:
            first = min(asks, key=lambda i: int(i.rpartition(":")[2]))
            out.append((f"{name} needs you", run, asks[first] or ""))
        if done and done not in told:
            out.append((f"{name} is finished", run, None))
        ids += sorted(asks) + ([done] if done else [])
    return out, ids


def notify_round(root=None, now=None, post=None, on=True):
    """One round -> the texts posted. The ids are written before the first post: a crash never repeats one."""
    from . import termnotify
    p = path()
    st = _read(p)
    told = set(st["told"]) if st else set()
    new, ids = texts(look(root, now), told)
    hosts = approvals.hosts_new()
    merges = approvals.merges_new()
    ids += [i for i, *_ in (*hosts, *merges)]
    if st is None or set(ids) - told:
        # what is there now goes last: KEEP cuts the oldest, never an open question
        doc = {"v": 1, "told": ([i for i in (st["told"] if st else []) if i not in set(ids)] + ids)[-max(KEEP, len(ids)):]}
        _rows().move(_rows().mine(ROW), lambda cur: dict(cur, doc=doc)) if _rows() else jobs.write_json(p, doc)
    if st is None or not on:
        return []
    sent = []
    for text, run, repo in new:
        msg = f"{termnotify.clean(run['project'])}: {text}"
        (post or termnotify.post)(termnotify.osascript, msg, webparts.route_of(run["project"], "plan", run["id"]) if repo is None else question_route(repo))
        sent.append(msg)
    for name in [n for i, n in hosts if i not in told]:
        sent.append(f"{termnotify.clean(name)}: a change of the host waits for your approval")
        (post or termnotify.post)(termnotify.osascript, sent[-1], "#/")
    for name, task in [m[1:] for m in merges if m[0] not in told]:
        sent.append(f"{termnotify.clean(name)}: {task} waits for your approval")
        (post or termnotify.post)(termnotify.osascript, sent[-1], "#/")
    return sent


class Round:
    """`termnotify.start_loop`'s round object."""
    def __init__(self, clock=time.monotonic):
        self.clock, self.last, self.failing = clock, None, False

    def round(self):
        from . import termnotify
        now = self.clock()
        if self.last is not None and now - self.last < EVERY:
            return
        self.last = now
        try:
            notify_round(on=termnotify.enabled())
            self.failing = False
        except (SystemExit, Exception) as e:  # noqa: BLE001 - the loop lives; one line per failing streak
            if not self.failing:
                print(f"plan_notice: {type(e).__name__}: {e}", file=sys.stderr)
            self.failing = True
