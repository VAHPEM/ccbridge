# -*- coding: utf-8 -*-
"""What runs for one person, as one program that a user service can hold (`python -m ccbridge.person_runner`; docs/design/STORE.md 5.1, "What runs
for a person, as built"; the unit's template: deploy/person/factory-runner.service). It is that person's terminal server (`term_server`: the same
socket, the same lock), which takes over in its process what the board's process does for its own home today:

- the round that ends a pause and brings back what it held (`pause_step.start_loop`);
- `recover` after a restart of the machine (`_recover`), again until this restart is settled: the core may come up much later than this program;
- a card's model that a killed runner of this person left stopped (`card_slot.start_loop`): no other account sees what is left of the job;
- the slow round that starts this person's queued tasks when there is room (`queue_round.start_loop`);
- when the core has an account of its own: the spool of this home, which the core cannot read (`store_spoolhand`), what its boxed workers read of the
  tasks (`store_public.keep`), and the end of the tasks that it
  merged (`mergeq_hand`), and the sums of this home for the People page and its alerts, whose notices it shows (`people_sums`).

So it takes the place of a process and adds none. It is for a home whose board does not run in the same home: there the board starts the terminal
server itself, and whoever comes second is refused with the exit status `REFUSED`, which the unit does not start again.

It ends without the panes and the jobs: each has a process of its own. Nothing here installs or starts a unit. Standard library only."""
import contextlib
import os
import signal
import sys
import threading

from . import autostart_linux, bootinfo, card_slot, config, graphserver, mergeq_hand, orch_base, pause_step, people_sums, queue_round, recover, store_public, store_spoolhand, term_server

REFUSED = 3                             # the exit status of a start that would be refused again right away
AGAIN, SLOWEST = 60.0, 600.0            # s between two passes of `recover` while something of this restart is open


def _ended(pid):
    """Has our child `pid` ended (it is then no zombie)? None: there is none."""
    if pid is None:
        return True
    with contextlib.suppress(ChildProcessError):
        return os.waitpid(pid, os.WNOHANG)[0] == pid
    return True


def _recover(done):
    """One pass at a time, in a process of its own (`recover.spawn_boot`): a stop of this program cuts none in the middle of a start."""
    child, pause = None, AGAIN
    while True:
        if _ended(child):
            child = recover.spawn_boot()                    # None: settled, or switched off
        if done.wait(pause):
            return
        pause = min(SLOWEST, pause * 2)


def _newer(done, every=3.0):
    """The core runs another version now (`factory update` moved the link): this program ends, its unit starts the new one. Panes and jobs go on."""
    from . import corehome
    link = config.repo_root().parent / "ccbridge"
    while not done.wait(every):
        if corehome.is_person() and link.is_symlink() and os.path.realpath(link) != os.path.realpath(config.repo_root()):
            print("the core runs another version of ccbridge: starting again with it", file=sys.stderr, flush=True)
            os.kill(os.getpid(), signal.SIGTERM)
            return


def loops():
    """Once the socket is ours. -> an Event: set it to end the round of `recover`."""
    term_server._loops()
    pause_step.start_loop()
    done = threading.Event()
    store_spoolhand.start(done)
    mergeq_hand.start(done)
    card_slot.start_loop(done)
    queue_round.start_loop(done)
    people_sums.start(done)
    threading.Thread(target=store_public.keep, args=(done,), name="public", daemon=True).start()
    threading.Thread(target=_newer, args=(done,), name="newer", daemon=True).start()
    if config.load().get("recover_after_boot", True) and bootinfo.boot_ts() is not None:
        threading.Thread(target=_recover, args=(done,), name="recover", daemon=True).start()
    return done


def main(argv):
    if argv:
        print("usage: python -m ccbridge.person_runner", file=sys.stderr)
        return 2
    try:
        orch_base.refuse_inside_worker()
        for k in autostart_linux.SERVICE_VARS:              # systemd's words for this process alone: a pane inherits none of them
            os.environ.pop(k, None)
        graphserver.run(term_server.make_handler(config.expand(config.load()["beacon_runs"])), loops)
    except (SystemExit, orch_base.OrchestratorError) as e:
        if isinstance(e, SystemExit) and not isinstance(e.code, str):
            raise
        print(e, file=sys.stderr)                           # another one serves this home, or this system has no such socket
        return REFUSED
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
