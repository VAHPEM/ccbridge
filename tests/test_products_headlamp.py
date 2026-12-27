"""deploy/products/headlamp: a page that can only read. The rights are checked as data, the scripts with a fake kubectl."""
import copy
import datetime
import glob
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRODUCTS = os.path.join(HERE, "deploy", "products")
PLACE = os.path.join(PRODUCTS, "headlamp")

LOOK = ("get", "list", "watch")
# (group, kind): the verbs it may have. A new kind belongs here only when nobody can read a secret through it.
ALLOWED = {("", kind): LOOK for kind in ("namespaces", "nodes", "pods", "services", "events", "persistentvolumeclaims",
                                         "persistentvolumes", "resourcequotas")}
ALLOWED.update({("apps", kind): LOOK for kind in ("deployments", "replicasets", "statefulsets", "daemonsets")})
ALLOWED.update({("batch", kind): LOOK for kind in ("jobs", "cronjobs")})
ALLOWED.update({("networking.k8s.io", kind): LOOK for kind in ("ingresses", "networkpolicies")})
ALLOWED.update({("", "pods/log"): ("get",), ("events.k8s.io", "events"): LOOK, ("discovery.k8s.io", "endpointslices"): LOOK,
                ("storage.k8s.io", "storageclasses"): LOOK, ("metrics.k8s.io", "pods"): LOOK, ("metrics.k8s.io", "nodes"): LOOK})


def read(name):
    with open(os.path.join(PLACE, name), encoding="utf-8") as f:
        return f.read()


def faults(role):
    """What a role grants beyond ALLOWED, as a list of sentences; unknown fields count too (aggregationRule)."""
    bad = ["field " + name for name in set(role) - {"apiVersion", "kind", "metadata", "rules"}]
    bad += ["label " + name for name in role["metadata"].get("labels", {}) if name != "app"]   # aggregate-to-...
    for rule in role["rules"]:
        bad += ["field " + name for name in set(rule) - {"apiGroups", "resources", "verbs"}]
        for group in rule.get("apiGroups", []):
            for kind in rule.get("resources", []):
                for verb in rule["verbs"]:
                    if verb not in ALLOWED.get((group, kind), ()):
                        bad.append("%s %s/%s" % (verb, group, kind))
    return bad


def documents(name):
    """{(kind, name): text} of a manifest; enough for looking, without a YAML library."""
    found = {}
    for part in re.split(r"(?m)^---$", read(name)):
        found[re.search(r"(?m)^kind: (\S+)", part).group(1), re.search(r"(?m)^  name: (\S+)", part).group(1)] = part
    return found


class Rights(unittest.TestCase):
    def setUp(self):
        self.role = json.loads(read("role.json"))

    def test_the_role_grants_reading_of_named_kinds_and_nothing_else(self):
        self.assertEqual((self.role["kind"], self.role["metadata"]["name"]), ("ClusterRole", "headlamp-reader"))
        self.assertEqual(faults(self.role), [])
        granted = {(g, r) for rule in self.role["rules"] for g in rule["apiGroups"] for r in rule["resources"]}
        for needed in (("", "namespaces"), ("", "pods"), ("", "events"), ("", "pods/log"), ("apps", "deployments")):
            self.assertIn(needed, granted)

    def test_the_check_finds_every_right_that_must_not_be_there(self):
        for group, kind, verb in (("", "secrets", "get"), ("", "secrets", "list"), ("", "configmaps", "get"), ("*", "pods", "get"),
                                  ("", "*", "get"), ("", "pods", "*"), ("", "pods/exec", "create"), ("", "pods/exec", "get"),
                                  ("", "pods/attach", "create"), ("", "pods/portforward", "create"), ("", "pods/proxy", "get"),
                                  ("", "services/proxy", "get"), ("", "nodes/proxy", "get"), ("", "pods/log", "create"),
                                  ("", "serviceaccounts/token", "create"), ("", "users", "impersonate"),
                                  ("", "serviceaccounts", "impersonate"), ("rbac.authorization.k8s.io", "clusterroles", "bind"),
                                  ("rbac.authorization.k8s.io", "clusterroles", "escalate"), ("helm.cattle.io", "helmcharts", "get"),
                                  ("", "pods", "create"), ("", "pods", "update"), ("", "pods", "patch"), ("", "pods", "delete"),
                                  ("", "pods", "deletecollection"), ("", "pods/ephemeralcontainers", "patch")):
            with self.subTest(kind=kind, verb=verb):
                role = copy.deepcopy(self.role)
                role["rules"].append({"apiGroups": [group], "resources": [kind], "verbs": [verb]})
                self.assertEqual(len(faults(role)), 1)
        role = copy.deepcopy(self.role)
        role["rules"].append({"nonResourceURLs": ["*"], "verbs": ["get"]})
        self.assertTrue(faults(role))
        self.assertTrue(faults(dict(self.role, aggregationRule={})))
        role = copy.deepcopy(self.role)
        role["metadata"]["labels"]["rbac.authorization.k8s.io/aggregate-to-view"] = "true"
        self.assertTrue(faults(role))

    def test_nothing_else_grants_a_right(self):
        for path in glob.glob(os.path.join(PLACE, "*.yaml")):
            self.assertNotRegex(read(os.path.basename(path)), r"kind: \"?(Cluster)?Role(Binding)?\b", path)
        script = read("headlamp.sh")
        self.assertEqual(re.findall(r"roleRef: .*", script),
                         ["roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: headlamp-reader}"])
        self.assertEqual(re.findall(r"subjects: .*", script), ["subjects: [{kind: ServiceAccount, name: person-$1, namespace: headlamp}]"])

    def test_headlamp_holds_no_token(self):
        page = documents("headlamp.yaml")
        self.assertIn("\nautomountServiceAccountToken: false", page["ServiceAccount", "headlamp"])
        pod = page["Deployment", "headlamp"]
        self.assertIn("\n      automountServiceAccountToken: false", pod)
        self.assertNotRegex(pod, r"serviceAccountToken:|secretKeyRef|secretRef|secretName|secret:")
        self.assertRegex(page["ConfigMap", "no-token"], r'(?m)^data:\n  token: ""$')


