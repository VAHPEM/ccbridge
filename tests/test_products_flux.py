"""deploy/products/flux/ and release.py: which controllers run, what they may do and reach, and that Flux never deletes a product.
Read as text, because Python has no YAML; with kubectl here, the result of the patches is looked at too. No network, no cluster."""
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

PLACE = Path(__file__).resolve().parent.parent / "deploy" / "products"
sys.path.insert(0, str(PLACE))
import release  # noqa: E402
import sealed  # noqa: E402
import ship_timer  # noqa: E402

sys.path.remove(str(PLACE))
NAMES = ("source-controller", "kustomize-controller", "helm-controller")


def read(name):
    return (PLACE / "flux" / name).read_text(encoding="utf-8")


def documents(text):
    """By (kind, name); without the comments."""
    found = {}
    for part in re.split(r"^---$", re.sub(r"(^|\s)#.*", "", text), flags=re.M):
        kind = re.search(r"^kind: (\w+)$", part, re.M)
        name = re.search(r"^metadata:(?: \{name: ([\w.-]+)|\n(?:  .*\n)*?  name: ([\w.-]+)$)", part, re.M)
        if kind:
            found[(kind.group(1), name.group(1) or name.group(2))] = part
    return found


def rules(part):
    """[(groups, resources, verbs, names)] of the rules as rights.yaml writes them, one or more lines each."""
    def words(rule, key):
        said = re.search(r"\b%s: \[([^]]*)\]" % key, rule)
        return tuple(word.strip().strip('"') for word in said.group(1).split(",")) if said else ()
    body = part[part.index("rules:"):]
    return [tuple(words(rule, key) for key in ("apiGroups", "resources", "verbs", "resourceNames")) for rule in re.split(r"^  - ", body, flags=re.M)[1:]]


class Pinned(unittest.TestCase):
    def test_flux_pinned_controllers_by_digest(self):
        text = read("kustomization.yaml")
        for name in NAMES:
            self.assertRegex(text, r"name: ghcr\.io/fluxcd/%s\n    newTag: v[\d.]+\n    digest: sha256:[0-9a-f]{64}\n" % name)
            tag = re.search(r"%s\n    newTag: (\S+)" % name, text).group(1)
            self.assertIn("image: ghcr.io/fluxcd/%s:%s\n" % (name, tag), read("install.yaml"), "patch and export are of two versions")
        self.assertEqual(sorted(set(re.findall(r"image: (\S+)", read("install.yaml")))), sorted(set(re.findall(r"image: (\S+-controller:\S+)", read("install.yaml")))))
        self.assertEqual(len(re.findall(r"^kind: Deployment$", read("install.yaml"), re.M)), 3)

    def test_flux_pinned_program_is_of_the_same_version_as_the_controllers(self):
        self.assertIn("# Flux Version: %s\n" % sealed.FLUX_VERSION, read("install.yaml"))
        _, _, member, url, digest = sealed.TOOLS["flux"]
        self.assertEqual(member, "flux")
        self.assertIn("/%s/flux_%s_linux_amd64.tar.gz" % (sealed.FLUX_VERSION, sealed.FLUX_VERSION[1:]), url)
        self.assertRegex(digest, "^[0-9a-f]{64}$")


