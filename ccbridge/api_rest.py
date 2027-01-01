# -*- coding: utf-8 -*-
"""When the API refuses the account or its key, not one request: the API rests, and tasks go on with the subscription (26 Dec 2026).

The kind of refusal comes from the job's relay as one of KINDS (`api_relay_bill.refusal`), so there is a rest only with a relay. `heard` is asked by
the job's guard (`apiday.Guard`): it writes the rest down and says why the job ends; the task is then queued again (`apiday.go_on`).

One record, `api_rest.json`: `kind`, `since` (the first refusal), `at` (the last one, and the record's name) and for the credit and the limit `next`. It
is a file with config `store` on, too: it belongs to the key, which lies encrypted in this ccbridge home and in no other, and a runner must
be able to write it while the server is away. Another home on the same account learns it from one refused job of its own.

While it rests, neither the share nor a job that starts takes the API (`closed`). A `--billing api` that somebody named is tried all the same.
- Credit used up, or a spend limit reached (one set in the Claude Console, or the usage tier's for a month): from `next` on one job may try. No claim is stored that could be left over: the job that tries says so in its meta (`api_try` = the
  record's `at`), and while such a job lives no other one tries. Refused: `next` is a day later. A 200: the rest is over.
- Key: until `ccbridge apikey set` stores one (or a named try gets a 200). `apikey set` and `config api_billing=true` end every rest."""
import contextlib
import datetime
import os
import time

from . import apikey, config, jobs

CREDIT, LIMIT, KEY, RIGHT = KINDS = ("credit", "limit", "key", "right")
DAILY = (CREDIT, LIMIT)                 # these come back by themselves: one job tries again after AGAIN_S
AGAIN_S = 24 * 3600
SAID = {CREDIT: "API credit used up", LIMIT: "API spend limit reached", KEY: "API key not valid or expired", RIGHT: "API key without the right or a workspace"}
# task.json / meta `billing_why` of what the rest sent to the subscription
WHY = {CREDIT: "API credit used up, tried again after a day: subscription",
       LIMIT: "API spend limit reached (Claude Console), tried again after a day: subscription",
       KEY: "API key not valid or expired, `ccbridge apikey set` stores a new one: subscription",
       RIGHT: "API key without the right or a workspace, `ccbridge apikey set` stores another: subscription"}


def _path():
    return config.home() / "api_rest.json"


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def read():
    """The record, None: the API does not rest. A broken one is none: one more refused job writes it anew."""
    r = jobs.read_json(_path(), None)
    ok = isinstance(r, dict) and r.get("kind") in KINDS and all(_num(r.get(k)) for k in ("since", "at", "next"))
    return r if ok else None


def _due(r):
    """The credit or the spend limit may be tried again. Also when the clock went back behind the refusal: else it could rest for ever."""
    return r["kind"] in DAILY and not r["at"] - 60 <= time.time() < r["next"]


def closed(r=None):
    """The record while a job that nobody named the API for may not take it, else None."""
    r = r or read()
    return r if r and (not _due(r) or _tried(r)) else None


def _tried(r):
    from . import apiday
    return any(m.get("api_try") == r["at"] and job.status(m) in jobs.ACTIVE for _, job, m in apiday.recent())


def _newer_key(began, key):
    """A key was stored since a relay read its own: what it says is about the old one. `key`: the file it read (`apikey.stamp`), so that no
    step of the clock matters. None, it saw no file: by the time `began`; a file's time in the future then proves nothing."""
    if key is not None:
        return apikey.stamp() not in (None, key)
    try:
        return began < os.stat(apikey.path()).st_mtime <= time.time() + 1
    except OSError:
        return False


def begin(kind, began, key=None):
    """The API refused a job whose relay read the key at `began`, from the file `key`. -> the new record; None: nothing
    new, a rest of this kind lasts already, or that key is no longer the stored one."""
    config.home().mkdir(parents=True, exist_ok=True)
    with jobs.locked(config.home() / "api_rest.lock"):
        was, now = read(), time.time()
        same = was and (was["kind"] == kind or not {was["kind"], kind} & set(DAILY))       # a credit is no spend limit: each says its own
        if _newer_key(began, key) or (same and not _due(was)):
            return None
        r = {"kind": kind, "since": was["since"] if same else now, "at": now, "next": now + AGAIN_S if kind in DAILY else 0}
        jobs.write_json(_path(), r)
        return r


