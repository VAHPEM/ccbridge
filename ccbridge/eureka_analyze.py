# -*- coding: utf-8 -*-
"""Eureka's experiment analysis: runs.jsonl + a locked rule -> analysis.json (pure, standard library only).

The rules are `docs/design/EUREKA.md` `### Analysis rules`. Callers: `orch_reqs._analyze(rule, runs_text)` =
`analyze(rule, parse_runs(runs_text))`. Nothing here touches a file, the clock or the environment, so the same rule
and runs give a byte-identical `json.dumps(analysis, sort_keys=True)`.

Sequential looks: the rule declares `looks` (ascending per-arm run counts, the last == `max_runs_per_arm`). The data
are analysed only at a declared look: at the largest look <= the smallest per-arm run count (runs.jsonl lines), each
arm cut to that many runs, the same (task, run) cells in every arm (shared tasks first, then by run index; never by line
order); extra runs are ignored and named in `reasons`. A rule with neither `max_runs_per_arm` nor `looks` has one final
look at all its data (no cut). Before the first look no per-arm verdict is reported. Stopping only at declared looks is
the point: peeking after every run and stopping at the first "significant" result inflates the false-positive rate
far beyond 1 - confidence. At a non-final look an undecided arm suggests "continue" (run on to the next look); adopt /
reject only when decisive there; at the final look undecided means "inconclusive". A/A never adopts at any look.
Relative amounts ("10%") are taken against |baseline mean|; a baseline mean of exactly 0 leaves them undefined, which
never adopts (inconclusive, named in `reasons`). Overflowing metric values raise ValueError.
`method` "judgment" rules are not analysed here (the caller checks; analyze refuses them).
"""
import hashlib
import json
import math
import random
import statistics

DEFAULT_CONFIDENCE = 0.95
N_BOOT = 2000
DIRECTIONS = ("lower", "higher")


# ---------------------------------------------------------------- input

def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def parse_runs(text):
    """runs.jsonl text -> list of run dicts `{"arm", "task", "run", "metrics"}`; blank lines are skipped.

    Lines are split on "\n" (a trailing "\r" is dropped) only, so a raw U+2028 inside a JSON string stays in its line.
    Raises ValueError naming the 1-based line for a malformed line (not JSON, not an object, a missing or mistyped
    field, a non-finite or boolean metric value)."""
    runs = []
    for no, line in enumerate(text.split("\n"), 1):  # \n (and \r\n) only: not U+2028 & co. (str.splitlines)
        line = line[:-1] if line.endswith("\r") else line
        if not line.strip():
            continue
        try:
            doc = json.loads(line)
        except ValueError as e:
            raise ValueError("runs line %d: not JSON (%s)" % (no, e)) from None
        if not isinstance(doc, dict):
            raise ValueError("runs line %d: not a JSON object" % no)
        for key in ("arm", "task"):
            if not isinstance(doc.get(key), str) or not doc[key].strip():
                raise ValueError("runs line %d: %r must be a non-empty string" % (no, key))
        run = doc.get("run")
        if not isinstance(run, int) or isinstance(run, bool):
            raise ValueError("runs line %d: 'run' must be an integer" % no)
        metrics = doc.get("metrics")
        if not isinstance(metrics, dict) or not metrics:
            raise ValueError("runs line %d: 'metrics' must be a non-empty object" % no)
        for name, value in metrics.items():
            if not _is_number(value):
                raise ValueError("runs line %d: metric %r must be a finite number" % (no, name))
        runs.append({"arm": doc["arm"], "task": doc["task"], "run": run, "metrics": dict(metrics)})
    return runs


def _amount(value, what):
    """number or "<n>%" -> (float, relative: bool); negative or malformed -> ValueError."""
    if isinstance(value, str) and value.strip().endswith("%"):
        try:
            num = float(value.strip()[:-1])
        except ValueError:
            raise ValueError("rule: %s %r is not a number or '<n>%%'" % (what, value)) from None
        rel = True
    elif _is_number(value):
        num, rel = float(value), False
    else:
        raise ValueError("rule: %s %r is not a number or '<n>%%'" % (what, value))
    if not math.isfinite(num) or num < 0:
        raise ValueError("rule: %s %r must be >= 0" % (what, value))
    return (num / 100.0 if rel else num), rel


