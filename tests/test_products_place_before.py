"""A copy before each new version, a check after it, and the way back: the chart against a small stand-in for the
Kubernetes API (what `lookup` finds), and `products.sh up` with a fake kubectl and helm.

The same in a real cluster: deploy/products/try/versions.sh."""
import http.server
import json
import os
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from tests.ports import own_port
from tests.test_products_place_chart import CHART, HELM, PLACE, documents, render

OLD = "example/hello:old"
STORE = "example/postgres:running"
SCRIPT = "umask 022\n\"$@\" > /handover/copy\n"
COPY = {"name": "copy", "image": OLD, "command": ["sh", "-euc", SCRIPT, "sh", "old-save", "/old"],
        "env": [{"name": "A", "value": "old"}], "securityContext": {"runAsUser": 4711, "runAsGroup": 4711},
        "volumeMounts": [{"name": "files", "mountPath": "/old"}, {"name": "handover", "mountPath": "/handover"}]}
DATABASE = {"/apis/apps/v1/namespaces/hello/statefulsets/db":
            {"spec": {"template": {"spec": {"containers": [{"name": "postgres", "image": STORE}]}}}},
            "/api/v1/namespaces/hello/persistentvolumeclaims/data-db-0": {}}
FOLDER = {"/api/v1/namespaces/hello/persistentvolumeclaims/files": {}}
NIGHTLY = {"/apis/batch/v1/namespaces/hello/cronjobs/dump-files":
           {"spec": {"jobTemplate": {"spec": {"template": {"spec": {
               "initContainers": [{"name": "wait", "image": STORE}, COPY],
               "containers": [{"name": "store", "image": STORE}]}}}}}}}
KINDS = {"/api/v1": ("v1", [("secrets", "Secret"), ("persistentvolumeclaims", "PersistentVolumeClaim"), ("services", "Service"),
                            ("persistentvolumes", "PersistentVolume"), ("namespaces", "Namespace"), ("pods", "Pod"),
                            ("resourcequotas", "ResourceQuota")]),
         "/apis/apps/v1": ("apps/v1", [("statefulsets", "StatefulSet"), ("deployments", "Deployment")]),
         "/apis/batch/v1": ("batch/v1", [("cronjobs", "CronJob"), ("jobs", "Job")]),
         "/apis/networking.k8s.io/v1": ("networking.k8s.io/v1", [("networkpolicies", "NetworkPolicy"), ("ingresses", "Ingress")])}


class Api(http.server.BaseHTTPRequestHandler):
    """As much of the API as `lookup` needs: which kinds there are, and the objects in `server.objects`."""

    def do_GET(self):
        path, code = self.path.split("?")[0], 200
        if path == "/version":
            body = {"major": "1", "minor": "34", "gitVersion": "v1.34.0"}
        elif path == "/api":
            body = {"kind": "APIVersions", "versions": ["v1"]}
        elif path == "/apis":
            body = {"kind": "APIGroupList", "apiVersion": "v1", "groups": [
                {"name": name, "versions": [{"groupVersion": name + "/v1", "version": "v1"}],
                 "preferredVersion": {"groupVersion": name + "/v1", "version": "v1"}} for name in ("apps", "batch", "networking.k8s.io")]}
        elif path in KINDS:
            version, kinds = KINDS[path]
            body = {"kind": "APIResourceList", "apiVersion": "v1", "groupVersion": version, "resources": [
                {"name": name, "singularName": "", "namespaced": kind not in ("Namespace", "PersistentVolume"), "kind": kind, "verbs": ["get", "list"]}
                for name, kind in kinds]}
        elif path in self.server.objects:
            version, kinds = KINDS[path.split("/namespaces/")[0]]
            body = {"apiVersion": version, "kind": dict(kinds)[path.split("/")[-2]],
                    "metadata": {"name": path.split("/")[-1], "namespace": "hello"}}
            body.update(self.server.objects[path])
        else:
            code, body = 404, {"kind": "Status", "apiVersion": "v1", "status": "Failure", "reason": "NotFound", "code": 404}
        said = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(said)))
        self.end_headers()
        self.wfile.write(said)

    def log_message(self, *_words):
        pass


