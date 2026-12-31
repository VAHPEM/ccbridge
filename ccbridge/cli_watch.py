# -*- coding: utf-8 -*-
"""CLI: `watch` — block and print ONE compact line per event that needs the orchestrator; silent otherwise.

Each printed line wakes the orchestrator once, silence costs nothing. A pane runs `watch --once` with the Bash tool's
`run_in_background` (no 30-minute cap, unlike Monitor; app chats may keep Monitor): it exits 0 after the first round
that printed and the pane starts it again; its cursor (`watch_cursor`: per pane, per conversation, on disk) keeps a
line from printing twice, so a re-arm prints only new events. What needs nobody now (`watch_sort`) does not end it: it is kept
on disk and comes in one digest (`watch_digest`) with the next line that does, or after 30 minutes. Without `--task` / `--plan` / `--req` a factory pane's
watch prints only what that pane can act on (`watch_own`; `--all`: every item); other callers see every item. Every
round (`--interval` seconds) runs `orchestrator.tick_items` (so queued tasks start, exactly like `tick`) and turns
each task's attention signals (`orch_board.signals`: question, candidate, proposed problem, the task's state,
usage-limit wait, started after a resource wait) into events. An event is printed once per cursor (keyed by
item id + signal; no pane: per run); what already needs the orchestrator when `watch` starts is printed in the first round. A watched
task (`--task`, or a task of a watched `--plan`) that reaches done / abandoned prints one line; when every watched
task has, and no question for Ve of them waits (`askq_wait.keeps`), `watch` exits 0 (a plan itself never counts: its status stays "plan", review R2 C01).

`--req REQ-<n>` (repeatable): the only REQs whose lines are printed (an unknown id: exit 2 before the first round).
Alone it prints no task, merge, goal, wiring or audit item, only those REQs' lines and the stuck Eureka pane (7) of a
watched open REQ's repo (a REQ left `working` there has no line of its own), and exits 0 once every watched REQ is
acked or canceled. With `--task` / `--plan` their other items print as without it, and it exits when both are over.

A watch ends with its starter (`watch_round.Starter`): its parent died, so nobody reads it: one line, exit 0.
A round that raises prints one `watch: error: ...` line and the watch goes on (R2 C02); `ERROR_MAX` failing rounds in
a row end it with exit 1. A store that is down (config `store` "on") is said once, ends nothing, `--once` neither. `--rounds N` stops after N rounds (tests, one-shot checks). Line format:
`<task id>: <event>: <what to do>` (at most `LINE_MAX` characters, one line; `COMMAND_MAX` with a review's command). The merge queue's results are items
too (`merge_done` / `merge_failed` / `merge_conflict`); a watched task in a queue ends only after its line. So is
a live pane idle after a turn an API error cut (`termidle.stuck`, kind "pane": `--task / --plan` by repo, as REQ items).

Eureka (docs/design/EUREKA.md "Watch event lines"): the caller's role is decided once per watch
(`orch_reqtasks.caller`). The Factory also gets the REQ / goal items (`req_input`, `req_done` until acked: its line
says waiting tasks start after `req ack`, `req_budget_exhausted`, `req_nopane`, `req_untaken`: still submitted 5 min
after `req new` while the pane runs, maybe at Claude Code's folder-trust prompt, which ccbridge never answers; quiet
only while a REQ of that repo is `working` / `input_required` and the pane has run a turn since its host started;
`req_wiring`: the Eureka pane waits while a checkout-mode task's wiring is in its checkout (tick opens it after);
`goal_locked`) and skips the items of
`--req` tasks while Eureka handles them: the REQ is open and not `req:nopane` (`tick` does the same:
`board_items(factory=True)`). The Eureka pane gets `req_new`,
`req_reply`, `req_budget_exhausted` and only its repo's `--req` task items; its rounds start only those tasks."""
import sys
import time

