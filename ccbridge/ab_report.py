# -*- coding: utf-8 -*-
"""`ccbridge ab report`: what the tasks of each arm of an experiment took. It only reads.

A task counts for the arm it drew, also when it went to opus later (`model_route.escalated`): that is part of the arm's price. Per merged task:
- **rounds**: 1 + its candidates that were rejected + its reviews of which a finding became a problem;
- **findings above low**: high, medium or of unknown severity, that became problems (not skipped, not refuted);
- **hours**: from `task new` to the finish;
- **USD**: all its jobs and those of its reviews, at the list prices of `jobscan.PRICES`. A task with a job whose cost is not
  known has none: it is left out of the mean and counted.
Tasks that were given up, or still run, are counted beside it: an arm that merges less must not look cheaper."""
import datetime
import re
import statistics

from . import ab_experiment, jobs, jobtokens, model_route, model_table, tasks


def _findings(t):
    """(rounds that a review added, findings above low) of the task's reviews."""
    rounds = above = 0
    for rid, rec in (t.data.get("reviews") or {}).items():
        done = rec.get("findings") if isinstance(rec, dict) else None
        kept = [fid for fid, what in (done if isinstance(done, dict) else {}).items() if re.match(r"P\d", str(what))]
        if not kept:
            continue
        found = jobs.read_json(t.p("reviews") / rid / "findings.json", None)
        sev = {f.get("id"): f.get("severity") for f in found if isinstance(f, dict)} if isinstance(found, list) else {}
        rounds += 1
        above += sum(1 for fid in kept if sev.get(fid) != "low")
    return rounds, above


def _usd(t, reviews):
    """None when the cost of a job is not known."""
    total = 0.0
    for x in (t, *reviews):
        if any(u and u["total"] and u["usd"] is None for u in map(jobtokens.of_job, x.jobs)):
            return None
        total += (jobtokens.of_task(x) or {}).get("usd") or 0.0         # a session that two jobs shared counts once
    return total


def row(t, reviews):
    """The numbers of one merged task."""
    _nodes, events = model_route.graph(t)
    refused = sum(1 for e in events if isinstance(e, dict) and e.get("op") == "verify" and e.get("verdict") == "rejected")
    again, above = _findings(t)
    began, end = t.data.get("created_ts"), _epoch(t.data.get("finished"))
    return {"rounds": 1 + refused + again, "above": above, "usd": _usd(t, reviews),
            "hours": (end - began) / 3600 if end and isinstance(began, (int, float)) else None}


def _epoch(iso):
    """Seconds of `jobs.now_iso()`'s text, or None."""
    try:
        return datetime.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except (TypeError, ValueError):
        return None


def collect(ab):
    """{arm: {"assigned", "open", "given_up", "to_opus", "rows"}}."""
    out = {arm: {"assigned": 0, "open": 0, "given_up": 0, "to_opus": 0, "rows": []} for arm in ab["arms"]}
    every = tasks.all_tasks()
    for t in every:
        arm = next((a.get("arm") for a in ab_experiment.assignments(t.data) if a.get("experiment") == ab["name"]), None)
        if not isinstance(arm, str):
            continue
        got = out.setdefault(arm, {"assigned": 0, "open": 0, "given_up": 0, "to_opus": 0, "rows": []})
        got["assigned"] += 1
        models = [model_table.family(j.meta.get("model")) for j in t.jobs]
        got["to_opus"] += "sonnet" in models and "opus" in models[models.index("sonnet"):]
        if t.data.get("status") == "done" and (t.data.get("merged") or t.data.get("commit")):
            got["rows"].append(row(t, [r for r in every if r.data.get("review_of") == t.id]))
        else:
            got["given_up" if t.data.get("status") in tasks.FINAL else "open"] += 1
    return out


def _mean(rows, key, form):
    have = [r[key] for r in rows if r[key] is not None]
    if not have:
        return "-"
    return f"{form % statistics.mean(have)} (median {form % statistics.median(have)}" + (f", {len(have)} of {len(rows)} known)" if len(have) < len(rows) else ")")


def lines(ab):
    out = []
    for arm, got in collect(ab).items():
        rows = got["rows"]
        out.append(f"  {arm}: assigned {got['assigned']}, merged {len(rows)}, open {got['open']}, given up or not merged {got['given_up']}, "
                   f"went from sonnet to opus {got['to_opus']}")
        if rows:
            out.append(f"    per merged task, mean: rounds {_mean(rows, 'rounds', '%.1f')} · findings above low {_mean(rows, 'above', '%.1f')} · "
                       f"hours to the merge {_mean(rows, 'hours', '%.1f')} · USD with its reviews {_mean(rows, 'usd', '%.2f')}")
    return out
