"""The chart `product`, rendered with the pinned helm when it is there (products.sh fetches it), otherwise its files."""
import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

PLACE = Path(__file__).resolve().parent.parent / "deploy" / "products"
CHART = PLACE / "chart" / "product"


def pinned(name):
    return re.search(r"(?m)^%s=(\S+)" % name, (PLACE / "products.sh").read_text(encoding="utf-8")).group(1)


def find_helm():
    version = pinned("HELM_VERSION")
    for path in (os.environ.get("PRODUCTS_HELM"), os.path.expanduser("~/.local/share/products/helm-" + version),
                 shutil.which("helm")):
        if path and os.access(path, os.X_OK):
            said = subprocess.run([path, "version", "--short"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  universal_newlines=True, timeout=20).stdout
            if said.startswith(version):
                return path
    return None


HELM = find_helm()


def render(name="hello", *sets):
    words = [HELM, "template", name, str(CHART), "--set", "image=example/hello:1"]
    for one in sets:
        words += ["--set", one]
    return subprocess.run(words, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)


def documents(text):
    """{(kind, name): text of the document}; enough for looking, without a YAML library."""
    found = {}
    for part in re.split(r"(?m)^---$", text):
        kind = re.search(r"(?m)^kind: (\S+)", part)
        if kind:
            found[kind.group(1), re.search(r"(?m)^  name: (\S+)", part).group(1)] = part
    return found


@unittest.skipUnless(HELM, "the pinned helm is not here; the files are checked below")
class TestRendered(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        done = render("hello", "models=true", "address.tailnet=m.example.ts.net:8451", "egress[0].to=internet",
                      "egress[0].ports={443}", "secrets[0].env=API_KEY", "secrets[0].secret=mine", "secrets[0].key=k")
        assert done.returncode == 0, done.stderr
        cls.docs = documents(done.stdout)
        cls.text = done.stdout

    def test_products_place_chart_namespace_is_closed_and_limited(self):
        self.assertIn("pod-security.kubernetes.io/enforce: restricted", self.docs["Namespace", "hello"])
        quota = self.docs["ResourceQuota", "product"]
        for line in ("limits.memory: 3Gi", 'services.nodeports: "0"', 'services.loadbalancers: "0"'):
            self.assertIn(line, quota)
        closed = self.docs["NetworkPolicy", "closed"]
        self.assertIn("podSelector: {}", closed)
        self.assertIn("policyTypes: [Ingress, Egress]", closed)
        self.assertNotIn("ingress:", closed)

    def test_products_place_chart_everything_lives_in_the_products_namespace(self):
        for (kind, name), text in self.docs.items():
            if kind not in ("Namespace", "PersistentVolume"):
                self.assertRegex(text, r"(?m)^  namespace: hello$", "%s %s" % (kind, name))

    def test_products_place_chart_only_the_ingress_comes_in(self):
        rule = self.docs["NetworkPolicy", "app"]
        coming = rule[rule.index("  ingress:"):rule.index("  egress:")]
        self.assertEqual(1, coming.count("- from:"))
        self.assertIn("app.kubernetes.io/name: traefik", coming)

    def test_products_place_chart_only_named_things_go_out(self):
        full = self.docs["NetworkPolicy", "app"]
        for part in ("port: 4318", "port: 5432", "10.41.0.1/32", "port: 443", "192.168.0.0/16"):
            self.assertIn(part, full)
        plain = documents(render().stdout)["NetworkPolicy", "app"]
        self.assertEqual(2, plain[plain.index("  egress:"):].count("- to:"))        # traces, database
        self.assertNotIn("ipBlock", plain)

    def test_products_place_chart_every_container_has_limits_and_no_rights(self):
        containers = len(re.findall(r"(?m)^ +image: ", self.text))
        self.assertEqual(5, containers)            # product, its waiting step, database, nightly and last dump
        self.assertEqual(containers, len(re.findall(r"limits: \{cpu: .+, memory: .+, ephemeral-storage: \w+\}", self.text)))
        self.assertEqual(containers, self.text.count("drop: [ALL]"))
        self.assertEqual(4, self.text.count("runAsNonRoot: true"))
        self.assertEqual(4, self.text.count("automountServiceAccountToken: false"))

    def test_products_place_chart_dump_every_night_and_before_the_end(self):
        self.assertIn('schedule: "10 2 * * *"', self.docs["CronJob", "dump"])
        last = self.docs["Job", "dump-final"]
        self.assertIn("helm.sh/hook: pre-delete", last)
        self.assertIn("-final.dump", last)
        self.assertNotRegex(last, r"grep .*-final")                                 # the last dump is never cleaned up
        folder = self.docs["PersistentVolume", "hello-dumps"]
        self.assertIn("path: /backup/postgres/products/hello", folder)
        self.assertIn("persistentVolumeReclaimPolicy: Retain", folder)

    def test_products_place_chart_secrets_by_reference_and_addresses(self):
        app = self.docs["Deployment", "app"]
        self.assertIn('secretKeyRef: {name: "mine", key: "k"}', app)
        self.assertIn("http://models.machine.svc.cluster.local:8000", app)
        self.assertIn("host: hello.localhost", self.docs["Ingress", "app"])
        self.assertIn("m.example.ts.net:8451", self.docs["IngressRoute", "tailnet"])

    def test_products_place_chart_without_database(self):
        docs = documents(render("hello", "database.enabled=false").stdout)
        self.assertFalse({"StatefulSet", "CronJob", "Job", "Secret", "PersistentVolume"} & {kind for kind, _ in docs})
        self.assertNotIn("DATABASE_URL", docs["Deployment", "app"])

    def test_products_place_chart_refuses_mistakes(self):
        for name, value in (("kube-system", "port=1"), ("hello", "databse.enabled=false"), ("hello", "user=0"),
                            ("hello", "image=")):
            self.assertNotEqual(0, render(name, value).returncode, (name, value))


class TestFiles(unittest.TestCase):
    """Needs nothing: the promises that must not get lost in an edit."""

    def setUp(self):
        self.files = {path.name: path.read_text(encoding="utf-8") for path in (CHART / "templates").iterdir()}
        self.all = "\n".join(self.files.values())

    def test_products_place_chart_files_ask_for_no_rights(self):
        self.assertNotRegex(self.all, r"hostNetwork|hostPort|privileged|LoadBalancer|NodePort")
        self.assertEqual(1, self.all.count("hostPath:"))                            # the folder of the dumps
        self.assertIn("pod-security.kubernetes.io/enforce: restricted", self.files["namespace.yaml"])

    def test_products_place_chart_limits_the_disk_of_a_container(self):
        limits = [line for line in self.all.splitlines() if re.match(r"\s*limits: \{", line)]
        self.assertEqual(self.all.count("image: {{"), len(limits))
        for line in limits:
            self.assertIn("ephemeral-storage: ", line)
        self.assertIn("limits.ephemeral-storage: ", self.files["namespace.yaml"])   # the sum of them

    def test_products_place_chart_the_password_outlives_the_database(self):
        secret = self.files["database.yaml"].split("---")[0]
        self.assertIn("kind: Secret", secret)
        self.assertIn("helm.sh/resource-policy: keep", secret)

    def test_products_place_chart_files_start_closed(self):
        self.assertRegex(self.files["network.yaml"], r"podSelector: \{\}\n  policyTypes: \[Ingress, Egress\]")

    def test_products_place_chart_files_dump_before_delete(self):
        self.assertIn("helm.sh/hook: pre-delete", self.files["database.yaml"])
        self.assertIn("persistentVolumeReclaimPolicy: Retain", self.files["database.yaml"])

    def test_products_place_chart_schema_knows_every_value(self):
        schema = json.loads((CHART / "values.schema.json").read_text(encoding="utf-8"))
        values = (CHART / "values.yaml").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r"(?m)^(\w+):", values)), set(schema["properties"]) - {"global"})
        self.assertFalse(schema["additionalProperties"])

    def test_products_place_chart_images_are_pinned(self):
        values = (CHART / "values.yaml").read_text(encoding="utf-8")
        cluster = (PLACE / "machine" / "cluster.yaml").read_text(encoding="utf-8")
        images = re.findall(r"(?m)^ +image: (\S+)", values + cluster)
        self.assertEqual(2, len(images))
        for image in images:
            self.assertRegex(image, r":\d+\.\d+")
        self.assertRegex(pinned("HELM_SHA256"), r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
