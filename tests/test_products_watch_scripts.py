"""deploy/products/watch: the scripts, run against a fake kubectl and helm that write down what they were given."""
import contextlib
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WATCH = os.path.join(HERE, "deploy", "products", "watch")
SECRET = "geheim-nur-im-cluster"

KUBECTL = r"""#!/bin/sh
echo "kubectl $*" >> "$FAKE/calls"
case "$*" in
  "get namespace watch") [ -z "${FAKE_NO_NAMESPACE:-}" ] ;;
  "-n watch get secret watch-secrets") [ -e "$FAKE/has-secret" ] ;;
  *"get secret watch-secrets -o jsonpath"*) printf '%s' "$FAKE_SECRET" | base64 ;;
  *"get secret watch-secrets -o go-template=apiVersion"*) printf 'data:\n  encryption-key: QUFB\n' ;;
  *"get secret watch-secrets -o go-template"*) printf '  encryption-key: %s\n' "${FAKE_KEY:-QUFB}" ;;
  "create -f -"|"apply --server-side"*) cat >> "$FAKE/stdin" ;;
  *"clickhouse-client"*"--multiquery'"|*"--multiquery") q=$(cat); echo "$q" >> "$FAKE/sql"
     case "$q" in *"LIKE"*) echo "${FAKE_TTL_SET:-0}" ;; *"count()"*) echo 1 ;; esac ;;
  *"RESTORE DATABASE default"*) cat "$FAKE/sql" > "$FAKE/sql-before" 2>/dev/null; : > "$FAKE/sql" ;;
  "-n watch get secret watch-projects -o go-template"*) printf 'factory\nshop\n' ;;
  *"get secret watch-projects -o jsonpath"*) printf '%s' "$FAKE_SECRET" | base64 ;;
  *"exec -i deployment/langfuse-web"*|"apply -f -") cat > /dev/null ;;
  *"weed shell"*) cat >> "$FAKE/weed" ;;
  *"pg_dump"*) [ -z "${FAKE_EMPTY_DUMP:-}" ] && echo dump; exit 0 ;;
  *"cat /var/lib/clickhouse/backups/now.zip"*) echo zip ;;
  *"rclone copy s3:langfuse /tmp/o"*) echo tar ;;
esac
"""
HELM = r"""#!/bin/sh
echo "helm $*" >> "$FAKE/calls"
[ "$1" = pull ] || exit 0
while [ $# -gt 1 ]; do [ "$1" = -d ] && d=$2; shift; done
echo "not the chart" > "$d/langfuse-$FAKE_CHART.tgz"
"""


