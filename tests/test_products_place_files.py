"""deploy/products without a cluster and without rights: the closed settings, `admin.sh --check`, the scripts.

The rendered chart is in test_products_place_chart.py."""
import hashlib
import os
import re
import shutil
import subprocess
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

PLACE = Path(__file__).resolve().parent.parent / "deploy" / "products"
MACHINE = PLACE / "machine"
OURS = "10.41.0.1"
LINUX = sys.platform.startswith("linux") and os.uname().machine == "x86_64"


def read(*parts):
    return PLACE.joinpath(*parts).read_text(encoding="utf-8")


def bare(text):
    """The text without its comments."""
    return "\n".join(re.sub(r"(^|\s)#.*", "", line).rstrip() for line in text.splitlines())


# `image: name:tag`, also quoted, with a digest or a comment. The tag follows the last colon and holds no slash, so a
# registry's host (with or without a port) stays in group 1.
IMAGE_TAG = re.compile(r"""^([ \t]*(?:-[ \t]+)?image:[ \t]+["']?[^\s"'@#]+):\w[\w.-]*"""
                       r"""(?=(?:@sha256:[0-9a-f]+)?["']?[ \t]*(?:[ \t]#.*)?$)""", re.M)
ALLOWED = re.compile(r"^(127\.|10\.4[0-3]\.|0\.0\.0\.0$|192\.0\.2\.)|^(10\.0\.0\.0|100\.64\.0\.0|169\.254\.0\.0|"
                     r"172\.16\.0\.0|192\.168\.0\.0|10\.77\.0\.0)$")


def foreign_addresses(text):
    """Addresses that do not belong in a public repository; the version of an image is none."""
    found = re.findall(r"\b\d+\.\d+\.\d+\.\d+\b", IMAGE_TAG.sub(r"\1", text))
    return [address for address in found if not ALLOWED.search(address)]


class TestClosedByDefault(unittest.TestCase):
    def setUp(self):
        self.config = bare(read("machine", "config.yaml"))

    def test_products_place_k3s_binds_to_its_own_address(self):
        for key in ("node-ip", "bind-address", "advertise-address"):
            self.assertRegex(self.config, r"(?m)^%s: %s$" % (key, re.escape(OURS)))
        self.assertIn("flannel-iface: products0", self.config)
        self.assertNotIn("0.0.0.0", self.config)

    def test_products_place_no_load_balancer_no_node_port_no_tunnel(self):
        self.assertRegex(self.config, r"disable:\n  - servicelb\b")
        self.assertIn("nodeport-addresses=%s/32" % OURS, self.config)
        self.assertIn("iptables-localhost-nodeports=false", self.config)
        self.assertIn("flannel-backend: host-gw", self.config)
        self.assertIn("DenyServiceExternalIPs", self.config)

    def test_products_place_kubeconfig_is_not_for_everybody(self):
        self.assertIn('write-kubeconfig-mode: "0640"', self.config)

    def test_products_place_ingress_has_no_address_outside(self):
        cluster = bare(read("machine", "cluster.yaml"))
        self.assertRegex(cluster, r"service:\n +spec:\n +type: ClusterIP\n")
        self.assertNotRegex(cluster, r"LoadBalancer|NodePort|hostPort|hostNetwork|externalIPs")

    def test_products_place_services_with_a_selector_are_not_pruned(self):
        # k3s applies cluster.yaml at each start and prunes every object of a kind in the file that is not
        # in it; the EndpointSlices Kubernetes makes for a Service with a selector carry the file's hash
        # label, so they go too, and not always come back until the next start.
        docs = bare(read("machine", "cluster.yaml")).split("\n---\n")
        selected = [doc for doc in docs if re.search(r"(?m)^kind: Service$", doc)
                    and re.search(r"(?m)^  selector:", doc)]
        self.assertTrue(selected)  # products-ingress and registry, else this test says nothing
        for doc in selected:
            name = re.search(r"(?m)^  name: (\S+)$", doc).group(1)
            self.assertRegex(doc, r'(?m)^    objectset\.rio\.cattle\.io/prune: "false"$', msg=name)

    def test_products_place_guard_covers_every_cluster_address(self):
        guard = bare(read("machine", "guard.nft"))
        ranges = {"10.41.0.0/24"} | set(re.findall(r"-cidr: (\S+)", self.config))
        self.assertEqual(3, len(ranges))
        for direction in ("daddr", "saddr"):
            found = re.search(r"ip %s \{([^}]*)\} counter drop" % direction, guard)
            self.assertEqual(ranges, {part.strip() for part in found.group(1).split(",")})
        self.assertIn("hook prerouting priority -350", guard)           # before any address translation
        self.assertIn('oifname "cni0" iifname != "cni0" ct state != { established, related } counter drop', guard)
        self.assertIn('iifname "cni0" oifname "virbr*" counter drop', guard)

    def test_products_place_k3s_does_not_start_without_the_guard(self):
        unit = read("machine", "k3s.service")
        self.assertRegex(unit, r"(?m)^Requires=products-guard\.service$")
        self.assertRegex(unit, r"(?m)^After=products-guard\.service")
        guard = read("machine", "products-guard.service")
        self.assertLess(guard.index("nft -f"), guard.index("ip link add"))
        self.assertIn("WantedBy=multi-user.target", guard)              # survives a reboot

    def test_products_place_forwarders_listen_on_closed_addresses_only(self):
        table = re.search(r'FORWARDS="\n(.*?)"', read("admin.sh"), re.S).group(1)
        rows = [line.split() for line in table.splitlines()]
        self.assertEqual({"ingress", "registry", "models"}, {row[0] for row in rows})
        for _name, listen, _target in rows:
            self.assertIn(listen.split(":")[0], ("127.0.0.1", OURS))

    def test_products_place_forwarders_start_after_the_guard_without_a_cycle(self):
        """An early socket (sockets.target) that waits for a service is a cycle: systemd then drops one of the two."""
        text = read("admin.sh")
        unit = text[text.index("unit_socket()"):text.index("unit_service()")]
        for part in ("After=products-guard.service", "DefaultDependencies=no", "WantedBy=multi-user.target"):
            self.assertIn(part, unit)
        self.assertNotIn("sockets.target", unit)

    def test_products_place_no_private_data_in_a_public_repository(self):
        for path in PLACE.rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                text = path.read_text(encoding="utf-8")
                self.assertNotRegex(text, r"/home/\w|\.ts\.net(?<!example\.ts\.net)|PRIVATE KEY", str(path))
                self.assertEqual([], foreign_addresses(text), str(path))

    def test_products_place_an_image_version_is_no_address_a_real_address_is_found(self):
        digest = "@sha256:" + "a1" * 32
        for line in ("image: click/server:26.8.36.3", "  - image: 'click/server:26.8.36.3-alpine'  # pinned",
                     'image: "reg.example:5000/click/server:26.8.36.3%s"' % digest, "image: server:26.8.36.3" + digest):
            self.assertEqual([], foreign_addresses(line), line)
            self.assertEqual(["192.168.7.9"], foreign_addresses(line + "\nhost: 192.168.7.9\n"), line)
        for line in ("image: 192.168.7.9/server:26.8.36.3", "image: 192.168.7.9:5000/server:26.8.36.3" + digest,
                     "image: 192.168.7.9:5000/server", "image: 192.168.7.9", "image: server:1.2  # from 192.168.7.9",
                     "image: a:192.168.7.9/server", "image:\n  url: a:192.168.7.9", "server: name:192.168.7.9",
                     "my-image: name:192.168.7.9", "# see image: name:192.168.7.9"):
            self.assertEqual(["192.168.7.9"], foreign_addresses(line), line)


