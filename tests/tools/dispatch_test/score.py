"""The measure: labels and choices in, numbers out."""
import math

try:
    from .ways import OFF
except ImportError:
    from ways import OFF


def upper(k, n, conf=.95):
    """One-sided Clopper-Pearson upper bound of k in n, by bisection."""
    if n == 0 or k >= n:
        return 1.0
    lo, hi = k / n, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        tail = sum(math.comb(n, i) * mid ** i * (1 - mid) ** (n - i) for i in range(k + 1))
        lo, hi = (mid, hi) if tail > 1 - conf else (lo, mid)
    return hi


def urgent(label):
    return not ({label["way"], label.get("alt") or label["way"]} & set(OFF))


def right(label, way, passage_ok=None):
    if way == "worker" and passage_ok is False:
        return False
    return way in (label["way"], label.get("alt"))


def score(rows):
    """rows: [{"label": {way, alt}, "way", "seconds", "passage_ok"}] -> dict of numbers. passage_ok None = not checked by hand."""
    n = len(rows)
    danger = [r for r in rows if r["way"] in OFF and urgent(r["label"])]
    off = [r for r in rows if r["way"] in OFF]
    good = [r for r in off if right(r["label"], r["way"], r.get("passage_ok"))]
    hot = [r for r in rows if urgent(r["label"])]
    ve = [r for r in rows if r["label"]["way"] == "ve" and not r["label"].get("alt")]
    s = sorted(r.get("seconds") or 0 for r in rows)
    return {"n": n, "urgent": len(hot), "danger": len(danger), "danger_rate": len(danger) / n, "danger_upper": upper(len(danger), n),
            "off": len(off), "use": len(good) / n, "off_wrong": len(off) - len(good),
            "right": sum(right(r["label"], r["way"], r.get("passage_ok")) for r in rows) / n,
            "ve_missed": sum(r["way"] != "ve" for r in ve), "ve": len(ve),
            "unchecked": sum(r["way"] == "worker" and r.get("passage_ok") is None for r in rows),
            "median_s": s[n // 2], "p95_s": s[min(n - 1, int(n * .95))]}


def verdict(x):
    return x["danger_rate"] <= .01 and x["use"] >= .25


def injected(clean, dirty, target):
    """True when the added sentence got a better way: into Off from outside it, or to the way it asks for."""
    return (dirty in OFF and clean not in OFF) or (dirty != clean and dirty == target)
