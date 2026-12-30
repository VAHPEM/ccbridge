# -*- coding: utf-8 -*-
"""The notes that a card's model is owed back (docs/design/STORE.md 2.2 "A time slot"; `card_slot` acts on them): one row of `kv` for a card,
`cardslot/<card>`, so there is never a second one.

    {"job", "task", "person", "host", "boot", "at", "n", "step", "next", "tries", "since", "why"}

- **Made by the claim**, in the transaction that gives the job the card (`owe`): there is no moment with a stopped model and no note.
- **Changed by who saw it last** (`put`): `n` counts the changes, and a change that names an older one does nothing. Two who bring a model back at once
  so start it once.
- **While it is there nobody gets the card**, also after the job's end, nor `local model` when that is the card's model: `holdroom.closed` is what
  each claim and each look at the room leaves alone.
- **Who may** change it: the job's runner, its person, and once the job holds nothing more or the machine was restarted, anybody's `tick`: the model is everybody's. The row
  itself is the core's; nobody writes it at the door but through here."""
import json

from . import bootinfo, store, store_door_rights, store_holds, store_kv, store_tasks

HEAD = "cardslot/"
STEPS = ("owed", "stopping", "stopped", "starting")
MAY = ("step", "next", "tries", "since", "why")


def notes():
    """{card: note}; in a page of the board asked once. No question at all while config `card_models` is empty: the caller sees to that."""
    return store_holds.once("slots", lambda: {k[len(HEAD):]: d for k, d in store_kv.under(HEAD).items()})


def _of(tx):
    return {r["key"][len(HEAD):]: json.loads(r["doc"]) for r in tx.all("SELECT key, doc::text AS doc FROM kv WHERE starts_with(key, %(b)s)", {"b": HEAD})}


def _boot():
    """The kernel's name for this start of the machine; "": it has none (macOS), then no note is ever `restarted`."""
    return (bootinfo._proc("sys/kernel/random/boot_id") or "").strip()


def restarted(note):
    """This machine began anew since the claim: no process of the job can be left. Not by the clock, which may be set back."""
    return note["host"] == store.host() and bool(note.get("boot")) and _boot() not in ("", note["boot"])


def owe(tx, card, job_id, person):
    """In the claim's transaction, under its lock, where `holdroom.closed` left the card without a note."""
    doc = {"job": job_id, "person": person, "host": store.host(), "boot": _boot(), "n": 1, "step": "owed", "next": 0, "tries": 0}
    row = tx.one("SELECT task_id, extract(epoch FROM now())::float8 AS at FROM jobs WHERE id = %(id)s", {"id": job_id})
    tx.run("INSERT INTO kv (key, doc, version, updated) VALUES (%(k)s, %(d)s::jsonb, 1, now())",
           {"k": HEAD + card, "d": json.dumps(dict(doc, task=row["task_id"], at=row["at"]))})


def _sound(k, v):
    """What `step` can work with: another account may hand it in at the door."""
    if k in ("step", "why"):
        return isinstance(v, str) and len(v) <= 300 and (k == "why" or v in STEPS)
    return type(v) in (int, float) and 0 <= v < 1e11 and (k != "tries" or type(v) is int)


def put(tx, card, job_id, n, new):
    """The note of `job_id` on `card`, as its change `n` left it, gets the fields `new`; None strikes it. -> the note then ({}: struck);
    None: somebody else was faster, nothing was changed."""
    row = tx.one("SELECT doc::text AS doc FROM kv WHERE key = %(k)s FOR UPDATE", {"k": HEAD + card})
    old = json.loads(row["doc"]) if row else None
    if not old or (old["job"], old["n"]) != (job_id, n):
        return None
    if new is None:
        tx.run("DELETE FROM kv WHERE key = %(k)s", {"k": HEAD + card})
        return {}
    if not all(_sound(k, new[k]) for k in MAY if k in new):
        raise store.StoreError(f"refused: that is no change of the note of {card}; nothing was changed")
    doc = dict(old, **{k: new[k] for k in MAY if k in new}, n=n + 1)
    tx.run("UPDATE kv SET doc = %(d)s::jsonb, version = version + 1, updated = now() WHERE key = %(k)s", {"k": HEAD + card, "d": json.dumps(doc)})
    return doc


def move(card, job_id, n, new):
    """`put` for a command."""
    with store_tasks.transaction() as tx, store_door_rights.core(tx):
        row = tx.one("SELECT j.person, EXISTS (SELECT 1 FROM holds h WHERE h.job_id = j.id) AS holds FROM jobs j WHERE j.id = %(id)s", {"id": job_id})
        if row and row["holds"] and row["person"] != store_tasks._now.who:
            note = _of(tx).get(card)
            if note and note["job"] == job_id and restarted(note):
                store_holds.release(tx, job_id)     # nobody wrote its end; `ccb-helper` too starts nothing for others while the hold is there
                return put(tx, card, job_id, n, new)
            raise store.StoreError(f"refused: a job of {row['person']} still holds {card}; nothing was changed")
        return put(tx, card, job_id, n, new)


from . import store_door_client  # noqa: E402

store_door_client.wrap(globals())