@unittest.skipUnless(HELM, "the pinned helm is not here")
class TestCopyBeforeRendered(unittest.TestCase):
    def upgrade(self, objects, *sets):
        """The documents of the chart as helm renders them for an update of what `objects` says is there."""
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Api)
        server.objects = objects
        threading.Thread(target=server.serve_forever, daemon=True).start()
        words = [HELM, "template", "hello", str(CHART), "--is-upgrade", "--dry-run=server", "--disable-openapi-validation", "--set", "image=example/hello:new",
                 "--kube-apiserver", "http://127.0.0.1:%d" % server.server_address[1]]
        for one in sets:
            words += ["--set", one]
        try:
            with tempfile.TemporaryDirectory() as home:
                done = subprocess.run(words, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30,
                                      env={"HOME": home, "PATH": os.environ["PATH"], "KUBECONFIG": "/dev/null"})
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(0, done.returncode, done.stderr)
        return documents(done.stdout)

    def before(self, docs):
        return {name for kind, name in docs if kind == "Job" and "helm.sh/hook: pre-upgrade" in docs[kind, name]}

    def test_products_place_before_only_what_is_there_is_copied(self):
        for objects, wanted in (({}, set()),                                    # a first installation
                                (DATABASE, {"dump-before"}),
                                (FOLDER, set()),                                # its files are in no backup: up warns
                                (dict(FOLDER, **NIGHTLY), {"dump-files-before"}),
                                (dict(DATABASE, **dict(FOLDER, **NIGHTLY)), {"dump-before", "dump-files-before"})):
            docs = self.upgrade(objects)
            self.assertEqual(wanted, self.before(docs))
            for name in wanted:
                job = docs["Job", name]
                for line in ("hook-delete-policy: before-hook-creation,hook-succeeded", "backoffLimit: 0", "namespace: hello"):
                    self.assertIn(line, job)
                self.assertLess(int(re.search(r"activeDeadlineSeconds: (\d+)", job).group(1)), 15 * 60)
        self.assertEqual(set(), self.before(documents(render().stdout)))
        # Never before a way back, or a broken database would block it.
        self.assertNotIn("rollback", re.sub(r"\{\{-? */\*.*?\*/", "", (CHART / "templates" / "before.yaml").read_text(), flags=re.S))

    def test_products_place_before_the_running_version_makes_the_copy(self):
        """Also when the new one names other images, another folder or no copy at all."""
        docs = self.upgrade(dict(DATABASE, **dict(FOLDER, **NIGHTLY)), "database.image=example/postgres:new", "files.path=/new",
                            "files.dump={new-save}", "env.A=new")
        base, files = docs["Job", "dump-before"], docs["Job", "dump-files-before"]
        self.assertNotRegex(base + files, r":new|new-save|/new|value: .?new")
        self.assertEqual({STORE}, set(re.findall(r"image: (\S+)", base)))
        self.assertEqual([STORE, OLD, STORE], re.findall(r"image: (\S+)", files))
        self.assertRegex(files, r"(?s)- old-save\n +- /old\n.*runAsUser: 4711.*mountPath: /old\n")
        self.assertIn(":new", docs["CronJob", "dump-files"])

    def test_products_place_before_the_pods_are_those_of_the_night(self):
        """Same rights, same network, same script; only the ending of the names and what is cleaned up differ."""
        docs = self.upgrade(dict(DATABASE, **dict(FOLDER, **NIGHTLY)), "files.path=/data", "files.dump={save}")

        def pod(kind, name):
            text = docs[kind, name]
            lines = text[text.index("labels: {role:"):].splitlines()
            depth = len(lines[1]) - len(lines[1].lstrip())
            return [lines[0]] + [line[depth:] for line in lines[1:]]
        night = "\n".join(pod("CronJob", "dump")).replace("nightly", "before").replace("head -n -14", "head -n -5")
        self.assertEqual(re.sub(r"image: \S+", "image: X", night).strip(),
                         re.sub(r"image: \S+", "image: X", "\n".join(pod("Job", "dump-before"))).strip())
        stored = ["\n".join(pod(*one)).split("  containers:")[1]
                  for one in (("CronJob", "dump-files"), ("Job", "dump-files-before"))]
        self.assertEqual(re.sub(r"image: \S+", "image: X", stored[0].replace("nightly", "before").replace("head -n -14", "head -n -5")).strip(),
                         re.sub(r"image: \S+", "image: X", stored[1]).strip())
        self.assertIn("role: copy", docs["Job", "dump-files-before"])
        self.assertIn("-before.files", docs["Job", "dump-files-before"])

    def test_products_place_before_start_within_and_the_secrets_revision(self):
        app = documents(render().stdout)["Deployment", "app"]
        self.assertIn("progressDeadlineSeconds: 180\n", app)
        self.assertNotIn("annotations", app)                                    # an update of the chart alone restarts nothing
        app = documents(render("hello", "startWithin=60", "secretsRevision=1e5a").stdout)["Deployment", "app"]
        self.assertIn("progressDeadlineSeconds: 60\n", app)
        self.assertIn('annotations: {products/secrets-revision: "1e5a"}', app[app.index("  template:"):])
        for wrong in ("startWithin=0", "startWithin=soon", "check=ask", "secretsRevision=true"):
            self.assertNotEqual(0, render("hello", wrong).returncode, wrong)

    def test_products_place_before_the_check_reaches_the_product_only(self):
        plain = documents(render().stdout)
        self.assertFalse({("Pod", "check"), ("NetworkPolicy", "check")} & set(plain))
        self.assertNotIn("role: check", "".join(plain.values()))
        docs = documents(render("hello", "check={python3,/check.py}", "port=9000", "env.A=b", "secrets[0].env=K",
                                "secrets[0].secret=mine", "secrets[0].key=k").stdout)
        pod = docs["Pod", "check"]
        for line in ("helm.sh/hook: test", "    role: check\n", '- "python3"\n        - "/check.py"', 'value: "http://app"',
                     '{name: "A", value: "b"}', "activeDeadlineSeconds: 120", "runAsNonRoot: true", "restartPolicy: Never",
                     "automountServiceAccountToken: false"):
            self.assertIn(line, pod)
        self.assertNotRegex(pod, "secretKeyRef|DATABASE_URL|volumeMounts|hostPath")
        self.assertEqual((2, 2), (pod.count("drop: [ALL]"), pod.count("limits: {")))
        rule = docs["NetworkPolicy", "check"]
        self.assertIn("policyTypes: [Ingress, Egress]", rule)
        self.assertRegex(rule, r"egress:\n +- to:\n +- podSelector:\n +matchLabels: \{role: app\}\n +ports:\n +- \{port: 9000\}\n*(#.*)?$")
        self.assertEqual(1, docs["NetworkPolicy", "app"].count("matchLabels: {role: check}"))
        for name in ("database", "dump", "closed"):
            self.assertNotIn("check", docs["NetworkPolicy", name])


