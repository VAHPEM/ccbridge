# -*- coding: utf-8 -*-
"""CLI: `rules show | step | list | check` (`rulepack`), and the cards: the rules of a step, printed by that step's own
command after its normal output (`after`, from `cli.main`; `deliver`, from a `watch` round). After a compaction a card
already printed comes as its pointer line; `rules step` prints it once more, then needs `--full`.

A card is printed once per conversation, later only the line `rules: ccbridge rules step <step>`. A conversation is the
pane's Claude session (`watch_cursor.session`: by ancestry, never env; a compaction starts it anew: the hook of
`termlaunch.hooks` touches `compacted` in the pane dir) or, for a chat of the Claude app, its name (`--as app:NAME`): a card
again after APP_S. Anybody else, a worker first of all, gets nothing. What was printed: `~/.ccbridge/rulecards.json`
{"v": 1, "conv": {key: {"at", "steps": {step: when}}}}, changed under the flock `rulecards.lock`, a conversation dropped
after KEEP_S. Store on: a row of `cursors` for each conversation (`<person>/rules/<key>`), recorded before the card is printed too.
Nothing here ever fails the command that ran."""
import re
import sys
import time

from . import config, contract, jobs, model_table, rulepack, watch_round
from .orch_base import OperationFailed

APP_S = 6 * 3600.0              # an app chat has no session id: its name counts as one conversation this long
KEEP_S = 14 * 86400.0
STEPS_OF = {"goal lock": ("plan",), "plan new": ("spec", "hand-over"), "task new": ("supervise",), "review new": ("supervise",),
            "merge enqueue": ("merge",), "req new": ("req",), "goal new": ("brainstorm",), "repo new": ("rename",),
            "pause on": ("pause",)}
_SUB = ("task_cmd", "goal_cmd", "req_cmd", "plan_cmd", "review_cmd", "merge_cmd", "op", "what")


# --- which steps ------------------------------------------------------------------------------------------------
def steps_of(item, sig):
    """The steps a watch / tick line about this signal of a board item belongs to."""
    kind, _, rest = str(sig).partition(":")
    if kind == "v":
        return ["verify"]
    if kind == "review" and rest.startswith("none:"):        # "no further review needed" (`review_need.late_round`)
        return []
    if kind in ("review", "recover"):
        return [kind]
    if kind == "merge":
        return ["push" if rest.startswith("done:") else "merge-trouble"]
    if sig.startswith("req:done:"):
        return ["req-done"]
    if sig.startswith("plan:orphan:"):
        return ["recover"]
    if kind == "state" and item.get("waits_for_finish") and rest.split(":", 1)[0] not in ("queued", "waiting_req"):
        return ["review" if _task(item["id"]).get("review_of") else "verify"]
    if kind == "state" and "job ended (lost)" in (item.get("attention") or ""):     # `orch_board.attention`
        return ["recover"]
    return []


def _task(tid):
    from . import tasks
    try:
        return tasks.resolve(tid).data
    except LookupError:
        return {}


def _steps(args, code):
    """The steps of the command that just ended with `code`."""
    from . import orch_quiet
    sub = next((v for v in (getattr(args, d, None) for d in _SUB) if isinstance(v, str)), "")
    what = f"{args.command} {sub}".strip()
    if getattr(args, "json", False) or getattr(args, "dry_run", False) or code not in ((0, 3) if what == "tick" else (0,)):
        return []
    if what == "tick":
        items = getattr(args, "rule_items", None) or []
        items = items if args.rows else orch_quiet.acted_on(items, config.load())
        return [s for i in items for sig in i.get("signals") or () for s in steps_of(i, sig)]
    if what == "task finish":
        d = _task(args.task)
        if d.get("mode") == "plan":
            return ["report"]
        return ["merge"] + (["push"] if d.get("merged") or d.get("commit") and not d.get("worktree") else [])
    out = list(STEPS_OF.get(what, ())) + list(getattr(args, "rule_steps", ()))      # rule_steps: the handler's own
    return out + (["lab"] if what == "task new" and getattr(args, "allow_labhand", False) else [])


# --- who asks, and what it has seen -----------------------------------------------------------------------------
def caller():
    """-> (node, conversation key) of the orchestrator that runs this command, or None: a worker, Ve's shell, the
    Overview pane, an app chat without a name."""
    from . import orch_ident, watch_cursor
    with watch_round.one():
        me, _repo, _src = orch_ident.whoami()
        if orch_ident.valid_app(me):
            return "app", me
        hit = watch_cursor.session()
    if not hit or orch_ident.is_overview(hit[0]):
        return None
    ident, conv, d = hit
    try:
        conv += f":{(d / 'compacted').stat().st_mtime_ns}"
    except OSError:
        pass                                            # never compacted
    return "orchestrator" if ident.rpartition("/")[2] in ("p1", "p2", "p3", "p4", "p5", "p6") else "eureka", conv


def _num(v):
    return float(v) if isinstance(v, (int, float)) else 0.0


def _claim_row(conv, steps, now):
    """`claim` with the store on: looked at and recorded under the lock of the conversation's row."""
    from . import orch_ident, store_kv
    new = []

    def on(cur):
        had = cur["doc"].get("steps") if isinstance(cur["doc"], dict) else None
        had = {s: at for s, at in (had if isinstance(had, dict) else {}).items() if not orch_ident.is_app(conv) or now - _num(at) < APP_S}
        new[:] = [s for s in steps if s not in had]
        return dict(cur, doc={"at": now, "steps": dict(had, **{s: now for s in new})})
    store_kv.drop_old(store_kv.mine("rules/"), KEEP_S)
    store_kv.move(store_kv.mine(f"rules/{conv}"), on)
    return new