from . import askq_mark, askq_wait, cli_rules, config, eureka_role, eureka_sleep, eureka_store as store, jobtokens, orchestrator, pause, \
    repoid, repoid_now, stopall, tasks, termnext, termsess, watch_cursor as wc, watch_digest, watch_own, watch_round, watch_sort
from .store import Down

LINE_MAX = 240
COMMAND_MAX = 600                        # a line that ends with a `ccbridge review new` command: cut, it could not be run
ERROR_MAX = 10                           # failing rounds in a row before watch gives up (exit 1)


def _cut(text, n=LINE_MAX):
    text = " ".join(str(text).split())
    n = COMMAND_MAX if "-> ccbridge review new " in text else n
    return text if len(text) <= n else text[:n - 3] + "..."


def event_line(item, sig):
    """One compact line for one new signal of a board item (None: not an event for the orchestrator)."""
    tid, att = item["id"], item.get("attention") or ""
    kind, _, rest = sig.partition(":")
    if kind in ("req", "goal", "merge", "pane", "review", "plan", "recover"):   # review_need; orphan plan; restart
        line = (item.get("lines") or {}).get(sig)
        return _cut(line) if line else None
    if kind == "decision":               # `orch_decisions.plan_warnings`: decision:<plan>:<step>:<warning>, once each
        line = (item.get("decisions") or {}).get(sig)
        return _cut(line) if line else None
    if kind == "q":
        mark = watch_sort.MARKS.get((item.get("asked") or {}).get(rest), "")
        what = f"open question {rest}{mark}: `ccbridge questions {tid}`"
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
        return _cut(att if kind == "audit" else f"{orchestrator.orch_named(tid)}: {att}")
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
        if more := item.get("ideas"):       # with the job's end, no line of their own (`jobsays.told`)
            return _cut(f"{orchestrator.orch_named(tid)}: {what}", LINE_MAX - len(more)) + more
    else:
        what = f"{sig}: {att}"
    return _cut(f"{orchestrator.orch_named(tid)}: {what}")


def _state_part(att):
    """An attention text without its question / candidate / proposed-problem parts (those are events of their own)."""
    own = ("open question(s)", "candidate(s) to verify", "proposed problem(s)", "token alert", "decision warning(s)",
           "review needed (", "fix round needs review (")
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
                repos.add(repoid_now.of(dict(d, repo=d[key])))
        reqs.update(r for r in (d.get("after_req"), d.get("req")) if r)

    def concerns(item):
        return (item["id"] in reqs or item.get("from_task") in mine or bool(mine & set(item.get("blocks") or ()))
                or (bool(item.get("repo")) and repoid.main(item["repo"]) in repos))
    return concerns


def _watched_reqs(req_ids):
    """The `--req` REQs now -> (every one is acked or canceled, the real paths of the open ones' repos)."""
    reqs = [store.read_req(rid) for rid in sorted(req_ids)]
    return (all(r.get("ack") or r.get("state") == "canceled" for r in reqs),
            {repoid_now.of(r) for r in reqs if r.get("state") in store.OPEN})


def _eureka_pane_in(item, repos):
    """Is `item` the stuck Eureka pane of one of `repos`?"""
    return (item.get("kind") == "pane" and item["id"].rsplit(":", 1)[-1] == str(termsess.EUREKA_PANE)
            and repoid.main(item.get("repo") or "") in repos)


