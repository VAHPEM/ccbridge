"""deploy/products/watch: the address for traces. The factory's own sessions reach it on loopback only and have a project of
their own, kept 30 days; a product is sorted by its namespace and gets no key. No cluster: a fake kubectl notes everything."""
import contextlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WATCH = os.path.join(HERE, "deploy", "products", "watch")
KEY = "sk-lf-geheim"

KUBECTL = r"""#!/bin/sh
echo "kubectl $*" >> "$FAKE/calls"
case "$*" in
  "-n watch get secret watch-projects") [ -e "$FAKE/names" ] ;;
  *"create secret generic watch-projects") : > "$FAKE/names" ;;
  *"get secret watch-projects -o go-template"*) cat "$FAKE/names" ;;
  *"get secret watch-projects -o jsonpath"*) printf '%s' "$FAKE_SECRET" | base64 ;;
  *"patch secret watch-projects"*) cat >> "$FAKE/patches" ;;
  *"exec -i deployment/langfuse-web"*) cat >> "$FAKE/exec-stdin"; exit "${FAKE_EXEC:-0}" ;;
  "apply -f -") cat > "$FAKE/projects.yaml" ;;
  *"--multiquery") q=$(cat); echo "$q" >> "$FAKE/sql"
     case "$q" in *"LIKE"*) echo 0 ;; *"count()"*) echo 1 ;; esac ;;
  *"weed shell"*) cat > /dev/null ;;
esac
"""


def read(*parts):
    with open(os.path.join(WATCH, *parts), encoding="utf-8") as f:
        return f.read()


class Address(unittest.TestCase):
    def setUp(self):
        self.collector = read("traces", "collector.yaml")

    def test_products_watch_factory_port_is_open_on_loopback_only(self):
        ports = re.findall(r"\{[^{}]*hostPort[^{}]*\}", self.collector)
        self.assertEqual(ports, ["{name: factory, containerPort: 4319, hostIP: 127.0.0.1, hostPort: 4318}"])
        for name in ("traces/collector.yaml", "network.yaml", "langfuse/values.yaml", "langfuse/clickhouse.yaml"):
            self.assertNotRegex(read(*name.split("/")), r"hostNetwork: true|NodePort|LoadBalancer|externalIPs", name)

    def test_products_watch_factory_port_is_closed_to_products(self):
        rule = [r for r in read("network.yaml").split("---") if "namespaceSelector" in r]
        self.assertEqual(len(rule), 1)
        self.assertIn("{app: traces}", rule[0])
        self.assertEqual(re.findall(r"port: (\d+)", rule[0]), ["4318"])
        service = self.collector.split("kind: Service\n", 1)[1].split("---")[0]
        self.assertNotIn("4319", service)

    def test_products_watch_factory_and_products_have_the_agreed_address(self):
        service = self.collector.split("kind: Service\n", 1)[1].split("---")[0]
        self.assertIn("metadata: {name: traces, namespace: watch}", service)
        self.assertIn("{name: otlp, port: 4318}", service)
        self.assertIn('otlp/products: {protocols: {http: {endpoint: "0.0.0.0:4318"}}}', self.collector)
        self.assertIn('otlp/factory: {protocols: {http: {endpoint: "0.0.0.0:4319"}}}', self.collector)

    def test_products_watch_factory_memory_bounds_fit_in_each_other(self):
        limit = int(re.search(r"limits: \{memory: (\d+)Mi\}", self.collector).group(1))
        soft = int(re.search(r"limit_mib: (\d+)", self.collector).group(1))
        self.assertLess(soft, limit)

    def test_products_watch_factory_what_a_sender_says_about_its_namespace_is_thrown_away_first(self):
        self.assertIn("resource/forget: {attributes: [{key: k8s.namespace.name, action: delete}]}", self.collector)
        line = re.search(r"traces/_in: .*processors: \[(.*?)\]", read("project.sh")).group(1).split(", ")
        self.assertLess(line.index("resource/forget"), line.index("k8s_attributes"))


