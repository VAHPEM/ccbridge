# -*- coding: utf-8 -*-
"""The schema of a REQ's decision rule (rule.json, docs/design/EUREKA.md "Contracts"): pure checks and defaults, no file and no store.
`eureka_store` and `orch_reqs` re-export it."""
import math
import re

RULE_KEYS = {"primary", "guardrails", "min_runs_per_arm", "arms", "baseline_arm", "confidence", "seed", "task_set",
             "method", "max_runs_per_arm", "looks", "hypotheses"}
METHODS = ("stats", "judgment")     # judgment: e.g. two prototypes shown to Ve; the verdict is the judge's choice
_PCT = re.compile(r"[0-9]+(\.[0-9]+)?%")


def _int(v):
    return not isinstance(v, bool) and isinstance(v, int)


def _amount(v, what):
    if isinstance(v, str):
        return [] if _PCT.fullmatch(v) else [f"{what} must be a number or \"<n>%\""]
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
        return [f"{what} must be a number >= 0 or \"<n>%\""]
    return []


def _metric(m, what, amount_key):
    if not isinstance(m, dict):
        return [f"{what} must be an object"]
    probs = []
    if not isinstance(m.get("metric"), str) or not m["metric"].strip():
        probs.append(f"{what}.metric must be a name")
    if m.get("direction") not in ("lower", "higher"):
        probs.append(f"{what}.direction must be lower or higher")
    probs += _amount(m.get(amount_key), f"{what}.{amount_key}")
    extra = set(m) - {"metric", "direction", amount_key}
    if extra:
        probs.append(f"{what}: unknown keys {', '.join(sorted(extra))}")
    return probs


def _hypotheses(h):
    if not isinstance(h, list) or not h:
        return ["hypotheses must be a non-empty list of {id, text, kept, why}"]
    probs, ids = [], set()
    for i, x in enumerate(h):
        w = f"hypotheses[{i}]"
        if not isinstance(x, dict):
            probs.append(f"{w} must be an object")
            continue
        if set(x) != {"id", "text", "kept", "why"}:
            probs.append(f"{w} must have exactly the keys id, text, kept, why")
        if not isinstance(x.get("id"), str) or not x["id"].strip() or x["id"] in ids:
            probs.append(f"{w}.id must be a unique name")
        ids.add(x.get("id") if isinstance(x.get("id"), str) else None)
        for k in ("text", "why"):
            if not isinstance(x.get(k), str) or not x[k].strip():
                probs.append(f"{w}.{k} must be a text")
        if not isinstance(x.get("kept"), bool):
            probs.append(f"{w}.kept must be true or false")
    if not probs and not any(x["kept"] for x in h):
        probs.append("hypotheses: at least one must be kept")
    return probs


def _runs(rule):
    """min_runs_per_arm, max_runs_per_arm (default min), looks (default [max]): ints, min <= max, looks strictly
    ascending in [min, max], the last == max."""
    n = rule.get("min_runs_per_arm")
    if not _int(n) or n < 2:
        return ["min_runs_per_arm must be an integer >= 2"]
    mx = rule.get("max_runs_per_arm", n)
    if not _int(mx) or mx < n:
        return [f"max_runs_per_arm must be an integer >= min_runs_per_arm ({n})"]
    looks = rule.get("looks", [mx])
    if not (isinstance(looks, list) and looks and all(_int(x) for x in looks)):
        return ["looks must be a non-empty list of integers"]
    probs = []
    if any(b <= a for a, b in zip(looks, looks[1:])):
        probs.append("looks must be strictly ascending")
    if any(not n <= x <= mx for x in looks):
        probs.append(f"looks must each be in [min_runs_per_arm, max_runs_per_arm] = [{n}, {mx}]")
    if looks[-1] != mx:
        probs.append(f"the last look must be max_runs_per_arm ({mx})")
    return probs


def rule_defaults(rule) -> dict:
    """The rule with the Round 2 defaults filled in: method stats, max_runs_per_arm = min, looks = [max]."""
    r = dict(rule)
    r.setdefault("method", "stats")
    if "min_runs_per_arm" in r:
        r.setdefault("max_runs_per_arm", r["min_runs_per_arm"])
        r.setdefault("looks", [r["max_runs_per_arm"]])
    return r


def check_rule(rule) -> list:
    """Pure schema check of rule.json (docs/design/EUREKA.md, spec Round 2); [] = valid. method judgment: the
    stats keys (primary, min_runs_per_arm, seed, task_set) are optional, checked when present."""
    if not isinstance(rule, dict):
        return ["the rule must be a JSON object"]
    probs = [f"unknown key {k}" for k in sorted(set(rule) - RULE_KEYS)]
    method = rule.get("method", "stats")
    if method not in METHODS:
        probs.append("method must be stats or judgment")
    stats = method != "judgment"
    if stats or "primary" in rule:
        probs += _metric(rule.get("primary"), "primary", "min_effect")
    g = rule.get("guardrails", [])
    if not isinstance(g, list):
        probs.append("guardrails must be a list")
    else:
        for i, x in enumerate(g):
            probs += _metric(x, f"guardrails[{i}]", "max_regression")
    if stats or any(k in rule for k in ("min_runs_per_arm", "max_runs_per_arm", "looks")):
        probs += _runs(rule)
    arms = rule.get("arms")
    if not (isinstance(arms, list) and all(isinstance(a, str) and a.strip() for a in arms) and len(set(arms)) >= 2
            and len(set(arms)) == len(arms)):
        probs.append("arms must be a list of at least 2 distinct names")
    elif rule.get("baseline_arm") not in arms:
        probs.append("baseline_arm must be one of arms")
    c = rule.get("confidence", 0.95)
    if isinstance(c, bool) or not isinstance(c, (int, float)) or not 0 < c < 1:
        probs.append("confidence must be a number between 0 and 1")
    if (stats or "seed" in rule) and not _int(rule.get("seed")):
        probs.append("seed must be an integer")
    if (stats or "task_set" in rule) and (not isinstance(rule.get("task_set"), str) or not rule["task_set"].strip()):
        probs.append("task_set must be a name")
    probs += _hypotheses(rule.get("hypotheses"))
    return probs
