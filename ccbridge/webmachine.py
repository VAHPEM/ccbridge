# -*- coding: utf-8 -*-
"""GET /api/machine.json?range=30m|2h|today|7d: the numbers of the board's Machine page (and Home's tiles).

{"at", "ok", "error", "step", "start", "end", "now": {...}, "alerts", "series": {"ram": [[t, v], ...], ...}}
(docs/ARCHITECTURE.md "Machine page"): bytes, percent 0-100, degrees C, watt; an unknown value is null, an unknown
series an empty list.

The queries are the fixed ones below (`NOW`, `SERIES`) against config `prometheus_url`; a request picks one of four
ranges and nothing else. A series has at most `POINTS` + 1 points (`step_of`). An answer is kept `KEEP` s per range, so
several tabs cost one round. All reading ends `LIMIT` s after it began: what has not arrived by then is missing.
Prometheus away: `ok` false, one sentence in `error`, HTTP 200, and what the machine itself says (`machine_local`).
No host name, address, command line or user is in the answer. Standard library only."""
import datetime
import http.client
import json
import math
import re
import shutil
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from . import config, machine_local

LIMIT = 2.0                             # s for all of an answer's reading
KEEP = 4.0                              # s an answer is served again (the page asks every 5 s)
POINTS = 300
SCRAPE = 15                             # s between two of Prometheus' readings: no finer step
READERS = 8                             # requests at once
BYTES_MAX = 4_000_000
RANGES = {"30m": 1800, "2h": 7200, "today": None, "7d": 604800}
DEFAULT_RANGE = "2h"
ALERTS = {"cpu_temp": 93, "gpu_temp": 85, "ram_free": 6_000_000_000, "disk": 80, "backup_age": 129_600}

CPU_CHIPS = 'node_hwmon_chip_names{chip_name=~"k10temp|zenpower|coretemp|cpu_thermal"}'
NOT_OWN_NET = "lo|docker.*|veth.*|br-.*|virbr.*|vnet.*|tailscale.*|wg.*|tun.*|tap.*|cni.*|flannel.*|cali.*"
OWN_NET = f'device!~"{NOT_OWN_NET}"'
BACKUP_FS = 'mountpoint=~"/(.*/)?backups?",fstype!~"tmpfs|autofs"'
NOW = {                                 # instant queries
    "up": "up",
    "ram_total": "max(node_memory_MemTotal_bytes)",
    "ram_free": "max(node_memory_MemAvailable_bytes)",
    "cpu": '100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[1m])))',
    "cpu_temp": f"max(node_hwmon_temp_celsius * on(instance, chip) group_left(chip_name) {CPU_CHIPS})",
    "net_in": f"sum(rate(node_network_receive_bytes_total{{{OWN_NET}}}[1m]))",
    "disk_total": 'max(node_filesystem_size_bytes{mountpoint="/"})',
    "disk_free": 'max(node_filesystem_free_bytes{mountpoint="/"})',
    "disk_avail": 'max(node_filesystem_avail_bytes{mountpoint="/"})',
    "backup_disk_total": f"max(node_filesystem_size_bytes{{{BACKUP_FS}}})",
    "backup_disk_free": f"max(node_filesystem_free_bytes{{{BACKUP_FS}}})",
    "nvme_temp": 'max(smartctl_device_temperature{temperature_type="current",device=~"nvme.*"})',
    "nvme_temp_max": 'min(smartctl_device_temperature{temperature_type="critical_limit_max",device=~"nvme.*"})',
    "backup_at": "max(restic_last_success_timestamp_seconds)",
    "backup_unit": 'node_systemd_unit_state{name="restic-backup.service"} == 1',
    "gpu_used": "DCGM_FI_DEV_FB_USED_BYTES",
    "gpu_total": "DCGM_FI_DEV_FB_CAPACITY_BYTES",
    "gpu_load": "100 * DCGM_FI_DEV_GPU_UTIL_RATIO",
    "gpu_power": "DCGM_FI_DEV_BOARD_POWER_WATTS",
    "gpu_temp": "DCGM_FI_DEV_GPU_TEMP_CELSIUS",
}
# range queries; %(w)s / %(r)s: the seconds one point stands for. It is their highest reading (a short peak stays
# visible over 7 days), for the two rates their average
SERIES = {
    "ram": "max(node_memory_MemTotal_bytes) - min(min_over_time(node_memory_MemAvailable_bytes[%(w)ss]))",
    "cpu": '100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[%(r)ss])))',
    "cpu_temp": f"max(max_over_time(node_hwmon_temp_celsius[%(w)ss]) * on(instance, chip) group_left(chip_name) {CPU_CHIPS})",
    "net_in": f"sum(rate(node_network_receive_bytes_total{{{OWN_NET}}}[%(r)ss]))",
}
# by card number alone: the exporter's other labels (driver version, host name) change, and would split a card's history
GPU_SERIES = {
    "mem": "max by (gpu) (max_over_time(DCGM_FI_DEV_FB_USED_BYTES[%(w)ss]))",
    "load": "100 * max by (gpu) (max_over_time(DCGM_FI_DEV_GPU_UTIL_RATIO[%(w)ss]))",
    "power": "max by (gpu) (max_over_time(DCGM_FI_DEV_BOARD_POWER_WATTS[%(w)ss]))",
}

