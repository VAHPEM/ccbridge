# -*- coding: utf-8 -*-
"""One session's usage apart by model and by day, for the People page (`people_tokens`): the messages and the `result` that `webusage` has
parsed, looked at once more and never read again. The tokens of a window are `webusage._Series.window`'s, one series per model.

- **A session with a `result`**: each model's own counters and cost, as its `modelUsage` says (less what an earlier file of the session had
  reached: `less`), shared over time by that model's messages; a model no message names (a title made on the side): by all messages.
- **Without one** (running, killed, interactive): its messages, each at its list price (`jobscan.price`).
- **The price of a window** is the share of its messages' list price, else of its tokens. A model without a list price: None, never 0."""
import bisect

from . import jobscan

NOT_NAMED = ""                  # nobody recorded which model it was


def name(model):
    """`claude-x-1[1m]`, `claude-x-1-20260101` -> `claude-x-1`: one model is one row."""
    return (jobscan._model_id(model) or NOT_NAMED)[:80]


def of_message(m, c):
    """(model, list price or None) of an assistant message with the counters `c` (input, cache write, cache read, output)."""
    u = m["usage"]
    cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    hour = cc.get("ephemeral_1h_input_tokens")
    hour = min(int(hour), c[1]) if type(hour) in (int, float) and 0 <= hour <= c[1] else 0
    return name(m.get("model")), jobscan.price([0, m.get("model"), c, hour, u.get("speed")])


def of_result(e):
    """{model: (counters, usd or None)} of a `result` event's `modelUsage`; None without one."""
    mu, out = e.get("modelUsage"), {}
    for model, v in mu.items() if isinstance(mu, dict) else ():
        if isinstance(v, dict):
            c, usd = tuple(jobscan._n(v.get(k)) for k in jobscan.MU), v.get("costUSD")
            usd = float(usd) if type(usd) in (int, float) and usd >= 0 else None
            was = out.get(name(model), ((0, 0, 0, 0), None))
            out[name(model)] = tuple(a + b for a, b in zip(was[0], c)), usd if was[1] is None else was[1] + (usd or 0.0)
    return out or None


def less(models, prior):
    """`models` less the running totals of the session's earlier file (`webusage._Sess.prior`)."""
    had = prior[2] if prior and len(prior) > 2 and prior[2] else {}
    if not models or not had:
        return models
    return {m: (tuple(max(0, a - b) for a, b in zip(c, had[m][0])), None if usd is None else max(0.0, usd - (had[m][1] or 0.0))) if m in had else (c, usd)
            for m, (c, usd) in models.items()}


class _Model:
    """One model's part of a session: `window(lo, hi)` -> (counters, usd or None) or None."""
    __slots__ = ("model", "series", "price", "sums")

    def __init__(self, model, msgs, result, usd, fallback):
        from . import webusage
        self.model, self.series = model, webusage._Series([m[:2] for m in msgs], result, 0.0, fallback)
        acc, self.sums = 0.0, [0.0]
        for _, p in sorted(((m[1] if m[1] is not None else fallback, m[3] or 0.0) for m in msgs if m[1] is not None or fallback is not None), key=lambda x: x[0]):
            acc += p
            self.sums.append(acc)
        self.price = usd

    def window(self, lo, hi=None):
        s = self.series
        got = s.window(lo, hi)
        if got is None or self.price is None:
            return got and (got[0], None)
        i = bisect.bisect_right(s.times, lo)
        j = len(s.times) if hi is None else bisect.bisect_right(s.times, hi)
        if self.sums[-1] > 0 and len(self.sums) == len(s.times) + 1:
            return got[0], self.price * (self.sums[j] - self.sums[i]) / self.sums[-1]
        return got[0], self.price * sum(got[0]) / (sum(s.own) or 1)


class Split:
    """What a `webusage._Series` keeps for this module; the models' parts are made when they are first asked for."""
    __slots__ = ("args", "made")

    def __init__(self, msgs, result, usd, fallback, models):
        self.args, self.made = (msgs, result, usd, fallback, models), None

    def models(self):
        """[`_Model`] of this session, those that used nothing left out."""
        if self.made is None:
            self.made = self._make()
        return self.made

    def _make(self):
        msgs, result, usd, fallback, models = self.args
        full = [m if len(m) > 3 else (*m[:2], NOT_NAMED, None) for m in msgs]
        by = {}
        for m in full:
            if sum(m[0]):
                by.setdefault(m[2], []).append(m)
        if result is None:
            return [_Model(k, ms, None, None if any(m[3] is None for m in ms) else sum(m[3] for m in ms), fallback) for k, ms in by.items()]
        if not models:                          # an old `result`: all of it is the model's that the messages name most
            top = max(by, key=lambda k: sum(sum(m[0]) for m in by[k])) if by else NOT_NAMED
            models = {top: (result, usd)}
        known = sum(u or 0.0 for _, u in models.values())
        k = usd / known if usd > 0 and known > 0 else 1.0       # the parts are never more or less than the session's own total
        return [_Model(m, by.get(m) or full, c, None if u is None else u * k, fallback) for m, (c, u) in models.items() if sum(c)]


def total(series):
    """The whole list price of these sessions: (usd, does it leave a model out?)."""
    usd, out = 0.0, False
    for s in series:
        for m in s.split.models():
            usd, out = usd + (m.price or 0.0), out or m.price is None
    return usd, out
