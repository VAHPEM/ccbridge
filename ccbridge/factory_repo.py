# -*- coding: utf-8 -*-
"""`ccbridge factory repo DIR`: the core gets a bare copy of one more repository (docs/design/STORE.md 3.2, "Repositories"). Both halves.

The person's (`hand`): a bundle of the branch and an order, in their folder of /srv/factory-in; then it waits for the core's answer. The core's (`look`, in
`factory_loops`): the order is the account's whose file it is, and counts when the store knows the repository and it is nobody's private one.
**Where the core pushes to** comes from the person too, so it must be a host reached by ssh: a path or another protocol would be opened as the core.
The key that it pushes with is made for this one copy; its public half is in `repos/index.json`. Standard library only."""
import contextlib
import json
import os
import re
import stat
import time
from pathlib import Path

from . import boardpeople, config, corehome, factory_core, jobs, mergeq_bare, mergeq_hand, repoaddr, repoid, store, store_factory

ORDER = "new-copy.json"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}\Z")
KEY = re.compile(r"[0-9a-f]{12}\Z")
SSH = re.compile(r"(?:ssh://[A-Za-z0-9_.][A-Za-z0-9_.@:-]*/|[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]*:)[A-Za-z0-9_~./-]+\Z")
WAIT = 120.0
_seen = {}                      # account -> the last order looked at


class Refused(Exception):
    """Why the core takes no copy."""


# --- the person's half ----------------------------------------------------------------------------------------------------
def hand(path, say=print):
    from . import factory_move, worktree
    if not corehome.is_person():
        raise store.StoreError("the core has no account of its own here: the merge queue works in the checkout itself, nothing to hand over")
    real = repoaddr.top(path)
    if not os.path.isdir(os.path.join(real, ".git")):
        raise store.StoreError(f"{path} is no main checkout of a repository")
    rid = repoid.meet(real)
    index = Path(mergeq_hand.COPIES) / "index.json"
    if rid in jobs.read_json(index, {}):
        say(f"the core has a copy of {repoid.name(real)} already")
        return 0
    branch, head = factory_move._branch(real)
    origin, name = factory_move.origin_of(real), repoid.name(real)
    if not NAME.match(name):
        raise store.StoreError(f"{name} cannot be the name of a copy (letters, digits, '.', '_', '-'): nothing was changed")
    if origin and not SSH.match(origin):
        say(f"the core will not push it: {origin} is no address that is reached by ssh")
        origin = ""
    n = f"{time.time_ns()}"
    mergeq_hand.bundle(real, head, mergeq_hand.folder() / "repo.bundle", mergeq_bare.HAND + "repo")
    p = mergeq_hand.folder() / ORDER
    corehome.write_open(p, {"n": n, "key": rid, "name": name, "branch": branch, "head": head, "origin": origin}, 0o640)
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        d = jobs.read_json(index, {})
        said = d.get("answers", {}).get(mergeq_hand.account(), {})
        if said.get("n") == n:
            if not said.get("ok"):
                raise store.StoreError(f"refused by the core: {said.get('text')}")
            say(said["text"])
            worktree.git(["update-ref", "-d", mergeq_bare.HAND + "repo"], real, check=False)
            return 0
        time.sleep(0.5)
    raise store.StoreError("the core has not answered: is it up (`ccbridge factory status`)? The order stays, it is taken up when the core is there")


# --- the core's half --------------------------------------------------------------------------------------------------------
def _order(account):
    try:
        fd = os.open(Path(mergeq_bare.IN) / account / ORDER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    with os.fdopen(fd, encoding="utf-8", errors="replace") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != corehome.uid_of(account) or st.st_size > 5000:
            return None
        try:
            d = json.loads(fh.read(5000))
            return {k: str(d[k])[:1000] for k in ("n", "key", "name", "branch", "head", "origin")}
        except (ValueError, KeyError, TypeError):
            return None


def take(person, account, d):
    """The copy that `d` asks for. -> what to say; `Refused`."""
    if not KEY.match(d["key"]) or not NAME.match(d["name"]) or not factory_core.BRANCH.match(d["branch"]) or ".." in d["branch"] or not mergeq_bare.HEX.match(d["head"]):
        raise Refused("that is no order for a copy")
    if d["origin"] and not SSH.match(d["origin"]):
        raise Refused(f"{d['origin']!r} is no address that is reached by ssh")
    table = mergeq_bare.table()
    if d["key"] in table:
        return "the core has a copy of it already"
    with store.reader() as r:
        if not store_factory.may_hand(r, d["key"]):
            raise Refused("the store does not know that repository, or it is private to one person: everybody here can read the core's copies. A private one is merged in "
                          "its owner's own clone, with its merge queue off")
    had, name, n = {r["dir"].lower() for r in table.values()}, f"{d['name']}.git", 2
    while name.lower() in had or name.lower() == "ccbridge.git" or (config.home() / "repos" / name).exists():
        name, n = f"{d['name']}-{n}.git", n + 1
    p = mergeq_bare._fetch_file(account, "repo")
    try:
        factory_core.bare(name, p, d["branch"], d["origin"], ref=mergeq_bare.HAND + "repo", head=d["head"])
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(p)
    key = factory_core.deploy_key(name) if d["origin"] else ""
    factory_core.write_table(dict(table, **{d["key"]: {"dir": name, "branch": d["branch"], "origin": d["origin"], "path": ""}}))
    return f"the core has a copy: {name}" + (f". It pushes to {d['origin']} with this key, which must have write access there: {key}" if key else "; it is pushed nowhere")


def look():
    """One look of the core's loop."""
    for person, account in boardpeople.accounts().items():
        d = _order(account)
        if d is None or _seen.get(account) == d["n"]:
            continue
        done = factory_core.answers().get(account, {})
        if done.get("n") != d["n"]:
            try:
                said = {"ok": True, "text": take(person, account, d)}
            except store.Down:
                raise                                   # asked again
            except (Refused, mergeq_bare.Refused, store.StoreError, OSError) as e:
                said = {"ok": False, "text": " ".join(str(e).split())[:500]}
            factory_core.answer(account, dict(said, n=d["n"]))
        _seen[account] = d["n"]