class Scripts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="watch-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.watch = os.path.join(self.tmp, "watch")
        shutil.copytree(WATCH, self.watch, ignore=shutil.ignore_patterns("__pycache__"))
        self.fake = os.path.join(self.tmp, "fake")
        os.makedirs(self.fake)
        for name, text in (("kubectl", KUBECTL), ("helm", HELM)):
            path = os.path.join(self.fake, name)
            with open(path, "w") as f:
                f.write(text)
            os.chmod(path, 0o755)
        with open(os.path.join(WATCH, "versions.env")) as f:
            self.versions = dict(re.findall(r"^([A-Z_0-9]+)=(\S+)$", f.read(), re.M))

    def run_script(self, name, *args, **env):
        full = {"PATH": self.fake + ":/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "FAKE": self.fake, "HOME": self.tmp,
                "FAKE_SECRET": SECRET, "FAKE_CHART": self.versions["LANGFUSE_CHART_VERSION"], "TMPDIR": self.tmp}
        full.update(env)
        return subprocess.run(["sh", os.path.join(self.watch, name)] + list(args), env=full, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)

    def read(self, name):
        path = os.path.join(self.fake, name)
        if not os.path.exists(path):
            return ""
        with open(path) as f:
            return f.read()

    def has_secret(self):
        open(os.path.join(self.fake, "has-secret"), "w").close()

    def test_install_makes_secrets_through_stdin_and_prints_none(self):
        r = self.run_script("install.sh", WATCH_EMAIL="a@example.org")
        made = self.read("stdin")
        values = re.findall(r'"((?:[ps]k-lf-)?[0-9a-f]{24,64})"', made)
        self.assertGreaterEqual(len(values), 9)
        self.assertEqual(len(re.findall(r'encryption-key: "[0-9a-f]{64}"', made)), 1)
        for value in values:
            self.assertNotIn(value, r.stdout)
            self.assertNotIn(value, self.read("calls"), "a secret on a command line")

    def test_install_stops_when_the_chart_is_another_one(self):
        r = self.run_script("install.sh", WATCH_EMAIL="a@example.org")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("stopped", r.stdout)
        self.assertNotIn("helm upgrade", self.read("calls"))

    def test_a_second_install_keeps_the_secrets(self):
        self.has_secret()
        self.run_script("install.sh")
        self.assertEqual(self.read("stdin"), "")

    def test_install_refuses_an_address_that_would_break_the_manifest(self):
        r = self.run_script("install.sh", WATCH_EMAIL='a"b@example.org')
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.read("stdin"), "")

    def test_keep_days_sets_every_table_and_the_raw_copies(self):
        r = self.run_script("keep-days.sh")
        self.assertEqual(r.returncode, 0, r.stdout)
        sql = self.read("sql")
        days = self.versions["TRACE_DAYS"]
        for table in ("events_full", "events_core", "observations", "traces", "scores"):
            self.assertRegex(sql, r"ALTER TABLE default\.%s MODIFY TTL toDate\(\w+\) \+ INTERVAL %s DAY DELETE" % (table, days))
        self.assertIn("-ttl=%sd" % self.versions["RAW_EVENT_DAYS"], self.read("weed"))

    def test_keep_days_leaves_a_table_that_is_right_already(self):
        self.run_script("keep-days.sh", FAKE_TTL_SET="1")
        self.assertNotIn("ALTER TABLE", self.read("sql"))

    def test_keep_days_refuses_nonsense(self):
        path = os.path.join(self.watch, "versions.env")
        with open(path, "a") as f:
            f.write("\nTRACE_DAYS=0\n")
        self.assertEqual(self.run_script("keep-days.sh").returncode, 2)
        self.assertEqual(self.read("sql"), "")

    def test_backup_is_private_and_whole(self):
        out = os.path.join(self.tmp, "backups")
        r = self.run_script("backup.sh", out)
        self.assertEqual(r.returncode, 0, r.stdout)
        folder = r.stdout.strip().splitlines()[-1]
        self.assertEqual(sorted(os.listdir(folder)), ["SHA256SUMS", "clickhouse.zip", "objects.tar", "postgres.dump", "secrets.yaml"])
        self.assertEqual(os.stat(os.path.join(folder, "secrets.yaml")).st_mode & 0o077, 0)
        self.assertEqual(os.stat(folder).st_mode & 0o077, 0)

    def test_a_backup_with_an_empty_part_is_not_called_a_backup(self):
        out = os.path.join(self.tmp, "backups")
        r = self.run_script("backup.sh", out, FAKE_EMPTY_DUMP="1")
        self.assertEqual(r.returncode, 1)
        self.assertTrue(all(n.endswith(".part") for n in os.listdir(out)))

    def backup(self):
        r = self.run_script("backup.sh", os.path.join(self.tmp, "backups"))
        self.assertEqual(r.returncode, 0, r.stdout)
        os.remove(os.path.join(self.fake, "calls"))
        return r.stdout.strip().splitlines()[-1]

    def test_restore_needs_the_long_word_and_a_whole_backup(self):
        folder = self.backup()
        self.assertEqual(self.run_script("restore.sh", folder).returncode, 2)
        with open(os.path.join(folder, "postgres.dump"), "a") as f:
            f.write("x")
        self.assertEqual(self.run_script("restore.sh", "--replace-everything", folder).returncode, 1)
        self.assertEqual(self.read("calls"), "")

    def test_restore_refuses_an_installation_with_other_secrets(self):
        folder = self.backup()
        self.has_secret()
        r = self.run_script("restore.sh", "--replace-everything", folder, FAKE_KEY="QkJC")
        self.assertEqual(r.returncode, 1)
        self.assertIn("other secrets", r.stdout)
        self.assertNotIn("scale", self.read("calls"))


@contextlib.contextmanager
def ready():
    """A Scripts case that is set up, for the tests below that are called by their plain name."""
    case = Scripts()
    try:
        case.setUp()
        yield case
    finally:
        case.doCleanups()


def test_a_refused_install_creates_no_namespace():
    with ready() as case:
        for env in ({}, {"WATCH_EMAIL": 'a"b@example.org'}):
            r = case.run_script("install.sh", FAKE_NO_NAMESPACE="1", **env)
            case.assertNotEqual(r.returncode, 0)
            case.assertIn("WATCH_EMAIL", r.stdout)
            case.assertNotRegex(case.read("calls"), r"kubectl (-n watch )?(create|apply)")
        case.run_script("install.sh", FAKE_NO_NAMESPACE="1", WATCH_EMAIL="a@example.org")
        calls = case.read("calls")
        case.assertLess(calls.index("create namespace watch"), calls.index("create -f -"))


def test_restore_makes_projects_and_days_again_after_the_databases():
    with ready() as case:
        folder = case.backup()
        case.has_secret()
        with open(os.path.join(case.watch, "versions.env"), "a") as f:
            f.write("\nLANGFUSE_CHART_SHA256=%s\n" % hashlib.sha256(b"not the chart\n").hexdigest())
        r = case.run_script("restore.sh", "--replace-everything", folder)
        case.assertEqual(r.returncode, 0, r.stdout)
        after = case.read("calls").split("RESTORE DATABASE default", 1)[1]
        for name in ("factory", "shop"):   # shop: made since the backup
            case.assertRegex(after, r"(?s)rollout status deployment/langfuse-web.*exec -i deployment/langfuse-web .* %s [0-9a-f]{32}\n" % name)
        for table in ("events_full", "events_core", "observations", "traces", "scores"):
            case.assertIn("ALTER TABLE default.%s MODIFY TTL" % table, case.read("sql"))


if __name__ == "__main__":
    unittest.main()
