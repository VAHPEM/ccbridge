# -*- coding: utf-8 -*-
"""CLI: `ccbridge factory move [--back] | join | status | update [--back] | repo DIR` (docs/design/STORE.md 5.1): the core in an account of its own. The
work is in `factory_move`, `factory_update` (in the core) and `factory_repo`, loaded only for these commands."""
import os
import time
from pathlib import Path

from . import corehome, jobs, orch_base, store

HOME = "/srv/factory"
WAIT = 1800.0                           # s: a dump and a migration may take long


def _state():
    d = jobs.read_json(Path(HOME) / "update.json", {})
    return d if isinstance(d, dict) else {}


def cmd_update(back=False, say=print, wait=None):
    """The order goes into the first person's folder: the door is shut meanwhile (`factory_update.asked`)."""
    from . import mergeq_hand
    if not corehome.is_person():
        raise store.StoreError("the core has no account of its own here: `git pull` in the main checkout and `ccbridge serve` are the update")
    p, n = mergeq_hand.folder() / "update.json", f"{time.time_ns()}"
    if not p.parent.is_dir():
        raise store.StoreError(f"{p.parent} is not there: this account is no person of the core's")
    jobs.write_json(p, {"op": "back" if back else "update", "n": n})
    os.chmod(p, 0o640)
    end, step = time.monotonic() + (WAIT if wait is None else wait), None
    while time.monotonic() < end:
        st = _state()
        if st.get("n") == n:
            said = st.get("answer") or {}
            if said.get("n") == n:
                if not said.get("ok"):
                    raise orch_base.OperationFailed(said.get("text") or "the update failed")
                if st.get("step") != "link":                    # `link`: the core is just starting again with it
                    say(said.get("text"))
                    return 0
            if st.get("step") != step:
                step = st.get("step")
                say(f"  {step}")
        elif time.monotonic() > end - (WAIT if wait is None else wait) + 30 and st.get("n") != n:
            raise orch_base.OperationFailed("the core did not take the order: it is down, or this account is not the first person's (`ccbridge factory status`)")
        time.sleep(0.5)
    raise orch_base.OperationFailed("the core has not said how it ended: `ccbridge factory status`")


def cmd_status(say=print):
    from . import boardsock, mergeq_hand, store_door
    if not corehome.account():
        from . import store_freeze
        m = store_freeze.marker()
        say("one account: board, door, merge queue and store run in this one" + (f"; `{m.get('why')}` is at the step {m.get('stage')}" if m else ""))
        return 0
    code = 0
    say(f"the core runs in the account {corehome.account()}")
    for name in ("board", store_door.NAME):
        try:
            s = boardsock._open(2.0, name)
            with s:
                good = boardsock.peer(s)[1] == corehome.owner(name)
            text = "open" if good else "held by another account: not believed"
        except (OSError, boardsock.NotOwn) as e:
            good, text = False, f"not open ({' '.join(str(e).split())[:100]})"
        say(f"  {name}: {text}")
        code = code if good else 1
    st = _state()
    if st:
        say(f"  last update: {st.get('step')} ({st.get('at')})" + (f": {st['error']}" if st.get("error") else ""))
        code = 1 if st.get("error") else code
    copies = {k: r for k, r in jobs.read_json(Path(mergeq_hand.COPIES) / "index.json", {}).items() if k != "answers"}
    say("  copies: " + (", ".join(sorted(f"{r['dir'][:-4]} ({r['branch']})" for r in copies.values())) or "none"))
    return code


def cmd_factory(args):
    orch_base.refuse_inside_worker()
    op = args.factory_cmd
    if op == "status":
        return cmd_status()
    if op == "update":
        return cmd_update(args.back)
    if op == "repo":
        from . import factory_repo
        return factory_repo.hand(args.dir)
    from . import factory_move, store_door_switch

    def go():
        if op == "join":
            return factory_move.join()
        return factory_move.back() if args.back else factory_move.move(args.repo or ())
    return store_door_switch.as_core(lambda: go())()            # the old core stops in it: it asks the server itself


def add_parser(sub):
    p = sub.add_parser("factory", help="the core (board, door, merge queue, store) in a Linux account of its own")
    fsub = p.add_subparsers(dest="factory_cmd", required=True)
    s = fsub.add_parser("move", help="freeze this home and pack what the core needs; then the administrator runs deploy/factory/switch.sh")
    s.add_argument("--back", action="store_true", help="end the freeze: before switch.sh, or after `switch.sh --back`")
    s.add_argument("--repo", action="append", metavar="DIR", help="a repository the core gets a copy of besides those whose merge queue is on (may repeat)")
    fsub.add_parser("join", help="this home finds the core (each person's unit runs it at its start)")
    fsub.add_parser("status", help="the core's sockets, its last update, its copies; exit 1 when something is wrong")
    s = fsub.add_parser("update", help="merged main of ccbridge becomes the version that the core and all commands run")
    s.add_argument("--back", action="store_true", help="the version before, when it knows the store as it is now")
    s = fsub.add_parser("repo", help="the core gets a copy of one more repository, which its merge queue works on")
    s.add_argument("dir", metavar="DIR")
    p.set_defaults(fn=cmd_factory)