class TestStored(unittest.TestCase):
    """The storing script of the database's copy, with stand-ins for the programs of PostgreSQL."""

    def store(self, top, **tools):
        helpers = (CHART / "templates" / "_helpers.tpl").read_text(encoding="utf-8")
        ending = re.search(r'define "product.unstored" -}}\n(.*)\n', helpers).group(1)
        script = re.search(r"(?m)^        - \|\n((?:          .*\n)+)", helpers.split('define "product.dumppod"')[1]).group(1)
        for old, new in (("{{ .root.Release.Name }}", "two"), ("{{ $kind }}", "before"), ("{{ $clean }}", "before"), ("{{ $keep }}", "5"),
                         ('{{ include "product.unstored" . }}', ending), ("/dumps", str(top / "dumps"))):
            script = script.replace(old, new)
        self.assertNotIn("{{", script)
        (top / "bin").mkdir(exist_ok=True)
        full = dict(pg_isready="exit 0", pg_dump='echo whole > "${2#--file=}"', pg_restore='grep -q whole "$2"', sleep="exit 0")
        full.update(tools)
        for name, body in full.items():
            (top / "bin" / name).write_text("#!/bin/bash\n%s\n" % body)
            (top / "bin" / name).chmod(0o755)
        return subprocess.run(["bash", "-euc", script], env={"PATH": "%s/bin:%s" % (top, os.environ["PATH"])}, timeout=30,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)

    def test_products_place_before_a_bad_copy_is_never_stored_and_five_stay(self):
        if os.uname().sysname != "Linux":
            self.skipTest("the script runs in a Linux container")
        with tempfile.TemporaryDirectory() as scratch:
            top = Path(scratch)
            (top / "dumps").mkdir()
            others = ["two-20200101T000000Z-%s" % end for end in ("nightly.dump", "final.dump", "before.files")]
            for name in others + ["two-2020010%dT000000Z-before.dump" % day for day in range(1, 8)]:
                (top / "dumps" / name).write_text("whole")
            here = sorted(os.listdir(str(top / "dumps")))
            for tools in ({"pg_dump": 'echo who > "${2#--file=}"'},                        # cut off, and not noticed
                          {"pg_dump": ': > "${2#--file=}"'},                               # empty
                          {"pg_dump": 'echo whole > "${2#--file=}"; exit 1'}, {"pg_dump": "exit 1"}):
                done = self.store(top, **tools)
                self.assertNotEqual(0, done.returncode, tools)
                self.assertIn("no copy was stored; free in the folder", done.stdout)
                self.assertEqual(here, sorted(os.listdir(str(top / "dumps"))), tools)
            done = self.store(top, pg_dump="exit 1", df="printf 'Avail\\n12\\n'")
            self.assertIn("IT IS FULL", done.stdout)
            done = self.store(top)
            self.assertEqual(0, done.returncode, done.stdout)
            self.assertNotIn("no copy", done.stdout)
            left = sorted(os.listdir(str(top / "dumps")))
            self.assertEqual(sorted(others), [name for name in left if name in others])
            self.assertEqual(5, len([name for name in left if name.endswith("-before.dump")]))
            self.assertNotIn("two-20200103T000000Z-before.dump", left)
            self.assertIn("two-20200104T000000Z-before.dump", left)