def systemctl_that_only_looks(runs, called):
    """A systemctl for a test: it answers the questions (all of them yes when `runs`, else no); anything else is written
    into `called`."""
    return ('#!/bin/sh\ncase "$1" in is-active|is-enabled) exit %d ;; esac\necho "$0 $*" >> "%s"\nexit 1\n'
            % (0 if runs else 3, called))


class TestScripts(unittest.TestCase):
    def run_it(self, *words, **env):
        full = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/"), "LC_ALL": "C"}
        full.update(env)
        return subprocess.run(["bash"] + [str(word) for word in words], env=full, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, universal_newlines=True, timeout=30)

    def test_products_place_scripts_parse(self):
        for path in (PLACE / "admin.sh", PLACE / "products.sh", MACHINE / "stop-pods.sh"):
            done = self.run_it("-n", path)
            self.assertEqual((0, ""), (done.returncode, done.stdout), str(path))

    def test_products_place_admin_downloads_one_pinned_checked_program(self):
        text = bare(read("admin.sh"))
        self.assertRegex(text, r"(?m)^VERSION=v\d+\.\d+\.\d+\+k3s\d+$")
        self.assertRegex(text, r"(?m)^SHA256=[0-9a-f]{64}$")
        self.assertEqual(1, len(re.findall(r"\bcurl -", text)))
        put = text[text.index("put_k3s()"):]
        self.assertLess(put.index("sha256sum --check"), put.index('mv "$tmp"'))
        self.assertNotIn("tailscale", text)

    @unittest.skipUnless(LINUX, "admin.sh is for Linux on x86_64")
    def test_products_place_check_needs_no_rights_and_changes_nothing(self):
        """On a machine with or without the cluster: --check only calls programs that look."""
        if os.getuid() == 0:
            self.skipTest("must run without rights")
        for runs in (True, False):
            with tempfile.TemporaryDirectory() as scratch:
                for tool in ("curl", "install", "mv", "ln", "rm", "mkdir", "chmod", "nft", "ip", "iptables", "mktemp"):
                    shim = Path(scratch, tool)
                    real = shutil.which(tool, path=os.environ["PATH"] + ":/usr/sbin:/sbin") or "/bin/false"
                    looks = '[ "$*" = "-4 route show table all" ] && exec %s "$@"\n' % real if tool == "ip" else ""
                    shim.write_text('#!/bin/sh\n%secho "$0 $*" >> "%s/called"\n' % (looks, scratch))
                    shim.chmod(0o755)
                shim = Path(scratch, "ss")                                  # the ports of this machine do not matter here
                shim.write_text("#!/bin/sh\n")
                shim.chmod(0o755)
                shim = Path(scratch, "systemctl")                           # nor do its services
                shim.write_text(systemctl_that_only_looks(runs, scratch + "/called"))
                shim.chmod(0o755)
                done = self.run_it(PLACE / "admin.sh", "--check", PATH=scratch + ":" + os.environ["PATH"])
                if "STOP" in done.stdout:
                    self.skipTest("this machine cannot take the cluster: " + done.stdout.strip())
                said = "the cluster %s\n%s" % ("runs" if runs else "does not run", done.stdout)
                self.assertEqual(0, done.returncode, said)
                self.assertFalse(Path(scratch, "called").exists(), said)
            lines = done.stdout.splitlines()
            self.assertEqual({"would", "ok"}, {line.split()[0] for line in lines} | {"would"}, said)
            for part in ("k3s v", "/etc/rancher/k3s/guard.nft", "/backup/postgres", "restic-excludes", "forwarder models",
                         "also after a reboot"):
                self.assertIn(part, done.stdout, said)
            self.assertEqual("nothing was changed", lines[-1].split(None, 1)[1], said)

    def test_products_place_admin_refuses_without_rights_and_unknown_words(self):
        done = self.run_it(PLACE / "admin.sh", "--please")
        self.assertEqual(1, done.returncode)
        self.assertIn("--check | --undo", done.stdout)
        if os.getuid():
            for words in ([], ["--undo"]):
                done = self.run_it(PLACE / "admin.sh", *words)
                self.assertEqual(1, done.returncode)
                self.assertIn("needs administrator rights", done.stdout)

    def test_products_place_undo_keeps_the_data(self):
        text = read("admin.sh")
        undo = text[text.index("undo_all()"):text.index('case "${1:-}"')]
        for line in undo.splitlines():
            if re.search(r"\brm\b", line) and not line.strip().startswith("say "):
                self.assertNotRegex(line, r'"\$DATA|"\$DUMPS|/var/lib|"\$EXCLUDES')
        self.assertIn('say kept "$DATA', undo)
        self.assertIn('say kept "$DUMPS', undo)

    def test_products_place_status_shows_a_product_that_has_no_metrics_yet(self):
        """`kubectl top` fails in a pod's first minute; the table must not end there."""
        with tempfile.TemporaryDirectory() as scratch:
            shim = Path(scratch, "kubectl")
            shim.write_text('#!/bin/sh\ncase "$*" in\n*" top "*) exit 1 ;;\n*"get namespace"*) echo hello ;;\n'
                            '*"get deployment"*) echo 1 ;;\n*"get pods"*) echo 0 ;;\n'
                            '*"get ingress"*) echo hello.localhost ;;\nesac\n')
            shim.chmod(0o755)
            done = self.run_it(PLACE / "products.sh", "status", PRODUCTS_DUMPS=scratch,
                               PATH=scratch + ":" + os.environ["PATH"])
        self.assertEqual(0, done.returncode, done.stdout)
        self.assertRegex(done.stdout, r"(?m)^hello +up +\? +0 +none yet +http://hello\.localhost:8480$")

    # --- admin.sh as if by sudo: its paths lie in a scratch folder, every program that acts is a fake that writes a log

    RULES = ("*filter\n:INPUT ACCEPT [0:0]\n:KUBE-FIREWALL - [0:0]\n:FLANNEL-FWD - [0:0]\n"
             '-A INPUT -s 10.77.0.0/24 -p tcp -m comment --comment "lab: nobody asks the \\"KUBE-API\\" -j KUBE-X" -j DROP\n'
             "-A INPUT -m comment --comment KUBE-API -j DROP\n"
             '-A INPUT -m comment --comment "kubernetes firewall" -j KUBE-FIREWALL\n'
             "-A FORWARD -j FLANNEL-FWD\n-A FORWARD -j DOCKER-USER\n-A KUBE-FIREWALL -j DROP\nCOMMIT\n")

    def scratch(self, installed=True):
        """A folder with a copy of deploy/products; with installed, as after a run of admin.sh."""
        if not LINUX or os.getuid() == 0:
            self.skipTest("admin.sh is for Linux on x86_64, and this must run without rights")
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        top = Path(holder.name)
        shutil.copytree(str(PLACE), str(top / "products"))
        for name in ("bin", "units", "etc", "data", "run", "usr"):
            (top / name).mkdir()
        for name in ("log", "mounts"):
            (top / name).write_text("")
        for name in ("rm", "ip", "nft", "umount", "systemctl", "ss", "curl", "install", "ip6tables-save", "iptables-save"):
            self.fake(top, name, 'echo "$(basename "$0") $*" >> "%s/log"' % top)
        self.fake(top, "id", "echo 0")
        for name in ("iptables-restore", "ip6tables-restore"):         # the real ones read their input to the end
            self.fake(top, name, 'cat > /dev/null; echo "$(basename "$0") $*" >> "%s/log"' % top)
        text = read("admin.sh")
        for old, new in (("UNITS=/etc/systemd/system", "UNITS=%s/units" % top), ("ETC=/etc/rancher/k3s", "ETC=%s/etc" % top),
                         ("DATA=/var/lib/rancher/k3s", "DATA=%s/data" % top), ("/proc/self/mounts", "%s/mounts" % top),
                         ("/usr/local/bin", "%s/usr" % top), ("/run/", "%s/run/" % top),
                         ("/usr/lib/systemd/system}", "%s/units}" % top), ("DUMPS=/backup/postgres", "DUMPS=%s/dumps" % top),
                         ("EXCLUDES=/etc/restic-excludes", "EXCLUDES=%s/excludes" % top)):
            self.assertIn(old, text)
            text = text.replace(old, new)
        (top / "products" / "admin.sh").write_text(text)
        if installed:
            for path in MACHINE.iterdir():
                shutil.copy(str(path), str(top / ("units" if path.suffix == ".service" else "etc")))
        return top

    def fake(self, top, name, body):
        path = top / "bin" / name
        path.write_text("#!/bin/bash\n%s\n" % body)
        path.chmod(0o755)

    def admin(self, top, *words, uid="1000"):
        done = self.run_it(top / "products" / "admin.sh", *words, PATH="%s/bin:/usr/sbin:/usr/bin:/sbin:/bin" % top,
                           TMPDIR=str(top), SUDO_UID=uid, SUDO_GID=uid, SUDO_USER="somebody")
        return done, (top / "log").read_text()

    def test_products_place_check_says_whether_the_installed_services_run(self):
        """Everything in place, so --check gets as far as asking systemctl: both answers, on any machine."""
        top = self.scratch()
        (top / "usr" / "k3s").write_text("#!/bin/sh\n")                 # stands for the program, with its own sum
        (top / "usr" / "k3s").chmod(0o755)
        script = top / "products" / "admin.sh"
        wanted = "SHA256=" + hashlib.sha256((top / "usr" / "k3s").read_bytes()).hexdigest()
        script.write_text(re.sub(r"(?m)^SHA256=[0-9a-f]{64}$", wanted, script.read_text()))
        uid = str(os.getuid())
        done, _log = self.admin(top, uid=uid)                           # writes the texts: user.yaml, the forwarders
        if "STOP" in done.stdout:
            self.skipTest("this machine cannot take the cluster: " + done.stdout.strip())
        self.assertEqual(0, done.returncode, done.stdout)
        (top / "etc" / ".not-applied").unlink()                         # `rm` is a fake here, so is `install`
        (top / "dumps").mkdir()
        for runs, word in ((True, "ok"), (False, "would")):
            with self.subTest(runs=runs):
                (top / "log").write_text("")
                (top / "bin" / "systemctl").write_text(systemctl_that_only_looks(runs, top / "called"))
                done, log = self.admin(top, "--check", uid=uid)
                self.assertEqual(0, done.returncode, done.stdout)
                self.assertFalse((top / "called").exists(), done.stdout)
                self.assertNotRegex(log, r"(?m)^(curl|install|rm|nft|umount) ")
                lines = done.stdout.splitlines()
                self.assertEqual([word], [line.split()[0] for line in lines if "also after a reboot" in line], done.stdout)
                others = [line for line in lines if "also after a reboot" not in line]
                self.assertEqual({"ok"}, {line.split()[0] for line in others}, done.stdout)

    def test_products_place_admin_knows_the_sum_of_every_machine_file(self):
        """After a wanted change in machine/: put the output of `sha256sum *` there into SUMS."""
        table = re.search(r'(?m)^SUMS="\n(.*?)\n"', read("admin.sh"), re.S).group(1)
        self.assertEqual({path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in MACHINE.iterdir()},
                         {line.split()[1]: line.split()[0] for line in table.splitlines()})

    def test_products_place_admin_refuses_a_changed_machine_file(self):
        for words in (["--check"], []):
            top = self.scratch(installed=False)
            with (top / "products" / "machine" / "stop-pods.sh").open("a") as file:
                file.write("echo added after the review\n")
            done, log = self.admin(top, *words)
            self.assertEqual(1, done.returncode, done.stdout)
            self.assertRegex(done.stdout, r"STOP .*not what was reviewed.*stop-pods\.sh")
            self.assertNotRegex(log, r"(?m)^(curl|install|systemctl)")
            self.assertEqual([], list((top / "etc").iterdir()))
        top = self.scratch(installed=False)
        (top / "products" / "machine" / "guard.nft").unlink()
        self.assertIn("guard.nft", self.admin(top, "--check")[0].stdout)

    def test_products_place_undo_stops_when_the_rules_cannot_be_read(self):
        for table in ("iptables", "ip6tables"):
            for body in ('echo "Parsing nftables rule failed" >&2; exit 1',
                         "echo \"# Table \\`filter' is incompatible, use 'nft' tool.\""):
                top = self.scratch()
                self.fake(top, table + "-save", body)
                done, log = self.admin(top, "--undo")
                self.assertEqual(1, done.returncode, done.stdout)
                self.assertRegex(done.stdout, "STOP .*%s-save cannot read.*nothing was changed:\n.*(failed|incompatible)" % table)
                self.assertNotRegex(log, r"(?m)^(systemctl|nft|rm|ip|umount) ")

    def test_products_place_undo_keeps_the_guard_while_rules_of_k3s_are_left(self):
        top = self.scratch()
        (top / "rules").write_text(self.RULES)
        self.fake(top, "iptables-save", 'cat "%s/rules"' % top)          # the fake restore changes nothing
        done, log = self.admin(top, "--undo")
        self.assertEqual(1, done.returncode, done.stdout)
        self.assertIn("still has rules of k3s; the guard stays", done.stdout)
        self.assertNotIn("nft delete", log)
        self.assertNotIn("firewall rules are gone", done.stdout)

    def test_products_place_undo_keeps_a_rule_that_only_mentions_kube(self):
        top = self.scratch()
        (top / "rules").write_text(self.RULES)
        self.fake(top, "iptables-save", 'cat "%s/rules"' % top)
        self.fake(top, "iptables-restore", 'cat > "{0}/new"; mv "{0}/new" "{0}/rules"'.format(top))
        done, log = self.admin(top, "--undo")
        self.assertEqual(0, done.returncode, done.stdout)
        wanted = [line for line in self.RULES.splitlines()
                  if "KUBE-API" in line or "DOCKER" in line or line in ("*filter", ":INPUT ACCEPT [0:0]", "COMMIT")]
        self.assertEqual(wanted, (top / "rules").read_text().splitlines())
        self.assertIn("nft delete table inet products_guard", log)

    def test_products_place_undo_refuses_when_nothing_here_is_ours(self):
        for foreign in (None, "k3s-agent.service", "kubelet.service"):
            top = self.scratch(installed=False)
            if foreign:
                (top / "units" / foreign).write_text("[Service]\n")
            done, log = self.admin(top, "--undo")
            self.assertEqual(1, done.returncode, done.stdout)
            self.assertIn("another Kubernetes" if foreign else "nothing of this script is here", done.stdout)
            self.assertEqual("", log)
            if foreign:
                self.assertIn("another Kubernetes", self.admin(top, "--check")[0].stdout)

    def test_products_place_undo_takes_away_a_half_finished_install(self):
        top = self.scratch(installed=False)
        (top / "etc" / ".not-applied").write_text("")                    # cut off during the download
        done, _log = self.admin(top, "--undo")
        self.assertEqual(0, done.returncode, done.stdout)
        self.assertIn("the program, its settings and its units are removed", done.stdout)

    # --- products.sh with a database whose volume outlived it

    def products(self, *words, **state):
        """Run products.sh with a fake kubectl and helm: (what it said, what helm was asked, --no-hooks with it)."""
        with tempfile.TemporaryDirectory() as scratch:
            top = Path(scratch)
            (top / "bin").mkdir()
            self.fake(top, "kubectl", 'case "$*" in\n*--raw*) echo "{\\"groups\\":[]}" ;;\n*"get namespace"*jsonpath*) echo true ;;\n*observedGeneration*) echo "1=1 1=1 1=1 1=1" ;;\n'
                      '*"get pvc files"*jsonpath*) echo 1Gi ;;\n*"get deployment"*mountPath*) echo /data ;;\n'
                      '*"get pvc files"*) echo "%s" ;;\n*"get cronjob dump-files"*) echo "%s" ;;\n*"get cronjob dump "*) echo "%s" ;;\n'
                      '*"get pvc data-db-0"*) echo "%s" ;;\n*"get statefulset db"*) echo "%s" ;;\n'
                      '*"create job"*) all="$*"; echo "${all##*--from=}" >> "%s/log"\n'
                      '  case "$*" in *dump-files) f=files ;; *) f=dump ;; esac; : > "%s/dumps/two/two-1-nightly.$f" ;;\n'
                      '*" wait "*job/%s*) exit %d ;;\n*" wait "*job/*) exit 0 ;;\n*"get job"*) echo True ;;\nesac'
                      % (state.get("files", ""), state.get("copier", ""), state.get("dumper", ""), state.get("claim", ""),
                         state.get("base", ""), top, top, state.get("fails", ""), state.get("dump_fails", False)))
            self.fake(top, "helm", 'echo "$1" >> "%s/log"\n[[ "$*" != *--no-hooks* ]] || echo no-hooks >> "%s/log"\n[ "$1" != template ] || echo "kind: %s"' % (top, top, state.get("new", "")))
            self.fake(top, "curl", "echo 200")
            (top / "values.yaml").write_text("")
            done = self.run_it(PLACE / "products.sh", *[str(top / word) if word == "values.yaml" else word for word in words],
                               PRODUCTS_HELM=str(top / "bin" / "helm"), PRODUCTS_DUMPS=str(top / "dumps"), HOME=scratch,
                               PATH="%s/bin:%s" % (top, os.environ["PATH"]))
            log = top / "log"
            self.kept = sorted(path.name for path in top.glob("dumps/two/*"))
            return done, log.read_text().split() if log.exists() else []

    def test_products_place_remove_refuses_a_database_that_was_switched_off(self):
        done, helm = self.products("remove", "two", claim="pvc/data-db-0")
        self.assertEqual((1, []), (done.returncode, helm), done.stdout)
        self.assertIn("Nothing was deleted", done.stdout)
        self.assertIn("kubectl -n two delete statefulset/db pvc/data-db-0", done.stdout)
        self.assertIn("run remove again", done.stdout)
        # With a database helm makes the last dump too; without one there is nothing to dump, whatever the release says.
        for state, asked in (({"claim": "pvc/data-db-0", "base": "statefulset/db"}, ["cronjob/dump", "uninstall"]), ({}, ["uninstall", "no-hooks"])):
            self.assertEqual(asked, self.products("remove", "two", **state)[1])

    def test_products_place_remove_leaves_the_release_alone_when_the_dump_fails(self):
        done, helm = self.products("remove", "two", claim="pvc/data-db-0", base="statefulset/db", dump_fails=True)
        self.assertEqual((1, ["cronjob/dump"]), (done.returncode, helm), done.stdout)
        self.assertRegex(done.stdout, r"(?s)last dump of two failed\. Nothing was deleted.*delete statefulset/db.*run remove again")

    def test_products_place_up_refuses_to_switch_off_a_database_with_data(self):
        done, helm = self.products("up", "two", "values.yaml", claim="pvc/data-db-0", base="statefulset/db", new="Deployment")
        self.assertEqual((1, ["template"]), (done.returncode, helm), done.stdout)
        self.assertIn("Nothing was changed", done.stdout)
        self.assertRegex(done.stdout, r"(?s)delete statefulset/db pvc/data-db-0.*run the same up again")
        for state in ({"claim": "pvc/data-db-0", "new": "StatefulSet"}, {"new": "Deployment"}):
            done, helm = self.products("up", "two", "values.yaml", **state)
            self.assertEqual((0, ["template", "upgrade"]), (done.returncode, helm), done.stdout)

    # --- the same for a product that keeps files

    FILES = {"files": "pvc/files", "copier": "cronjob/dump-files"}
    BASE = {"claim": "pvc/data-db-0", "base": "statefulset/db", "dumper": "cronjob/dump"}

    def test_products_place_remove_never_deletes_files_without_a_copy(self):
        done, asked = self.products("remove", "two", files="pvc/files")
        self.assertEqual((1, []), (done.returncode, asked), done.stdout)
        self.assertRegex(done.stdout, r"(?s)files\.dump is not set\. Nothing was deleted.*files\.dump set, then remove again.*"
                                      r"kubectl -n two delete deployment/app pvc/files.*run remove again")
        done, asked = self.products("remove", "two", fails="dump-files", dump_fails=True, **self.FILES)
        self.assertEqual((1, ["cronjob/dump-files"]), (done.returncode, asked), done.stdout)
        self.assertRegex(done.stdout, r"(?s)last copy of the files of two failed\. Nothing was deleted.*pvc/files.*run remove again")
        both = dict(self.FILES, **self.BASE)
        done, asked = self.products("remove", "two", fails="dump-files", dump_fails=True, **both)
        self.assertEqual((1, ["cronjob/dump", "cronjob/dump-files"]), (done.returncode, asked), done.stdout)
        done, asked = self.products("remove", "two", **both)
        self.assertEqual((0, ["cronjob/dump", "cronjob/dump-files", "uninstall"]), (done.returncode, asked), done.stdout)

    def test_products_place_remove_after_one_part_was_deleted_by_hand(self):
        """helm's own last job for that part could never run; the other part's copy must stay for good all the same."""
        for state, job, kept in ((dict(self.BASE, copier="cronjob/dump-files"), "cronjob/dump", "two-1-final.dump"),
                                 (dict(self.FILES, dumper="cronjob/dump"), "cronjob/dump-files", "two-1-final.files")):
            done, asked = self.products("remove", "two", **state)
            self.assertEqual((0, [job, "uninstall", "no-hooks"]), (done.returncode, asked), done.stdout)
            self.assertEqual([kept], self.kept)

    def test_products_place_up_refuses_to_switch_off_files_that_are_there(self):
        done, asked = self.products("up", "two", "values.yaml", new="Deployment", **self.FILES)
        self.assertEqual((1, ["template"]), (done.returncode, asked), done.stdout)
        self.assertRegex(done.stdout, r"(?s)switches the files of two off.*Nothing was changed.*products\.sh dump two.*"
                                      r"delete deployment/app pvc/files.*run the same up again")
        claim, job = "\n---\nkind: PersistentVolumeClaim\nmetadata:\n  name: files", "\n---\nkind: CronJob\nmetadata:\n  name: dump-files"
        # A product may be called `files` or `dump-files`: its namespace is neither the folder nor the copy of it.
        space = "Namespace\nmetadata:\n  name: %s\n---\nkind: PersistentVolumeClaim\nmetadata:\n  name: dumps"
        done, asked = self.products("up", "files", "values.yaml", new=space % "files", **self.FILES)
        self.assertEqual((1, ["template"]), (done.returncode, asked), done.stdout)
        done, asked = self.products("up", "dump-files", "values.yaml", new=space % "dump-files" + claim, **self.FILES)
        self.assertEqual((0, ["template", "upgrade"]), (done.returncode, asked), done.stdout)
        self.assertIn("WARNING: the files of dump-files are in no backup", done.stdout)
        done = self.products("up", "files", "values.yaml", new=space % "files")[0]
        self.assertEqual((0, False), (done.returncode, "WARNING" in done.stdout), done.stdout)
        for new, warned in (("Deployment" + claim, True), ("Deployment" + claim + job, False)):
            done, asked = self.products("up", "two", "values.yaml", new=new, **self.FILES)
            self.assertEqual((0, ["template", "upgrade"]), (done.returncode, asked), done.stdout)
            self.assertEqual(warned, "WARNING: the files of two are in no backup" in done.stdout, done.stdout)

    def test_products_place_dump_takes_both_and_says_what_it_cannot(self):
        both = dict(self.FILES, **self.BASE)
        self.assertEqual(["cronjob/dump", "cronjob/dump-files"], self.products("dump", "two", **both)[1])
        self.assertEqual(["cronjob/dump-files"], self.products("dump", "two", **self.FILES)[1])
        done, asked = self.products("dump", "two", fails="dump-[0-9]", dump_fails=True, **both)
        self.assertEqual((1, ["cronjob/dump", "cronjob/dump-files"]), (done.returncode, asked), done.stdout)
        done, asked = self.products("dump", "two", **dict(both, copier=""))
        self.assertEqual((1, ["cronjob/dump"]), (done.returncode, asked), done.stdout)
        self.assertIn("files.dump is not set", done.stdout)

    def test_products_place_status_says_when_files_are_in_no_backup(self):
        done = self.products("status", "two", files="pvc/files")[0]
        self.assertRegex(done.stdout, r"files: .* in /data, 1Gi asked for[^\n]*\n +last copy: +NONE IS MADE, .*no backup")
        done = self.products("status", "two", **self.FILES)[0]
        self.assertRegex(done.stdout, r"last copy: +none yet in ")

    def test_products_place_status_table_shows_what_is_saved_worst(self):
        source = read("products.sh")
        parts = [re.search(r"(?ms)^%s\(\) \{(?:[^\n]* \}|.*?^\})$" % name, source).group(0)
                 for name in ("newest", "last_dump", "data", "files", "copies", "oldest_save")]
        with tempfile.TemporaryDirectory() as scratch:
            top = Path(scratch)
            (top / "two").mkdir()
            script = top / "script"
            script.write_text('set -euo pipefail\nDUMPS=$PWD_TOP\nk() { case "$*" in %s esac; }\n' % " ".join(
                '*"%s"*) echo "$%s" ;;' % pair for pair in (("pvc files", "F"), ("cronjob dump-files", "C"), ("pvc data-db-0", "D")))
                + "\n".join(parts) + "\noldest_save two\n")

            def said(**env):
                full = dict(F="", C="", D="", PWD_TOP=scratch, TZ="UTC")
                full.update(env)
                return self.run_it(script, **full).stdout.strip()

            self.assertEqual("NO COPY OF FILES", said(F="x", D="x"))
            for name, stamp in (("two-1-nightly.dump", 86400), ("two-1-nightly.files", 2 * 86400)):
                self.assertEqual("none yet", said(F="x", C="x", D="x"))
                (top / "two" / name).touch()
                os.utime(str(top / "two" / name), (stamp, stamp))
            self.assertEqual("1970-01-02 00:00", said(F="x", C="x", D="x"))
            self.assertEqual("1970-01-03 00:00", said(F="x", C="x"))
            self.assertEqual("1970-01-02 00:00", said(D="x"))

    def test_products_place_user_script_refuses_bad_names_before_anything_else(self):
        for name in ("", "Hello", "a/b", "../x", "-x", "x" * 31):
            done = self.run_it(PLACE / "products.sh", "remove", name, KUBECONFIG="/nonexistent")
            self.assertEqual(1, done.returncode, name)
            self.assertIn("a product's name", done.stdout)


