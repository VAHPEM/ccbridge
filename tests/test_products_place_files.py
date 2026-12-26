"""deploy/products without a cluster and without rights: the closed settings, `admin.sh --check`, the scripts.

The rendered chart is in test_products_place_chart.py."""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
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
            self.fake(top, "kubectl", 'case "$*" in\n*"get namespace"*jsonpath*) echo true ;;\n'
                      '*"get pvc data-db-0"*) echo "%s" ;;\n*"get statefulset db"*) echo "%s" ;;\n'
                      '*" wait "*job/*) exit %d ;;\n*"get job"*) echo True ;;\nesac'
                      % (state.get("claim", ""), state.get("base", ""), state.get("dump_fails", False)))
            self.fake(top, "helm", 'echo "$1" >> "%s/log"\n[[ "$*" != *--no-hooks* ]] || echo no-hooks >> "%s/log"\n[ "$1" != template ] || echo "kind: %s"' % (top, top, state.get("new", "")))
            self.fake(top, "curl", "echo 200")
            (top / "values.yaml").write_text("")
            done = self.run_it(PLACE / "products.sh", *[str(top / word) if word == "values.yaml" else word for word in words],
                               PRODUCTS_HELM=str(top / "bin" / "helm"), PRODUCTS_DUMPS=str(top / "dumps"), HOME=scratch,
                               PATH="%s/bin:%s" % (top, os.environ["PATH"]))
            log = top / "log"
            return done, log.read_text().split() if log.exists() else []

    def test_products_place_remove_refuses_a_database_that_was_switched_off(self):
        done, helm = self.products("remove", "two", claim="pvc/data-db-0")
        self.assertEqual((1, []), (done.returncode, helm), done.stdout)
        self.assertIn("Nothing was deleted", done.stdout)
        self.assertIn("kubectl -n two delete statefulset/db pvc/data-db-0", done.stdout)
        self.assertIn("run remove again", done.stdout)
        # With a database helm makes the last dump too; without one there is nothing to dump, whatever the release says.
        for state, asked in (({"claim": "pvc/data-db-0", "base": "statefulset/db"}, ["uninstall"]), ({}, ["uninstall", "no-hooks"])):
            self.assertEqual(asked, self.products("remove", "two", **state)[1])

    def test_products_place_remove_leaves_the_release_alone_when_the_dump_fails(self):
        done, helm = self.products("remove", "two", claim="pvc/data-db-0", base="statefulset/db", dump_fails=True)
        self.assertEqual((1, []), (done.returncode, helm), done.stdout)
        self.assertRegex(done.stdout, r"(?s)last dump of two failed\. Nothing was deleted.*delete statefulset/db.*run remove again")

    def test_products_place_up_refuses_to_switch_off_a_database_with_data(self):
        done, helm = self.products("up", "two", "values.yaml", claim="pvc/data-db-0", base="statefulset/db", new="Deployment")
        self.assertEqual((1, ["template"]), (done.returncode, helm), done.stdout)
        self.assertIn("Nothing was changed", done.stdout)
        self.assertRegex(done.stdout, r"(?s)delete statefulset/db pvc/data-db-0.*run the same up again")
        for state in ({"claim": "pvc/data-db-0", "new": "StatefulSet"}, {"new": "Deployment"}):
            done, helm = self.products("up", "two", "values.yaml", **state)
            self.assertEqual((0, ["template", "upgrade"]), (done.returncode, helm), done.stdout)

    def test_products_place_user_script_refuses_bad_names_before_anything_else(self):
        for name in ("", "Hello", "a/b", "../x", "-x", "x" * 31):
            done = self.run_it(PLACE / "products.sh", "remove", name, KUBECONFIG="/nonexistent")
            self.assertEqual(1, done.returncode, name)
            self.assertIn("a product's name", done.stdout)


if __name__ == "__main__":
    unittest.main()
