# -*- coding: utf-8 -*-
"""CLI: `audit run <repo>` (step 1 only, prints where it wrote), `audit status [<repo>]`, `audit reset <repo>`
(automatic audits back on), `audit ack <repo>` (Ve answered the Ask-Ve items). The policy runs in `tick`
(`tokaudit_tick`); README "Token audit"."""
import os
import time

from ccbridge import config, orchestrator
from ccbridge.cli_base import UsageError

from . import tokaudit, tokaudit_state as state, tokaudit_tick


def _repo(arg):
    """A repo path, or the name of a repo with an audit state."""
    p = config.expand(arg)
    if os.path.isdir(p):
        return os.path.realpath(p)
    hits = [st["repo"] for st in state.all_states() if os.path.basename(st["repo"]) == arg or st["key"] == arg]
    if len(hits) == 1:
        return hits[0]
    raise UsageError(f"{arg}: no such directory" + (f" (ambiguous: {', '.join(hits)})" if hits else ""))


def cmd_audit_run(args):
    orchestrator.refuse_inside_worker()      # writes ~/.ccbridge/audits
    repo, now = _repo(args.repo), time.time()
    try:
        with state.held():
            an = tokaudit.analyze(repo, now, days=args.days, skip=state.excluded())
            jpath, md = tokaudit.write(an)
            st = state.load(an["repo_key"], repo)
            st["last_analysis"] = {"ts": now, "stamp": an["generated_utc"], "json": jpath, "md": md,
                                   "signals": [s["id"] for s in an["signals"]], "manual": True}
            state.save(st)
    except state.Busy as e:
        raise UsageError(str(e))
    print(f"analysis: {jpath}")
    print(f"analysis.md: {md}")
    print("signals: " + (", ".join(f"{s['id']}={s['value']}" for s in an["signals"]) or "none"))
    return 0


def cmd_audit_status(args):
    cfg = config.load()
    for line in tokaudit_tick.status_lines(cfg, _repo(args.repo) if args.repo else None):
        print(line)
    return 0


def _change(args, fn, done):
    orchestrator.refuse_inside_worker()
    repo = _repo(args.repo)
    try:
        with state.held():
            st = state.load(state.repo_key(repo), repo)
            fn(st)
            state.save(st)
    except state.Busy as e:
        raise UsageError(str(e))
    print(done.format(name=os.path.basename(repo)))
    return 0


def cmd_audit_reset(args):
    def reset(st):
        if st.get("auto_off"):
            st.setdefault("resets", []).append({"ts": time.time(), "was": st["auto_off"]})
        for a in st.get("audits") or []:          # the fruitless count starts again
            if a.get("fruitless"):
                a["fruitless_reset"] = True
        st.update(auto_off=None, note="automatic audits turned back on (audit reset)")
    return _change(args, reset, "token audit {name}: automatic audits on")


def cmd_audit_ack(args):
    def ack(st):
        for a in st.get("audits") or []:
            if a.get("ask_ve"):
                a["ask_acked"] = time.time()
            if a.get("task_failed"):
                a["task_failed_acked"] = time.time()
    return _change(args, ack, "token audit {name}: Ask-Ve items and failed follow-ups acknowledged")


def add_audit_parser(sub):
    """The `audit` command group (one line in `cli_parser.build_parser` calls this)."""
    ap = sub.add_parser("audit", help="token audit of a repo that burns tokens fast (README \"Token audit\")")
    asub = ap.add_subparsers(dest="audit_cmd", required=True)
    p = asub.add_parser("run", help="step 1 only: the $0 analysis (JSON + analysis.md); prints where it wrote")
    p.add_argument("repo")
    p.add_argument("--days", type=float, default=7)
    p.set_defaults(fn=cmd_audit_run)
    p = asub.add_parser("status", help="per repo: last audit, signals, cooldown, auto_off, why no new audit")
    p.add_argument("repo", nargs="?")
    p.set_defaults(fn=cmd_audit_status)
    p = asub.add_parser("reset", help="turn a repo's automatic audits back on after auto_off")
    p.add_argument("repo")
    p.set_defaults(fn=cmd_audit_reset)
    p = asub.add_parser("ack", help="Ve answered the repo's Ask-Ve items: clear their attention line")
    p.add_argument("repo")
    p.set_defaults(fn=cmd_audit_ack)
    return ap