class Page(unittest.TestCase):
    def setUp(self):
        self.pod = documents("headlamp.yaml")["Deployment", "headlamp"]

    def test_the_version_is_pinned_by_digest_with_its_source_and_date(self):
        images = re.findall(r"image: (\S+)", self.pod)
        self.assertEqual(len(images), 2)
        self.assertEqual(len(set(images)), 1)
        self.assertRegex(images[0], r"^ghcr\.io/headlamp-k8s/headlamp@sha256:[0-9a-f]{64}$")
        self.assertRegex(read("headlamp.yaml"), r"Version (\d+\.\d+\.\d+) of 20\d\d-\d\d-\d\d, "
                                                r"https://github\.com/kubernetes-sigs/headlamp/releases/tag/v\1 ")

    def test_the_pod_has_no_root_no_writable_root_and_a_memory_limit(self):
        self.assertRegex(self.pod, r"runAsNonRoot: true\n\s+runAsUser: [1-9]\d*\n\s+runAsGroup: [1-9]")
        self.assertIn("seccompProfile: {type: RuntimeDefault}", self.pod)
        for line in ("allowPrivilegeEscalation: false", "readOnlyRootFilesystem: true", "capabilities: {drop: [ALL]}"):
            self.assertEqual(self.pod.count(line), 2, line)
        self.assertEqual(len(re.findall(r"limits: \{.*memory: \d+Mi", self.pod)), 2)
        self.assertNotRegex(self.pod, r"hostPath|hostNetwork|hostPort|hostPID|privileged|add:")
        self.assertIn("pod-security.kubernetes.io/enforce: restricted", read("headlamp.yaml"))

    def test_tmp_holds_what_the_page_unpacks(self):
        unpacked = 33884                    # KiB: the web files of the pinned version, written to /tmp at every start
        tmp = int(re.search(r"- name: tmp\n\s+emptyDir: \{sizeLimit: (\d+)Mi\}", self.pod).group(1))
        pod = int(re.findall(r"limits: \{.*ephemeral-storage: (\d+)Mi", self.pod)[-1])
        self.assertGreaterEqual(tmp * 1024, 2 * unpacked)
        self.assertGreater(pod, tmp)        # the container's limit counts the volume and the logs together

    def test_everything_that_could_do_more_is_switched_off(self):
        args = re.findall(r"(?m)^            - (-\S+)$", self.pod)
        self.assertIn("-in-cluster", args)
        for name in ("unsafe-use-service-account-token", "proxy-auth", "enable-helm", "enable-service-proxy",
                     "enable-dynamic-clusters", "enable-namespace-discovery", "allow-kubeconfig-changes",
                     "watch-plugins-changes", "cache-enabled", "tracing-enabled", "metrics-enabled"):
            self.assertIn("-%s=false" % name, args)
        self.assertIn("-proxy-urls=", args)
        self.assertIn('{name: HEADLAMP_STATIC_PLUGINS_DIR, value: ""}', self.pod)