class Rights(unittest.TestCase):
    def setUp(self):
        self.parts = documents(read("rights.yaml"))

    def test_flux_rights_controllers_are_no_administrators(self):
        self.assertNotIn("cluster-admin", re.sub(r"#.*", "", read("rights.yaml") + read("kustomization.yaml")))
        for name in ("cluster-reconciler-flux-system", "crd-controller-flux-system"):
            self.assertRegex(read("kustomization.yaml"), r"kind: ClusterRoleBinding, name: %s}\n    patch: \|-\n      \$patch: delete\n" % name)
        for _, resources, verbs, _ in rules(self.parts[("ClusterRole", "products-flux")])[:-1]:
            self.assertFalse({"secrets", "deployments", "clusterroles", "serviceaccounts"} & set(resources), (resources, verbs))
        self.assertEqual(rules(self.parts[("Role", "act-as-deployer")]), [(("",), ("serviceaccounts",), ("get", "impersonate"), ("deployer",))])
        self.assertEqual(rules(self.parts[("Role", "open-secrets")]), [(("",), ("secrets",), ("get",), ("sops-age",))])
        self.assertEqual(re.findall(r"name: (\S+-controller)", self.parts[("RoleBinding", "open-secrets")]), ["kustomize-controller"])

    def test_flux_rights_deployer_has_the_kinds_of_the_chart_and_no_more(self):
        chart = set()
        for path in (PLACE / "chart/product/templates").iterdir():
            chart |= set(re.findall(r"^kind: (\w+)$", path.read_text(encoding="utf-8"), re.M))
        kinds = {one.lower().replace("policy", "policie").replace("ingress", "ingresse") + "s" if one != "IngressRoute" else "ingressroutes" for one in chart}
        given, gone, sets = set(), set(), None
        for _, resources, verbs, _ in rules(self.parts[("ClusterRole", "products-deployer")]):
            given |= set(resources)
            gone |= set(resources) if "delete" in verbs else set()
            sets = verbs if "replicasets" in resources else sets
            self.assertNotIn("*", resources + verbs)
        self.assertEqual(sets, ("list",), "more than was agreed for replicasets")
        self.assertEqual(given - {"replicasets"}, kinds - {"persistentvolumes"})
        self.assertFalse(gone & {"namespaces", "secrets", "persistentvolumeclaims", "statefulsets"}, "Flux could delete data")
        self.assertEqual(rules(self.parts[("ClusterRole", "products-deployer-volumes")]), [(("",), ("persistentvolumes",), ("get", "create", "patch"), ())])

    def test_flux_rights_deployer_is_bound_to_no_place_here_but_products(self):
        cluster = [part for (kind, _), part in self.parts.items() if kind == "ClusterRoleBinding" and "name: deployer" in part]
        self.assertEqual(len(cluster), 1)
        self.assertIn("name: products-deployer-volumes}\nsubjects", cluster[0])
        for (kind, _), part in self.parts.items():
            if kind == "RoleBinding" and "ServiceAccount, name: deployer" in part:
                self.assertIn("namespace: products}\nroleRef", part)


class Network(unittest.TestCase):
    def test_flux_network_has_no_way_to_the_internet(self):
        text = read("network.yaml")
        self.assertEqual(re.findall(r"cidr: (\S+?)\}", text), ["10.41.0.1/32"])
        self.assertNotIn("except", text)
        parts = documents(text)
        self.assertEqual({name for _, name in parts}, {"closed", "ask-source", "source", "registry"})
        self.assertRegex(parts[("NetworkPolicy", "closed")], r"podSelector: \{\}\n  policyTypes: \[Ingress, Egress\]")
        self.assertNotRegex(text, r"- (to|from): *(\[\]|\[\{\}\])|egress: *\[?\{\}|namespaceSelector: *\{\}|- \{\}")
        for port in re.findall(r"port: (\d+)", text):
            self.assertIn(port, {"53", "6443", "9090", "5000"})
        self.assertNotIn("kind: NetworkPolicy", read("install.yaml"))

    def test_flux_network_only_source_reaches_the_registry(self):
        part = documents(read("network.yaml"))[("NetworkPolicy", "registry")]
        self.assertIn("namespace: machine", part)
        self.assertEqual(re.findall(r"matchLabels: \{([^}]*)\}", part),
                         ["app: registry", "kubernetes.io/metadata.name: flux-system", "app: source-controller"])


