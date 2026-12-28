# -*- coding: utf-8 -*-
"""CLI: `usage [--person ID] [--days N] [--json]` (read only, also in a worker: `usage_people`) and
`person [ID [--name N --email E | --clear]]` (the author of a person's commits: `commit_author`), and `person ID --pause | --continue`, the
administrator's: one person is shut out and let in again (`store_paused`), with the store's password, never through the door
(the core in an account of its own does it for them: `boardvouch`)."""
import argparse
import json
import time

from . import commit_author, orch_ident, usage_people, websums
from .cli_base import UsageError

DAYS_MAX = 3650


def _days(text):
    if not (text.isascii() and text.isdigit() and 1 <= int(text) <= DAYS_MAX):
        raise argparse.ArgumentTypeError(f"a whole number of days, 1 to {DAYS_MAX}")
    return int(text)


def cmd_usage(args):
    pid = args.person
    if pid is not None and pid != usage_people.UNKNOWN and not orch_ident.valid_person(pid):
        raise UsageError(f"{pid!r} is no person's id (like ana)")
    rows = [r for r in usage_people.look(args.days, time.time()) if pid in (None, r["person"])]
    if args.json:
        print(json.dumps({"days": args.days, "people": rows}, indent=2, ensure_ascii=False))
        return 0
    last = "last day" if args.days == 1 else f"last {args.days} days"
    if not rows:
        print(f"no tokens{' of ' + pid if pid else ''} in the {last}")
        return 0
    print(f"tokens in the {last}")
    wide = max(len(n) for r in rows for n in (r["person"], *("  " + x["name"] for x in r["repos"])))
    for r in rows:
        print(f"{r['person']:<{wide}}  {websums.compact(r['tokens']['total']):>5}")
        for x in r["repos"]:
            print(f"{'  ' + x['name']:<{wide}}  {websums.compact(x['tokens']['total']):>5}")
    return 0


def cmd_person(args):
    pid, new = args.person, (args.name, args.email)
    if args.pause is not None:
        if pid is None or args.clear or new != (None, None):
            raise UsageError("`ccbridge person ID --pause` or `--continue`, and nothing else")
        from . import boardvouch, corehome, store_door_switch, store_paused
        if corehome.is_person():                    # the password is the core's: it does it, asked through the board
            print(boardvouch.send(action="person-pause" if args.pause else "person-continue", person=pid))
            return 0
        print(store_door_switch.as_core(store_paused.put)(pid, args.pause))
        return 0
    if args.clear and new != (None, None):
        raise UsageError("give --name and --email, or --clear")
    if args.clear or new != (None, None):
        if pid is None:
            raise UsageError("whose? `ccbridge person ID ...`")
        if not args.clear and None in new:
            raise UsageError("give both --name and --email")
        commit_author.put(pid, *new)
    print("\n".join(commit_author.lines(pid)))
    return 0


def add_parser(sub):
    p = sub.add_parser("usage", help="tokens used, per person and repository, most first (read only)")
    p.add_argument("--person", metavar="ID", help="only this person's (`unknown`: what nobody can be named for)")
    p.add_argument("--days", type=_days, default=7, metavar="N", help="the last N days (default %(default)s)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_usage)
    p = sub.add_parser("person", help="the git name and address a person's task commits get as author: show, set, clear")
    p.add_argument("person", nargs="?", metavar="ID")
    p.add_argument("--name")
    p.add_argument("--email", help="never printed again")
    p.add_argument("--clear", action="store_true", help="commits of this person are made as git is set up")
    shut = p.add_mutually_exclusive_group()
    shut.add_argument("--pause", action="store_true", default=None, help="the administrator's: shut this person out (a lost laptop); their running jobs end by themselves")
    shut.add_argument("--continue", dest="pause", action="store_false", help="let them in again")
    p.set_defaults(fn=cmd_person)
