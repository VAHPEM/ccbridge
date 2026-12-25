# -*- coding: utf-8 -*-
"""Claude Code's own spans on their way to Langfuse: config `traces_otlp_url`, "" = off. One job's or pane's part of its
relay (`otlp`).

Langfuse does not know Claude Code's names for tokens: `otlp_spans` knows the names on both sides and builds every span anew
from a fixed list. `Spans` keeps at most `QUEUE_MAX` of them while the receiver is slow or away and counts what it drops.
Nothing here steers any work: a trace may have holes. Where a job stands in the tree, and what is sent at its end:
`tracetree`."""
import collections
import http.client
import json
import threading
import time

from . import otlp, tracetree
from .otlp_spans import attributes, items, translate

KEY = otlp.TRACES               # the receiver's base (OTEL_EXPORTER_OTLP_ENDPOINT)
RETRY_S = 15.0                  # what the receiver did not take is sent again after this
QUEUE_MAX, BATCH = 5000, 200    # spans
UNKNOWN_MAX = 20                # names of unknown spans kept for `doctor`


def rows(part, key):
    """The list `part[key]` of an export; for a part in another form one None for each span in it, at least one."""
    if isinstance(part, dict):
        got = part.get(key)
        if isinstance(got, list):
            return got
        if got is None and not set(part) - {key, "resource", "scope", "schemaUrl"}:
            return []                           # nothing in it: a list left out is an empty one
    try:
        return [None] * max(1, json.dumps(part).count('"startTimeUnixNano"'))
    except RecursionError:
        return [None]