def _check_rule(rule):
    """The rule.json schema (EUREKA.md `## Contracts`); ValueError names the first fault."""
    if not isinstance(rule, dict):
        raise ValueError("rule: not an object")
    p = rule.get("primary")
    if not isinstance(p, dict) or not isinstance(p.get("metric"), str) or not p["metric"]:
        raise ValueError("rule: primary.metric missing")
    if p.get("direction") not in DIRECTIONS:
        raise ValueError("rule: primary.direction must be lower or higher")
    _amount(p.get("min_effect"), "primary.min_effect")
    guards = rule.get("guardrails", [])
    if not isinstance(guards, list):
        raise ValueError("rule: guardrails must be a list")
    for g in guards:
        if not isinstance(g, dict) or not isinstance(g.get("metric"), str) or not g["metric"]:
            raise ValueError("rule: a guardrail lacks its metric")
        if g.get("direction") not in DIRECTIONS:
            raise ValueError("rule: guardrail %s direction must be lower or higher" % g["metric"])
        _amount(g.get("max_regression"), "guardrail %s max_regression" % g["metric"])
    mr = rule.get("min_runs_per_arm")
    if not isinstance(mr, int) or isinstance(mr, bool) or mr < 2:
        raise ValueError("rule: min_runs_per_arm must be an integer >= 2")
    arms = rule.get("arms")
    if (not isinstance(arms, list) or len(arms) < 2 or len(set(arms)) != len(arms)
            or not all(isinstance(a, str) and a for a in arms)):
        raise ValueError("rule: arms must be >= 2 distinct non-empty strings")
    if rule.get("baseline_arm") not in arms:
        raise ValueError("rule: baseline_arm must be one of arms")
    c = rule.get("confidence", DEFAULT_CONFIDENCE)
    if not _is_number(c) or not 0 < c < 1:
        raise ValueError("rule: confidence must be in (0, 1)")
    seed = rule.get("seed")
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError("rule: seed must be an integer")
    if rule.get("method", "stats") != "stats":
        raise ValueError("rule: method %r is not analysed here (stats only)" % rule.get("method"))
    _looks(rule)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _looks(rule):
    """(max_runs_per_arm, looks) with the defaults; ValueError for a fault."""
    mn = rule["min_runs_per_arm"]
    mx = rule.get("max_runs_per_arm", mn)
    if not _is_int(mx) or mx < mn:
        raise ValueError("rule: max_runs_per_arm must be an integer >= min_runs_per_arm")
    looks = rule.get("looks", [mx])
    if (not isinstance(looks, list) or not looks or not all(_is_int(x) for x in looks)
            or any(b <= a for a, b in zip(looks, looks[1:])) or looks[0] < mn or looks[-1] != mx):
        raise ValueError("rule: looks must be ascending integers in [min_runs_per_arm, max_runs_per_arm], "
                         "the last == max_runs_per_arm")
    return mx, list(looks)


def canonical_sha256(obj):
    """sha256 of the canonical JSON (sort_keys, no spaces, ASCII) of obj."""
    text = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- statistics

def _stats(values):
    if not values:
        return {"n": 0, "mean": None, "median": None, "stdev": None}
    return {"n": len(values), "mean": statistics.fmean(values), "median": statistics.median(values),
            "stdev": statistics.stdev(values) if len(values) >= 2 else 0.0}


def bootstrap_ci(diffs, confidence, seed, n_boot=N_BOOT):
    """Percentile bootstrap CI of the mean of diffs -> (lo, hi); `random.Random(seed)`, n_boot resamples.

    Deterministic for (diffs, confidence, seed, n_boot). Empty diffs -> ValueError."""
    diffs = [float(d) for d in diffs]
    if not diffs:
        raise ValueError("bootstrap_ci: no differences")
    if not 0 < confidence < 1 or n_boot < 1:
        raise ValueError("bootstrap_ci: confidence must be in (0, 1) and n_boot >= 1")
    rng = random.Random(seed)
    k = len(diffs)
    means = sorted(math.fsum(rng.choices(diffs, k=k)) / k for _ in range(n_boot))
    alpha = (1.0 - confidence) / 2.0
    lo_i = min(n_boot - 1, max(0, int(math.floor(alpha * n_boot))))
    hi_i = min(n_boot - 1, max(lo_i, int(math.ceil((1.0 - alpha) * n_boot)) - 1))
    return means[lo_i], means[hi_i]