class Network(unittest.TestCase):
    def test_closed_by_default_and_open_only_for_the_ingress_names_and_the_api(self):
        rules = documents("network.yaml")
        self.assertEqual(set(rules), {("NetworkPolicy", "closed"), ("NetworkPolicy", "page")})
        closed, page = rules["NetworkPolicy", "closed"], rules["NetworkPolicy", "page"]
        self.assertIn("  podSelector: {}\n  policyTypes: [Ingress, Egress]\n", closed)
        self.assertNotIn("ingress:", closed)
        self.assertEqual(re.findall(r"port: (\w+)", closed), ["53", "53"])
        self.assertIn("matchLabels: {k8s-app: kube-dns}", closed)
        into, out = page.split("  egress:")
        self.assertEqual(into.count("- from:"), 1)
        self.assertIn("matchLabels: {app.kubernetes.io/name: traefik}", into)
        self.assertEqual(re.findall(r"cidr: ([^}]+)", out), ["10.41.0.1/32"])
        self.assertEqual(re.findall(r"port: (\w+)", out), ["6443"])
        self.assertNotIn("Selector", out)

    def test_the_browser_talks_to_this_page_only(self):
        self.assertIn("connect-src 'self';", read("address.yaml"))
        for name in ("address.yaml", "tailnet.yaml"):      # both ways in: the rule on the page, Headlamp's own on /clusters
            text = read(name)
            self.assertEqual(text.count("- kind: Rule"), 2)
            self.assertEqual(text.count("middlewares: [{name: only-here}]"), 1)
            self.assertIn("&& PathPrefix(`/clusters`)\n      services:", text)

    def test_no_other_page_of_the_tailnet_name_gets_the_token(self):
        # Cookies know no ports: products must not be asked for the paths of Headlamp's cookies, and Headlamp must not
        # answer a request that another page makes.
        with open(os.path.join(PRODUCTS, "chart", "product", "templates", "app.yaml"), encoding="utf-8") as f:
            rules = re.findall(r"match: (.*X-Forwarded-Host.*)", f.read())
        self.assertEqual(len(rules), 1)
        for path in ("/clusters", "/wsMultiplexer"):
            self.assertIn(" && !PathPrefix(`%s`)" % path, rules[0])
        self.assertNotIn("||", rules[0])
        rules = re.findall(r"match: (.*)", read("tailnet.yaml"))
        self.assertEqual(len(rules), 2)
        for rule in rules:
            self.assertIn(" && (!HeaderRegexp(`Origin`, `.`) || Header(`Origin`, `https://@TAILNET@`))", rule)

    def test_no_real_name_in_any_file(self):
        for name in os.listdir(PLACE):
            self.assertNotRegex(re.sub(r"machine\.example\.ts\.net", "", read(name)), r"\.ts\.net|/home/\w|/Users/\w", name)


class OurCharts(unittest.TestCase):
    """Headlamp shows pods, and so their environment, arguments and annotations."""

    def test_no_pod_gets_a_secret_as_a_plain_value(self):
        words = r"(?i)PASS|SECRET|TOKEN|SALT|CREDENTIAL|_KEY|DATABASE_URL"
        seen = 0
        for folder, _, names in os.walk(PRODUCTS):
            for name in names:
                if os.path.splitext(name)[1] not in (".yaml", ".tpl", ".sh"):
                    continue
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    text = f.read()
                for variable, rest in re.findall(r"- (?:\{ *)?name: [\"']?([\w.-]+)[\"']?((?:,|\n).*)", text):
                    if re.search(words, variable):
                        seen += 1
                        self.assertNotRegex(rest, r"\bvalue:", "%s in %s" % (variable, name))
        self.assertGreater(seen, 5)


