# -*- coding: utf-8 -*-
"""The result card of the People page: per person, repository and goal, from ccbridge's own records only (docs/design/APP-ONLY.md, "The People page").

A **change** is a finished task (no plan, no review) whose work reached its base branch in the last `DAYS` days: `merged`, or a commit made without a
worktree. Its person is `usage_people`'s, its goal its plan's (`goal`), else its request's (`req` -> `goal`), else none.

- **List price per change**: every session of its run and of its reviews' runs, at its list price. A change without a price is left out, and counted.
- **Sent back**: a review's finding became a step of it (task.json `reviews`), or its decisions book has a `reject` or `reopen` of the orchestrator.
- **Stepped in**: questions to the administrator that name it (the queue's or the book's `ask-ve`, the greater number: they are two records of the
  same), approvals clicked for it, and `needs-ve` lines about it. Not a question that another person answers (`askq.person_of`; the book's are the
  change's person's), nor one that was withdrawn.
- **Start to merge**: from the start of its first job to its end; the median.

Fewer than `LEAST` changes: only their number. Rows go by repository and goal in the alphabet, one person's alone: nobody is set beside another."""
import re
import statistics

from . import askq, boardrows, config, orch_ident, tasks, usage_split, webparts, webusage

DAYS = 90
LEAST = 5
HEAD = re.compile(r"^## \S+ · ", re.M)
BOOK = re.compile(r"(reject|reopen|ask-ve) (?!problem )")
ASKED = re.compile(r"^(Ve decides|cleared): (.*)$", re.M)            # as `askq_mark` writes them
QUEUED = re.compile(r"^Why: .*\((Q\w+)\)\s*$", re.M)
NOT_TAKEN = ("skipped", "not reproduced", "undecided")
_done = {}                      # (home, task) -> (task.json as read, its reviews', what its book changes with, the change): made again when one is another


def _book(got):
    """(whether a task's decisions book (`boardrows.log`'s answer) has a `reject` or `reopen`, [the queue's id or ""] of its questions that no
    later entry withdrew)."""
    back, asks = False, []                              # asks: [(text, the queue's id)]
    for part in HEAD.split((got[1]() if got else "") or "")[1:]:
        word = BOOK.match(part)
        if not word:
            continue
        if word[1] != "ask-ve":
            back = True
            continue
        said, q = ASKED.search(part), QUEUED.search(part)
        if said and said[1] == "cleared":
            _withdrawn(asks, said[2].strip())
        else:
            asks.append((said[2].strip() if said else "", q[1] if q else ""))
    return back, [q for _, q in asks]


def _withdrawn(asks, text):
    """Take off `asks` the questions that `text` names, joined by `; ` (one may hold that itself). One the book does not know was asked elsewhere."""
    while text:
        hit = max((a for a in asks if a[0] and (text == a[0] or text.startswith(a[0] + "; "))), key=lambda a: len(a[0]), default=None)
        if hit:
            asks.remove(hit)
            text = text[len(hit[0]) + 2:]
        else:
            text = text.partition("; ")[2]


def _landed(r, lo, now):
    """When this record's change reached its base branch, None: it is no change of the window."""
    d, run = r["d"], r["run"]
    if run is None or run["kind"] == "plan" or d.get("review_of") or d.get("status") != "done":
        return None
    if not (d.get("merged") or d.get("commit") and not d.get("worktree")):
        return None
    at = webparts.parse_ts(d.get("finished"))
    return at if at is not None and lo < at <= now else None


def _price(root, runs):
    """The list price of all sessions of `runs` (ids); None when there is none or one of them has no price."""
    series = [s for i in runs if (part := webusage._sums.get((root, i))) for s in part.series]
    usd, out = usage_split.total(series)
    return None if out or not series else usd


def _sent_back(d):
    for r in (d.get("reviews") or {}).values() if isinstance(d.get("reviews"), dict) else ():
        found = r.get("findings") if isinstance(r, dict) else None
        if any(isinstance(v, str) and v and not v.startswith(NOT_TAKEN) for v in (found.values() if isinstance(found, dict) else ())):
            return True
    return False


def _changes(recs, root, whose, lo, now):
    """[{"tid", "person", "repo", "goal", "usd", "back", "asked", "took"}]; `asked`: `_book`'s questions"""
    home, reviews, by = str(config.home()), {}, {r["id"]: r for r in recs}
    for r in recs:
        if isinstance(r["d"].get("review_of"), str) and r["run"]:
            reviews.setdefault(r["d"]["review_of"], []).append(r)
    goals = {rid: d.get("goal") for rid, d in boardrows.eureka("reqs")}
    out, kept, todo, book_of = [], {}, [], boardrows.log_reader()
    for r in recs:
        at = _landed(r, lo, now)
        if at is not None:
            todo.append((r, at))
    first = {r["id"]: next((j for j in webparts._list(r["d"].get("jobs")) if isinstance(j, str)), None) for r, _ in todo}
    meta = boardrows.meta_reader([j for j in first.values() if j], str(config.jobs_dir()))
    for r, at in todo:
        d, tid, mine = r["d"], r["id"], reviews.get(r["id"], [])
        log = book_of(tid)
        key = (d, [x["d"] for x in mine], log and log[0])
        had = _done.get((home, tid))
        if had is None or had[0] is not d or had[2] != key[2] or len(had[1]) != len(key[1]) or any(a is not b for a, b in zip(had[1], key[1])):
            back, asks = _book(log)
            m = meta(first[tid]) if first[tid] else None
            began = webparts.ts_of((m or {}).get("started_ts")) or webparts.ts_of((m or {}).get("created_ts"))
            had = (*key, {"back": back or _sent_back(d), "asked": asks, "took": at - began if began and began <= at else None})
        kept[home, tid] = had
        plan = by.get(d.get("plan")) if isinstance(d.get("plan"), str) else None
        goal = (plan and plan["d"].get("goal")) or goals.get(d.get("req"))
        out.append(dict(had[3], tid=tid, person=whose(tid), repo=r["run"]["project"], goal=goal if isinstance(goal, str) else "",
                        usd=_price(root, [r["run"]["id"], *(x["run"]["id"] for x in mine)])))
    for k in [k for k in _done if k[0] == home and k not in kept]:
        _done.pop(k, None)
    _done.update(kept)
    return out