class TestHello(unittest.TestCase):
    """The four versions of the sample product, with a folder in place of a database."""

    def serve(self, folder, kind):
        """Starts one; its address, or None when it ends by itself."""
        port = own_port(self.addCleanup)
        app = subprocess.Popen([sys.executable, str(PLACE / "hello" / "app.py")], stderr=subprocess.DEVNULL,
                               env=dict(os.environ, HELLO_IS=kind, FOLDER=folder, PORT=str(port)))
        self.addCleanup(app.wait)
        self.addCleanup(app.kill)
        while app.poll() is None:
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                return "http://127.0.0.1:%d" % port
            except OSError:
                time.sleep(0.02)
        return None

    def run_app(self, word, folder, url=""):
        return subprocess.run([sys.executable, str(PLACE / "hello" / "app.py"), word], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=dict(os.environ, FOLDER=folder, APP_URL=url), timeout=60)

    def test_products_place_before_hello_is_what_the_trial_needs(self):
        with tempfile.TemporaryDirectory() as folder:
            good, never, wrong = (self.serve(folder, kind) for kind in ("good", "never", "wrong"))
            self.assertEqual(0, self.run_app("check", folder, good).returncode)
            self.assertEqual(b"ok\n", urllib.request.urlopen(wrong + "/healthz", timeout=30).read())
            self.assertIn(b"from -1 to -1", self.run_app("check", folder, wrong).stderr)
            with self.assertRaises(urllib.error.HTTPError) as said:
                urllib.request.urlopen(never + "/healthz", timeout=30)
            self.assertEqual(503, said.exception.code)
            said.exception.close()
            copy = Path(folder, "copy")
            copy.write_bytes(self.run_app("save", folder).stdout)
            base = sqlite3.connect(str(copy))
            self.assertEqual(2, base.execute("select count(*) from visit").fetchone()[0])
            base.close()
            self.assertIsNone(self.serve(folder, "changes"))
            self.assertIsNone(self.serve(folder, "good"))                          # the old one meets the changed database
            self.assertNotEqual(0, self.run_app("check", folder, good).returncode)
            self.assertNotEqual(0, self.run_app("save", folder + "/none").returncode)

    def test_products_place_before_the_trial_touches_nothing_else(self):
        trial = (PLACE / "try" / "versions.sh").read_text(encoding="utf-8")
        self.assertEqual("", subprocess.run(["bash", "-n", str(PLACE / "try" / "versions.sh")], stderr=subprocess.PIPE,
                                            universal_newlines=True).stderr)
        self.assertLess(trial.index("export KUBECONFIG=$WORK/kubeconfig"), trial.index("k() {"))
        self.assertLess(trial.index("trap finish EXIT"), trial.index("cluster create"))
        for part in ("CLUSTER=products-try-$$", "--kubeconfig-update-default=false", "--kubeconfig-switch-context=false",
                     '"$K3D" cluster delete "$CLUSTER"'):
            self.assertIn(part, trial)
        self.assertNotIn("localhost:5000", trial)

    def test_products_place_before_the_trial_finds_the_old_chart(self):
        """The takeover is only tried when the files of then are really there."""
        trial = (PLACE / "try" / "versions.sh").read_text(encoding="utf-8")
        commit = re.search(r"^BEFORE=(\w+)", trial, re.M).group(1)
        if subprocess.run(["git", "-C", str(PLACE), "cat-file", "-e", commit], stderr=subprocess.DEVNULL).returncode:
            self.skipTest("a clone without the old commit")
        lines = re.search(r"^git -C \"\$PLACE\" archive .*\n.*\n", trial, re.M).group(0)
        for before, wanted in ((commit, 0), ("0" * 40, 2)):
            with tempfile.TemporaryDirectory() as then:
                done = subprocess.run(["bash", "-uo", "pipefail", "-c", "stop() { exit 2; }\n" + lines], stderr=subprocess.DEVNULL,
                                      env=dict(os.environ, PLACE=str(PLACE), THEN=then, BEFORE=before))
                self.assertEqual(wanted, done.returncode)
                if not wanted:
                    self.assertIn("version: 0.1.0", Path(then, "chart", "product", "Chart.yaml").read_text())


