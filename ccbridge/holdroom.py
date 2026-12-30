# -*- coding: utf-8 -*-
"""Holds with an amount (docs/design/STORE.md 2.2; config `store` on): what a resource can give, what a job wants of it, and the room that is
left once the older waiting jobs have theirs. Pure: `store_holds` has the rows, `resources` asks.

- **What is set up** stands in the config: `resources` {name: {"capacity": n, "unit": "MiB", "group": "card"}}, less what the local model always keeps
  there (`support_model_keeps` {name: n}). Both are fixed numbers, never a measured one: a pause that unloads the model changes nothing here.
  A name nobody set up has capacity 1.
- **A change of it waits** while somebody holds the resource (`settled`): raised under a job that holds the whole, a second one would join it; lowered
  under live holds, their sum would pass it.
- **What a job wants** is names, of resources or of groups (any one of the group), each with an amount. No amount (None): the whole of it, of a group the
  whole of one that is free, so a hold without a number shares with nobody, as before.
- **A time slot** (`slots`, config `card_models`; `card_slot`): an amount that no card has room for beside its model, but some card has without it. The
  job then holds the whole of that card, and all of `MODEL`, of which each job on the local model holds one: so neither runs while the other does, and
  the older one goes first, as for every other thing that is held."""
import re

ONE = {"capacity": 1, "unit": "piece", "group": None}
SHARED = "lab tools"                        # no `--hold` can name it: many jobs take one each, or one job takes the whole (`resources.needs`)
MODEL = "local model"                       # nor this one: each job with `--model local` takes one, a time slot on that model's card the whole
MANY = dict(ONE, capacity=1000000, unit="job")
CONTAINER, HELPED = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}\Z"), re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")


def unset(name):
    """What a resource is that nobody set up."""
    return MANY if name in (SHARED, MODEL) else ONE


class Hold(str):
    """A name with the amount it was given (`card=8000`)."""
    amount = None


def amounts(names):
    """{name: amount} of those that were given one."""
    return {str(n): n.amount for n in names if getattr(n, "amount", None)}


def shown(n):
    return f"{n}={n.amount}" if getattr(n, "amount", None) else n


def given(names):
    """The field of a task's data beside its `holds`, only where there is an amount."""
    got = amounts(names)
    return {"hold_amounts": got} if got else {}


def check_config(cfg, name_ok, single=()):
    """`config.validate`. `single`: names that other code looks for by themselves (a lab machine, Docker): a group must not hide one."""
    have, keeps = cfg.get("resources", {}), cfg.get("support_model_keeps", {})
    if not isinstance(have, dict) or not isinstance(keeps, dict):
        raise SystemExit("ccbridge: resources and support_model_keeps must be objects {name: ...}")
    for n, r in have.items():
        if not name_ok(n) or not isinstance(r, dict) or set(r) - set(ONE) or not _count(r.get("capacity")):
            raise SystemExit(f'ccbridge: resources: {n!r} needs a name of [a-z0-9-] and {{"capacity": a whole number > 0}}, with "unit" and "group" if wanted')
        if not isinstance(r.get("unit", ""), str) or r.get("group") is not None and (not name_ok(r["group"]) or r["group"] in have):
            raise SystemExit(f"ccbridge: resources: {n}: unit is a text, group a name of [a-z0-9-] that is no resource")
        if n in single and r.get("group"):
            raise SystemExit(f"ccbridge: resources: {n} belongs to no group: ccbridge must see by its name that a job holds it")
    for n, k in keeps.items():
        if n not in have or not _count(k) or k >= have[n]["capacity"]:
            raise SystemExit(f"ccbridge: support_model_keeps: {n!r} must be one of resources, with a whole number > 0 below its capacity")
    models = cfg.get("card_models", {})
    if not isinstance(models, dict):
        raise SystemExit("ccbridge: card_models must be an object {card: how its model is stopped and started}")
    for n, m in models.items():
        road = set(m) - {"local"} if isinstance(m, dict) else set()
        name = m[min(road)] if len(road) == 1 and road <= {"container", "helper"} else None
        if n not in keeps or not isinstance(name, str) or not (CONTAINER if road == {"container"} else HELPED).match(name) or type(m.get("local", True)) is not bool:
            raise SystemExit(f'ccbridge: card_models: {n!r} must be one of support_model_keeps, with {{"container": NAME}} or {{"helper": NAME}}, and '
                             '"local": false when `--model local` runs on another card')


def _count(n):
    return type(n) is int and 0 < n < 2 ** 31


def table(cfg):
    """{name: {"capacity", "unit", "group"}} of the resources that are set up."""
    keeps = cfg.get("support_model_keeps") or {}
    return {n: {**ONE, **r, "capacity": r["capacity"] - keeps.get(n, 0)} for n, r in (cfg.get("resources") or {}).items()}


def slots(cfg):
    """{card: {"full": its capacity without its model, "local": `--model local` runs on it}} of the cards whose model can step aside."""
    return {n: {"full": cfg["resources"][n]["capacity"], "local": m.get("local", True)} for n, m in (cfg.get("card_models") or {}).items()}


