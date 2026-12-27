# -*- coding: utf-8 -*-
"""`ccbridge ask new | list | show | note | answer | withdraw | take`: questions for Ve that arise while a plan runs."""
import json

from . import askq, askq_phase, config
from .orch_base import OrchestratorError, refuse_inside_worker

OFF = ("the setting ask_queue is off: the app does not show this question. Flag it for Ve as well: `ccbridge task ask-ve <task> "
       "\"<question>\"`, or the question dialog")


def _option(text):
    label, _, about = text.partition("|")
    return {"label": label.strip(), "description": about.strip()}


def _known():
    """A command of the queue also renews what the hook reads (the setting may just have been turned on)."""
    askq_phase.refresh()


def cmd_new(args):
    refuse_inside_worker()
    e, new = askq.add(args.question, [_option(o) for o in args.option or ()], header=args.header or "", multi=args.multi,
                      parks=args.parks or "", task=args.task, plan=args.plan)
    _known()
    print(f"{e['id']} " + ("is in Ve's queue" if new else f"was there already ({e['state']})")
          + (f" · plan {e['plan']}" if e.get("plan") else "") + ". Go on with everything that does not need the answer.")
    if e["state"] == askq.ANSWERED:
        print(f"it has an answer: `ccbridge ask take {e['id']}`")
    if not e.get("parks"):
        print(f"say what waits for it: `ccbridge ask note {e['id']} --parks \"...\"`")
    if config.load()["ask_queue"] != "on":
        print(OFF)


def cmd_list(args):
    got = [e for e in askq.every() if args.all or e["state"] in (askq.OPEN, askq.ANSWERED)]
    try:
        refuse_inside_worker()
    except OrchestratorError:
        pass                              # a worker may read; it renews nothing
    else:
        _known()
    if args.json:
        print(json.dumps(got, indent=2, ensure_ascii=False))
        return
    for e in got:
        print(f"{e['id']} {e['state']} · {askq.owner_of(e)} · {e.get('asked_at')} · {askq.short(e)}"
              + (f" · waits: {askq.short({'text': e['parks']}, 60)}" if e.get("parks") else ""))
    if not got:
        print("no questions wait")


def cmd_show(args):
    e = askq.get(args.id)
    if args.json:
        print(json.dumps(e, indent=2, ensure_ascii=False))
        return
    out = askq.lines_of(e) + (askq.answer_lines(e) if e.get("answered_at") else [])
    print("\n".join(out + ([f"withdrawn: {e['why']}"] if e["state"] == askq.WITHDRAWN else [])))


def cmd_note(args):
    refuse_inside_worker()
    e = askq.note(args.id, args.parks, args.task, args.plan)
    print(f"{e['id']} noted" + (f" · plan {e['plan']}" if e.get("plan") else "") + (f" · task {e['task']}" if e.get("task") else "")
          + (f" · waits: {e['parks']}" if e.get("parks") else ""))


def cmd_answer(args):
    refuse_inside_worker()
    e = askq.answer(args.id, args.choice or (), args.words or "")
    print(f"{e['id']} answered")


def cmd_withdraw(args):
    refuse_inside_worker()
    print(f"{askq.withdraw(args.id, args.why)['id']} withdrawn")


def cmd_take(args):
    refuse_inside_worker()
    e, again = askq.take(args.id)
    if again:
        print(f"{e['id']} was taken before, at {e['taken_at']}; the answer again:")
    print("\n".join(askq.lines_of(e) + askq.answer_lines(e)))


def add_parser(sub):
    asub = sub.add_parser("ask", help="questions for Ve that arise while a plan runs").add_subparsers(dest="ask_cmd", required=True)
    p = asub.add_parser("new", help="put a question into Ve's queue and go on working")
    p.add_argument("question")
    p.add_argument("--option", action="append", metavar="LABEL|WHAT IT MEANS", help="up to 4; the recommended one's label ends with (Recommended)")
    p.add_argument("--header")
    p.add_argument("--multi", action="store_true", help="several options may be chosen")
    p.set_defaults(fn=cmd_new)
    n = asub.add_parser("note", help="say what waits for the answer, or which task or plan it is about")
    n.add_argument("id")
    n.set_defaults(fn=cmd_note)
    for x in (p, n):
        x.add_argument("--parks", metavar="TEXT", help="one line: what waits for the answer")
        x.add_argument("--task")
        x.add_argument("--plan")
    p = asub.add_parser("list", help="the questions that wait, the oldest first")
    p.add_argument("--all", action="store_true", help="also those taken or withdrawn")
    p.set_defaults(fn=cmd_list)
    s = asub.add_parser("show", help="one question whole")
    s.add_argument("id")
    s.set_defaults(fn=cmd_show)
    for x in (p, s):
        x.add_argument("--json", action="store_true")
    p = asub.add_parser("answer", help="Ve only, in a plain shell: answer a question")
    p.add_argument("id")
    p.add_argument("--choice", action="append", metavar="LABEL|NUMBER")
    p.add_argument("--words")
    p.set_defaults(fn=cmd_answer)
    p = asub.add_parser("withdraw", help="the question no longer stands")
    p.add_argument("id")
    p.add_argument("--why", required=True)
    p.set_defaults(fn=cmd_withdraw)
    p = asub.add_parser("take", help="print Ve's answer whole and mark it as received")
    p.add_argument("id")
    p.set_defaults(fn=cmd_take)
