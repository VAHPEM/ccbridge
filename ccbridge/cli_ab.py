# -*- coding: utf-8 -*-
"""CLI: `ab status | report | on | off | define`: the A/B experiment switches (`ab_experiment`, `ab_experiments`,
docs/ab-experiment.md); `advise`: the coach's `pretask split` (the coach of the A/B feature `advice`)."""
import re
import sys

from . import ab_experiment, ab_report, config, orchestrator

_FIELD = re.compile(r":(?=(?:model|sets|features)=)")


def parse_arm(spec):
    """`NAME[:model=M][:sets=KEY=VALUE]...[:features=F,G]` -> (name, arm object); `sets=` may repeat."""
    name, _, rest = spec.partition(":")
    what = {}
    for item in _FIELD.split(":" + rest)[1:] if rest else []:
        key, _, value = item.partition("=")
        if key == "sets":
            what.setdefault("sets", []).append(value)
        elif key in what:
            raise orchestrator.OrchestratorError(f"--arm {spec}: {key} given twice")
        else:
            what[key] = value if key == "model" else [f for f in value.split(",") if f]
    if rest and not what or not name:
        raise orchestrator.OrchestratorError(f"--arm {spec}: expected NAME, or NAME:model=M / :sets=KEY=VALUE / "
                                             ":features=" + ",".join(config.AB_FEATURES))
    return name, what


def _checked(cur, more):
    """`more` (the new `ab_experiments`) if `cur` with it passes `config.check_abs`, else OrchestratorError (a refusal:
    nothing is written)."""
    try:
        config.check_abs(dict(cur, ab_experiments=more))
    except ValueError as e:
        raise orchestrator.OrchestratorError(f"ab_experiments: {e}")
    return {"ab_experiments": more}


def _switch(name, on):
    """`ab on|off --name NAME` of an `ab_experiments` item: read-modify-write of that list under config.lock."""
    def change(cur):
        more = [dict(ab) for ab in cur["ab_experiments"]]
        hit = [ab for ab in more if ab.get("name") == name]
        if not hit:
            raise orchestrator.OrchestratorError(f"no experiment {name} (`ccbridge ab status` lists them)")
        hit[0]["enabled"] = on
        return _checked(cur, more)
    config.save(change, defaults=False)


def _first(cur, on):
    """`ab on|off` of `ab_experiment`: refused like a listed one if it clashes; writes only its switch."""
    _checked(dict(cur, ab_experiment=dict(cur["ab_experiment"], enabled=on)), cur["ab_experiments"])
    return {"ab_experiment": {"enabled": on}}


def _define(args):
    arms = {}
    for spec in args.arm:
        name, what = parse_arm(spec)
        if name in arms:
            raise orchestrator.OrchestratorError(f"arm {name} given twice")
        arms[name] = what
    ab = {"enabled": False, "name": args.name, "block_size": args.block_size or 2 * len(arms), "arms": arms}
    if args.repos is not None:
        ab["repos"] = [r.strip() for r in args.repos.split(",") if r.strip()]
    config.save(lambda cur: _checked(cur, list(cur["ab_experiments"]) + [ab]), defaults=False)


def header(ab):
    repos = ", ".join(ab.get("repos") or []) or "every repo"
    return (f"A/B experiment {ab['name']}: {'ON' if ab['enabled'] else 'OFF'} (blocks of {ab['block_size']}; "
            f"repos: {repos}; {config.path()})")


def cmd_ab(args):
    name = getattr(args, "name", None)
    if args.op == "report":
        ab = ab_experiment.find(config.load(), name)
        if ab is None:
            raise orchestrator.OrchestratorError(f"no experiment {name} (`ccbridge ab status` lists them)")
        print("\n".join([header(ab)] + ab_report.lines(ab)))
        return 0
    if args.op != "status":
        orchestrator.refuse_inside_worker()
        first = ab_experiment.settings(config.load())
        if args.op == "define":
            _define(args)
        elif name is None or name == first.get("name"):      # the old single experiment: only its switch is written
            config.save(lambda cur: _first(cur, args.op == "on"), defaults=False)
        else:
            _switch(name, args.op == "on")
        if args.op == "on":
            print("the G-4 brief requires Ve's approval before this is switched on")
    cfg = config.load()
    if args.op != "status":
        print(header(ab_experiment.find(cfg, name)))
        return 0
    for ab in ab_experiment.experiments(cfg):
        print(header(ab))
        for arm, (assigned, finished, never) in ab_experiment.counts(cfg, ab).items():
            what = ab_experiment.describe(ab["arms"][arm]) if arm in ab["arms"] else "no longer configured"
            print(f"  {arm:<10} assigned {assigned:>3} · finished {finished:>3} · never ran {never:>3} · {what}")
    print(ab_experiment.HINT)
    return 0


def add_parser(sub):
    p = sub.add_parser("ab", help="the A/B experiments on new tasks (off by default; docs/ab-experiment.md)")
    ops = p.add_subparsers(dest="op", required=True)
    ops.add_parser("status", help="each experiment: the switch, repos, the arms, assigned / finished / never-run tasks")
    r = ops.add_parser("report", help="what each arm's tasks cost: rounds to the merge, review findings above low, time to the merge, USD")
    r.add_argument("--name", help="an experiment of ab_experiments (default: the experiment of ab_experiment)")
    for op, text in (("on", "assign eligible new tasks of every pane to an arm (needs Ve's approval)"),
                     ("off", "stop assigning; tasks that have an arm keep it")):
        o = ops.add_parser(op, help=text)
        o.add_argument("--name", help="an experiment of ab_experiments (default: the experiment of ab_experiment)")
    d = ops.add_parser("define", help="add an experiment to ab_experiments, switched off")
    d.add_argument("name", help="its name (a new one: letters, digits, '.', '_', '-')")
    d.add_argument("--arm", action="append", required=True, metavar="SPEC",
                   help="an arm (repeat, at least one): control, sonnet:model=sonnet, "
                        "rot:sets=max_session_context_tokens=100000, p1:features=logfilter,handoff")
    d.add_argument("--repos", help="only tasks of these repositories (folder names, comma-separated; default: every)")
    d.add_argument("--block-size", type=int, help="draws per block, a multiple of the arms (default: twice the arms)")
    p.set_defaults(fn=cmd_ab)
    return p


def cmd_advise(args):
    """`advise --plan FILE --repo R [--json]`: the coach's `pretask split` (G-9 P2.2) for the orchestrator before it
    splits work into tasks; it only reads. Exit 0 when the coach ran, else one line and exit 1."""
    out, why = ab_experiment.advise_split(config.load(), args.plan, args.repo, as_json=args.json)
    if why:
        raise orchestrator.OperationFailed(why)
    sys.stdout.write(out if not out or out.endswith("\n") else out + "\n")
    return 0


def add_advise_parser(sub):
    p = sub.add_parser("advise", help="the coach's advice on splitting a plan into tasks (`pretask split`), before "
                       "the orchestrator splits it; exit 1 when the coach did not run")
    p.add_argument("--plan", required=True, metavar="FILE", help="the plan to split")
    p.add_argument("--repo", required=True, metavar="R", help="the repo the tasks would work in")
    p.add_argument("--json", action="store_true", help="the coach's JSON output")
    p.set_defaults(fn=cmd_advise)
    return p