def closed(notes, have, cards):
    """{resource: its whole capacity}: what nobody gets while the models of the cards in `notes` are owed back (`store_slots`). `MODEL` too, when one of
    them is the local model: it may still run, and the way back may have to stop it once more."""
    out = {c: capacity(c, have) for c in notes}
    return dict(out, **{MODEL: MANY["capacity"]}) if any(cards.get(c, {}).get("local") for c in notes) else out


def slot_on(name, amount, have, cards, needs=()):
    """The cards on which `amount` of `name` is a time slot; [] when it is none: some member has the room beside its model, or nobody named one.
    `needs`: all that the job wants; one that runs on the local model gets no slot on that model's card."""
    ms = members(name, have) if amount and cards else []
    if any(capacity(m, have) >= amount for m in ms):
        return []
    return [m for m in ms if m in cards and cards[m]["full"] >= amount and not (MODEL in needs and cards[m]["local"])]


def touches(name, amount, have, cards, needs=()):
    """The resources that `amount` of `name` may take something of."""
    on = slot_on(name, amount, have, cards, needs)
    return on + [MODEL] * any(cards[m]["local"] for m in on) if on else members(name, have)


def settled(have, rows, held):
    """`have` as it counts now: a resource with a hold (`held`: names) stays as the store has it. `rows`: those of the table `resources`."""
    return dict(have, **{r["name"]: {"capacity": r["capacity"], "unit": r["unit"], "group": r["grp"]} for r in rows if r["name"] in held})


def members(name, have):
    """The resources that `name` stands for: those of a group, else itself."""
    return sorted(n for n, r in have.items() if r["group"] == name) or [name]


def capacity(name, have):
    return have.get(name, unset(name))["capacity"]


def need(names, amounts=None):
    """{name: amount, None for the whole}."""
    return {n: (amounts or {}).get(n) for n in names or ()}


def refusal(needs, have, cards=None):
    """Why a job with these `needs` could never start, or None."""
    for n, a in needs.items():
        ms = members(n, have)
        most = max((cards or {}).get(m, {}).get("full") or capacity(m, have) for m in ms)
        if slot_on(n, a, have, cards):
            if not slot_on(n, a, have, cards, needs):
                return f"{a} of {n} is a time slot, in which the local model stops: a job that runs on that model cannot have it"
        elif a and a > most:
            return f"{a} of {n} is more than there is: {most} {have.get(ms[0], ONE)['unit']}" + (" on one of them" if ms != [n] else "")
        if ms != [n] and (both := [m for m in ms if m in needs]):
            return f"{n} means any of {', '.join(ms)}: name {n} or {both[0]}, not both"
    return None


class Room:
    """What is free of each resource: its capacity less the live holds `held` [(resource, amount)], less what `keep` set aside. `want`: what is set
    up now (`table`), where a held resource in `have` still counts as before (`settled`). `cards`: `slots`."""

    def __init__(self, have, held=(), want=None, cards=None):
        self.have, self.want, self.used, self.kept, self.cards = have, have if want is None else want, {}, {}, cards or {}
        for r, a in held:
            self.used[r] = self.used.get(r, 0) + a

    def free(self, r):
        return capacity(r, self.have) - self.used.get(r, 0) - self.kept.get(r, 0)

    def fits(self, name, amount, needs=()):
        """The resource the claim would take for it: the fullest with room, or None. A time slot: the smallest card that nobody uses, nor its model.
        `needs` as for `slot_on`."""
        if on := slot_on(name, amount, self.have, self.cards, needs):
            got = [m for m in on if self.free(m) >= capacity(m, self.have) and (not self.cards[m]["local"] or self.free(MODEL) >= MANY["capacity"])]
            return min(got, key=lambda m: (self.cards[m]["full"], m)) if got else None
        got = [m for m in members(name, self.have) if self.free(m) >= (amount or capacity(m, self.have))]
        return min(got, key=lambda m: (self.free(m), m)) if got else None

    def keep(self, needs):
        """Set aside what an older waiting job needs. Without room for it: on the member that has the most left of those that are big enough for it.
        Nobody younger takes from that one, so what is free there only grows until the job fits. -> False, and nothing is set aside, for a job that
        can never start as things are set up."""
        if refusal(needs, self.want, self.cards):
            return False
        for name, amount in needs.items():
            if on := slot_on(name, amount, self.want, self.cards, needs):
                r = self.fits(name, amount, needs) or max(on, key=lambda m: (self.free(m), m))
                for x in [r] + [MODEL] * self.cards.get(r, {}).get("local", False):
                    self.kept[x] = self.kept.get(x, 0) + capacity(x, self.have)
                continue
            big = [m for m in members(name, self.want) if capacity(m, self.want) >= (amount or 1)]
            r = self.fits(name, amount) or max(big, key=lambda m: (self.free(m), m))
            self.kept[r] = self.kept.get(r, 0) + (amount or capacity(r, self.have))
        return True
