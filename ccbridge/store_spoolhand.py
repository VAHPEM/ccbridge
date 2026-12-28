# -*- coding: utf-8 -*-
"""The spool of a home that the core cannot read (docs/design/STORE.md 3.1 and 5.1): files whose runner is gone are handed in through the door by
that person's own program (`person_runner`), each second, oldest first.

The core judges a file as it judges one of its own folder (`store_spool.take`): the job's key, which only the job's runner had, proves it, and the
job must be the caller's. So nobody makes up an end, not for their own job either, and nobody hands in another person's. Its number is looked for
under the row's lock: handed in twice it counts once. The file goes only after the core has saved it. One that the core refuses stays where it is and is
said once (this program's log); `recover` takes its job for one that has an end (`store_spool.jobs_waiting`)."""
import contextlib
import os
import sys
import threading

from . import corehome, orch_ident, store, store_door_client, store_door_rights, store_door_runner, store_spool, store_tasks

EVERY = 1.0                 # s between two looks into the folder
_said = set()


def hand_in(job, n, data):
    """In the core: the text `data` of the spool's file `n` of `job` is in the store: now, or it was before. StoreError: refused."""
    if not isinstance(job, str) or type(n) is not int or not isinstance(data, str) or len(data) > store_spool.MAX:
        raise store.StoreError("refused: that is no file of the spool; nothing was changed")
    with store_tasks.transaction() as tx:
        row = tx.one(store_door_runner.ROW + " FOR UPDATE", {"id": job})
        if row is None:
            raise store.StoreError(f"refused: there is no job {job[:80]}; nothing was changed")
        who = orch_ident.acts_for()
        if who and row["person"] != who[1]:
            raise store.StoreError(f"refused: job {job} is {row['person']}'s, this caller works for {who[1]}; nothing was changed")
        try:
            rec, ref = store_spool.parsed(data, job, n, store_door_runner._key(tx, row)), f"spool:{job}:{n}"
            if tx.one("SELECT 1 AS x FROM events WHERE ref = %(ref)s", {"ref": ref}):
                return
            was, tx._actor = tx._actor, f"job {job}"        # whose word it is
            try:
                store_door_runner._write(tx, row, store_spool.apply(tx, row, rec, ref))
            finally:
                tx._actor = was
        except (store_spool.Bad, ValueError, KeyError, TypeError, AttributeError) as e:
            raise store.StoreError(f"refused: the spool's file {n} of job {job}: {e}; nothing was changed") from None


def send():
    """Hand in what lies in this home's spool. -> how many files went. `store.Down`: the core is away, all of it waits."""
    sent, held = 0, set()
    for job, n, name in store_spool.waiting():
        if job in held:
            continue
        try:
            data = store_spool.plain(store_spool.folder() / name, store_spool.MAX)[0].decode("utf-8")
            hand_in(job, n, data)
        except FileNotFoundError:                       # its runner has sent it after all
            continue
        except store.Down:
            raise
        except (store_spool.Bad, store.StoreError, OSError, ValueError) as e:
            held.add(job)                               # the later ones of that job keep their order
            if name not in _said:
                _said.add(name)
                print(f"spool: {store_spool.clean(name)} stays: {e}", file=sys.stderr, flush=True)
            continue
        with contextlib.suppress(FileNotFoundError):
            os.unlink(store_spool.folder() / name)
        sent += 1
    return sent


def _round(done):
    away = False
    while not done.wait(EVERY):
        if not corehome.is_person():
            continue
        try:
            send()
            away = False
        except (Exception, SystemExit) as e:  # noqa: BLE001 - the thread goes on
            if not away:
                print(f"spool: {type(e).__name__}: {' '.join(str(e).split())[:300]}", file=sys.stderr, flush=True)
            away = True


def start(done):
    """The thread of `person_runner`; it ends when `done` is set."""
    threading.Thread(target=_round, args=(done,), name="spool", daemon=True).start()


store_door_client.wrap(globals())
