"""deploy/products/watch: what the files promise, read as text (no cluster, no yaml package)."""
import os
import re
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WATCH = os.path.join(HERE, "deploy", "products", "watch")


def read(*parts):
    with open(os.path.join(WATCH, *parts), encoding="utf-8") as f:
        return f.read()


def files():
    for folder, _, names in os.walk(WATCH):
        if "__pycache__" in folder:
            continue
        for n in names:
            if not n.endswith(".pyc"):
                yield os.path.relpath(os.path.join(folder, n), WATCH)


def versions():
    return dict(re.findall(r"^([A-Z_0-9]+)=(\S+)$", read("versions.env"), re.M))


class Versions(unittest.TestCase):
    def test_every_image_has_a_full_version(self):
        seen = []
        for name in files():
            if name.endswith((".yaml", ".sh")):
                seen += re.findall(r"^\s*(?:- )?image: ([^\s{$]+)\s*$", read(name), re.M)
        seen.append(versions()["RCLONE_IMAGE"])
        self.assertGreaterEqual(len(seen), 7)
        for image in seen:
            self.assertRegex(image, r":v?\d+\.\d+[\w.-]*$", image)
            self.assertNotIn("latest", image)

    def test_the_charts_images_are_pinned(self):
        text = read("langfuse", "values.yaml")
        tags = re.findall(r"image: \{tag: \"([^\"]+)\"", text)
        self.assertEqual(len(tags), 4, "Langfuse, PostgreSQL, Valkey, SeaweedFS")
        for tag in tags:
            self.assertRegex(tag, r"^\d+\.\d+")

    def test_chart_version_and_checksum(self):
        v = versions()
        self.assertRegex(v["LANGFUSE_CHART_VERSION"], r"^\d+\.\d+\.\d+$")
        self.assertRegex(v["LANGFUSE_CHART_SHA256"], r"^[0-9a-f]{64}$")
        script = read("install.sh")
        self.assertLess(script.index("sha256sum -c"), script.index("helm upgrade"))


class Private(unittest.TestCase):
    def test_no_secret_host_name_or_home_path_in_any_file(self):
        bad = {
            "a Langfuse key": r"\b[ps]k-lf-[0-9a-f]{6}", "a long hex value": r"\b[0-9a-f]{32,}\b",
            "a private key": r"BEGIN [A-Z ]*PRIVATE KEY", "a home path": r"/home/\w|/Users/\w",
            "a tailnet name": r"\.ts\.net", "a password": r"(?i)password[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9]{8,}[\"']?\s*$",
        }
        for name in files():
            text = read(name).replace(versions()["LANGFUSE_CHART_SHA256"], "")
            for what, pattern in bad.items():
                hits = [h for h in re.findall(pattern, text, re.M) if "POSTGRES_PASSWORD" not in h]
                self.assertEqual(hits, [], "%s in %s" % (what, name))

    def test_langfuse_takes_every_secret_from_the_secret_made_at_install(self):
        text = read("langfuse", "values.yaml")
        for key in ("salt", "encryption-key", "nextauth-secret", "login-password", "project-secret-key"):
            self.assertRegex(text, r"name: watch-secrets, key: %s\}" % key)
        for part in ("postgresql:", "clickhouse:", "redis:", "s3:"):
            block = text.split("\n" + part, 1)[1].split("\n\n", 1)[0]
            self.assertIn("existingSecret: watch-secrets", block, part)
        self.assertNotRegex(text, r"(?m)^\s*(password|rootPassword|value): \"?\w{8,}")


class Limits(unittest.TestCase):
    def test_telemetry_off_and_sign_up_closed(self):
        text = read("langfuse", "values.yaml")
        self.assertRegex(text, r"telemetryEnabled: false\b")
        self.assertRegex(text, r"signUpDisabled: true\b")

    def test_every_part_has_a_memory_limit(self):
        for name in ("langfuse/clickhouse.yaml", "logs/victorialogs.yaml", "prometheus/kube-state-metrics.yaml",
                     "traces/collector.yaml"):
            text = read(name)
            self.assertEqual(len(re.findall(r"^\s+image: ", text, re.M)),
                             len(re.findall(r"limits: \{memory: \d+[MG]i\}", text)), name)
        self.assertEqual(len(re.findall(r"limits: \{(?:cpu: \"\d\", )?memory: \d+[MG]i\}", read("langfuse", "values.yaml"))), 5)

    def test_clickhouse_stays_below_its_limit_and_its_own_logs_are_capped(self):
        text = read("langfuse", "clickhouse.yaml")
        own = int(re.search(r"max_server_memory_usage: (\d+)", text).group(1))
        limit = int(re.search(r"limits: \{memory: (\d+)Gi\}", text).group(1)) << 30
        self.assertLess(own, limit * 0.85)
        for table in ("trace_log", "text_log", "metric_log", "asynchronous_metric_log", "opentelemetry_span_log", "latency_log"):
            self.assertRegex(text, r'(?m)^    %s: \{"@remove": "1"\}' % table)
        for table in ("query_log", "part_log", "error_log"):
            self.assertRegex(text, r"(?m)^    %s: \{.*INTERVAL 7 DAY DELETE" % table)

    def test_logs_are_kept_14_days_with_a_size_limit_below_the_volume(self):
        text = read("logs", "victorialogs.yaml")
        self.assertIn("-retentionPeriod=14d", text)
        size = int(re.search(r"maxDiskSpaceUsageBytes=(\d+)GiB", text).group(1))
        self.assertLess(size, int(re.search(r"storage: (\d+)Gi", text).group(1)))

    def test_trace_days_are_set(self):
        v = versions()
        self.assertGreater(int(v["TRACE_DAYS"]), 0)
        self.assertGreater(int(v["RAW_EVENT_DAYS"]), 0)

    def test_only_the_comparison_folder_holds_the_store_that_lost(self):
        for name in files():
            if name.endswith((".yaml", ".sh", ".env")) and not name.startswith("try"):
                self.assertNotRegex(read(name), r"grafana/loki|fluent-bit", name)

    def test_other_namespaces_reach_only_the_address_for_traces(self):
        rules = read("network.yaml").split("---")
        self.assertIn("podSelector: {}", rules[0])
        self.assertNotIn("namespaceSelector", rules[0])
        self.assertIn("{app: traces}", rules[1])
        self.assertEqual("".join(rules).count("namespaceSelector"), 1)


class Prometheus(unittest.TestCase):
    def test_every_scraped_address_is_a_fixed_address_of_a_part(self):
        targets = re.findall(r'targets: \["([\d.]+):(\d+)"\]', read("prometheus", "scrape.yml"))
        self.assertEqual(len(targets), 5)
        manifests = "".join(read(n) for n in files() if n.endswith(".yaml"))
        for address, port in targets:
            self.assertIn("clusterIP: %s " % address, manifests.replace("\n", " "))
            self.assertRegex(manifests, r"port: %s\b" % port)

    def test_few_alerts_and_both_disk_and_down(self):
        names = re.findall(r"- alert: (\w+)", read("prometheus", "alerts.yml"))
        self.assertLessEqual(len(names), 6)
        for name in ("WatchPartDown", "WatchDiskLow"):
            self.assertIn(name, names)


if __name__ == "__main__":
    unittest.main()
