# -*- coding: utf-8 -*-
"""CLI: `ab status | on | off`: the A/B experiment switch (`ab_experiment`, docs/ab-experiment.md)."""
from . import ab_experiment, config, orchestrator


def cmd_ab(args):
    if args.op != "status":
        orchestrator.refuse_inside_worker()
        config.save({"ab_experiment": {"enabled": args.op == "on"}}, defaults=False)
        if args.op == "on":
            print("the G-4 brief requires Ve's approval before this is switched on")
    cfg = config.load()
    ab = ab_experiment.settings(cfg)
    print(f"A/B experiment {ab['name']}: {'ON' if ab['enabled'] else 'OFF'} (blocks of {ab['block_size']}; "
          f"{config.path()})")
    if args.op == "status":
        for arm, (assigned, finished, never) in ab_experiment.counts(cfg).items():
            what = ab_experiment.describe(ab["arms"][arm]) if arm in ab["arms"] else "no longer configured"
            print(f"  {arm:<10} assigned {assigned:>3} · finished {finished:>3} · never ran {never:>3} · {what}")
        print(ab_experiment.HINT)
    return 0


def add_parser(sub):
    p = sub.add_parser("ab", help="the A/B experiment on new tasks (off by default; docs/ab-experiment.md)")
    ops = p.add_subparsers(dest="op", required=True)
    ops.add_parser("status", help="the switch, the arms, assigned / finished / never-run tasks per arm")
    ops.add_parser("on", help="assign eligible new tasks of every pane to an arm (needs Ve's approval)")
    ops.add_parser("off", help="stop assigning; tasks that have an arm keep it")
    p.set_defaults(fn=cmd_ab)
    return p