def claim(conv, steps, now=None):
    """The `steps` whose card this conversation has not had yet, recorded. A state file that cannot be read or written
    costs a repeated card, never a missing one."""
    from . import orch_ident, tasks
    now = time.time() if now is None else now
    try:
        if tasks.on():
            return _claim_row(conv, steps, now)
        home = config.home()
        home.mkdir(parents=True, exist_ok=True)
        with jobs.locked(home / "rulecards.lock"):
            doc = jobs.read_json(home / "rulecards.json", {})
            convs = doc.get("conv") if isinstance(doc, dict) else None
            convs = {k: v for k, v in (convs if isinstance(convs, dict) else {}).items()
                     if isinstance(v, dict) and now - _num(v.get("at")) < KEEP_S}
            had = convs.get(conv, {}).get("steps")
            had = {s: at for s, at in (had if isinstance(had, dict) else {}).items()
                   if not orch_ident.is_app(conv) or now - _num(at) < APP_S}
            new = [s for s in steps if s not in had]
            convs[conv] = {"at": now, "steps": dict(had, **{s: now for s in new})}
            jobs.write_json(home / "rulecards.json", {"v": 1, "conv": convs})
        return new
    except (OSError, ValueError, OperationFailed):
        return list(steps)


def deliver(steps, said=None):
    """The text to print for `steps`: each one's card, or its pointer line; "" when there is nothing to say. `said`: the
    steps this process has spoken of already (a watch): left out, and added to. Never raises."""
    try:
        said = set() if said is None else said
        steps = [s for s in dict.fromkeys(steps) if s not in said]
        who = caller() if steps and rulepack.present() else None
        if not who:
            return ""
        cards = {s: rulepack.card(who[0], s) for s in steps}
        cards = {s: text for s, text in cards.items() if text}
        # printed once per conversation: a compaction (the `:<mtime>` of the key) leaves the pointer
        new = claim(re.sub(r":\d{19}$", "", who[1]), list(cards)) if cards else []
        if new:
            claim(who[1], new)          # and `rules step` knows it was read since that compaction
        said.update(cards)
        return "\n".join(f"rules for the step `{s}`:\n{text}" if s in new else f"rules: ccbridge rules step {s}"
                         for s, text in cards.items())
    except Exception:  # noqa: BLE001 - the command itself is done
        return ""


def after(args, code):
    """`cli.main`, after a handler that did not raise: print the cards of its step."""
    try:
        text = deliver(_steps(args, code)) if rulepack.present() else ""
        if text:
            print(text)
    except Exception:  # noqa: BLE001 - the command itself is done
        pass


# --- the commands -----------------------------------------------------------------------------------------------
def _own_node():
    from . import orch_ident
    who = caller()
    if who:
        return who[0]
    return "builder" if orch_ident._workerish() or orch_ident.whoami()[2] == "worker" else "app"


def cmd_rules(args):
    """Reads only: workers may run it."""
    if args.op == "check":
        faults = rulepack.gaps() + rulepack.check()
        print("\n".join(faults) or f"rules: no faults in {len(rulepack.blocks())} block(s)")
        return 1 if faults else 0
    if args.op == "list":
        for b in rulepack.blocks():
            print(f"{b['id']}\t{','.join(b['nodes'])}\t{b['step']}\t{len(b['text'])}")
        return 0
    if args.op == "show" and args.node == "models":
        print(model_table.text())
        return 0
    node = args.node or _own_node()
    text = rulepack.pack(node) if args.op == "show" else rulepack.card(node, args.step)
    if not text:
        what = f"no pack for {node}" if args.op == "show" else f"no rules of step {args.step} for {node}"
        print(f"ccbridge: {what}" + ("" if rulepack.present() else f": no rule files in {rulepack.src()}"), file=sys.stderr)
        return 1
    gone = rulepack.lost(node) if args.op == "show" else []
    if gone:
        print(f"ccbridge: WARNING: rules of {node} are missing ({', '.join(gone)}): tell Ve", file=sys.stderr)
    if args.op == "show" and node == "builder":
        text += "\n\n" + contract.log_rule().rstrip()          # as its session gets it (`contract.worker_rules`)
    if args.op == "step" and not args.full and not args.node:
        who = caller()
        if who and who[0] != "app" and not claim(who[1], [args.step]):
            text = f"rules of the step `{args.step}`: already printed here: `ccbridge rules step {args.step} --full`"
    print(text)
    return 1 if gone else 0


def add_parser(sub):
    p = sub.add_parser("rules", help="the rules of one role (show), of one step (step), every rule block (list), its "
                       "faults (check)")
    s = p.add_subparsers(dest="op", required=True)
    q = s.add_parser("show", help="the rules a role gets at the start of a session; `models`: the model table")
    q.add_argument("node", choices=(*rulepack.NODES, "models"))
    q = s.add_parser("step", help="the rules of one step (the step's own command prints them once by itself)")
    q.add_argument("step", choices=rulepack.STEPS)
    q.add_argument("--node", choices=rulepack.NODES, help="whose (default: the caller's own role)")
    q.add_argument("--full", action="store_true", help="the whole output")
    s.add_parser("list", help="one line per block: id, roles, step, characters")
    s.add_parser("check", help="exit 1 with every fault of the source, one per line")
    p.set_defaults(fn=cmd_rules)
    return p