KUBECTL = r"""#!/bin/sh
echo "kubectl $*" >> "$FAKE/calls"
case "$*" in
  "get namespace headlamp -o jsonpath"*) [ -e "$FAKE/up" ] && printf headlamp ;;
  "get namespace headlamp -o name"*) if [ -e "$FAKE/up" ] || [ -n "${FAKE_FOREIGN:-}" ]; then echo namespace/headlamp; fi ;;
  "-n headlamp get serviceaccount person-"*) [ -e "$FAKE/$5" ] && echo "serviceaccount/$5" ;;
  "-n headlamp delete serviceaccount person-"*) rm -f "$FAKE/$5" ;;
  "create -f -") text=$(cat); printf '%s\n' "$text" >> "$FAKE/stdin"
     touch "$FAKE/$(printf '%s' "$text" | sed -n 's/^  name: \(person-.*\)/\1/p')" ;;
  "-n headlamp create token "*) [ -z "${FAKE_NO_TOKEN:-}" ] || { echo "error: refused" >&2; exit 1; }
     printf '%s\n' "$FAKE_TOKEN" ;;
  "apply -f -") cat >> "$FAKE/stdin" ;;
  *"rollout restart"*) [ -z "${FAKE_NO_RESTART:-}" ] || exit 1 ;;
  *"get deployment headlamp"*) printf 1 ;;
  *"get pods -l role=page"*".status.reason"*) cat "$FAKE/dead" 2>/dev/null ;;
  *"get events --field-selector=involvedObject.name="*) cat "$FAKE/events" 2>/dev/null ;;
  *"get pods -l role=page"*) cat "$FAKE/live" 2>/dev/null || echo "page-1 Running " ;;
esac
exit 0
"""


