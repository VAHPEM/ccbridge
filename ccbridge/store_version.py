# -*- coding: utf-8 -*-
"""A store that is older than this code (docs/design/STORE.md 2.3, "The order for a new version"). `store.check_version` lets every process work on the
versions `store.OLDEST` to `LATEST`; here is what needs more than the oldest: config `door`, whose rules are in the database since `store_schema_door.VERSION`."""
from . import config, store, store_door_switch, store_schema, store_schema_door

_known = {"ok": False}          # this core has seen that its store has what the door needs; a version never goes back


def fits(have=None):
    """Refuse a store that is too old for the door, in one sentence. `have`: its version, None: look."""
    if have is None:
        with store_door_switch.core_thread():
            c = store.open_connection("factory_read", wait=0)
            try:
                have = store.version_of(c)
            except store.client().Error as e:           # it went away after it let us in
                raise store._error(e, store.place()) from None
            finally:
                c.close()
    store.check_version(have)
    if have < store_schema_door.VERSION:
        raise store.StoreError(f"config door=on needs the store at version {store_schema_door.VERSION}, it is version {have}: ccbridge store migrate")


def known(anew=False):
    """For the core: `fits`, asked until it was true once."""
    _known["ok"] = _known["ok"] and not anew
    if not _known["ok"]:
        fits()
        _known["ok"] = True


def may_switch(updates):
    """`ccbridge config door=on`: refused, with nothing written, unless the store is seen to have what the door needs."""
    if store_door_switch.check_config(dict(config.load(), **updates)) == "on":
        fits()


def older(have):
    """The note about a store that this code runs on and could bring further; "": there is none."""
    if have >= store_schema.LATEST:
        return ""
    return f"version {have} works, this ccbridge knows {store_schema.LATEST}: ccbridge store migrate, once every process runs this code"


def doctor_rows(cfg, have, row):
    """An older store is a note; with config `door` on, one that is too old for it is a fault."""
    if older(have):
        row("INFO", "store version", older(have))
    if store_door_switch.switched(cfg):
        try:
            fits(have)
        except store.StoreError as e:
            row("FAIL", "store door", str(e))