def _steps_in(changes, lo):
    """{task: how often the administrator had to step in}, and the kinds of record that could not be read."""
    n, queue, gone, missing, whose, mine = {}, {}, set(), [], {}, {c["tid"] for c in changes}
    try:
        for e in askq.every():
            if e.get("state") == askq.WITHDRAWN:
                gone.add(e.get("id"))
            elif isinstance(e.get("task"), str) and e["task"] in mine:
                key = e.get("plan"), e.get("asked_by")
                if key not in whose:                    # many questions of one plan: its files are looked at once
                    whose[key] = askq.person_of(e)
                if whose[key] == orch_ident.FIRST:
                    queue[e["task"]] = queue.get(e["task"], 0) + 1
    except Exception:  # noqa: BLE001 - one entry nobody can read: the book still has the task's own
        missing.append("the queue of questions")
    lines, clicks = {}, {}
    if tasks.on():
        from . import store, store_approvals
        for e in boardrows.said(lo):
            if e["about"]:
                lines[e["about"]] = lines.get(e["about"], 0) + 1
        try:
            for r in store_approvals.recent(10000):
                clicks[r["what"]] = clicks.get(r["what"], 0) + 1
        except store.StoreError:                        # a store from before the approvals: there were no clicks to count
            pass
    else:
        lines = _file_lines(lo)
    for c in changes:
        t = c["tid"]
        book = sum(q not in gone for q in c["asked"]) if c["person"] == orch_ident.FIRST else 0
        n[t] = max(queue.get(t, 0), book) + clicks.get(t, 0) + clicks.get(f"merge:{t}", 0) + lines.get(t, 0)
    return n, missing


def _file_lines(lo):
    from . import mapfacts, mapread
    base, n = config.home() / "logs", {}
    for repo in mapread.entries(base):
        for f in mapread.entries(base / repo):
            if f.endswith(".jsonl"):
                for at, by, about in mapread.kept(base / repo / f, mapfacts._needs, ()):
                    tid = about or by.split("/")[0]
                    if at is not None and at >= lo:
                        n[tid] = n.get(tid, 0) + 1
    return n


def figures(recs, root, whose, now, me):
    """{task: [list price or None, how often the administrator stepped in]} of `me`'s changes: what only their home knows (`people_sums`)."""
    lo = now - DAYS * 86400.0
    mine = [c for c in _changes(recs, root, whose, lo, now) if c["person"] == me]
    asked, _ = _steps_in(mine, lo)
    return {c["tid"]: [None if c["usd"] is None else round(c["usd"], 6), asked[c["tid"]]] for c in mine}


def cards(recs, root, whose, now, told=None):
    """{person: [row]}. A row: {"repo", "goal", "title", "changes"} and, of `LEAST` changes or more, `usd` (per change) over `priced` of them,
    `back`, `asked` (in all), `seconds` (the median) over `timed` of them."""
    lo = now - DAYS * 86400.0
    changes = _changes(recs, root, whose, lo, now)
    asked, missing = _steps_in(changes, lo)
    for c in changes if told else ():                       # {person: `figures`}: each person's word counts for their own changes alone
        if c["tid"] in told.get(c["person"], ()):
            c["usd"], asked[c["tid"]] = told[c["person"]][c["tid"]]
    titles = {gid: d.get("title") for gid, d in boardrows.eureka("goals")}
    groups = {}
    for c in changes:
        groups.setdefault((c["person"], c["repo"], c["goal"]), []).append(c)
    out = {}
    for (pid, repo, goal), cs in sorted(groups.items()):
        title = titles.get(goal)
        row = {"repo": repo, "goal": goal, "title": title[:200] if isinstance(title, str) else "", "changes": len(cs)}
        if len(cs) >= LEAST:
            usd, took = [c["usd"] for c in cs if c["usd"] is not None], [c["took"] for c in cs if c["took"] is not None]
            row.update(usd=round(sum(usd) / len(usd), 4) if usd else None, priced=len(usd), back=sum(c["back"] for c in cs),
                       asked=sum(asked[c["tid"]] for c in cs), seconds=round(statistics.median(took)) if took else None, timed=len(took), missing=missing)
        out.setdefault(pid, []).append(row)
    return out
