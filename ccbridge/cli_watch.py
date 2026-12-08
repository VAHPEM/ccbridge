# -*- coding: utf-8 -*-
"""CLI: `watch` — block and print ONE compact line per event that needs the orchestrator; silent otherwise.

Made for Claude Code's Monitor tool: each printed line wakes the orchestrator once, silence costs nothing. Every
round (`--interval` seconds) runs `orchestrator.tick_items` (so queued tasks start, exactly like `tick`) and turns
each task's attention signals (`orch_board.signals`: question, candidate, proposed problem, the task's state,
usage-limit wait, started after a resource wait) into events. An event is printed once per run (keyed by
task id + signal); what already needs the orchestrator when `watch` starts is printed in the first round. A watched
task (`--task`, or a task of a watched `--plan`) that reaches done / abandoned prints one line; when every watched
task has, `watch` exits 0 (a plan itself never counts: its status stays "plan", review R2 C01). A round that raises
prints one `watch: error: ...` line and the watch goes on (R2 C02); `ERROR_MAX` failing rounds in a row end it with
exit 1. `--rounds N` stops after N rounds (tests, one-shot checks). Line format:
`<task id>: <event>: <what to do>` (at most `LINE_MAX` characters, one line). The merge queue's results are items
too (`merge_done` / `merge_failed` / `merge_conflict`); a watched task in a queue ends only after its line. So is
a live pane idle after a turn an API error cut (`termidle.stuck`, kind "pane": `--task / --plan` by repo, as REQ items).

Eureka (docs/design/EUREKA.md "Watch event lines"): the caller's role is decided once per watch
(`orch_reqtasks.caller`). The Factory also gets the REQ / goal items (`req_input`, `req_done` until acked: its line
says waiting tasks start after `req ack`, `req_budget_exhausted`, `req_nopane`, `req_untaken`: still submitted 5 min
after `req new` while the pane runs, maybe at Claude Code's folder-trust prompt, which ccbridge never answers;
`req_wiring`: the Eureka pane waits while a checkout-mode task's wiring is in its checkout (tick opens it after);
`goal_locked`) and skips the items of
`--req` tasks while Eureka handles them: the REQ is open and not `req:nopane` (`tick` does the same:
`board_items(factory=True)`). The Eureka pane gets `req_new`,
`req_reply`, `req_budget_exhausted` and only its repo's `--req` task items; its rounds start only those tasks."""
import os
import sys
import time

from . import config, jobtokens, orchestrator, tasks

LINE_MAX = 240
ERROR_MAX = 10                           # failing rounds in a row before watch gives up (exit 1)


def _cut(text, n=LINE_MAX):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 3] + "..."


def event_line(item, sig):
    """One compact line for one new signal of a board item (None: not an event for the orchestrator)."""
    tid, att = item["id"], item.get("attention") or ""
    kind, _, rest = sig.partition(":")
    if kind in ("req", "goal", "merge", "pane"):
        line = (item.get("lines") or {}).get(sig)
        return _cut(line) if line else None
    if kind == "decision":               # `orch_decisions.plan_warnings`: decision:<plan>:<step>:<warning>, once each
        line = (item.get("decisions") or {}).get(sig)
        return _cut(line) if line else None
    if kind == "q":
        what = f"open question {rest}: `ccbridge questions {tid}`"
    elif kind == "v":
        what = f"candidate {rest} to verify: `ccbridge verify {tid} {rest} --accept|--reject`"
    elif kind == "p":
        what = f"proposed problem {rest}: `ccbridge problems {tid}` then accept|reject"
    elif kind == "started":
        what = f"started: {att}"
    elif kind == "usage":
        what = "usage limit: " + att.split(";")[0]
    elif kind == "tokens":               # `jobtokens.alerts`: tokens:job:<id> / tokens:task, once each
        key = "task total" if rest == "task" else f"job {rest.partition(':')[2]} "
        what = next((jobtokens.watch_text(tid, p.strip(), LINE_MAX) for p in att.split(";")
                     if p.strip().startswith("token alert") and key in p), f"token alert: `ccbridge task show {tid}`")
    elif kind in ("audit", "auto"):      # token audit (`tokaudit_tick`) / the automatic round (`orch_auto`)
        return _cut(att if kind == "audit" else f"{tid}: {att}")
    elif kind == "state":
        st = rest.split(":", 1)[0]
        if st in ("queued", "waiting_req"):
            return None                  # waiting for a slot / a REQ: tick / watch starts it, nothing for the orchestrator
        if item.get("waits_for_finish"):
            what = f"done: all problems settled; check the work, then `ccbridge task finish {tid}`"
        elif "stalled (" in att:
            what = "stall: " + att[att.index("stalled ("):].split(")")[0] + f"): `ccbridge task show {tid}`"
        elif "job ended (" in att:
            what = "job ended / needs orchestrator: " + att[att.index("job ended ("):].split(")")[0] + ")" \
                + f": `ccbridge task show {tid}`"
        else:
            what = f"{st}: {_state_part(att) or 'needs the orchestrator'}"
    else:
        what = f"{sig}: {att}"
    return _cut(f"{tid}: {what}")


