"""Asks both log stores the same questions about the removed container and times them.

    search.py LINES [VICTORIALOGS LOKI]     LINES = "total" from `load.sh kill-one`; addresses default to two port-forwards
"""
import json
import re
import statistics
import sys
import time
import unicodedata
import urllib.parse
import urllib.request

LINES = int(sys.argv[1])
VL, LOKI = (sys.argv[2:4] + ["http://localhost:19428", "http://localhost:13100"][len(sys.argv[2:4]):])
NS, POD = "product-b", "talk-2"
ACCENTS, PLAIN = "Đơn hàng đã hủy theo yêu cầu", "Don hang da huy theo yeu cau"
NOW = time.time()


def get(url, **args):
    with urllib.request.urlopen(url + "?" + urllib.parse.urlencode(args), timeout=60) as r:
        return r.read().decode()


def victoria(ns, pod=None, text=None, span=(NOW - 7200, NOW)):
    q = 'kubernetes.pod_namespace:="%s"' % ns + (' kubernetes.pod_name:="%s"' % pod if pod else "")
    out = get(VL + "/select/logsql/query", query=q + (' "%s"' % text if text else ""), start=span[0], end=span[1], limit=1000000)
    return [(r["_time"], r.get("_msg", "") + (" n=%s" % r["n"] if "n" in r else "")) for r in map(json.loads, out.splitlines())]


def loki(ns, pod=None, text=None, span=(NOW - 7200, NOW)):
    q = '{namespace="%s"%s}' % (ns, ',pod="%s"' % pod if pod else "") + (' |= "%s"' % text if text else "")
    found, end = [], int(span[1] * 1e9)
    while True:   # Loki hands out at most 5000 lines at a time
        out = json.loads(get(LOKI + "/loki/api/v1/query_range", query=q, start=int(span[0] * 1e9), end=end, limit=5000))
        page = [v for s in out["data"]["result"] for v in s["values"]]
        found += page
        if len(page) < 5000:
            return found
        end = min(int(v[0]) for v in page)


def numbers(rows):
    out = []
    for _, line in rows:
        m = re.search(r"#(\d+)\]| n=(\d+)|\"n\": (\d+)", line)
        if m:
            out.append(int(next(g for g in m.groups() if g)))
    return out


def timed(f, *a, **k):
    took = []
    for _ in range(5):
        t = time.time()
        rows = f(*a, **k)
        took.append((time.time() - t) * 1000)
    return rows, statistics.median(took)


want = {i: len([n for n in range(1, LINES) if n % 1000 == i]) for i in (100, 101, 102)}
print("%-44s %14s %20s" % ("question about the removed container", "VictoriaLogs", "Loki"))


def row(name, expected, *a, **k):
    cells = []
    for store in (victoria, loki):
        rows, ms = timed(store, *a, **k)
        cells.append("%6d %5.0f ms" % (len(rows), ms))
    print("%-44s %s   %s   expected %s" % (name, cells[0], cells[1], expected))


for name, store in (("VictoriaLogs", victoria), ("Loki", loki)):
    n = numbers(store(NS, POD))
    print("%s: numbered lines %d, different %d, missing %d of %d" % (
        name, len(n), len(set(n)), len(set(range(1, LINES)) - set(n)), LINES - 1))
row("all its lines", LINES, NS, POD)
row("text with accents", want[100], NS, POD, ACCENTS)
row("text without accents", want[101], NS, POD, PLAIN)
row("accents typed as separate marks", want[102], NS, POD, unicodedata.normalize("NFD", ACCENTS))
row("its last line", 1, NS, POD, "HET pod=")
row("text, whole product", "-", NS, None, ACCENTS)
first = victoria(NS, POD)
times = sorted(t for t, _ in first)
at = time.mktime(time.strptime(times[len(times) // 2][:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
row("one minute in the middle", "about 600", NS, POD, None, (at, at + 60))
row("a word no line has", 0, NS, POD, "khongcotrongnhatky")