OFF = "Prometheus is switched off in the settings (prometheus_url), so the charts are empty."
AWAY = "Prometheus does not answer, so the charts are empty."
PARTLY = "Prometheus did not send every reading in time."


def check_url(value, key):
    """`value` as (scheme, host, port), None for "": only http(s)://host[:port], no user, path or query."""
    if value == "":
        return None
    try:
        u = urlsplit(value) if isinstance(value, str) else None
        if u and u.scheme in ("http", "https") and u.hostname and "@" not in u.netloc and u.path in ("", "/") \
                and not u.query and not u.fragment and not re.search(r"[\s\x00-\x1f\x7f]", value):
            return u.scheme, u.hostname, u.port or (443 if u.scheme == "https" else 80)
    except ValueError:
        pass
    raise SystemExit(f'ccbridge: {key} must be "" or http(s)://host[:port]')


def check_config(cfg):
    for key in ("prometheus_url", "support_model_url"):
        check_url(cfg[key], key)


def fetch(base, path, timeout, method="GET"):
    """(status, body) of one request to `base` (`check_url`'s value), whole within `timeout` s. No proxy, no redirect.
    OSError / http.client.HTTPException when it does not answer."""
    end = time.monotonic() + timeout
    cls = http.client.HTTPSConnection if base[0] == "https" else http.client.HTTPConnection
    c = cls(base[1], base[2], timeout=timeout)
    try:
        c.request(method, path, headers={"Accept": "*/*", "Connection": "close"})
        sock = c.sock
        r = c.getresponse()
        parts, size = [], 0
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise OSError("too slow")
            if sock.fileno() >= 0:
                sock.settimeout(left)
            data = r.read1(65536)
            if not data:
                return r.status, b"".join(parts)
            parts.append(data)
            size += len(data)
            if size > BYTES_MAX:
                raise OSError("answer too large")
    finally:
        c.close()


def in_time(jobs, limit):
    """{name: value} of `jobs` ({name: callable}) that ended within `limit` s without an error, READERS at once. The
    threads are daemons with a time limit of their own: one that is late is not waited for."""
    out, left, lock, done = {}, list(jobs.items()), threading.Lock(), threading.Event()
    end, still = time.monotonic() + limit, [len(left)]

    def work():
        while time.monotonic() < end:
            with lock:
                if not left:
                    return
                name, fn = left.pop(0)
            try:
                value, ok = fn(), True
            except Exception:  # noqa: BLE001 - one reading less, never a broken page
                value, ok = None, False
            with lock:
                if ok:
                    out[name] = value
                still[0] -= 1
                if not still[0]:
                    done.set()
    for _ in range(min(READERS, len(left))):
        threading.Thread(target=work, daemon=True).start()
    if jobs:
        done.wait(limit)
    with lock:
        return dict(out)


