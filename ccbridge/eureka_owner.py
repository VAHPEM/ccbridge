# -*- coding: utf-8 -*-
"""Who owns a REQ (G-13 design "Owner"): the identity of the orchestrator that ran `req new` (`orch_ident`), written
once into req.json under `reqs_lock` and never changed (`eureka_store.transition` refuses it). `None` = the shared
Eureka (a caller without identity, and every REQ written before the field existed). Owner is NO privilege on the
Factory side (`req ack` / `reply` / `cancel` stay open to any Factory caller): app names are self-declared.

`--owner NAME` on `req new` is an alias of the global `--as` (same argparse dest; `normalise` is its type), so
`orch_ident.set_as` validates it. Under a pane, the pane's ancestry is the identity: a claim there is refused, not
silently ignored, so an orchestrator never believes it filed a REQ for someone else."""
import argparse
import re

from . import orch_ident
from .eureka_ids import valid_owner, of_owner  # noqa: F401 - one definition: an owner -> its Eureka pane id (7 or e:<owner>)
from .orch_base import OrchestratorError

BARE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def normalise(name):
    """argparse `type` of `--owner` / `--as`: a bare `<name>` -> one's own chat `app:<name>` (with the caller's person in front when
    that is not the first); anything else unchanged (`set_as` then accepts `app:<name>` or refuses, exit 2)."""
    if not isinstance(name, str) or not BARE_RE.match(name):
        return name
    try:
        return orch_ident.join(orch_ident.person(), f"app:{name}")
    except Exception as e:  # noqa: BLE001 - whose process this is cannot be told: never the first person's name
        raise argparse.ArgumentTypeError(str(e)) from None


def owner_of(r):
    """A REQ's owner, or None (shared). Old REQs without the key read as None."""
    return (r.get("owner") or None) if isinstance(r, dict) else None


def owner_for_new(claimed=None):
    """The owner `req new` writes: the caller's pane (`<repo>/p<N>`) or app (`app:<name>`) identity, else None.
    `claimed`: the `--owner` / `--as` value given on the command line; under a pane it is refused (exit 2). A Eureka
    pane (`<repo>/eureka`) owns nothing (`eureka_role.gate` refuses its `req new` anyway). An identity `of_owner`
    cannot map (a repo folder with '#' or a control character) also gets None: the shared Eureka takes the REQ."""
    me, _repo, src = orch_ident.whoami()
    if src == "pane" and claimed:
        raise OrchestratorError(f"refused: --owner / --as {claimed!r} under a pane: a pane's owner comes from the "
                                f"pane ({me}); run `req new` without it")
    if not orch_ident.valid(me) or not valid_owner(me):
        return None
    return me


def mine(reqs):
    """`req list --mine`: the REQs whose owner is the caller's identity (none for a caller without one)."""
    me = orch_ident.identity()
    if not orch_ident.valid(me):
        return []
    return [r for r in reqs if owner_of(r) == me]
