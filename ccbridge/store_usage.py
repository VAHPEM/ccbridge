# -*- coding: utf-8 -*-
"""What a job used, as events of the kind `usage` (docs/design/STORE.md 2.1; step 6c), written in the transaction that ends the job: one for each
of its sessions and each model there, from `usage.models` that `jobtokens.measure` puts into the result (`of_session`, `split`).

- **Once**: `ref` = "usage:<job>:<session>:<model>". An end told twice, by hand or from the spool, finds them there; so does a signed end after `lost`.
- **A continued session** is another job's: that one writes its own share only, so the sum over the rows is what was spent.
- `work_ms` (from the job's start to its end) and `wait_ms` (its task stood waiting for a hold) are the job's, so they stand in its first row only."""
import hashlib
import os

from . import jobscan

MOST = 200                      # rows of one job


def of_session(recs, msgs=None, cum=-1, base=None, mine=None):
    """{model: [in, cache write, cache read, out, usd or None]} of this job's share of one session, counted as `jobtokens._session` does: `msgs`, the
    messages by their transcripts, or without them `recs`: the running total of `recs[cum]` less the one before the job (`base`), and what came after.
    `mine`: this job's cost there; what no model is named for goes to the one with the most tokens, so the rows add up to it."""
    out = {}

    def add(model, c, usd):
        have = out.setdefault(jobscan._model_id(model) if isinstance(model, str) and model else "unknown", [0, 0, 0, 0, None])
        have[:4] = [a + b for a, b in zip(have, c)]
        have[4] = have[4] if usd is None else (have[4] or 0.0) + usd
    if msgs is not None:
        for v in msgs:
            add(v[1], v[2], jobscan.price(v))
        return out
    if cum >= 0:
        costs, models = (base[2], base[3]) if base else ({}, {})
        for m, c in recs[cum].models.items():
            usd = recs[cum].costs.get(m)
            add(m, [max(0, a - b) for a, b in zip(c, models.get(m, (0, 0, 0, 0)))], None if usd is None else max(0.0, usd - costs.get(m, 0.0)))
    for r in recs[max(cum, 0):]:
        later = [v for v in r.msgs.values() if v[0] >= (r.result[3] if r.result else 0)]
        if r.result and r.result[1] is None:        # an older Claude Code: one sum, of the model that spoke last
            add(max(r.msgs.values(), key=lambda v: v[0])[1] if r.msgs else None, r.result[2], None)
        for v in later:
            add(v[1], v[2], jobscan.price(v))
    rest = (mine or 0.0) - sum(c[4] or 0.0 for c in out.values())
    if out and rest > 1e-9:
        most = max(out.values(), key=lambda c: sum(c[:4]))
        most[4] = (most[4] or 0.0) + rest
    return out


def split(sessions, local=False):
    """[{"session", "model", "in", "cached", "out", "usd"}] of {session: {model: [in, cache write, cache read, out, usd or None]}}, the largest first."""
    out = [{"session": s[4:] if s.startswith("sid:") else os.path.basename(s), "model": m, "in": c[0] + c[1], "cached": c[2], "out": c[3], "usd": 0.0 if local else c[4]}
           for s, by in sessions.items() for m, c in by.items() if sum(c[:4]) or c[4]]
    return sorted(out, key=lambda r: (-(r["in"] + r["cached"] + r["out"]), r["session"], r["model"]))[:MOST]


def _int(v):
    return v if type(v) is int and 0 <= v < 1 << 62 else None


def _usd(v):
    return round(v, 6) if type(v) in (int, float) and 0 <= v < 1e6 else None


def _role(tx, row):
    d = tx.one("SELECT review_of FROM tasks WHERE id = %(id)s", {"id": row["task_id"]}) if row["task_id"] else None
    return "reviewer" if d and d["review_of"] else "builder"


def write(tx, row, usage, ended=None):
    """The rows of the job `row` (locked: its id, task_id, doc). `usage`: its result's, or None. `ended`: when it ended (None: now)."""
    got = usage.get("models") if isinstance(usage, dict) else None
    rows = {}
    for r in got[:MOST] if isinstance(got, list) else ():
        if isinstance(r, dict) and isinstance(r.get("session"), str) and isinstance(r.get("model"), str):
            key = f"usage:{row['id']}:{r['session']}:{r['model']}"
            rows.setdefault(key if len(key) <= 300 else key[:200] + hashlib.sha256(key.encode("utf-8", "replace")).hexdigest(), r)
    if not rows:
        return
    have = {r["ref"] for r in tx.all("SELECT ref FROM events WHERE ref = ANY(%(refs)s)", {"refs": list(rows)})}
    if have:                    # told before: what was counted then stays, a later look adds nothing
        return
    task = tx.one("SELECT repo, plan_id FROM tasks WHERE id = %(id)s", {"id": row["task_id"]}) or {} if row["task_id"] else {}
    at = tx.one("SELECT at, (extract(epoch FROM at - claimed) * 1000)::bigint AS ms FROM jobs, coalesce(%(at)s::timestamptz, now()) at WHERE id = %(id)s",
                {"id": row["id"], "at": ended})
    role, waited, first = _role(tx, row), row["doc"].get("waited_ms"), True
    for ref, r in rows.items():
        more = {"work_ms": max(0, at["ms"]) if at["ms"] is not None else None, "wait_ms": _int(waited)} if first else {}
        tx.event("usage", role, f"{r['model'][:80]}: {_int(r.get('in')) or 0} in, {_int(r.get('cached')) or 0} from the cache, {_int(r.get('out')) or 0} out",
                 ref=ref, at=at["at"], job_id=row["id"], task_id=row["task_id"], model=r["model"][:200], tokens_in=_int(r.get("in")),
                 tokens_cached=_int(r.get("cached")), tokens_out=_int(r.get("out")), cost_usd=_usd(r.get("usd")), **more, **task)
        first = False
