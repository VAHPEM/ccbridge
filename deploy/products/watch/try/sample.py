"""Memory and processor of the pods in one namespace, read from the cgroups inside a k3d node.

    sample.py NODE NAMESPACE SECONDS OUT.csv      one row per pod every 5 seconds
    sample.py --table OUT.csv [FROM TO]           mean and peak per app (seconds since the start)

anon = memory the program itself holds; working = anon + kernel + files in active use (what `kubectl top` shows).
"""
import collections
import csv
import json
import subprocess
import sys
import time

READ = r"""for d in $(find /sys/fs/cgroup/kubepods* -maxdepth 3 -type d -name 'pod*' -o -maxdepth 3 -type d -name '*-pod*.slice'); do
echo "P $d $(cat $d/memory.current) $(awk '$1=="anon"||$1=="inactive_file"{printf "%s ",$2}' $d/memory.stat) $(awk '$1=="usage_usec"{print $2}' $d/cpu.stat)"; done"""


def pods(ns):
    out = subprocess.run(["kubectl", "get", "pods", "-n", ns, "-o", "json"], capture_output=True, text=True, check=True).stdout
    found = {}
    for p in json.loads(out)["items"]:
        lab = p["metadata"].get("labels", {})
        name = lab.get("app") or lab.get("app.kubernetes.io/component") or lab.get("app.kubernetes.io/name") or p["metadata"]["name"]
        found[p["metadata"]["uid"].replace("-", "")] = name
    return found


def sample(node, ns, seconds, path):
    start, names = time.time(), {}
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t", "app", "anon", "working", "cpu_usec"])
        while time.time() - start < seconds:
            names.update(pods(ns))
            out = subprocess.run(["docker", "exec", node, "sh", "-c", READ], capture_output=True, text=True).stdout
            for line in out.splitlines():
                parts = line.split()
                if len(parts) != 6:
                    continue
                _, d, cur, x, y, cpu = parts
                uid = d.rsplit("pod", 1)[1].replace(".slice", "").replace("_", "").replace("-", "")
                if uid in names:
                    # memory.stat lists anon before inactive_file
                    w.writerow([int(time.time() - start), names[uid], x, int(cur) - int(y), cpu])
            f.flush()
            time.sleep(5)


def table(path, lo=0, hi=10 ** 9):
    rows = collections.defaultdict(list)
    for r in csv.DictReader(open(path)):
        if lo <= int(r["t"]) <= hi:
            rows[r["app"]].append((int(r["t"]), int(r["anon"]), int(r["working"]), int(r["cpu_usec"])))
    total = [0, 0, 0, 0, 0.0]
    print("%-28s %9s %9s %9s %9s %9s" % ("app", "anon avg", "anon max", "work avg", "work max", "cpu cores"))
    for app, v in sorted(rows.items()):
        m = 1048576
        cpu = (v[-1][3] - v[0][3]) / 1e6 / max(1, v[-1][0] - v[0][0])
        c = [sum(x[1] for x in v) / len(v) / m, max(x[1] for x in v) / m, sum(x[2] for x in v) / len(v) / m, max(x[2] for x in v) / m, cpu]
        total = [a + b for a, b in zip(total, c)]
        print("%-28s %9.0f %9.0f %9.0f %9.0f %9.3f" % ((app,) + tuple(c)))
    print("%-28s %9.0f %9.0f %9.0f %9.0f %9.3f   (MiB)" % (("sum",) + tuple(total)))


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[0] == "--table":
        table(a[1], *map(int, a[2:4]))
    else:
        sample(a[0], a[1], int(a[2]), a[3])
