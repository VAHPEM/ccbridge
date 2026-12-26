# -*- coding: utf-8 -*-
"""What a job uses while it still runs: the sums its relay (`otlp`) keeps in Prometheus, read for the board (`annotate`,
from `webruns.runs_doc`) and compared with the transcripts' count for `ccbridge doctor`. The transcripts stay the truth:
the board shows these only while a job runs. A job is one `instance`, noted in its meta.json (`metrics_instance`).
Claude Code's helper calls (source "auxiliary": titles, summaries) are in no transcript, so they are left out here.
"""
import http.client
import json
import re
import threading
import time
from urllib.parse import urlencode

from . import jobs, jobtokens, otlp, otlp_metrics, tasks, webread
from .websums import compact

EVERY, STALE, TIMEOUT = 10.0, 120.0, 3.0    # s: the board asks at most so often; shows no older answer; waits
LIMIT = 0.02                                # a larger difference from the transcripts is a doctor row
DAYS, WORST = 7, 5                          # doctor: jobs ended in the last days; rows at most
TYPES = {"input": "input", "output": "output", "cacheRead": "cache_read", "cacheCreation": "cache_write"}
NAMES = "|".join((otlp_metrics.TOKENS, otlp_metrics.COST, otlp_metrics.ACTIVE, otlp_metrics.DECISIONS))
OTLP_PATH = "/api/v1/otlp"                  # Prometheus' receiver; its query API is beside it


def empty():
    return {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "total": 0, "usd": 0.0, "active_s": 0.0,
            "refused": 0, "models": {}}


def query(url, days, instances=None):
    """{instance: sums} of the jobs seen in the last `days`; OSError / ValueError when it cannot be told."""
    host, port, base = otlp.split(url)
    if not base.endswith(OTLP_PATH):
        raise ValueError(f"{otlp_metrics.KEY} does not end in {OTLP_PATH}: not a Prometheus that can be asked")
    only = "" if instances is None else ',instance=~"' + "|".join(i for i in instances if re.fullmatch(r"[\w-]+", i)) + '"'
    q = f'last_over_time({{__name__=~"{NAMES}",job="{otlp.SERVICE}"{only}}}[{days}d])'
    conn = http.client.HTTPConnection(host, port, timeout=TIMEOUT)
    try:
        conn.request("GET", base[:-len(OTLP_PATH)] + "/api/v1/query?" + urlencode({"query": q}))
        r = conn.getresponse()
        body = r.read()
        if r.status != 200:
            raise OSError(f"HTTP {r.status}")
    except http.client.HTTPException as e:
        raise OSError(type(e).__name__) from e
    finally:
        conn.close()
    try:
        return parse(json.loads(body)["data"]["result"])
    except (LookupError, TypeError, AttributeError) as e:
        raise ValueError("an answer of another shape") from e


def parse(result):
    out = {}
    for s in result:
        m, v = s["metric"], float(s["value"][1])
        u = out.setdefault(m.get("instance", ""), empty())
        name = m.get("__name__")
        if m.get("source") == "auxiliary":
            continue
        if name == otlp_metrics.TOKENS and m.get("type") in TYPES:
            u[TYPES[m["type"]]] += int(v)
            u["total"] += int(v)
            u["models"][m.get("model", "other")] = u["models"].get(m.get("model", "other"), 0) + int(v)
        elif name == otlp_metrics.COST:
            u["usd"] += v
        elif name == otlp_metrics.ACTIVE:
            u["active_s"] += v
        elif name == otlp_metrics.DECISIONS and m.get("decision") == "reject":
            u["refused"] += int(v)
    return out


# --- the board -------------------------------------------------------------------------------------------------------
class Live:
    """The last answer, asked for again in a thread of its own: a build of runs.json never waits for Prometheus."""

    def __init__(self):
        self.lock, self.busy, self.asked, self.got, self.data = threading.Lock(), False, None, 0.0, {}

    def read(self, url, instances):
        now, want = time.monotonic(), (url, tuple(sorted(instances)))
        with self.lock:
            if not self.busy and (self.asked is None or self.asked[0] != want or now - self.asked[1] >= EVERY):
                self.busy, self.asked = True, (want, now)
                threading.Thread(target=self._ask, args=want, daemon=True).start()
            return dict(self.data) if self.data and now - self.got < STALE else {}

    def _ask(self, url, instances):
        data = None
        try:
            data = query(url, DAYS, instances)
        except (OSError, ValueError):
            pass
        finally:
            with self.lock:
                self.busy = False
                if data is not None:
                    self.data, self.got = data, time.monotonic()


live = Live()


def _none():
    return {"total": 0, "usd": 0.0, "active_s": 0.0, "refused": 0, "models": {}}


def _add(a, b):
    for k in ("total", "usd", "active_s", "refused"):
        a[k] += b.get(k) or 0
    for k, n in (b.get("models") or {}).items():
        a["models"][k] = a["models"].get(k, 0) + n