class SignIn(unittest.TestCase):
    TOKEN = "eyJ-only-in-the-file.a.b"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="headlamp-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.fake = os.path.join(self.tmp, "fake")
        self.tokens = os.path.join(self.tmp, "tokens")
        os.makedirs(self.fake)
        with open(os.path.join(self.fake, "kubectl"), "w") as f:
            f.write(KUBECTL)
        os.chmod(os.path.join(self.fake, "kubectl"), 0o755)
        self.touch("up")

    def touch(self, name):
        open(os.path.join(self.fake, name), "w").close()

    def run_it(self, *args, **env):
        full = {"PATH": self.fake + ":/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "FAKE": self.fake, "HOME": self.tmp,
                "HEADLAMP_TOKENS": self.tokens, "FAKE_TOKEN": self.TOKEN, "HEADLAMP_SETTLE": "0"}
        full.update(env)
        done = subprocess.run(["bash", "-c", 'umask 022; exec bash "$0" "$@"', os.path.join(PLACE, "headlamp.sh")] + list(args),
                              env=full, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        self.assertNotIn(self.TOKEN, done.stdout)
        self.assertNotIn(self.TOKEN, self.read("calls"))
        return done

    def read(self, name):
        path = os.path.join(self.fake, name)
        if not os.path.exists(path):
            return ""
        with open(path) as f:
            return f.read()

    def files(self):
        return sorted(os.listdir(self.tokens)) if os.path.isdir(self.tokens) else []

    def test_allow_writes_the_token_to_a_file_of_mode_600_and_never_prints_it(self):
        done = self.run_it("allow", "ann")
        self.assertEqual(done.returncode, 0, done.stdout)
        path = os.path.join(self.tokens, "ann.token")
        self.assertEqual(self.files(), ["ann.token"])
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.tokens).st_mode), 0o700)
        with open(path) as f:
            self.assertEqual(f.read().strip(), self.TOKEN)
        self.assertIn("create token person-ann --duration=168h", self.read("calls"))
        self.assertIn("name: headlamp-reader", self.read("stdin"))

    def test_allow_again_ends_the_older_token(self):
        self.run_it("allow", "ann")
        done = self.run_it("allow", "ann")
        self.assertEqual(done.returncode, 0, done.stdout)
        calls = self.read("calls").split("create token", 1)[1]
        self.assertLess(calls.index("delete serviceaccount person-ann"), calls.index("rollout restart"))
        self.assertLess(calls.index("rollout restart"), calls.index("create token"))

    def test_allow_after_a_failed_restart_still_cuts_open_pages(self):
        self.run_it("allow", "ann")
        for word in ("allow", "deny"):           # either one deletes the account and then fails to restart
            failed = self.run_it(word, "ann", FAKE_NO_RESTART="1")
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("may still show", failed.stdout)
            self.assertEqual(self.files(), [])
            before = len(self.read("calls"))
            done = self.run_it("allow", "ann")
            self.assertEqual(done.returncode, 0, done.stdout)
            calls = self.read("calls")[before:]
            self.assertIn("rollout restart", calls)
            self.assertLess(calls.index("rollout restart"), calls.index("create token"))

    def test_no_token_leaves_no_account_and_no_file(self):
        done = self.run_it("allow", "ann", FAKE_NO_TOKEN="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.files(), [])
        self.assertFalse(os.path.exists(os.path.join(self.fake, "person-ann")))

    def test_deny_takes_account_rights_file_and_open_pages(self):
        self.run_it("allow", "ann")
        self.run_it("allow", "ben")
        done = self.run_it("deny", "ann")
        self.assertEqual(done.returncode, 0, done.stdout)
        calls = self.read("calls")
        for call in ("-n headlamp delete serviceaccount person-ann", "delete clusterrolebinding headlamp-person-ann",
                     "rollout restart deployment/headlamp"):
            self.assertIn(call, calls)
        self.assertEqual(self.files(), ["ben.token"])
        self.assertTrue(os.path.exists(os.path.join(self.fake, "person-ben")))

    def test_deny_says_so_when_open_pages_could_not_be_cut_off(self):
        self.run_it("allow", "ann")
        done = self.run_it("deny", "ann", FAKE_NO_RESTART="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("may still show", done.stdout)

    def test_a_name_that_is_no_name_is_refused(self):
        for name in ("", "Ann", "../x", "a b", "-l", "a\"}\n---", "x" * 31):
            for word in ("allow", "deny"):
                self.assertNotEqual(self.run_it(word, name).returncode, 0, name)
        self.assertEqual(self.read("stdin"), "")
        self.assertNotIn("delete", self.read("calls"))

    def test_up_applies_our_files_and_puts_the_tailnet_name_in(self):
        self.assertEqual(self.run_it("up").returncode, 0)
        self.assertEqual(self.read("stdin"), "")
        done = self.run_it("up", HEADLAMP_TAILNET="machine.example.ts.net:8452")
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(self.read("stdin").count("Header(`X-Forwarded-Host`, `machine.example.ts.net:8452`)"), 2)
        self.assertNotIn("@TAILNET@", self.read("stdin"))
        for name in ("headlamp.yaml", "network.yaml", "address.yaml", "role.json"):
            self.assertIn(name, self.read("calls"))
        for bad in ("machine.example.ts.net", "x`) || PathPrefix(`/:1", "a/b:1"):
            self.assertNotEqual(self.run_it("up", HEADLAMP_TAILNET=bad).returncode, 0)

    def dead(self, *pods):
        """What kubectl prints for the page's pods: (name, minutes ago that it died, message[, phase, deleted at]); each
        created a day ago. Without a message the status says nothing, as with a pod that ended with 0 (Succeeded)."""
        now = datetime.datetime.now(datetime.timezone.utc)

        def at(minutes):
            return (now - datetime.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

        def line(name, ago, why, phase="Failed", deleted=""):
            return "%s %s %s\t%s\t%s\t%s\t%s\n" % (at(1440), at(1440), at(ago), name, phase, deleted,
                                                   "Evicted: " + why if why else ": ")

        return "".join(line(*pod) for pod in pods)

    def events(self, *events):
        """What kubectl prints for a pod's events: (second of the minute, type, reason, message)."""
        return "".join("2026-01-01T00:00:%02dZ 2026-01-01T00:00:%02dZ\t%s\t%s\t%s\n" % (s, s, kind, why, text)
                       for s, kind, why, text in events)

    def put(self, name, text):
        path = os.path.join(self.fake, name)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, 0o755)

    def slept(self):
        return [int(s) for s in re.findall(r"(?m)^sleep (\d+)$", self.read("calls"))]

    def test_status_counts_dead_pods_and_is_not_fine_within_the_hour(self):
        done = self.run_it("status")
        self.assertIn("Headlamp: up\n", done.stdout)
        self.assertIn("dead pods:         0\n", done.stdout)
        self.put("dead", self.dead(("page-b", 5, "tmp is over 32Mi"), ("page-a", 300, "something older")))
        done = self.run_it("status")
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("Headlamp: NOT FINE", done.stdout)
        self.assertRegex(done.stdout, r"dead pods: +2, the newest \(\S+Z\): Evicted: tmp is over 32Mi\n")
        self.put("dead", self.dead(("page-a", 61, "something older")))
        done = self.run_it("status")
        self.assertIn("Headlamp: up\n", done.stdout)
        self.assertRegex(done.stdout, r"dead pods: +1, ")

    def test_status_counts_succeeded_pods_with_the_reason_from_their_events(self):
        self.put("dead", self.dead(("page-b", 5, "", "Succeeded"), ("page-a", 300, "something older"),
                                   ("page-1", 0, "", "Running"), ("page-0", 0, "", "Succeeded", "2026-01-01T00:00:00Z")))
        self.put("events", self.events((1, "Warning", "Evicted", "tmp is over 32Mi"), (2, "Warning", "Unhealthy", "no answer"),
                                       (3, "Normal", "Killing", "Stopping container headlamp")))
        done = self.run_it("status")
        self.assertIn("Headlamp: NOT FINE", done.stdout)
        self.assertRegex(done.stdout, r"dead pods: +2, the newest \(\S+Z\): Evicted: tmp is over 32Mi\n")
        self.assertIn("involvedObject.name=page-b ", self.read("calls"))
        self.put("events", self.events((1, "Normal", "Pulled", "older"), (3, "Normal", "Killing", "Stopping container")))
        self.assertIn("): Killing: Stopping container\n", self.run_it("status").stdout)
        self.put("events", "")                                        # events are gone after an hour
        self.assertIn("): no reason given\n", self.run_it("status").stdout)

    def test_up_fails_when_the_pod_ends_succeeded(self):
        self.put("later", self.dead(("page-1", 1, "", "Succeeded")))
        self.put("events", self.events((1, "Warning", "Evicted", "tmp is over 32Mi")))
        self.put("sleep", '#!/bin/sh\ncp "$FAKE/later" "$FAKE/dead"\nprintf "page-1 Succeeded \\npage-2 Running \\n" > "$FAKE/live"\n')
        done = self.run_it("up", HEADLAMP_SETTLE="100")
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn("did not stay up", done.stdout)
        self.assertIn("Evicted: tmp is over 32Mi", done.stdout)

    def test_up_waits_and_says_up_when_the_pod_stays(self):
        self.put("sleep", '#!/bin/sh\necho "sleep $*" >> "$FAKE/calls"\n')
        self.put("live", "page-0 Running 2026-01-01T00:00:00Z\npage-1 Running \n")     # the old one is still on its way out
        done = self.run_it("up", HEADLAMP_SETTLE="12")
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("Headlamp is up", done.stdout)
        self.assertEqual(self.slept(), [5, 5, 2])
        os.remove(os.path.join(self.fake, "calls"))
        done = self.run_it("up", HEADLAMP_SETTLE="")                                  # nothing said: 100 seconds
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(sum(self.slept()), 100)

    def test_up_fails_with_the_reason_when_the_pod_is_evicted(self):
        self.put("later", self.dead(("page-1", 1, "tmp is over 32Mi"), ("page-9", 0, "of another pod")))
        self.put("sleep", '#!/bin/sh\ncp "$FAKE/later" "$FAKE/dead"\n'
                          'printf "page-1 Failed \\npage-2 Pending \\n" > "$FAKE/live"\n')
        done = self.run_it("up", HEADLAMP_SETTLE="100")
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn("did not stay up", done.stdout)
        self.assertIn("Evicted: tmp is over 32Mi", done.stdout)
        self.assertNotIn("Headlamp is up", done.stdout)

    def test_up_does_not_say_up_without_a_pod(self):
        self.put("live", "")
        self.put("dead", self.dead(("page-1", 1, "tmp is over 32Mi")))
        done = self.run_it("up")
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn("Evicted: tmp is over 32Mi", done.stdout)

    def test_a_namespace_of_somebody_else_is_left_alone(self):
        os.remove(os.path.join(self.fake, "up"))
        for word in ("up", "remove"):
            self.assertNotEqual(self.run_it(word, FAKE_FOREIGN="1").returncode, 0)
        self.assertNotRegex(self.read("calls"), r"delete|apply")

    def test_remove_takes_every_sign_in_and_the_role(self):
        self.run_it("allow", "ann")
        done = self.run_it("remove")
        self.assertEqual(done.returncode, 0, done.stdout)
        calls = self.read("calls")
        for call in ("delete clusterrolebinding -l app=headlamp", "delete clusterrole headlamp-reader", "delete namespace headlamp"):
            self.assertIn(call, calls)
        self.assertEqual(self.files(), [])


def test_allow_after_a_failed_restart_still_cuts_open_pages():
    """The case of SignIn under the name the review gave it (pytest finds it here, unittest in the class)."""
    result = SignIn("test_allow_after_a_failed_restart_still_cuts_open_pages").run()
    assert result.testsRun == 1 and result.wasSuccessful(), result.failures + result.errors


if __name__ == "__main__":
    unittest.main()