WRITER = """
import sqlite3, sys, time
base = sqlite3.connect(sys.argv[1], timeout=30, isolation_level=None)
base.execute("PRAGMA journal_mode=" + sys.argv[2])
base.execute("CREATE TABLE one(n INTEGER, t TEXT)"); base.execute("CREATE TABLE two(n INTEGER, t TEXT)")
print("ready", flush=True)
n = 0
while True:
    n += 1
    base.execute("BEGIN IMMEDIATE")
    base.execute("INSERT INTO one VALUES(?, ?)", (n, "x" * 3000)); base.execute("INSERT INTO two VALUES(?, ?)", (n, "y" * 3000))
    base.execute("COMMIT")
    time.sleep(0.0005)
"""


@unittest.skipUnless(LINUX, "the scripts of the copy run in Linux containers")
class TestCopyOfFiles(unittest.TestCase):
    """The two scripts of the chart's copy and the command and the way back of the README, without a cluster."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.top = Path(scratch.name)
        for name in ("data", "handover", "dumps"):
            (self.top / name).mkdir()
        pod = read("chart", "product", "templates", "_helpers.tpl").split('define "product.copypod"')[1]
        self.scripts = []
        for block in re.findall(r"(?m)^        - \|\n((?:          .*\n)+)", pod):
            ending = re.search(r'define "product.unstored" -}}\n(.*)\n', read("chart", "product", "templates", "_helpers.tpl")).group(1)
            for old, new in (("{{ .root.Release.Name }}", "guard"), ("{{ $kind }}", "nightly"), ("{{ $clean }}", "nightly"),
                             ("{{ $keep }}", "3"), ('{{ include "product.unstored" . }}', ending),
                             ("/handover", str(self.top / "handover")), ("/dumps", str(self.top / "dumps"))):
                block = block.replace(old, new)
            self.assertNotIn("{{", block)
            self.scripts.append(block)
        self.assertEqual(2, len(self.scripts))
        self.command = self.top / "save_files.py"             # the name the README gives it: another may hide a module
        self.assertIn("/app/%s," % self.command.name, read("README.md"))
        self.command.write_text(re.search(r"(?s)```python\n(.*?)```", read("README.md")).group(1))

    def copy(self, *command):
        """What the pod does: the second container runs only when the first ended well. True when a copy was stored."""
        for words in (["sh", "-euc", self.scripts[0], "sh"] + [str(word) for word in command], ["bash", "-euc", self.scripts[1]]):
            done = subprocess.run(words, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
            self.said = done.stdout
            if done.returncode:
                return False
        return True

    def stored(self):
        return sorted(path.name for path in (self.top / "dumps").iterdir())

    def test_products_place_a_failed_copy_leaves_nothing(self):
        old = self.top / "dumps" / "guard-20200101T000000Z-nightly.files"
        old.write_text("old")
        for command in (["sh", "-c", "echo half; exit 3"], ["true"], ["no-such-command"],
                        [sys.executable, self.command, self.top / "data", "missing.db"]):
            self.assertFalse(self.copy(*command), command)
            self.assertEqual([old.name], self.stored())
        self.assertIn("unable to open database file", self.said)
        self.assertFalse((self.top / "data" / "missing.db").exists())

    def test_products_place_a_copy_that_cannot_be_stored_leaves_nothing(self):
        (self.top / "handover" / "copy").write_text("x" * 100000)
        done = subprocess.run(["bash", "-c", 'ulimit -f 8; exec bash -euc "$0"', self.scripts[1]], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=30)
        self.assertNotEqual(0, done.returncode)
        self.assertEqual([], self.stored())

    def test_products_place_old_copies_go_the_last_one_and_the_dumps_stay(self):
        dumps = self.top / "dumps"
        for day in range(1, 6):
            for end in ("nightly.files", "nightly.dump"):
                (dumps / ("guard-2020010%dT000000Z-%s" % (day, end))).write_text("x")
        (dumps / "guard-20190101T000000Z-final.files").write_text("x")
        self.assertTrue(self.copy("echo", "new"))
        left = self.stored()
        self.assertEqual(3, len([name for name in left if name.endswith("nightly.files")]))
        self.assertIn("guard-20200105T000000Z-nightly.files", left)
        self.assertIn("guard-20190101T000000Z-final.files", left)
        self.assertEqual(5, len([name for name in left if name.endswith(".dump")]))

    def test_products_place_a_live_database_is_copied_whole_and_comes_back(self):
        rounds = int(os.environ.get("PRODUCTS_TRIAL_ROUNDS", "3"))
        data = self.top / "data"
        (data / "session.key").write_text("not a real key")
        (data / "session.key").chmod(0o600)
        back = re.search(r"exec -i files -- sh -c '(.*?)' < FILE", read("README.md")).group(1)
        for mode in ("WAL", "DELETE"):
            for old in data.glob("guard.db*"):
                old.unlink()
            writer = subprocess.Popen([sys.executable, "-c", WRITER, str(data / "guard.db"), mode], stdout=subprocess.PIPE)
            try:
                self.assertEqual(b"ready\n", writer.stdout.readline())
                seen = []
                for number in range(rounds):
                    time.sleep(0.3)
                    for old in (self.top / "dumps").iterdir():
                        old.unlink()
                    self.assertTrue(self.copy(sys.executable, self.command, data, "guard.db", "session.key"), self.said)
                    self.assertIsNone(writer.poll(), "the writer must not be disturbed")
                    folder = self.top / ("%s%d" % (mode, number))
                    folder.mkdir()
                    for end in ("-wal", "-shm", "-journal"):                 # left by the database that is replaced
                        (folder / ("guard.db" + end)).write_text("old")
                    with (self.top / "dumps" / self.stored()[0]).open("rb") as file:
                        subprocess.run(["sh", "-euc", back.replace("/files", str(folder))], stdin=file, check=True, timeout=30)
                    self.assertEqual(["guard.db", "session.key"], sorted(path.name for path in folder.iterdir()))
                    self.assertEqual(0o600, (folder / "session.key").stat().st_mode & 0o777)
                    base = sqlite3.connect(str(folder / "guard.db"))
                    self.assertEqual("ok", base.execute("PRAGMA integrity_check").fetchone()[0])
                    one, two = [base.execute("SELECT count(*), max(n) FROM " + table).fetchone() for table in ("one", "two")]
                    base.close()
                    self.assertEqual(one, two)                               # never half a transaction
                    self.assertEqual(one[0], one[1])
                    seen.append(one[0])
                    if rounds > 3:
                        print("%s copy %d: %d rows in each table, integrity_check ok" % (mode, number + 1, one[0]))
                self.assertEqual(sorted(set(seen)), seen)                    # the writer wrote on between the copies
                self.assertGreater(seen[0], 0)
            finally:
                writer.kill()
                writer.communicate()


if __name__ == "__main__":
    unittest.main()