class Spans:
    """`place`: `tracetree.Place`. `first()` is called once, when the receiver has taken the first spans: from then on there
    is something behind a link."""
    signal = "traces"

    def __init__(self, url, place, first=None):
        self.host, self.port, self.base = otlp.split(url)
        self.place, self.first = place, first
        self.parent = f"00-{place.trace}-{place.job}-01" if place.job else None        # TRACEPARENT; a pane's sessions read none
        self.queue, self.lock = collections.deque(), threading.Lock()
        self.sending, self.wake, self.over = threading.Lock(), threading.Event(), threading.Event()
        self.sent = self.dropped = self.flying = 0
        self.unknown = set()

    def start(self):
        threading.Thread(target=self._pass_on, daemon=True).start()
        return self

    def take(self, body):
        """One export of a session: its spans, translated, into the queue. What cannot be read (`rows`), a refused body
        (b"") included, is counted as dropped and costs only itself."""
        try:
            doc = json.loads(body)
        except (ValueError, RecursionError):
            doc = None
        spans = []
        for rs in rows(doc, "resourceSpans"):
            try:
                resource = attributes((rs.get("resource") or {}).get("attributes"))
            except (TypeError, AttributeError):
                resource = {}                   # only a version is read from it: the spans do not need it
            for ss in rows(rs, "scopeSpans"):
                spans += [self._translate(span, resource) for span in rows(ss, "spans")]
        self.put(spans)

    def _translate(self, span, resource):
        try:
            got = translate(span, resource, self.place)
        except (ValueError, TypeError, AttributeError, OverflowError, OSError):
            return None
        if got and got[1] and len(self.unknown) < UNKNOWN_MAX:
            self.unknown.add(got[1])
        return got and got[0]

    def put(self, spans):
        """None among them (a span that cannot be read) and what finds no room are dropped, and counted."""
        with self.lock:
            for s in spans:
                if s is None or len(self.queue) >= QUEUE_MAX:
                    self.dropped += 1
                else:
                    self.queue.append(s)
        self.wake.set()

    def send(self, timeout=None):
        """One batch -> True when the receiver is done with it. No proxy, no redirect: to this address or nowhere."""
        with self.sending:
            with self.lock:
                batch = [self.queue.popleft() for _ in range(min(BATCH, len(self.queue)))]
                self.flying = len(batch)
            if not batch:
                return True
            taken = self._post(batch, otlp.SEND_TIMEOUT if timeout is None else timeout)
            with self.lock:
                self.flying = 0
                if taken is None:               # away, slow or full: the same spans again later
                    self.queue.extendleft(reversed(batch))
                    while len(self.queue) > QUEUE_MAX:
                        self.queue.pop()
                        self.dropped += 1
                    return False
                self.dropped += len(batch) - taken
                news, self.sent = not self.sent and taken, self.sent + taken
        if news and self.first:
            try:
                self.first()
            except Exception:  # noqa: BLE001 - only the board's link depends on it
                pass
        return True

    def _post(self, batch, timeout):
        """-> how many spans were taken, None when it is worth another try."""
        doc = {"resourceSpans": [{"resource": {"attributes": items({"service.name": otlp.SERVICE})},
                                  "scopeSpans": [{"scope": {"name": otlp.SERVICE}, "spans": batch}]}]}
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            conn.request("POST", self.base + "/v1/traces", json.dumps(doc).encode(),
                         {"Content-Type": "application/json", "x-langfuse-ingestion-version": "4"})
            r = conn.getresponse()
            body = r.read(1 << 16)
        except (OSError, http.client.HTTPException):
            return None
        finally:
            conn.close()
        if r.status in (408, 429) or r.status >= 500:
            return None
        if not 200 <= r.status < 300:
            return 0
        try:
            lost = int(((json.loads(body) or {}).get("partialSuccess") or {}).get("rejectedSpans") or 0)
        except (ValueError, TypeError, AttributeError):
            lost = 0
        return len(batch) - min(max(lost, 0), len(batch))

    def _pass_on(self):
        while not self.over.is_set():
            self.wake.wait()
            self.wake.clear()
            while self.queue and not self.over.is_set():
                if not self.send():
                    self.over.wait(RETRY_S)

    def close(self, spans=()):
        """After the last process of the session: `spans` (the job's end) and what waits go now, for `END_TIMEOUT` in all,
        whatever the receiver does. -> {"trace_dropped": n, "trace_unknown": [names]}."""
        try:
            self.over.set()
            self.wake.set()
            with self.lock:
                self.queue.extendleft(reversed(list(spans)))        # first, and even when the queue is full
            t = threading.Thread(target=self._last, args=(time.monotonic() + otlp.END_TIMEOUT,), daemon=True)
            t.start()
            t.join(otlp.END_TIMEOUT)
            with self.lock:
                self.dropped += len(self.queue) + self.flying
                self.queue.clear()
        except Exception:  # noqa: BLE001 - a trace never costs a job or a pane its end
            pass
        return {"trace_dropped": self.dropped, "trace_unknown": sorted(self.unknown)}

    def _last(self, until):
        while self.queue and time.monotonic() < until:
            if not self.send(max(0.1, until - time.monotonic())):
                return


# --- the two that start sessions ------------------------------------------------------------------------------------
def of_job(cfg, job):
    return Spans(cfg[KEY], tracetree.of_job(job), first=lambda: job.update(traced="yes"))


def of_pane(cfg, label):
    """Each turn is a trace of its own."""
    return Spans(cfg[KEY], tracetree.of_pane(label))


def doctor_rows(row, metas):
    """`doctor`, only while traces are on: what the last jobs lost, and spans of a Claude Code newer than `SPANS`."""
    metas = [m for m in metas if "trace_dropped" in m]
    lost = sum(m["trace_dropped"] for m in metas if isinstance(m["trace_dropped"], int))
    names = sorted({str(n) for m in metas for n in m.get("trace_unknown") or ()})
    row("WARN" if lost else "OK", "traces", f"{lost} span(s) dropped in the last {len(metas)} job(s) with traces")
    if names:
        row("WARN", "traces: unknown spans", f"{', '.join(names)}: passed on with name and times only (`otlp_spans.SPANS`)")