def _per_task(runs, arm, metric):
    """{task: mean over the arm's runs of that task having the metric}."""
    acc = {}
    for r in runs:
        if r["arm"] == arm and metric in r["metrics"]:
            acc.setdefault(r["task"], []).append(r["metrics"][metric])
    return {t: statistics.fmean(v) for t, v in acc.items()}


def _paired(runs, arm, base, metric, direction):
    """(sorted shared tasks, sign-normalised diffs: positive = arm better than base)."""
    a, b = _per_task(runs, arm, metric), _per_task(runs, base, metric)
    shared = sorted(set(a) & set(b))
    sign = 1.0 if direction == "higher" else -1.0
    return shared, [sign * (a[t] - b[t]) for t in shared], a, b


# ---------------------------------------------------------------- verdict

def _judge(primary, guardrails, n_ok):
    """(verdict, reason) for one non-baseline arm, in the order the design states."""
    arm = primary.get("arm", "arm")
    if not n_ok:
        return "inconclusive", "%s: an arm has fewer runs than min_runs_per_arm" % arm
    if primary["pairs"] < 2:
        return "inconclusive", "%s: %d shared task(s), 2 needed" % (arm, primary["pairs"])
    lo, hi = primary["ci"]
    if lo <= 0 <= hi:
        return "inconclusive", "%s: the CI [%.6g, %.6g] includes 0" % (arm, lo, hi)
    breached = [g["metric"] for g in guardrails
                if g["regression"] is not None and g.get("limit", 0) is not None and not g["ok"]]
    if breached:
        return "reject", "%s: guardrail breached: %s" % (arm, ", ".join(breached))
    if hi < 0:
        return "reject", "%s: the CI [%.6g, %.6g] lies on the wrong side" % (arm, lo, hi)
    min_effect = primary["min_effect"]
    if min_effect is None:
        return "inconclusive", "%s: relative min_effect undefined (baseline mean 0)" % arm
    if hi < min_effect:
        return "reject", "%s: the CI upper end %.6g is below min_effect %.6g" % (arm, hi, min_effect)
    missing = [g["metric"] for g in guardrails if g["regression"] is None]
    if missing:
        return "inconclusive", "%s: no paired data for guardrail(s): %s" % (arm, ", ".join(missing))
    undefined = [g["metric"] for g in guardrails if g.get("limit", 0) is None]
    if undefined:
        return "inconclusive", "%s: relative max_regression undefined (baseline mean 0): %s" % (
            arm, ", ".join(undefined))
    if primary["mean_diff"] >= min_effect and lo > 0:
        return "adopt", "%s: mean_diff %.6g >= min_effect %.6g, CI above 0, guardrails pass" % (
            arm, primary["mean_diff"], min_effect)
    return "inconclusive", "%s: mean_diff %.6g below min_effect %.6g" % (arm, primary["mean_diff"], min_effect)


def suggest(primary, guardrails, n_ok, rule):
    """Suggested verdict for one non-baseline arm: "adopt" | "reject" | "inconclusive".

    primary: that arm's `analysis["primary"]["vs"][arm]` entry (needs pairs, ci, mean_diff, min_effect);
    guardrails: that arm's `analysis["guardrails"]` entries; n_ok: `min_runs_ok`; rule: the rule (A/A arm names
    casefold-equal -> never adopt). An entry with `"aa": true` never yields adopt either."""
    verdict, _ = _judge(primary, guardrails, n_ok)
    if verdict == "adopt" and (primary.get("aa") or _names_aa(rule)):
        return "inconclusive"
    return verdict


def _names_aa(rule):
    names = [a.casefold() for a in rule.get("arms", []) if isinstance(a, str)]
    return len(set(names)) != len(names)


# ---------------------------------------------------------------- analyze