def _stored(t, jobs_dir, skip=None):
    """What the task's jobs but `skip` used by their transcripts (`result.json`)."""
    out = _none()
    for jid in t["d"].get("jobs") or ():
        if isinstance(jid, str) and jid != skip:
            r = jobs.Job(f"{jobs_dir}/{jid}").result if tasks.on() else webread.read_json(f"{jobs_dir}/{jid}/result.json")
            b = jobtokens.clean(r.get("usage") if isinstance(r, dict) else None) or {}
            own = b.get("usd_own_by_session")               # `usd` counts a resumed session from its beginning
            _add(out, dict(b, usd=sum(own.values()) if own else b.get("usd")))
    return out


def annotate(url, rows, states, active, jobs_dir):
    """Gives a run with a job at work `live` {total, usd, active_s, refused, models}: that job's sums so far and what the
    task's earlier jobs used by their transcripts. A plan with such a run: the sum of all its runs, the ended ones by
    their transcripts. `rows`: `webruns`' (run, graph, task)."""
    if not url:
        return
    on, busy = {}, set()                    # run id -> its running job's instance; runs with a job at work
    for run, _, t in rows:
        meta, jst = states.get(t["jid"]) or (None, None)
        if jst in active:
            busy.add(run["id"])
            i = (meta or {}).get("metrics_instance")
            if isinstance(i, str):
                on[run["id"]] = i
    if not on:
        return
    got = live.read(url, on.values())
    plans = {run["plan"]: _none() for run, _, _ in rows if run.get("plan") and on.get(run["id"]) in got}
    for run, _, t in rows:
        shown, plan = on.get(run["id"]) in got, plans.get(run.get("plan"))
        if not shown and plan is None:
            continue
        u = _stored(t, jobs_dir, t["jid"] if run["id"] in busy else None)
        if shown:
            _add(u, got[on[run["id"]]])
            run["live"] = u
        if plan is not None:
            _add(plan, u)
    for run, _, _ in rows:
        if run["id"] in plans:
            run["live"] = plans[run["id"]]
        if "live" in run:
            run["live"].update(usd=round(run["live"]["usd"], 4), active_s=int(run["live"]["active_s"]))


# --- doctor ----------------------------------------------------------------------------------------------------------
def _apart(a, b):
    """How far `a` is from the truth `b`, as a share of it."""
    return (a - b) / b if b else (1.0 if a else 0.0)


def own_usd(u):
    """The transcripts' cost of one job, or None when it is not known: its own messages, priced."""
    if u.get("usd_note") or not u.get("usd_own_by_session"):
        return None
    return sum(u["usd_own_by_session"].values())


def compare(url, jobs_dir, now=None):
    """[(job id, metrics' sums or None, transcripts' usage, tokens apart, cost apart or None)] of the ended jobs."""
    now, ended = time.time() if now is None else now, []
    on = tasks.on()
    for d in jobs.all_jobs() if on else sorted(jobs_dir.iterdir()) if jobs_dir.is_dir() else ():
        m = d.meta if on else webread.read_json(str(d / "meta.json"))
        if not isinstance(m, dict) or not isinstance(m.get("metrics_instance"), str):
            continue
        end = m.get("ended_ts")
        if not isinstance(end, (int, float)) or now - end >= DAYS * 86400:
            continue
        r = d.result if on else webread.read_json(str(d / "result.json"))
        u = jobtokens.clean(r.get("usage")) if isinstance(r, dict) else None
        if u and u["total"]:
            ended.append((d.id if on else d.name, m["metrics_instance"], u))
    got = query(url, DAYS + 1) if ended else {}
    out = []
    for jid, i, u in ended:
        g, usd = got.get(i), own_usd(u)
        out.append((jid, g, u, _apart(g["total"], u["total"]) if g else None,
                    _apart(g["usd"], usd) if g and usd is not None else None))
    return out


def doctor_rows(cfg, row, jobs_dir):
    """`ccbridge doctor`: Claude Code's metrics against the transcripts. Never raises."""
    what, url = "live metrics", cfg.get(otlp_metrics.KEY)
    if not url:
        row("INFO", what, f"off (config {otlp_metrics.KEY})")
        return
    try:
        rows = compare(url, jobs_dir)
        if not rows:
            query(url, 1, ("none",))                    # no job to compare yet: does it answer?
    except (OSError, ValueError) as e:
        row("WARN", what, f"{url} cannot be read ({e or type(e).__name__}): workers go on, the board shows transcripts only")
        return
    none = sum(1 for r in rows if r[1] is None)
    bad = [r for r in rows if r[1] is not None and max(abs(r[3]), abs(r[4] or 0.0)) > LIMIT]
    text = (f"{len(rows) - none} job(s) of the last {DAYS} days compared with their transcripts, "
            f"{len(bad)} more than {LIMIT:.0%} apart")
    row("WARN" if bad or none else "OK", what, text + (f"; {none} left no metrics" if none else ""))
    for jid, g, u, dt, du in sorted(bad, key=lambda r: -max(abs(r[3]), abs(r[4] or 0.0)))[:WORST]:
        cost = f", ${g['usd']:.2f} for ${own_usd(u):.2f} ({du:+.1%})" if du is not None else ""
        row("WARN", f"metrics of {jid}", f"{compact(g['total'])} tokens, the transcript has {compact(u['total'])} "
                                         f"({dt:+.1%}){cost}")
