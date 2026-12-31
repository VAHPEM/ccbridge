# -*- coding: utf-8 -*-
"""What `test_people_sums_*.py` share: the documents that a person's own program hands in, and the rows they become."""
import json
import time

from ccbridge import store_sums

M = 1_000_000


def use(tokens=1000, rid="", name="other", at=None, **more):
    at = time.time() if at is None else at
    row = [time.strftime("%Y-%m-%d"), rid, name, "claude-opus-5-6", tokens, 0, 0, 0, 1.5]
    return dict({"at": at, "rows": {d: [row] for d in store_sums.DAYS}, "hours": {"0": tokens}, "changes": {"t-1": [2.5, 1]}}, **more)


def now(limits=(), disk=(1, 10)):
    return {"at": time.time(), "limits": [list(x) for x in limits], "disk": list(disk)}


def rows(db):
    return {(p, k): json.loads(d) for p, k, d in db.admin("SELECT person, kind, doc::text FROM people_sums")}
