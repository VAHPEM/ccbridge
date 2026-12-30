# -*- coding: utf-8 -*-
"""CLI: `approval list | show WHAT [VERSION] | check WHAT VERSION` (docs/design/STORE.md 3.2, "Approvals, as built"). It reads and writes nothing; there is no
command that approves: that is a click in the administrator's own window (`webapproval`).

`check` is what the host's own command asks before it applies a commit. Exit 0: exactly this commit of WHAT is approved. 1: it is not. 2: it cannot be told (the
store is off, away or too old, or anything else went wrong). Its exit code never comes from printing: a closed pipe changes nothing."""
import contextlib
import json
import sys

from . import approvals, store_approvals


def _say(text, err=False):
    with contextlib.suppress(OSError, ValueError):
        print(text, file=sys.stderr if err else sys.stdout, flush=True)


def cmd_check(args):
    try:
        if not store_approvals.whole(args.version):
            _say(f"not approved: {args.version[:80]!r} is no whole commit (40 or 64 hex digits)")
            return 1
        ok = (args.what, args.version) in store_approvals.approved([(args.what, args.version)])
    except KeyboardInterrupt:
        raise
    except BaseException as e:  # noqa: BLE001 - whatever it is: not known is never a yes
        _say(f"it cannot be told whether {args.what} at {args.version[:12]} is approved: {' '.join(str(e).split())[:300] or type(e).__name__}", err=True)
        return 2
    _say(f"{args.what} at {args.version} is approved" if ok is True else f"not approved: {args.what} at {args.version}; the administrator approves it in the app's window")
    return 0 if ok is True else 1


def _row(r):
    return f"{r['what']}  {r['version']}  approved by {r['person']} at {r['at'][:19]}"


def cmd_list(args):
    wait, done = approvals.pending(), store_approvals.recent(args.last)
    if args.json:
        print(json.dumps({"waiting": [{k: v for k, v in x.items() if k != "at"} for x in wait], "approved": [dict(r) for r in done]}, indent=2, ensure_ascii=False))
        return 0
    for x in wait:
        print(f"waits: {x['what']}  {x['version'] or '-'}  {x['title'][:80]}" + (f"  ({x['why']})" if x["why"] else ""))
    print("\n".join(_row(r) for r in done) if done else "nothing was approved yet") if done or not wait else None
    return 0


def cmd_show(args):
    rows = [r for r in store_approvals.of(args.what) if args.version in (None, r["version"])]
    for r in rows:
        print(_row(r))
    wait = [x for x in approvals.pending() if x["what"] == args.what and args.version in (None, x["version"])]
    for x in wait:
        print(f"waits: {x['what']}  {x['version'] or '-'}  {x['title']}\n  whose: {x['whose'] or '-'}\n  review: {x['review'] or '-'}\n  risk files: " +
              (", ".join(x["files"]) + (f" and {x['more']} more" if x["more"] else "") if x["files"] else "-") + (f"\n  {x['why']}" if x["why"] else ""))
        if args.patch and x["at"]:
            print(approvals.patch(x, None)[0])
    if not rows and not wait:
        print(f"{args.what}{' at ' + args.version if args.version else ''}: not approved, and it does not wait")
    return 0


def add_parser(sub):
    p = sub.add_parser("approval", help="what waits for the administrator's approval and what was approved (read only: only a click in their window approves)")
    s = p.add_subparsers(dest="approval_cmd", required=True)
    q = s.add_parser("list", help="what waits, then the newest approvals")
    q.add_argument("--last", type=int, choices=range(1, 501), default=20, metavar="N", help="how many approvals (1 to 500, default 20)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_list)
    q = s.add_parser("show", help="one thing: its approvals, and what waits")
    q.add_argument("what", help="merge:<task> or host:<repository>")
    q.add_argument("version", nargs="?")
    q.add_argument("--patch", action="store_true", help="the whole change that waits")
    q.set_defaults(fn=cmd_show)
    q = s.add_parser("check", help="exit 0 only when exactly this commit is approved; 1: it is not; 2: it cannot be told")
    q.add_argument("what")
    q.add_argument("version", help="the whole commit")
    q.set_defaults(fn=cmd_check)
