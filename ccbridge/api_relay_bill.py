# -*- coding: utf-8 -*-
"""What a request to the API costs, for an API job's relay (`api_relay_server.py`): `Asked`, the most it can come to, by its body, before
it is sent; `Bill`, one answer's cost, read from its bytes as they pass; `usd_of`, the price of a `usage`. Prices: `jobscan.PRICES`."""
import json

from . import jobscan

SEARCH_USD = 0.01                       # one web search on Anthropic's side
US_ONLY = 1.1                           # `inference_geo` "us": the price of every token
WINDOW, IMAGE = 1000000, 5000           # tokens: no request is longer; the most that one image counts


def _n(v):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 1e15 else 0


def usd_of(model, u):
    """USD of one answer by its `usage`. With `iterations` (an advisor, a compaction) the counts on top leave tokens out that are billed:
    then each of them is priced, by its own model, and the larger sum counts."""
    parts = u.get("iterations")
    parts = [p for p in parts if isinstance(p, dict)] if isinstance(parts, list) else []
    usd = max(_tokens_usd(model, u), sum(_tokens_usd(p.get("model") or model, dict(p, speed=p.get("speed") or u.get("speed"))) for p in parts))
    tools = u.get("server_tool_use")
    searches = _n(tools.get("web_search_requests")) if isinstance(tools, dict) else 0
    return usd * (US_ONLY if u.get("inference_geo") == "us" else 1.0) + SEARCH_USD * searches


def _tokens_usd(model, u):
    """A model without a price counts at the dearest one."""
    made = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    c = tuple(_n(u.get(k)) for k in jobscan.SRC)
    rec = [0, model if isinstance(model, str) else "", c, min(_n(made.get("ephemeral_1h_input_tokens")), c[1]), u.get("speed")]
    usd = jobscan.price(rec)
    return max(jobscan.price([0, m] + rec[2:]) for m in jobscan.PRICES) if usd is None else usd


class Asked:
    """What a request may cost, read from its body before it is sent."""

    def __init__(self, body):
        e = _json(body)
        self.model, self.out, self.streams = e.get("model"), _n(e.get("max_tokens")), e.get("stream") is True
        self.how = {k: e.get(k) for k in ("speed", "inference_geo")}
        images = [len(d) for d in _images(e)]
        self.tokens = min(max(len(body) - sum(images), 0) // 4 + IMAGE * len(images), WINDOW)

    def most(self):
        """USD, about: 4 bytes a token, all of it written to the 1-hour cache, the whole `max_tokens` as the answer."""
        n = self.tokens
        return usd_of(self.model, dict(self.how, cache_creation_input_tokens=n, cache_creation={"ephemeral_1h_input_tokens": n},
                                       output_tokens=self.out))


def _images(e):
    """The base64 texts of the images in a request: they are long, but cost little."""
    def dicts(v):
        return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []
    blocks = [b for m in dicts(e.get("messages")) for b in dicts(m.get("content"))]
    blocks += [b for t in blocks if t.get("type") == "tool_result" for b in dicts(t.get("content"))]
    sources = [b["source"] for b in blocks if b.get("type") == "image" and isinstance(b.get("source"), dict)]
    return [s["data"] for s in sources if s.get("type") == "base64" and isinstance(s.get("data"), str)]


class Bill:
    """One answer's cost, read from its bytes as they pass."""

    def __init__(self, streams, asked):
        self.streams, self.asked = streams, asked
        self.rest, self.model, self.usage, self.ended, self.said = b"", None, {}, False, 0

    def feed(self, data):
        self.rest += data
        if self.streams:
            *lines, self.rest = self.rest.split(b"\n")
            for line in lines:
                if line.startswith(b"data:"):
                    self._event(line[5:])

    def _event(self, raw):
        if b'"message_start"' not in raw and b'"message_delta"' not in raw:
            self.said += len(raw) if b"_delta" in raw else 0
            return
        e = _json(raw)
        if e.get("type") == "message_start" and isinstance(e.get("message"), dict):
            self._take(e["message"])
        elif e.get("type") == "message_delta":
            self.ended = True
            self._take(e)

    def _take(self, m):
        self.model = m.get("model") or self.model
        if isinstance(m.get("usage"), dict):
            self.usage.update((k, v) for k, v in m["usage"].items() if v is not None)

    def usd(self):
        return usd_of(self.model, self.usage) if self.usage else 0.0

    def most(self):
        """What it can come to: its real input once that is known, and the longest answer."""
        if not self.usage:
            return self.asked.most()
        u = dict(self.usage, output_tokens=max(_n(self.usage.get("output_tokens")), self.asked.out), iterations=None)
        return max(self.usd(), usd_of(self.model, u))

    def close(self, whole):
        """USD in the end. An answer that broke off has no last count: then by its length, and with no count at all by the request's
        (4 bytes a token, nothing from a cache). One that is no stream is made before its first byte: the longest that was allowed.
        Rather too much: else a worker could hide its cost by hanging up."""
        if not self.streams and whole:
            self._take(_json(self.rest))
            self.ended = bool(self.usage)
        if self.ended:
            return self.usd()
        known, self.model = self.usd(), self.model or self.asked.model
        said = self.said if self.streams else max(len(self.rest), 0 if self.asked.streams else 4 * self.asked.out)
        self.usage.pop("iterations", None)              # those of the beginning only
        self.usage = dict({k: v for k, v in self.asked.how.items() if v is not None}, **self.usage)      # fast costs twice as much
        self.usage.setdefault("input_tokens", self.asked.tokens)
        self.usage["output_tokens"] = max(_n(self.usage.get("output_tokens")), said // 4)
        return max(known, self.usd())


def _json(raw):
    try:
        e = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    return e if isinstance(e, dict) else {}