def number(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def whole(v):
    return None if v is None else int(v)


def query(base, path, args, timeout):
    """The `result` list of a Prometheus API call."""
    status, body = fetch(base, f"/api/v1/{path}?{urlencode(args)}", timeout)
    doc = json.loads(body)
    if status != 200 or doc.get("status") != "success":
        raise ValueError("query refused")
    return [r for r in doc["data"]["result"] if isinstance(r, dict) and isinstance(r.get("metric"), dict)]


def step_of(sec):
    """The shortest multiple of SCRAPE with at most POINTS steps in `sec` s."""
    return max(1, math.ceil(sec / POINTS / SCRAPE)) * SCRAPE


def span(name, now):
    """(start, end, step) of a range, on whole steps so that two answers draw the same points."""
    sec = RANGES[name]
    if sec is None:
        day = datetime.datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
        sec = max(900.0, now - day.timestamp())
    step = step_of(sec)
    end = int(now // step * step)
    return end - int(sec // step) * step, end, step


def points(row):
    out = []
    for t, v in row.get("values") or ():
        v = number(v)
        if v is not None:
            out.append([int(t), round(v, 2)])
    return out


def scalar(rows):
    return number(rows[0]["value"][1]) if rows else None


def by_gpu(rows):
    """{the exporter's card number: row}."""
    return {int(r["metric"]["gpu"]): r for r in rows or () if str(r["metric"].get("gpu", "")).isdigit()}


def card_name(name):
    name = re.sub(r"[^\w .+()/-]", "", str(name or ""))[:60]
    return re.sub(r"^NVIDIA |GeForce | Generation$| Blackwell$", "", name).strip() or "Graphics card"


def gpus(got, local):
    """The cards of the answer and the exporter's number of each; without the exporter, what `nvidia-smi` says."""
    rows = {k: by_gpu(got.get("gpu_" + k)) for k in ("used", "total", "load", "power", "temp")}
    order = sorted(set().union(*rows.values()))
    known = {c["uuid"]: c for c in local or ()}
    out = []
    for i in order:
        labels = next(r[i]["metric"] for r in rows.values() if i in r)
        val = {k: number(r[i]["value"][1]) if i in r else None for k, r in rows.items()}
        mine = known.get(labels.get("UUID"), {})
        out.append({"card": i, "name": card_name(labels.get("modelName")), "used": whole(val["used"]), "total": whole(val["total"]),
                    "load": val["load"], "power": val["power"], "power_limit": mine.get("power_limit"),
                    "temp": val["temp"], "programs": mine.get("programs", [])})
    if not order:
        out = [{k: card_name(v) if k == "name" else v for k, v in c.items() if k != "uuid"} for c in local or ()]
    return out, order


def clock(ts, now):
    """"18:35" today, "yesterday 18:35", else "24 Dec 18:35" (this machine's time)."""
    d, n = datetime.datetime.fromtimestamp(ts), datetime.datetime.fromtimestamp(now)
    days = (n.date() - d.date()).days
    return ("" if days == 0 else "yesterday " if days == 1 else f"{d.day} {d:%b} ") + f"{d:%H:%M}"


def support_row(model, cards, now):
    row = {"name": machine_local.SUPPORT, "state": model["state"], "note": model["note"], "sleep": model["sleep"]}
    if model["state"] == "ok":
        parts = [f"holds {p['ram'] / 2 ** 30:.0f} GB of the {c['name']}" for c in cards for p in c["programs"]
                 if p["name"] == machine_local.SUPPORT][:1]
        if model["requests"] is not None:
            n = model["requests"]
            since = f" since {clock(model['since'], now)}" if model["since"] else ""
            parts.append(f"has answered {n} request{'' if n == 1 else 's'}{since}")
        row["note"] = f"{model['note']} {' and '.join(parts) or 'answers'}"
    return row


def monitoring_row(rows, away, off=False):
    """`off`: no Prometheus is set up, which is a setting and no fault."""
    if off:
        return {"name": "Monitoring", "state": "unknown", "note": "Prometheus is switched off in the settings"}
    up = [number(r["value"][1]) for r in rows]
    dead = sum(1 for v in up if v != 1)
    if away:
        state, note = "down", "Prometheus does not answer"
    elif not up:
        state, note = "warn", "Prometheus answers, its sensors are unknown"
    elif dead:
        state, note = "warn", f"Prometheus and its sensors, {dead} of {len(up)} do not answer"
    else:
        state, note = "ok", f"Prometheus and its sensors, all {len(up)} answer"
    row = {"name": "Monitoring", "state": state, "note": note}
    if shutil.which("docker"):
        row.update(command="docker compose -p monitoring restart", command_label="Restart")
    return row


def watch_late(row, watch, now):
    """The row also says it when the watch backup (`machine_local.watch_backup`) is too old."""
    if not watch:
        return row
    at, since = watch
    if now - (since if at is None else at) <= ALERTS["backup_age"]:
        return row
    last = "there is none yet" if at is None else f"the last one is from {clock(at, now)}"
    note = f"{row['note']}; watch backup older than 36 hours: {last}"
    if row["state"] in ("down", "busy"):
        return dict(row, note=note)
    if row["state"] != "warn":              # the machine's own backup is fine: the command is for this one
        row = dict(row, command="systemctl --user start watch-backup.service", command_label="Back up now")
    return dict(row, state="warn", note=note)


def backup_row(at, unit, next_backup, now, away, late=False):
    """`at`: the last good backup; `unit`: the systemd states its service is in; `late`: Prometheus answers, but the
    reading of `at` did not arrive, so None does not mean that there was none."""
    row = {"name": "Backup", "state": "unknown"}
    if unit:
        row.update(command="sudo systemctl start restic-backup.service", command_label="Back up now")
    then = f", the next is at {next_backup}" if next_backup else ""
    last = f"the last good one was at {clock(at, now)}" if at else \
        "the time of the last good one did not arrive" if late else "none has finished yet"
    if at is None and not unit and not late:
        return dict(row, note="not known without Prometheus" if away else "no backup has reported here yet")
    if "failed" in unit:
        return dict(row, state="down", note=f"the last run failed, {last}{then}")
    if "activating" in unit:
        return dict(row, state="busy", note=f"a backup is running, {last}")
    if at is None and late:
        return dict(row, note=last + then)
    if at is None or now - at > ALERTS["backup_age"]:
        return dict(row, state="warn", note=last + then)
    return dict(row, state="ok", note=f"the last one at {clock(at, now)} went well{then}")


def build(name, cfg=None, now=None):
    """The document of range `name`."""
    from . import webterm_machine                          # it asks the support model, with `fetch` of this module
    cfg, now = cfg or config.load(), now or time.time()
    base, model = (check_url(cfg[k], k) for k in ("prometheus_url", "support_model_url"))
    start, end, step = span(name, now)
    w = {"w": max(step, 3 * SCRAPE), "r": max(step, 4 * SCRAPE)}
    begun = time.monotonic()

    def ask(path, args):
        return lambda: query(base, path, args, max(0.05, LIMIT - (time.monotonic() - begun)))
    jobs = {}
    if base:
        jobs = {("now", k): ask("query", {"query": q, "time": f"{now:.3f}"}) for k, q in NOW.items()}
        for group, table in (("series", SERIES), ("gpu", GPU_SERIES)):
            jobs.update({(group, k): ask("query_range", {"query": q % w, "start": start, "end": end, "step": step})
                         for k, q in table.items()})
    own = {("own", "programs"): machine_local.programs, ("own", "cards"): machine_local.cards.get,
           ("own", "next"): machine_local.next_backup.get, ("own", "watch"): machine_local.watch_backup}
    if model:
        own["own", "model"] = lambda: webterm_machine.state(model)
    res = in_time({**own, **jobs}, LIMIT)
    got = {k: v for (g, k), v in res.items() if g == "now"}
    missing = set(jobs) - set(res)
    away = len(missing) == len(jobs)
    cards, order = gpus(got, res.get(("own", "cards")))
    val = {k: scalar(got.get(k) or []) for k in NOW if not k.startswith("gpu_") and k not in ("up", "backup_unit")}
    used, total = machine_local.memory()
    if None not in (val["ram_total"], val["ram_free"]):
        used, total = val["ram_total"] - val["ram_free"], val["ram_total"]
    dused, dtotal, davail = machine_local.disk()
    if None not in (val["disk_total"], val["disk_free"]):
        dused, dtotal, davail = val["disk_total"] - val["disk_free"], val["disk_total"], val["disk_avail"]
    btotal, bfree = val["backup_disk_total"], val["backup_disk_free"]
    series = {}
    for k in SERIES:
        rows = res.get(("series", k))
        series[k] = points(rows[0]) if rows else []
    for k in GPU_SERIES:
        rows = by_gpu(res.get(("gpu", k)))
        series.update({f"gpu{n}_{k}": points(rows[i]) if i in rows else [] for n, i in enumerate(order)})
    unit = {str(r["metric"].get("state")) for r in got.get("backup_unit") or ()}
    services = [monitoring_row(got.get("up") or [], away, off=not base),
                watch_late(backup_row(val["backup_at"], unit, res.get(("own", "next")), now, away,
                                      late=not away and ("now", "backup_at") in missing),
                           res.get(("own", "watch")), now)]
    if model:
        services.insert(0, support_row(res.get(("own", "model")) or dict(webterm_machine.NO_ANSWER), cards, now))
    return {"at": int(now), "ok": not away, "error": (AWAY if base else OFF) if away else PARTLY if missing else None,
            "step": step, "start": start, "end": end,
            "now": {"ram_used": whole(used), "ram_total": whole(total), "cpu": val["cpu"], "cpu_temp": val["cpu_temp"],
                    "disk_used": whole(dused), "disk_total": whole(dtotal), "disk_avail": whole(davail),
                    "backup_disk_used": None if None in (btotal, bfree) else whole(btotal - bfree),
                    "backup_disk_total": whole(btotal), "nvme_temp": val["nvme_temp"],
                    "nvme_temp_max": val["nvme_temp_max"], "backup_at": whole(val["backup_at"]), "net_in": val["net_in"],
                    "gpus": cards, "services": services, "programs": res.get(("own", "programs")) or []},
            "alerts": ALERTS, "series": series}


_locks = {k: threading.Lock() for k in RANGES}
_kept = {}                              # range -> (made at, body)
_age = [0]                              # raised by `forget`: a reading begun before is not kept
_age_lock = threading.Lock()
TRIES = 3                               # a sleep / wake forgets twice, at its start and its end


def forget():
    """The next request reads anew (a sleep / wake just changed the numbers), and so does one that is reading now."""
    with _age_lock:
        _age[0] += 1
        _kept.clear()


def _read(name):
    """(made at, body) of a new reading. Forgotten while it was made: made again, and never kept."""
    for _ in range(TRIES):
        age = _age[0]
        doc = build(name)
        hit = (time.monotonic(), json.dumps(doc, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        with _age_lock:
            if age == _age[0]:
                _kept[name] = hit
                break
    return hit


def only_seen(raw):
    """`body`'s answer for a person who may not put the model server to sleep: without the button (the board refuses it too)."""
    doc = json.loads(raw)
    for row in doc["now"]["services"]:
        row.pop("sleep", None)
    return json.dumps(doc).encode()


def body(query_string):
    """(status, JSON bytes) of a request's query string."""
    name = parse_qs(query_string, keep_blank_values=True).get("range", [DEFAULT_RANGE])[-1]
    if name not in RANGES:
        return 400, json.dumps({"error": "range must be one of " + ", ".join(RANGES)}).encode()
    with _locks[name]:                                     # one round per range; whoever waited gets its answer
        hit = _kept.get(name)
        if not hit or time.monotonic() - hit[0] >= KEEP:
            hit = _read(name)
    return 200, hit[1]
