#!/usr/bin/env python3
"""What stands beside the cluster of flux.sh.

    beside.py alerts PORT FILE     takes what `ship` tells Alertmanager; a line of FILE for each alert
    beside.py forward PORT TO      leads PORT to TO:5000, as the forwarder of the machine leads to its registry
    beside.py explain NAME SHARE   how Flux, helm, Kubernetes and the note of `ship` see a product, for a line that says FAIL
    beside.py -c FILE ...          in place of Grype: an image with the label `hole` has a serious hole, any other has none"""
import datetime
import hashlib
import http.server
import json
import shutil
import socket
import subprocess
import sys
import tarfile
import threading


def alerts(port, path):
    class Alerts(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            for one in json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")):
                with open(path, "a", encoding="utf-8") as file:
                    file.write(json.dumps(one) + "\n")
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_):
            pass
    http.server.ThreadingHTTPServer(("127.0.0.1", int(port)), Alerts).serve_forever()


def lead(one, other):
    try:
        with one.makefile("rb", 0) as source, other.makefile("wb", 0) as target:
            shutil.copyfileobj(source, target)
        other.shutdown(socket.SHUT_WR)
    except OSError:
        pass


def serve(one, to):
    with one, socket.create_connection((to, 5000)) as other:
        back = threading.Thread(target=lead, args=(other, one), daemon=True)
        back.start()
        lead(one, other)
        back.join()


def forward(port, to):
    with socket.create_server(("", int(port)), backlog=128) as server:
        while True:
            threading.Thread(target=serve, args=(server.accept()[0], to), daemon=True).start()


def explain(name, share):
    def get(space, *words):
        done = subprocess.run(["kubectl", "-n", space, "get"] + list(words) + ["-o", "json"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if done.returncode:
            print("?", done.stderr.decode("utf-8", "replace").strip()[-200:])
        return json.loads(done.stdout.decode("utf-8")) if done.stdout.strip() else {}

    def conditions(status):
        for one in status.get("conditions") or []:
            print(" ", one["type"], one["status"], one.get("lastTransitionTime"), one.get("reason"), " ".join(one.get("message", "").split())[:300])

    def events(space, about, last):
        found = [one for one in get(space, "events").get("items", []) if about in ("", one["involvedObject"]["name"])]
        for one in sorted(found, key=lambda one: one.get("lastTimestamp") or one.get("eventTime") or "")[-last:]:
            print(" ", one.get("lastTimestamp") or one.get("eventTime"), one["involvedObject"]["name"], one.get("reason"), " ".join(one.get("message", "").split())[:260])

    print("-- Flux:")
    status = get("products", "helmreleases.helm.toolkit.fluxcd.io", name).get("status") or {}
    conditions(status)
    for one in status.get("history") or []:
        print("  history: version", one.get("version"), one.get("status"), one.get("lastDeployed"))
    events("products", name, 8)
    notes = [one["metadata"]["labels"] for one in get("products", "secret", "-l", "owner=helm,name=" + name).get("items", [])]
    print("-- helm:", *["%s=%s" % (one.get("version"), one.get("status")) for one in notes])
    print("-- Kubernetes:")
    app = get(name, "deployment", "app")
    if app:
        status = app.get("status") or {}
        print("  generation", app["metadata"].get("generation"), "startWithin", app["spec"].get("progressDeadlineSeconds"),
              app["spec"]["template"]["spec"]["containers"][0]["image"], {key: status[key] for key in status if key != "conditions"})
        conditions(status)
    for pod in get(name, "pods").get("items", []):
        ready = [(one["name"], one.get("ready"), one.get("restartCount")) for one in pod["status"].get("containerStatuses") or []]
        print("  pod", pod["metadata"]["name"], pod["status"].get("phase"), pod["metadata"].get("creationTimestamp"), ready)
    events(name, "", 12)
    try:
        with open("%s/ship/%s.json" % (share, name), encoding="utf-8") as file:
            print("-- the note of ship:", json.dumps(json.load(file)))
    except (OSError, ValueError) as error:
        print("-- no note of ship:", type(error).__name__)


def grype(words):
    if "status" in words:
        now = datetime.datetime.now(datetime.timezone.utc)
        print(json.dumps({"built": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "valid": True}))
    elif "update" not in words:
        out = dict(word.split("=", 1) for word in words if "=" in word)
        with tarfile.open(words[-1].split(":", 1)[-1]) as image:
            config = image.extractfile(json.load(image.extractfile("manifest.json"))[0]["Config"]).read()
        hole = {"vulnerability": {"id": "CVE-0000-0000", "severity": "High", "fix": {"state": "fixed", "versions": ["2"]}},
                "artifact": {"name": "stand-in", "version": "1", "type": "apk"}}
        bad = ((json.loads(config.decode("utf-8")).get("config") or {}).get("Labels") or {}).get("hole")
        with open(out["json"], "w", encoding="utf-8") as file:
            json.dump({"matches": [hole] if bad else [], "distro": {"name": "alpine", "version": "3"}, "descriptor": {"name": "grype"},
                       "source": {"target": {"imageID": "sha256:" + hashlib.sha256(config).hexdigest()}}}, file)
        with open(out["cyclonedx-json"], "w", encoding="utf-8") as file:
            json.dump({"components": [{"type": "library", "name": "stand-in"}]}, file)


if __name__ == "__main__":
    known = {"alerts": alerts, "forward": forward, "explain": explain}
    if sys.argv[1] in known:
        known[sys.argv[1]](*sys.argv[2:])
    else:
        grype(sys.argv[1:])
