# -*- coding: utf-8 -*-
"""`idea park|list|show|promote|drop`: ideas parked for later (Factory only; spec Round 2)."""
import json
import os

from . import orchestrator


def _line(d):
    tail = f" -> {d['req']}" if d.get("req") else (f" ({d['why']})" if d.get("why") else "")
    text = d.get("text") or ""
    text = text if len(text) <= 80 else text[:79] + "…"
    return f"{d['id']} {d['state']}{tail} · {os.path.basename(d.get('repo') or '')} · {' '.join(text.split())}"


def cmd_idea_park(args):
    orchestrator.refuse_inside_worker()
    d = orchestrator.idea_park(args.repo, args.text, from_task=args.from_task)
    print(f"{d['id']} parked" + (f" (from task {d['from_task']})" if d.get("from_task") else ""))


def cmd_idea_list(args):
    rows = orchestrator.idea_list(repo=args.repo, open_only=args.open)
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return
    print("\n".join(_line(d) for d in rows) if rows else "no ideas")


def cmd_idea_show(args):
    d = orchestrator.idea_show(args.idea)
    if args.json:
        print(json.dumps(d, indent=2, ensure_ascii=False))
        return
    print(_line(d))
    print(f"repo: {d['repo']}")
    print(f"created {d['created']} · updated {d['updated']}" + (f" · from task {d['from_task']}"
                                                                 if d.get("from_task") else ""))
    print(d.get("text") or "")


def cmd_idea_promote(args):
    orchestrator.refuse_inside_worker()
    d = orchestrator.idea_promote(args.idea, args.req)
    print(f"{d['id']} promoted -> {d['req']}")


def cmd_idea_drop(args):
    orchestrator.refuse_inside_worker()
    d = orchestrator.idea_drop(args.idea, args.why)
    print(f"{d['id']} dropped")