def analyze(rule, runs):
    """The analysis.json document for rule + runs (no file I/O).

    Metric values so large that the arithmetic overflows (or yields inf / nan) raise ValueError, never
    OverflowError, and never reach analysis.json as non-standard `Infinity` / `NaN`.

    `rule_sha256` / `runs_sha256` are computed here from canonical JSON (`canonical_sha256`: sort_keys, compact,
    ASCII) of the rule dict and of the parsed runs list; a caller that hashes the files' bytes instead overwrites them.
    Runs of arms not in `rule.arms` are ignored (named in `reasons`). Raises ValueError for an invalid rule or a
    duplicate (arm, task, run)."""
    try:
        doc = _analyze(rule, runs)
        json.dumps(doc, allow_nan=False)
    except OverflowError:
        raise ValueError("runs: metric values too large to analyse (overflow)") from None
    except ValueError as e:
        if "JSON compliant" not in str(e):
            raise
        raise ValueError("runs: metric values too large to analyse (non-finite result)") from None
    return doc


def _analyze(rule, runs):
    _check_rule(rule)
    seen = set()
    for r in runs:
        key = (r["arm"], r["task"], r["run"])
        if key in seen:
            raise ValueError("runs: duplicate run %r" % (key,))
        seen.add(key)
    arms = list(rule["arms"])
    base = rule["baseline_arm"]
    confidence = float(rule.get("confidence", DEFAULT_CONFIDENCE))
    seed = rule["seed"]
    p = rule["primary"]
    metric, direction = p["metric"], p["direction"]
    guards = rule.get("guardrails", [])
    reasons = []
    unknown = sorted({r["arm"] for r in runs} - set(arms))
    if unknown:
        reasons.append("ignored runs of arms not in the rule: %s" % ", ".join(unknown))
    all_runs, runs = runs, [r for r in runs if r["arm"] in set(arms)]
    runs, look = _at_look(rule, arms, runs, reasons)

    wanted = [metric] + [g["metric"] for g in guards]
    arm_stats = {}
    for arm in arms:
        names = sorted({m for r in runs if r["arm"] == arm for m in r["metrics"]} | set(wanted))
        arm_stats[arm] = {m: _stats([r["metrics"][m] for r in runs if r["arm"] == arm and m in r["metrics"]])
                          for m in names}
    min_runs = rule["min_runs_per_arm"]
    short = [a for a in arms if arm_stats[a][metric]["n"] < min_runs]
    min_runs_ok = not short
    if short:
        reasons.append("fewer than %d runs of %s: %s" % (min_runs, metric, ", ".join(short)))

    names_aa = _names_aa(rule)
    base_mean = arm_stats[base][metric]["mean"]
    eff, eff_rel = _amount(p["min_effect"], "primary.min_effect")
    # relative min_effect: against |baseline mean|; a baseline mean of exactly 0 leaves it undefined (None): never adopt
    min_effect = (eff * abs(base_mean) if base_mean else None) if eff_rel and base_mean is not None else eff
    if min_effect is None:
        reasons.append("relative min_effect %r undefined: baseline mean 0, adopt is never suggested" % p["min_effect"])
    vs, guard_rows, verdicts, aa_any = {}, [], {}, names_aa
    for arm in arms:
        if arm == base:
            continue
        shared, diffs, a_vals, b_vals = _paired(runs, arm, base, metric, direction)
        identical = bool(shared) and all(a_vals[t] == b_vals[t] for t in shared)
        aa = identical or names_aa
        aa_any = aa_any or aa
        mean_diff = statistics.fmean(diffs) if diffs else None
        ci = list(bootstrap_ci(diffs, confidence, seed)) if diffs else None
        entry = {"pairs": len(shared), "mean_diff": mean_diff,
                 "rel_diff": (mean_diff / abs(base_mean)) if mean_diff is not None and base_mean else None,
                 "ci": ci, "confidence": confidence, "improves": bool(mean_diff is not None and mean_diff > 0),
                 "beyond_min_effect": bool(mean_diff is not None and min_effect is not None
                                           and mean_diff >= min_effect),
                 "min_effect": min_effect, "aa": aa}
        vs[arm] = entry
        rows = []
        for g in guards:
            gm = g["metric"]
            _, g_diffs, _, _ = _paired(runs, arm, base, gm, g["direction"])
            regression = -statistics.fmean(g_diffs) if g_diffs else None
            amt, rel = _amount(g["max_regression"], "guardrail %s max_regression" % gm)
            g_base = arm_stats[base][gm]["mean"]
            limit = (amt * abs(g_base) if g_base else None) if rel and g_base is not None else amt
            rows.append({"metric": gm, "arm": arm, "regression": regression, "limit": limit,
                         "ok": bool(regression is not None and limit is not None and regression <= limit)})
        guard_rows.extend(rows)
        if not diffs:
            verdicts[arm] = ("inconclusive", "%s: no task shared with %s" % (arm, base))
            continue
        verdict, why = _judge(dict(entry, arm=arm), rows, min_runs_ok)
        if verdict == "adopt" and aa:
            verdict, why = "inconclusive", "%s: A/A comparison never adopts (%s)" % (arm, why)
        verdicts[arm] = (verdict, why)
    if look["index"] and not look["final"]:
        for arm, (verdict, why) in verdicts.items():
            if verdict == "inconclusive":
                verdicts[arm] = ("continue", "%s: undecided at look %d, continue to the next look (%s)"
                                 % (arm, look["index"], why))

    rank = {"adopt": 0, "continue": 1, "inconclusive": 2, "reject": 3}
    order = sorted(verdicts, key=lambda a: (rank[verdicts[a][0]],
                                            -(vs[a]["mean_diff"] if vs[a]["mean_diff"] is not None else -math.inf),
                                            arms.index(a)))
    suggested = verdicts[order[0]][0] if order else "inconclusive"
    if not look["index"]:
        suggested = "inconclusive"
        verdicts = {a: ("inconclusive", "%s: not judged before the first look" % a) for a in verdicts}
    best_arm = order[0] if order and suggested == "adopt" else None
    if aa_any:
        reasons.append("A/A comparison: adopt is never suggested")
    reasons.extend(verdicts[a][1] for a in arms if a in verdicts)
    return {"rule_sha256": canonical_sha256(rule), "runs_sha256": canonical_sha256(all_runs),
            "arms": arm_stats, "primary": {"metric": metric, "baseline": base, "vs": vs},
            "guardrails": guard_rows, "min_runs_ok": min_runs_ok, "aa": aa_any, "look": look,
            "suggested_verdict": suggested, "best_arm": best_arm, "reasons": reasons}


