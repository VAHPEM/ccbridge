# -*- coding: utf-8 -*-
"""CLI: `term prompt` / `term argv` — the run board Terminal tab's launcher (`termlaunch`) seen from the shell.

`term prompt REPO [--pane N]` prints the orchestrator instructions generated for pane N (1-3) of REPO (read-only).
`term argv REPO PANE [--fresh]` prints, as JSON, the argv and cwd `pane_command` gives that pane and the names of the
environment variables it removes / adds (never a value). It writes the pane's session state, so it is guarded like
every orchestrator command that writes state.
`term logout` revokes every login (`termauth.revoke_all`): open terminals close.
`term restore --dry-run | --status | --hold | --go`: the panes that come back after a machine restart (`termrestore`).
"""
import json
import sys

from . import config, orchestrator, termauth, termlaunch
from .cli_base import UsageError


def term_logout():
    orchestrator.refuse_inside_worker()
    termauth.revoke_all()
    print("every Terminal tab login revoked; open terminal connections close within seconds")
    return 0


def restore_dry_run():
    """-> one line per recorded pane not running: what a restore would do now, and why. Writes nothing."""
    from . import termctx, termrecord, termrestore as tr, termsess
    bi = tr._bi()
    bt = bi.boot_ts()
    p = tr._mine(bi.read(), bt) or {}
    done = {(q.get("key"), q.get("pane")): q for q in p.get("queue", [])}
    lines = [f"boot {tr._iso(bt) if bt else 'unknown (could not be read)'}; "
             f"{'this boot was seen at ' + tr._iso(p['first_seen']) if p.get('first_seen') else 'not seen yet'}"]
    for e in sorted(termrecord.read_record().values(), key=lambda e: (e["repo"], e["pane"])):
        state, why = tr.classify(e, bt)
        if state == "skipped" and why == "already running":
            continue                         # a running pane is no news (it showed as pending: Ve, 11 Dec 2026)
        if state == "pending":
            kind = termsess.kind(e["pane"])
            if kind == "claude":
                tok = termctx.usage(e["repo"], e["pane"]).get("context_tokens")
                limit = int(config.load().get("pane_resume_max_tokens", 150000))
                how = f"summary ({tok} tokens)" if isinstance(tok, int) and tok >= limit else "resume"
            else:
                how = "Eureka open" if kind == "eureka" else "fresh shell"
            what = f"restore ({how})"
        else:
            what = f"skip: {why}" if state else f"wait: {why}"
        seen = done.get((e["key"], e["pane"]))
        lines.append(f"{e['repo']} pane {e['pane']}: {what}"
                     + (f" [this boot: {seen.get('state')}{' - ' + seen['why'] if seen.get('why') else ''}]"
                        if seen else ""))
    return lines


def term_restore(how):
    """`term restore --dry-run | --status | --hold | --go` (termrestore). --hold / --go write: orchestrator only."""
    from . import termrestore
    try:
        termrestore._bi()
    except ImportError as e:                 # bootinfo (task t1210-112823) not merged yet
        print(f"term restore: ccbridge.bootinfo unavailable ({e})", file=sys.stderr)
        return 1
    if how == "dry-run":
        from . import bootinfo
        with bootinfo.writes_nothing():
            print("\n".join(restore_dry_run()))
        return 0
    if how in ("hold", "go"):
        orchestrator.refuse_inside_worker()
    st = termrestore.hold("cli") if how == "hold" else termrestore.go("cli") if how == "go" else termrestore.status()
    print(json.dumps(st, indent=1, ensure_ascii=False))
    return 0


def cmd_term(args):
    try:
        if args.op == "restore":
            return term_restore(args.how)
        if args.op == "logout":
            return term_logout()
        if args.op == "prompt":
            print(termlaunch.build_prompt(args.repo, args.pane), end="")
            return 0
        orchestrator.refuse_inside_worker()
        d = termlaunch.describe(args.repo, args.pane, fresh=args.fresh)
    except ValueError as e:
        raise UsageError(str(e))
    c = d["command"]
    print(json.dumps({"argv": c["argv"], "cwd": c["cwd"], "env_removed": d["removed"], "env_added": d["added"]},
                     indent=1, ensure_ascii=False))
    return 0