def watch(cfg, task_ids=(), plan_ids=(), *, req_ids=(), interval=10.0, rounds=None, window=True, out=None,
          sleep=time.sleep, once=False, cursor=None, starter=None, every=False):
    """The watch loop. -> exit code (0: everything watched is over, the rounds ran out, or `once` and a round printed).
    `cursor`: what was printed (`watch_cursor`; None: this process only). `starter` (`watch_round.Starter`): the watch
    ends, exit 0, before the next round once it is gone; None: not looked at. `every` (`--all`): no `watch_own`."""
    say = out or (lambda line: (print(line), sys.stdout.flush()))
    printed = []

    def out(line):
        printed.append(1)
        say(line)
    task_ids, plan_ids = set(task_ids), set(plan_ids)
    with watch_round.one():
        state = {"cursor": cursor if cursor is not None else wc.Memory(), "finished": set(), "errors": 0,
                 "role": orchestrator.eureka_caller(), "reqs": set(req_ids), "me": orchestrator.orch_identity(),
                 "msg_mark": None, "said": set(), "every": every}
        held = state["held"] = watch_digest.of(state["cursor"], state["me"])
    n = 0
    while True:
        n += 1
        if starter is not None and starter.ends(say):       # before this round claims or starts anything
            return 0
        del printed[:]
        with watch_round.one():         # one `ps` and one read of each file for the whole round
            done = _guarded(cfg, task_ids, plan_ids, state, window, out, say)
            if held:                    # what needed nobody comes with a line that does, or once it has waited long enough
                acts = len(printed)
                held.count(acts, held.show(out) if acts or held.due() else 0)
        if state["errors"] >= ERROR_MAX:
            out(f"watch: {ERROR_MAX} failing rounds in a row, giving up")
            return 1
        if done or (once and printed):
            return 0
        if rounds is not None and n >= rounds:
            return 0
        sleep(interval)


def _guarded(cfg, task_ids, plan_ids, state, window, out, say):
    """`_messages`, then `_round`, an error of either printed as one line. -> `_round`'s result (False: it raised). A store that is down is
    said once (`say`: not an event, so `once` goes on) until a round came through again; what is printed or known stays."""
    try:
        done = _looked(cfg, task_ids, plan_ids, state, window, out)
        state["down"] = False
        return done
    except Down as e:
        if not state.get("down"):
            state["down"] = True
            say(_cut(f"watch: {e}"))
        return False


def _looked(cfg, task_ids, plan_ids, state, window, out):
    answers = askq_wait.entries(state.get("me"))        # Ve's answers not taken: once per cursor and conversation
    if answers:
        state["cursor"].tell(answers, out)
    try:
        _messages(state, out)
    except Down:
        raise
    except Exception as e:  # noqa: BLE001 - the message store must not stop the task events; once per error
        line = _cut(f"watch: error: {type(e).__name__}: {e}")
        if state.get("msg_error") != line:
            state["msg_error"] = line
            out(line)
    try:
        done = _round(cfg, task_ids, plan_ids, state, window, out)
        state["errors"] = 0
    except Down:
        raise
    except Exception as e:  # noqa: BLE001 - a transient read error must not silence the Monitor
        state["errors"] += 1
        out(_cut(f"watch: error: {type(e).__name__}: {e}"))
        done = False
    return done


def _messages(state, out):
    """One line per message to the watching orchestrator (`orch_comm`): the unread ones in the first round, then each
    new one, never twice in this process. Reads from a byte offset; marks nothing read (`orch inbox` does). Then a
    `reply needed:` line per collision thread waiting for its answer: once per thread, again after each reminder.
    "Never twice" goes by the cursor (`m` / `r` keys, class "msg")."""
    me = state.get("me")
    if not me or me == "unknown":
        return
    if state.get("msg_reader") is None:
        state["msg_reader"] = orchestrator.orch_reader(me)
    msgs, mark = orchestrator.orch_follow(me, state["msg_mark"], state["msg_reader"])
    entries = [(f"m\t{m['id']}", "msg", _cut(orchestrator.orch_msg_line(m))) for m in msgs]
    entries += [(f"r\t{p['root']}\t{p['reminders']}", "msg", _cut(orchestrator.orch_reply_line(p)))   # again per
                for p in orchestrator.orch_pending(me)]                                             # reminder
    if entries:
        state["cursor"].tell(entries, out)
    state["msg_mark"] = mark            # only now: a store that went away on the way costs no message