def _at_look(rule, arms, runs, reasons):
    """(runs cut to the look, the look record); `index` 1-based, 0 = fewer runs than the first look (all kept).

    Runs per arm = the arm's runs.jsonl lines (the same n as `min_runs_per_arm`). A rule with neither
    `max_runs_per_arm` nor `looks` has one final look at all its data (no cut; n < min_runs_per_arm -> index 0):
    the spec defaults (looks = [min_runs_per_arm]) would cut a multi-task experiment to its first tasks. The cut keeps,
    per arm, the first `cut` runs in the order (task not run by every arm, run index, task): tasks every arm ran
    first, repetition by repetition, so the arms keep the same (task, run) cells and pairs survive, whatever the
    line order."""
    counts = {a: sum(1 for r in runs if r["arm"] == a) for a in arms}
    n = min(counts.values())
    if "max_runs_per_arm" not in rule and "looks" not in rule and n >= rule["min_runs_per_arm"]:
        return runs, {"index": 1, "runs_per_arm": n, "final": True}
    _, looks = _looks(rule)
    done = [x for x in looks if x <= n]
    if not done:
        reasons.append("fewer runs per arm (%d) than the first look (%d): inconclusive" % (n, looks[0]))
        return runs, {"index": 0, "runs_per_arm": n, "final": False}
    cut = done[-1]
    k = looks.index(cut) + 1
    common = set.intersection(*({r["task"] for r in runs if r["arm"] == a} for a in arms))
    kept = []
    for a in arms:
        mine = sorted((r for r in runs if r["arm"] == a), key=lambda r: (r["task"] not in common, r["run"], r["task"]))
        kept.extend(mine[:cut])
    extra = ["%s %d" % (a, counts[a] - cut) for a in arms if counts[a] > cut]
    if extra:
        reasons.append("analysed at look %d (%d runs per arm); ignored extra runs: %s" % (k, cut, ", ".join(extra)))
    return kept, {"index": k, "runs_per_arm": n, "final": k == len(looks)}