class NothingIsDeleted(unittest.TestCase):
    """docs/design/PRODUCTS-DEPLOY.md, section 3: one of these changed, and the next merge could take a product and its data away."""

    def test_flux_never_deletes_prune_and_deletion_policy(self):
        for item in release.follower("shop", "sha256:" + "a" * 64):
            if item["kind"] == "Kustomization":
                self.assertIs(item["spec"]["prune"], False)
                self.assertEqual(item["spec"]["deletionPolicy"], "Orphan")
                self.assertEqual(item["spec"]["serviceAccountName"], "deployer")
                break
        else:
            self.fail("no Kustomization")

    def test_flux_never_deletes_the_three_names_stay(self):
        made = release.objects("shop", {"image": "x"}, "sha256:" + "a" * 64)["release.yaml"]
        self.assertEqual((made["metadata"]["name"], made["metadata"]["namespace"], made["spec"]["releaseName"]), ("shop", "products", "shop"))
        self.assertFalse({"targetNamespace", "storageNamespace"} & set(made["spec"]), "another place: helm would uninstall and install anew")

    def test_flux_never_deletes_one_try_then_back(self):
        spec = release.objects("shop", {}, "sha256:" + "a" * 64)["release.yaml"]["spec"]
        self.assertEqual(spec["upgrade"]["remediation"], {"retries": 0, "remediateLastFailure": True, "strategy": "rollback"})
        self.assertEqual(spec["rollback"], {"disableWait": True}, "one that waits is noted as failed while the old version starts")
        self.assertFalse({"install", "driftDetection", "uninstall"} & set(spec), "left at their defaults")
        self.assertEqual((spec["test"], spec["timeout"], spec["upgrade"]["disableHooks"]), ({"enable": True}, "15m", False))

    def test_flux_never_deletes_an_existing_namespace_is_not_touched(self):
        made = release.objects("shop", {}, "sha256:" + "a" * 64)["namespace.yaml"]["metadata"]
        self.assertEqual(made["annotations"].pop("kustomize.toolkit.fluxcd.io/ssa"), "IfNotPresent")
        self.assertEqual(made["annotations"], {"meta.helm.sh/release-name": "shop", "meta.helm.sh/release-namespace": "products"})
        self.assertEqual(made["labels"].pop("app.kubernetes.io/managed-by"), "Helm")
        chart = (PLACE / "chart/product/templates/namespace.yaml").read_text(encoding="utf-8")
        for label, value in made["labels"].items():
            self.assertRegex(chart, r'%s: "?%s"?\n' % (re.escape(label), value))


class Parts(unittest.TestCase):
    def test_the_timer_copies_every_part(self):
        self.assertEqual({path.name for path in PLACE.glob("*.py")} - set(ship_timer.PARTS), set())


class Trial(unittest.TestCase):
    """try/flux.sh needs docker, so here only that it is whole and touches nothing real."""

    def test_flux_trial_is_whole_and_has_its_own_everything(self):
        file = PLACE / "try/flux.sh"
        self.assertEqual(subprocess.run(["bash", "-n", str(file)]).returncode, 0)
        text = file.read_text(encoding="utf-8")
        for name in re.search(r'^CASES="(.*)"$', text, re.M).group(1).split() + ["network", "restart", "end"]:
            self.assertIn("\ncase_%s() {" % name.replace("-", "_"), text)
        for name in ("KUBECONFIG", "PRODUCTS_SHARE", "PRODUCTS_DUMPS", "PRODUCTS_REGISTRY", "PRODUCTS_ALERTS"):
            self.assertRegex(text, r"(?:export|[ ])%s=(?:\$WORK|localhost:\$PORT|http://127\.0\.0\.1:\$ALERTS_PORT)" % name)
        pins = [re.findall(r"^K3D_\w+=.*$", (PLACE / "try" / one).read_text(encoding="utf-8"), re.M) for one in ("flux.sh", "versions.sh")]
        self.assertEqual(pins[0], pins[1], "one k3d for both trials")


@unittest.skipUnless(shutil.which("kubectl"), "needs kubectl, which has kustomize in it")
class Rendered(unittest.TestCase):
    def test_flux_rendered_with_its_patches(self):
        done = subprocess.run(["kubectl", "kustomize", str(PLACE / "flux")], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(done.returncode, 0, done.stderr.decode())
        text = done.stdout.decode()
        parts = documents(text)
        self.assertEqual(sorted(name for kind, name in parts if kind == "ClusterRole"), ["products-deployer", "products-deployer-volumes", "products-flux"])
        self.assertNotIn("name: cluster-admin", text)
        for name in NAMES:
            part = parts[("Deployment", name)]
            self.assertRegex(part, r"image: ghcr\.io/fluxcd/%s:v[\d.]+@sha256:[0-9a-f]{64}\n" % name)
            self.assertIn("memory: 512Mi", part)
            self.assertNotIn("1Gi", part)
            words = {"--default-service-account=default", "--no-cross-namespace-refs=true", "--feature-gates=DisableConfigWatchers=true"}
            self.assertEqual(words & set(re.findall(r"- (--\S+)", part)), set() if name == "source-controller" else words)
        self.assertIn("- --no-remote-bases=true", parts[("Deployment", "kustomize-controller")])
        self.assertIn("pod-security.kubernetes.io/enforce: restricted", parts[("Namespace", "flux-system")])


if __name__ == "__main__":
    unittest.main()