def _round(cfg, task_ids, plan_ids, state, window, out):
    """One watch round. -> True when everything watched (tasks, `--req` REQs) is over."""
    finished, req_ids, entries, steps = set(state["finished"]), state["reqs"], [], []
    reqs_over, req_repos = _watched_reqs(req_ids)       # before the items: a REQ's end comes after its line
    askq_mark.settle()                  # before the automatic steps: they stand still while a task's question waits
    who = state.get("role") or ("factory", None)
    if who[0] == eureka_role.UNSURE:        # a failed `ps` at the start must not silence the watch for its life
        who = state["role"] = orchestrator.eureka_caller()
    (role, repo), owner = who, getattr(who, "owner", None)       # `eureka_role.Owned`: the caller Eureka's owner
    landing = watch_sort.landing()              # a batch's results come together: one wake
    merging = orchestrator.merge_pending() | landing        # before the items: a queued task's end waits for its merge_* line
    if role != "factory":       # a Eureka: its owner's REQs and --req tasks only; "eureka?" (owner unknown): none
        repo = repo if role == "eureka" else None
        only = orchestrator.req_task_filter(repo, owner)
        _, items = orchestrator.tick_items(cfg, window=window, only=only)
    else:
        _, items = orchestrator.tick_items(cfg, window=window)
    all_t = {t.id: t for t in tasks.all_tasks()}
    if role != "factory":
        items = [i for i in items if i["id"] in all_t and only(all_t[i["id"]])]
        away = {r["id"] for r in store.all_reqs() if eureka_sleep.waits(r)}      # asleep: for its fresh pane
        items = [i for i in items if all_t[i["id"]].data.get("req") not in away]
        mine = {r["id"] for r in store.all_reqs() if (r.get("owner") or None) == owner} - away if repo else set()
        items += [i for i in orchestrator.eureka_items(cfg, "eureka", repo) if i["id"] in mine] if repo else []
    else:       # `tick_items` left out the --req tasks' items that are Eureka's
        items += orchestrator.eureka_items(cfg, "factory")
    held, quiet = state.get("held"), []
    look = watch_sort.Look(cfg, all_t, merging, lambda item, sig: held.first(watch_sort.quiet_key(wc.item_key(item, sig))))

    def key_of(item, sig):
        return watch_sort.key_of(look, item, sig) if held else wc.item_key(item, sig)
    present = {key_of(i, s) for i in items for s in i.get("signals") or ()}     # on the board now
    halt = stopall.line() or pause.line(cfg)    # Stop all / a pause: one line, once for each (nothing was started)
    if halt:
        present.add(wc.sig_key("stopall", halt))
        entries.append((wc.sig_key("stopall", halt), "sig", _cut(halt)))

    def plan_of(tid):
        t = all_t.get(tid)
        return t.data.get("plan") if t else None

    def told(item, sig):                        # built only when new: its step's rules follow the lines (`cli_rules`)
        line = event_line(item, sig)
        steps.extend(cli_rules.steps_of(item, sig) if line else ())
        return line
    free = termnext.event(cfg, state["me"]) if role == "factory" and not halt else None
    if free:                                    # this pane ended its last plan, and there is another one to take
        present.add(wc.sig_key(free[0], "nextplan"))
        entries.append((wc.sig_key(free[0], "nextplan"), "sig", _cut(free[1])))

    def add(sig, item, key, cls, line, plain=None):     # `watch_sort.TABLE` says whether the line wakes this pane
        told_act = key in state["cursor"].keys
        if held and not told_act and watch_sort.sort(look, item, sig) == watch_sort.INFORM:
            quiet.append((key, cls, plain or line))      # no rules card for what needs nobody
        else:
            entries.append((key, cls, line))
    present |= {watch_sort.quiet_key(k) for k in present}
    concerns = _eureka_filter(all_t, task_ids, plan_ids, plan_of)
    bare = role == "factory" and not (task_ids or plan_ids or req_ids or state["every"])
    own = watch_own.filter_for(state["me"], cfg, all_t) if bare else None

    def shown(item):
        if req_ids:
            if item["id"].startswith("REQ-"):
                return item["id"] in req_ids
            if _eureka_pane_in(item, req_repos):
                return True
            if not (task_ids or plan_ids):
                return False
        if item.get("kind") == "orphan":                # `plan:orphan:<plan>` (already the caller's repos)
            return not (task_ids or plan_ids) or item["plan"] in plan_ids
        if item.get("kind") == "recover":               # `recover:<what>:<task>`: its task's watchers, else all
            tid = item["task"].split(":")[0]
            return not (task_ids or plan_ids) or (tid in all_t and watched(tid, task_ids, plan_ids, plan_of))
        if item.get("kind") in ("req", "goal", "pane") or item["id"].startswith("audit-followup:"):
            return concerns(item)
        return watched(item["id"], task_ids, plan_ids, plan_of)
    for item in items:
        if not (shown(item) and (own is None or own(item))):
            continue
        for sig in item.get("signals") or ():
            if sig.startswith("merge:done:") and item["id"] in landing:
                continue                        # not told yet: it comes with its batch's last result
            add(sig, item, key_of(item, sig), wc.cls_of_sig(sig), lambda item=item, sig=sig: told(item, sig),
                lambda item=item, sig=sig: event_line(item, sig))
    over = []                                          # what is watched and has ended
    if task_ids or plan_ids:
        mine = [t for t in all_t.values() if watched(t.id, task_ids, plan_ids, plan_of)
                and t.data.get("mode") != "plan"]
        for t in mine:
            st = t.status()
            if st in tasks.FINAL and t.id not in finished and t.id not in merging:
                finished.add(t.id)          # its line: once per caller (a cursor's "hist" key)
                add(f"end:{st}", {"id": t.id}, f"d\t{t.id}\t{st}", "hist", _cut(f"{orchestrator.orch_named(t.id)}: task {st}"))
        tasks_over = mine and all(t.id in finished for t in mine) and all(i in all_t for i in task_ids)
        over.append("every watched task is finished" if tasks_over else None)
    if req_ids:
        over.append("every watched REQ is acked or canceled" if reqs_over else None)
    over = over if None not in over and not askq_wait.keeps(state["me"], task_ids, plan_ids, plan_of) else []
    # who asks is not known: neither is what is gone from its board, so the cursor drops nothing
    if quiet:
        entries += held.keep(quiet)
    state["cursor"].tell(entries, out, None if role == eureka_role.UNSURE else present)
    state["finished"] = finished        # only now: a round that broke off before says their lines again
    rules = cli_rules.deliver(steps, state.setdefault("said", set())) if steps else ""
    if rules:
        out(rules)
    if over:
        out("watch: " + " and ".join(over))
    return bool(over)


def cmd_watch(args):
    orchestrator.refuse_inside_worker()     # it starts queued tasks: the orchestrator's call
    reqs = getattr(args, "req", None) or []
    for ref in list(args.task or []) + list(args.plan or []) + reqs:
        if ref.startswith("-") or not ref.strip():
            from .cli_base import UsageError
            raise UsageError(f"bad id {ref!r}")
    task_ids = {tasks.resolve(r).id for r in args.task or []}
    plan_ids = {tasks.resolve(r).id for r in args.plan or []}
    req_ids = {orchestrator.resolve_req(r) for r in reqs}      # unknown: LookupError, exit 2
    with watch_round.one():
        cursor = wc.for_caller()
    try:
        return watch(config.load(), task_ids, plan_ids, req_ids=req_ids, interval=max(0.5, float(args.interval)),
                     rounds=args.rounds, window=not args.no_window, once=bool(getattr(args, "once", False)),
                     cursor=cursor, starter=watch_round.Starter(), every=bool(getattr(args, "all", False)))
    except KeyboardInterrupt:
        return 0
