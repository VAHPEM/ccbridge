# -*- coding: utf-8 -*-
"""`goal new|note|brief|lock|show|list`: the brainstorm's goal brief (docs/design/EUREKA.md)."""
import json
import os

from . import config, eureka_store, orchestrator
from .cli_base import read_text_arg


def cmd_goal_new(args):
    orchestrator.refuse_inside_worker()
    _goal, lines = orchestrator.goal_new(config.load(), args.repo, args.title, supersedes=args.supersedes)
    print("\n".join(lines))


def cmd_goal_note(args):
    orchestrator.refuse_inside_worker()
    gid = orchestrator.resolve_goal(args.goal)
    n = orchestrator.goal_note(gid, args.q, args.a)
    print(f"noted on {gid} ({n} Q/A)")


def cmd_goal_brief(args):
    orchestrator.refuse_inside_worker()
    gid = orchestrator.resolve_goal(args.goal)
    sha = orchestrator.goal_brief(gid, read_text_arg(args.file, "brief"))
    print(f"brief of {gid} replaced (sha256 {sha[:12]})")


def cmd_goal_lock(args):
    orchestrator.refuse_inside_worker()
    d = orchestrator.goal_lock(args.goal, args.approved_by, args.words, exit=args.exit)
    print(f"{d['id']} locked · brief sha256 {d['brief_sha256']}")


def cmd_goal_show(args):
    if getattr(args, "file", None):
        ident = eureka_store.resolve_goal(args.goal)
        print(eureka_store.shown_text(ident, args.file), end="")
        return
    d = orchestrator.goal_show(args.goal)
    if args.json:
        print(json.dumps(d, indent=2, ensure_ascii=False))
        return
    print(f"{d['id']} {d['state']} · {os.path.basename(d['repo'])} · {d['title']}")
    print(f"repo: {d['repo']}")
    print(f"created {d['created']}" + (f" · locked {d['locked_at']} by {d['approved_by']}: {d['approval_words']}"
                                       if d.get("locked_at") else ""))
    if d.get("brief_sha256"):
        print(f"brief sha256 {d['brief_sha256']} · exit {d.get('exit')}")
    print(f"brief: {d['brief_path'] or '(none yet)'} · clarifications: {d['clarifications']} Q/A")
    for k in ("supersedes", "superseded_by"):
        if d.get(k):
            print(f"{k.replace('_', ' ')}: {d[k]}")
    print("REQs: " + (", ".join(d["reqs"]) or "none"))


def cmd_goal_list(args):
    gs = orchestrator.goal_list(args.repo)
    if args.json:
        print(json.dumps(gs, indent=2, ensure_ascii=False))
        return
    for g in gs:
        print(f"{g['id']} {g.get('state')} {os.path.basename(g.get('repo') or '')} {g.get('title')}")
    if not gs:
        print("no goals")