class Projects(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="watch-factory-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.fake = os.path.join(self.tmp, "fake")
        os.makedirs(self.fake)
        path = os.path.join(self.fake, "kubectl")
        with open(path, "w") as f:
            f.write(KUBECTL)
        os.chmod(path, 0o755)

    def run_script(self, name, *args, **env):
        full = {"PATH": self.fake + ":/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "FAKE": self.fake, "HOME": self.tmp,
                "FAKE_SECRET": KEY}
        full.update(env)
        return subprocess.run(["sh", os.path.join(WATCH, name)] + list(args), env=full, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)

    def read(self, name):
        path = os.path.join(self.fake, name)
        if not os.path.exists(path):
            return ""
        with open(path) as f:
            return f.read()

    def known(self, *names):
        with open(os.path.join(self.fake, "names"), "w") as f:
            f.write("".join(n + "\n" for n in names))

    def test_products_watch_factory_has_a_project_and_a_pipeline_of_its_own(self):
        r = self.run_script("project.sh", "factory")
        self.assertEqual(r.returncode, 0, r.stdout)
        made = self.read("projects.yaml")
        self.assertIn("traces/factory: {receivers: [otlp/factory], processors: [memory_limiter, transform/factory], "
                      "exporters: [otlp_http/factory]}", made)
        self.assertIn('langfuse-project-id: "factory"', made)
        self.assertNotIn('== "factory"', made, "no product can write there by its namespace")
        self.assertIn("default_pipelines: [traces/products]", made)

    def test_products_watch_factory_install_makes_the_project(self):
        self.assertRegex(read("install.sh"), r"(?m)^\./project\.sh factory$")

    def test_products_watch_factory_and_each_product_are_kept_apart(self):
        self.known("factory", "hello")
        r = self.run_script("project.sh", "shop")
        self.assertEqual(r.returncode, 0, r.stdout)
        made = self.read("projects.yaml")
        for name in ("hello", "shop"):
            self.assertIn("condition: 'attributes[\"k8s.namespace.name\"] == \"%s\"', pipelines: [traces/%s]" % (name, name), made)
            self.assertIn("traces/%s: {receivers: [routing], exporters: [otlp_http/%s]}" % (name, name), made)
            self.assertIn("${file:/keys/%s}" % name, made)
        self.assertEqual(re.findall(r'"stringData":\{"([^"]+)"', self.read("patches")), ["shop"], "a known key is not replaced")

    def test_products_watch_factory_keys_are_never_printed_or_on_a_command_line(self):
        r = self.run_script("project.sh", "factory", "shop")
        made = re.findall(r"sk-lf-[0-9a-f]{32}", self.read("patches"))
        self.assertEqual(len(set(made)), 2)
        for key in made + [KEY]:
            for where in (r.stdout, self.read("calls"), self.read("projects.yaml")):
                self.assertNotIn(key, where)
        self.assertIn(KEY, self.read("exec-stdin"))

    def test_products_watch_factory_a_bad_name_changes_nothing(self):
        for name in ("a b", "Shop", "-x", "x-", "products", "watch", "", "a" * 61, 'x"y'):
            self.assertEqual(self.run_script("project.sh", name).returncode, 2, name)
        self.assertEqual(self.read("calls"), "")

    def test_products_watch_factory_the_collector_is_left_alone_when_langfuse_fails(self):
        r = self.run_script("project.sh", "shop", FAKE_EXEC="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.read("projects.yaml"), "")
        self.assertNotIn("rollout restart", self.read("calls"))

    def test_products_watch_factory_traces_are_kept_30_days(self):
        self.assertRegex(read("versions.env"), r"(?m)^FACTORY_DAYS=30$")
        r = self.run_script("keep-days.sh")
        self.assertEqual(r.returncode, 0, r.stdout)
        for table in ("events_full", "events_core", "observations", "traces", "scores"):
            self.assertRegex(self.read("sql"), r"ALTER TABLE default\.%s MODIFY TTL .*INTERVAL 90 DAY DELETE, .*"
                             r"INTERVAL 30 DAY DELETE WHERE project_id = 'factory'" % table)


@contextlib.contextmanager
def ready():
    """A Projects case that is set up, for the tests below that are called by their plain name."""
    case = Projects()
    try:
        case.setUp()
        yield case
    finally:
        case.doCleanups()


def test_products_watch_factory_a_project_named_in_breaks_nothing():
    with ready() as case:
        case.known("factory")
        r = case.run_script("project.sh", "in")
        case.assertEqual(r.returncode, 0, r.stdout)
        pipelines = re.findall(r"(?m)^ +(traces/[^:\s]+): \{", case.read("projects.yaml").split("pipelines:\n", 1)[1])
        case.assertEqual(sorted(pipelines), ["traces/_in", "traces/factory", "traces/in", "traces/products"])


def test_products_watch_factory_days_above_the_products_days():
    with ready() as case:
        watch = os.path.join(case.tmp, "watch")
        shutil.copytree(WATCH, watch)
        with open(os.path.join(watch, "versions.env"), "a") as f:
            f.write("\nTRACE_DAYS=90\nFACTORY_DAYS=91\n")
        r = case.run_script(os.path.join(watch, "keep-days.sh"))   # an absolute path wins over WATCH
        case.assertEqual(r.returncode, 2, r.stdout)
        case.assertIn("FACTORY_DAYS", r.stdout)
        case.assertEqual(case.read("calls"), "")
        with open(os.path.join(watch, "versions.env"), "a") as f:
            f.write("FACTORY_DAYS=90\n")
        case.assertEqual(case.run_script(os.path.join(watch, "keep-days.sh")).returncode, 0)


if __name__ == "__main__":
    unittest.main()