def over(at=None):
    """The end of the rest (`at`: only of the record of that time). -> whether there was one. Without `at` it always takes the lock: a job
    may be writing down just now that the key before was refused."""
    if at is not None and read() is None:
        return False
    config.home().mkdir(parents=True, exist_ok=True)
    with jobs.locked(config.home() / "api_rest.lock"):
        r = read()
        if r is None or at not in (None, r["at"]):
            return False
        with contextlib.suppress(FileNotFoundError):
            os.unlink(_path())
        return True


def heard(job, relay, ended=False):
    """What the API said of the account to this job so far -> the kind it refused, or "". A refusal that only this job is known to have
    (`sure` false) counts when it was the last word before the job's end (`ended`), and puts nothing to rest. Never raises."""
    if relay is None:
        return ""
    try:
        tried = job.meta.get("api_try")
        if relay.good and tried:
            over(tried)
        kind, sure = relay.refused or ("", False)
        if kind and sure and (r := begin(kind, relay.began, relay.key)) and kind not in DAILY:
            _tell(r)
    except Exception as e:  # noqa: BLE001 - the job ends the same way; the next one that is refused writes it down
        print(f"the API's rest not kept: {type(e).__name__}: {e}")      # runner.log
        kind, sure = relay.refused or ("", False)
    return kind if sure or ended else ""


def _tell(r):
    from . import logs
    try:
        logs.write(f"{SAID[r['kind']]}: tasks use the subscription until you store a new key with `ccbridge apikey set`"
                   + (", made in a workspace" if r["kind"] == RIGHT else ""), level="warn", source="api", by="ccbridge", kind="needs-ve")
    except (logs.LogError, OSError):
        pass


# --- what people read -------------------------------------------------------------------------------------------------
def _at(ts):
    return datetime.datetime.fromtimestamp(ts).strftime("%d %b %H:%M")


def line():
    """One sentence for `apikey status`, the board and doctor; "" while the API does not rest."""
    r = read()
    if not r:
        return ""
    said = f"{SAID[r['kind']]} since {_at(r['since'])}: tasks use the subscription"
    if r["kind"] not in DAILY:
        return said + " until `ccbridge apikey set` stores a new key" + (" made in a workspace" if r["kind"] == RIGHT else "")
    return said + ("; the next API job tries again" if _due(r) else f"; next try {_at(r['next'])}")


def known(choice):
    """For somebody who names `--billing api` during a rest: a line, else ""."""
    said = line() if choice == "api" else ""
    return f"{said}. Tried all the same, as named; refused again, the task goes on with the subscription" if said else ""


# --- the usage limit of the subscription --------------------------------------------------------------------------------
class Walls:
    """`tick`: which queued tasks wait because a live job waits for a usage limit. The subscription and the API have
    limits of their own, and so has each Claude account (`accountlimit.behind`): a task waits only behind a job on its own."""

    def __init__(self, cfg, waits):
        self.cfg, self.key = cfg, None
        self.api, self.sub = ([w for w in waits if (w.get("billing") == "api") == api] for api in (True, False))

    def bills_api(self, d):
        """The task's next job would bill the API now: its choice, the day's room, no rest, a key that can be read."""
        from . import billing
        if billing.with_chrome(self.cfg, d)["billing"] != "api":
            return False
        if self.key is None:
            self.key = billing.read_key() is not None
        return self.key

    def of(self, t):
        """The usage limit task `t` waits for, or None."""
        if not self.api and not self.sub:
            return None
        from . import accountlimit
        mine = self.api if self.bills_api(t.data) else accountlimit.behind(self.sub, t.data.get("repo"))
        return max((w["usage"] for w in mine), key=lambda u: u["until"], default=None)