KUBECTL = r"""
case "$*" in
    *--raw*) echo '{"groups":[]}' ;;
    *observedGeneration*) [ ! -e "$T/ready" ] || echo "2=2 1=1 1=1 1=1"; [ -e "$T/ready" ] || echo "2=2 1=1 1=1 1=" ;;
    *"jsonpath={.spec.template}"*) cat "$T/shape" ;;
    *Progressing*) cat "$T/reason" ;;
    *progressDeadlineSeconds*) echo -20 ;;
    *'type=="Available"'*) cat "$T/available" ;;
    *"get pvc"*creationTimestamp*) cat "$T/made" ;;
    *"status=deployed"*) cat "$T/deployed" ;;
    *"status in (pending"*) cat "$T/pending" ;;
    *"status!=unknown"*) cat "$T/last" ;;
    *"get job dump-before"*) cat "$T/failed" ;;
    *"get namespace"*jsonpath*) echo true ;;
    *"get pvc files"*) cat "$T/files" ;;
    *"get ingress"*) echo two.localhost ;;
    *" logs "*) echo "LOG $*" ;;
esac
"""
HELM_FAKE = r"""
echo "$*" >> "$T/log"
case "$1" in template) cat "$T/new" ;; *) . "$T/$1" ;; esac
"""


@unittest.skipUnless(os.uname().sysname == "Linux", "products.sh runs on the Linux machine of the cluster")
class TestUp(unittest.TestCase):
    CHECK = "kind: Pod\nmetadata:\n  name: check\n"
    WENT_BACK = "echo 3 > $T/last; exit 1"

    def up(self, *more, **state):
        """`up two` in a small world of files. What helm does is bash in upgrade, rollback and test. (code, said, asked)
        `run` takes the place of subprocess.run: it gets the command and its environment, and gives (code, said)."""
        run = state.pop("run", None)
        world = dict(ready="yes", shape="old", deployed="1\n", pending="", last="1\n", failed="", reason="", files="", new="", available="", made="", upgrade="echo 2 > $T/last",
                     rollback="true", test="true")
        world.update(state)
        with tempfile.TemporaryDirectory() as scratch:
            top = Path(scratch)
            for name, text in world.items():
                if name != "ready" or text:
                    (top / name).write_text(text)
            (top / "bin").mkdir()
            (top / "log").write_text("")
            for name, body in (("kubectl", KUBECTL), ("helm", HELM_FAKE), ("curl", "echo 200"), ("sleep", "exec /bin/sleep 0.02")):
                (top / "bin" / name).write_text("#!/bin/bash\n" + body)
                (top / "bin" / name).chmod(0o755)
            (top / "values.yaml").write_text("")
            command = ["bash", str(PLACE / "products.sh"), "up", "two", str(top / "values.yaml")] + list(more)
            env = {"PATH": "%s/bin:%s" % (top, os.environ["PATH"]), "HOME": scratch, "T": scratch, "LC_ALL": "C",
                   "TMPDIR": scratch, "PRODUCTS_HELM": str(top / "bin" / "helm"), "PRODUCTS_DUMPS": str(top / "dumps")}
            if run:
                code, said = run(command, env)
            else:
                done = subprocess.run(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
                code, said = done.returncode, done.stdout
            self.assertEqual([], list(top.glob("tmp*")), "scratch files are left")
            asked = [line for line in (top / "log").read_text().splitlines() if not line.startswith("template")]
            return code, said, asked

    def test_products_place_before_a_good_version_runs(self):
        code, said, asked = self.up(new=self.CHECK, upgrade="echo 2 > $T/last; mkdir -p $T/dumps/two; : > $T/dumps/two/two-1-before.dump")
        self.assertEqual((0, ["upgrade", "test"]), (code, [line.split()[0] for line in asked]), said)
        self.assertIn("--rollback-on-failure --wait", asked[0])
        self.assertNotIn("--no-hooks", asked[0])
        self.assertRegex(said, r"a copy from before this version: \S+/dumps/two/two-1-before\.dump\n")
        self.assertIn("two is up: http://two.localhost:8480", said)

    def test_products_place_before_a_first_installation_is_never_taken_away(self):
        """helm would uninstall it; often only a secret is missing, which needs the product to exist."""
        for ready, code in (("yes", 0), ("", 4)):
            done = self.up(deployed="", last="", ready=ready)
            self.assertEqual(code, done[0], done[1])
            self.assertNotIn("--rollback-on-failure", done[2][0])
        self.assertIn("two is DOWN and NEEDS YOU", done[1])

    def test_products_place_before_no_copy_no_upgrade(self):
        fails = dict(upgrade="echo job.batch/dump-before > $T/failed; " + self.WENT_BACK, new=self.CHECK)
        code, said, asked = self.up(**fails)
        self.assertEqual((1, 1), (code, len(asked)), said)
        self.assertRegex(said, r"(?s)LOG .*job.batch/dump-before.*NO COPY could be made.*two was not changed.*--without-copy")
        code, said, asked = self.up(ready="", **fails)
        self.assertEqual((4, 1), (code, len(asked)), said)
        code, said, asked = self.up("--without-copy")
        self.assertEqual(0, code, said)
        self.assertIn("--no-hooks", asked[0])
        code, said, asked = self.up("--witout-copy")
        self.assertEqual((1, []), (code, asked), said)

    def test_products_place_before_a_version_that_does_not_start_goes_back(self):
        code, said, asked = self.up(upgrade=self.WENT_BACK, new=self.CHECK)
        self.assertEqual((3, ["upgrade", "test"]), (code, [line.split()[0] for line in asked]), said)      # the old one is asked too
        self.assertRegex(said, r"(?s)did not become ready.*two WENT BACK: the version from before runs again")
        for state in ({"upgrade": "rm $T/ready; " + self.WENT_BACK},                # the old one does not start any more
                      {"upgrade": "echo new > $T/shape; " + self.WENT_BACK},        # helm could not go back: this is the new one
                      {"upgrade": self.WENT_BACK, "test": "exit 1"}):               # it starts, and answers wrong
            code, said, asked = self.up(new=self.CHECK, **state)
            self.assertEqual(4, code, said)
            self.assertRegex(said, "NEEDS? YOU")
            self.assertNotIn("runs again", said)

    def test_products_place_before_a_failure_from_before_the_way_back_does_not_count(self):
        """The deployment tells it for a moment longer; helm then says that the way back failed too."""
        late = "rm $T/ready; echo ProgressDeadlineExceeded > $T/reason; (/bin/sleep 0.1; : > $T/ready) & "
        code, said, _asked = self.up(upgrade=late + self.WENT_BACK, new=self.CHECK)
        self.assertEqual(3, code, said)
        code, said, _asked = self.up(upgrade="rm $T/ready; echo ProgressDeadlineExceeded > $T/reason; " + self.WENT_BACK)
        self.assertEqual(4, code, said)

    def test_products_place_before_a_version_that_answers_wrong_goes_back(self):
        wrong = "[ -e $T/asked ] && exit 0; : > $T/asked; exit 1"
        new = "echo new > $T/shape; echo 2 > $T/last"
        code, said, asked = self.up(new=self.CHECK, upgrade=new, test=wrong, rollback="echo old > $T/shape")
        self.assertEqual((3, "rollback two 1 --wait"), (code, " ".join(asked[2].split()[:4])), said)
        self.assertRegex(said, r"(?s)LOG .*pod/check.*its check failed.*WENT BACK")
        # helm's own word on the way back does not count, what runs does
        self.assertEqual(3, self.up(new=self.CHECK, upgrade=new, test=wrong, rollback="echo old > $T/shape; exit 1")[0])
        code, said, asked = self.up(new=self.CHECK, upgrade=new, test=wrong, rollback="exit 1")
        self.assertEqual(4, code, said)
        code, said, asked = self.up(new=self.CHECK, upgrade=new, test=wrong, deployed="")
        self.assertEqual((4, 2), (code, len(asked)), said)
        self.assertIn("ANSWERS WRONG, and there is no version to go back to", said)

    def test_products_place_before_a_product_that_is_down_is_only_repaired_forward(self):
        code, said, asked = self.up(ready="", upgrade="echo 2 > $T/last; : > $T/ready")
        self.assertEqual(0, code, said)
        self.assertIn("no version to go back to", said)
        self.assertNotIn("--rollback-on-failure", asked[0])
        self.assertNotIn("--no-hooks", asked[0])                                    # the copy is made all the same

    def test_products_place_before_helm_refuses_or_is_busy(self):
        code, said, asked = self.up(upgrade="echo 'Error: values are wrong' >&2; exit 1")
        self.assertEqual((1, 1), (code, len(asked)), said)
        self.assertRegex(said, r"(?s)values are wrong.*two was not changed")
        code, said, asked = self.up(pending="2\n")
        self.assertEqual((1, []), (code, asked), said)
        self.assertRegex(said, r"another up of two is running, or one was cut off(?s:.*)rollback two 1 --namespace products")

    def test_products_place_before_files_that_nothing_copied_until_now_are_told(self):
        claim = "kind: PersistentVolumeClaim\nmetadata:\n  name: files\n"
        code, said, _asked = self.up(files="pvc/files", new=claim)
        self.assertEqual(0, code, said)
        self.assertIn("WARNING: no copy of the files of two before this version", said)

    # A new version that answers wrong, and the old one that comes back and answers right.
    WRONG = dict(new=CHECK, upgrade="/bin/sleep 0.3; echo new > $T/shape; echo 2 > $T/last", test="grep -q old $T/shape",
                 rollback="echo old > $T/shape; echo 3 > $T/last")
    WENT = ["upgrade", "test", "rollback", "test"]

    def test_products_place_before_a_closed_pipe_does_not_stop_it(self):
        def lost(command, env):
            job = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            first = job.stdout.readline().decode()
            job.stdout.close()
            return job.wait(60), first
        code, said, asked = self.up(run=lost, **self.WRONG)
        self.assertEqual((3, self.WENT), (code, [line.split()[0] for line in asked]), said)

    def test_products_place_before_closed_streams_do_not_hold_it(self):
        """`up` gives its answer and ends, and the product's lock is free for the next one."""
        for closed in (">&- 2>&-", "<&- >&- 2>&-", "<&-", ">&-", "2>&-"):
            def shut(command, env):
                job = subprocess.Popen(["bash", "-c", 'exec "$@" ' + closed, "up"] + command, env=env, start_new_session=True,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    first = job.wait(20)
                except subprocess.TimeoutExpired:
                    os.killpg(job.pid, signal.SIGKILL)
                    job.wait()
                    first = "it hangs"
                after = subprocess.run(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
                return (first, after.returncode), after.stdout.decode()
            with self.subTest(closed=closed):
                code, said, asked = self.up(run=shut, **dict(self.WRONG, rollback="echo old > $T/shape; echo 1 > $T/last"))
                self.assertEqual(((3, 3), self.WENT * 2), (code, [line.split()[0] for line in asked]), said)

    def test_products_place_before_a_hangup_does_not_stop_it(self):
        """The whole group gets it, again and again from the first word on: helm, the wait for the ingress, the check, the way back."""
        def hung(command, env):
            job = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
            said = job.stdout.readline()
            while job.poll() is None:
                os.killpg(job.pid, signal.SIGHUP)
                time.sleep(0.02)
            said += job.stdout.read()
            job.stdout.close()
            return job.returncode, said.decode()
        code, said, asked = self.up(run=hung, **self.WRONG)
        self.assertEqual((3, self.WENT), (code, [line.split()[0] for line in asked]), said)
        self.assertIn("two WENT BACK", said)

    def test_products_place_before_one_up_at_a_time(self):
        """Also while the first asks its check, when helm calls the version `deployed`. Afterwards the way is free at once."""
        def twice(command, env):
            first = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            limit = time.time() + 30
            while not Path(env["T"], "asking").exists() and time.time() < limit:
                time.sleep(0.02)
            second = subprocess.run(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
            Path(env["T"], "go").write_text("")
            said = first.communicate(timeout=60)[0]
            third = subprocess.run(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
            return (first.returncode, second.returncode, third.returncode), (said + second.stdout + third.stdout).decode()
        ask = ": > $T/asking; for _ in $(seq 500); do [ -e $T/go ] && break; /bin/sleep 0.02; done"
        code, said, asked = self.up(run=twice, new=self.CHECK, test=ask)
        self.assertEqual(((0, 1, 0), ["upgrade", "test"] * 2), (code, [line.split()[0] for line in asked]), said)
        self.assertIn("another up of two is running. Nothing was changed.", said)

    def test_products_place_before_no_copy_of_a_product_that_never_ran(self):
        made = "2026-12-27T10:00:05Z\n2026-12-27T10:00:01Z\n"
        claim = "kind: PersistentVolumeClaim\nmetadata:\n  name: files\n"
        repair = dict(files="pvc/files", new=claim, ready="", upgrade="echo 2 > $T/last; : > $T/ready")
        for state, copied in (({"available": "False 2026-12-27T10:00:03Z", "made": made}, False),
                              ({"available": "", "made": made}, False),
                              ({"available": "False 2026-12-27T10:00:40Z", "made": made}, True),      # it ran, and is down now
                              ({"available": "True 2026-12-27T10:00:03Z", "made": made}, True),
                              ({"available": "False 2026-12-27T10:00:03Z", "made": ""}, True),        # in doubt
                              ({"available": "False what", "made": made}, True),
                              ({"available": "", "made": made, "shape": ""}, True)):                  # the deployment was deleted
            with self.subTest(**state):
                code, said, asked = self.up(**dict(repair, **state))
                self.assertEqual((0, copied), (code, "--no-hooks" not in asked[0]), said)
                self.assertEqual(not copied, "no version of two ever ran, so there is nothing to copy" in said)


if __name__ == "__main__":
    unittest.main()