def _state_part(att):
    """An attention text without its question / candidate / proposed-problem parts (those are events of their own)."""
    own = ("open question(s)", "candidate(s) to verify", "proposed problem(s)", "token alert", "decision warning(s)")
    return "; ".join(p.strip() for p in att.split(";") if p.strip() and not any(o in p for o in own))


def watched(item_id, task_ids, plan_ids, plan_of):
    if not task_ids and not plan_ids:
        return True
    return item_id in task_ids or item_id in plan_ids or plan_of(item_id) in plan_ids


def _eureka_filter(all_t, task_ids, plan_ids, plan_of):
    """Which REQ / goal items a `watch --task / --plan` prints: those of the watched tasks' (and plans' tasks') repos,
    and REQs that one of them opened (`from_task`), blocks, waits for (`--after`) or works on (`--req`)."""
    if not task_ids and not plan_ids:
        return lambda item: True
    mine = {tid for tid in all_t if watched(tid, task_ids, plan_ids, plan_of)} | set(task_ids)
    repos, reqs = set(), set()
    for tid in mine & set(all_t):
        d = all_t[tid].data
        for key in ("repo", "workdir"):
            if d.get(key):
                repos.add(os.path.realpath(d[key]))
        reqs.update(r for r in (d.get("after_req"), d.get("req")) if r)

    def concerns(item):
        return (item["id"] in reqs or item.get("from_task") in mine or bool(mine & set(item.get("blocks") or ()))
                or (bool(item.get("repo")) and os.path.realpath(item["repo"]) in repos))
    return concerns


def watch(cfg, task_ids=(), plan_ids=(), *, interval=10.0, rounds=None, window=True, out=None, sleep=time.sleep):
    """The watch loop. -> exit code (0: every watched task finished or the rounds ran out)."""
    out = out or (lambda line: (print(line), sys.stdout.flush()))
    task_ids, plan_ids = set(task_ids), set(plan_ids)
    state = {"seen": set(), "finished": set(), "errors": 0, "role": orchestrator.eureka_caller()}
    n = 0
    while True:
        n += 1
        try:
            done = _round(cfg, task_ids, plan_ids, state, window, out)
            state["errors"] = 0
        except Exception as e:  # noqa: BLE001 - a transient read error must not silence the Monitor
            state["errors"] += 1
            out(_cut(f"watch: error: {type(e).__name__}: {e}"))
            if state["errors"] >= ERROR_MAX:
                out(f"watch: {ERROR_MAX} failing rounds in a row, giving up")
                return 1
            done = False
        if done:
            return 0
        if rounds is not None and n >= rounds:
            return 0
        sleep(interval)


def _round(cfg, task_ids, plan_ids, state, window, out):
    """One watch round. -> True when every watched task is finished."""
    seen, finished = state["seen"], state["finished"]
    role, repo = state.get("role") or ("factory", None)
    merging = orchestrator.merge_pending()      # before the items: a queued task's end waits for its merge_* line
    if role == "eureka":
        only = orchestrator.req_task_filter(repo)
        _, items = orchestrator.tick_items(cfg, window=window, only=only)
    else:
        _, items = orchestrator.tick_items(cfg, window=window)
    all_t = {t.id: t for t in tasks.all_tasks()}
    if role == "eureka":
        items = [i for i in items if i["id"] in all_t and only(all_t[i["id"]])]
        items += orchestrator.eureka_items(cfg, "eureka", repo)
    else:       # `tick_items` left out the --req tasks' items that are Eureka's
        items += orchestrator.eureka_items(cfg, "factory")

    def plan_of(tid):
        t = all_t.get(tid)
        return t.data.get("plan") if t else None
    concerns = _eureka_filter(all_t, task_ids, plan_ids, plan_of)
    for item in items:
        if not (concerns(item) if item.get("kind") in ("req", "goal", "pane")
                or item["id"].startswith("audit-followup:") else
                watched(item["id"], task_ids, plan_ids, plan_of)):
            continue
        for sig in item.get("signals") or ():
            if (item["id"], sig) not in seen:
                seen.add((item["id"], sig))
                line = event_line(item, sig)
                if line:
                    out(line)
    if task_ids or plan_ids:
        mine = [t for t in all_t.values() if watched(t.id, task_ids, plan_ids, plan_of)
                and t.data.get("mode") != "plan"]
        for t in mine:
            st = t.status()
            if st in tasks.FINAL and t.id not in finished and t.id not in merging:
                finished.add(t.id)
                out(_cut(f"{t.id}: task {st}"))
        if mine and all(t.id in finished for t in mine) and all(i in all_t for i in task_ids):
            out("watch: every watched task is finished")
            return True
    return False


def cmd_watch(args):
    orchestrator.refuse_inside_worker()     # it starts queued tasks: the orchestrator's call
    for ref in list(args.task or []) + list(args.plan or []):
        if ref.startswith("-") or not ref.strip():
            from .cli_base import UsageError
            raise UsageError(f"bad id {ref!r}")
    task_ids = {tasks.resolve(r).id for r in args.task or []}
    plan_ids = {tasks.resolve(r).id for r in args.plan or []}
    try:
        return watch(config.load(), task_ids, plan_ids, interval=max(0.5, float(args.interval)),
                     rounds=args.rounds, window=not args.no_window)
    except KeyboardInterrupt:
        return 0
