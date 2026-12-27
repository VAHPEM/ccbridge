"""Steps 6 and 7 of `ship`: the values as the chart gets them, and the release, a small folder that Flux fetches by its digest.

Everything written here is JSON, which YAML readers take too: nothing of a repository is ever pasted into a text."""
import base64
import hashlib
import io
import json
import os
import re
import tarfile
import urllib.error
import urllib.request
from pathlib import Path

import scan
import sealed
from ship_base import CHECK, DUMPS, PACK, Stop, few, run

HERE = Path(__file__).resolve().parent
CHART = HERE / "chart/product"
INSIDE = "oci://registry.machine.svc.cluster.local:5000/"         # the registry as Flux sees it; scan.REGISTRY is the same from here
ACCOUNT, RELEASES = "deployer", "products"
HELM_LAYER = "application/vnd.cncf.helm.chart.content.v1.tar+gzip"
READER = """apiVersion: v1
kind: ConfigMap
metadata: {name: values}
data: {values: {{ .Values | toJson | b64enc | quote }}}
"""


def helm():
    return run(["bash", HERE / "products.sh", "helm"], "check", CHECK, "helm is not here", lasting=False).decode().strip().split("\n")[-1]


def read_values(program, file, folder):
    """A values file as helm itself reads it. There is no YAML in Python's own library, and a second reader could see other things."""
    chart = folder / "reader"
    (chart / "templates").mkdir(parents=True, exist_ok=True)
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: reader\nversion: 0.0.1\n", encoding="utf-8")
    (chart / "templates/values.yaml").write_text(READER, encoding="utf-8")
    shown = run([program, "template", "reader", chart, "--values", file], "check", CHECK, "deploy/values.yaml cannot be read", timeout=120, env=few())
    found = re.search(rb'data: \{values: "([A-Za-z0-9+/=]*)"\}', shown)
    try:
        said = json.loads(base64.b64decode(found.group(1)).decode("utf-8"))
        if isinstance(said, dict):
            return said
    except (AttributeError, ValueError):
        pass
    raise Stop(CHECK, "check", "deploy/values.yaml is no list of settings")


def complete(values, image, secrets=None):
    """What `up` sets too, the image by its digest, and the checksum of the encrypted file: another one starts the product anew."""
    values = json.loads(json.dumps(values))
    database = values.setdefault("database", {})
    dump = database.setdefault("dump", {}) if isinstance(database, dict) else None
    if not isinstance(dump, dict):
        raise Stop(CHECK, "check", "the chart does not take deploy/values.yaml")
    dump.update(folder=DUMPS, user=os.getuid(), group=os.getgid())
    values["image"] = image
    values.pop("secretsRevision", None)
    if secrets is not None:
        values["secretsRevision"] = hashlib.sha256(secrets).hexdigest()[:16]
    return values


def render(program, name, values, folder):
    file = folder / "values.json"
    file.write_text(json.dumps(values), encoding="utf-8")
    shown = run([program, "template", name, CHART, "--namespace", RELEASES, "--values", file],
                "check", CHECK, "the chart does not take deploy/values.yaml", timeout=120, env=few())
    if not holds(shown, "Deployment", "app"):
        raise Stop(CHECK, "check", "the chart makes nothing to run out of deploy/values.yaml")
    return shown


def holds(shown, kind, name):
    """Is this object in what helm rendered? Kind and name together, as in products.sh."""
    return any(re.search(rb"^kind: %s$" % kind.encode(), part, re.M) and re.search(rb"^metadata:\n(?:  .*\n)*?  name: %s$" % name.encode(), part, re.M)
               for part in re.split(rb"^---.*$", shown, flags=re.M))


# --- the folder

def oci(name, path, digest, **more):
    return {"apiVersion": "source.toolkit.fluxcd.io/v1", "kind": "OCIRepository", "metadata": {"name": name, "namespace": RELEASES},
            "spec": dict({"interval": "10m", "url": INSIDE + path, "insecure": True, "ref": {"digest": digest}}, **more)}


def namespace(name):
    """As the chart makes it, and marked as helm's, or helm would refuse to install into it."""
    return {"apiVersion": "v1", "kind": "Namespace", "metadata": {
        "name": name, "labels": {"products/product": "true", "pod-security.kubernetes.io/enforce": "restricted", "app.kubernetes.io/managed-by": "Helm"},
        "annotations": {"meta.helm.sh/release-name": name, "meta.helm.sh/release-namespace": RELEASES}}}


def objects(name, values, chart, copy=True):
    """What Flux applies, by file name. The three names of the release (its own, its namespace, and the two namespaces that are NOT
    written here) must never change: the helm-controller would uninstall the product and install it anew."""
    release = {"apiVersion": "helm.toolkit.fluxcd.io/v2", "kind": "HelmRelease", "metadata": {"name": name, "namespace": RELEASES}, "spec": {
        "releaseName": name, "serviceAccountName": ACCOUNT, "interval": "1h", "timeout": "15m",
        "chartRef": {"kind": "OCIRepository", "name": name + "-chart"},
        "upgrade": {"disableHooks": not copy, "remediation": {"retries": 0, "remediateLastFailure": True, "strategy": "rollback"}},
        # Kubernetes tells the failure of the new version until the old one has made progress. A way back that waits reads that as its
        # own end and is noted as failed, while the old version is starting. So it only applies; ship waits (cluster.ended_badly).
        "rollback": {"disableWait": True},
        "test": {"enable": True}, "values": values}}
    source = oci(name + "-chart", "charts/product", chart, layerSelector={"mediaType": HELM_LAYER, "operation": "copy"})
    there = namespace(name)
    there["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/ssa"] = "IfNotPresent"          # one that exists is not touched
    return {"namespace.yaml": there, "chart.yaml": source, "release.yaml": release}


def follower(name, digest):
    """The two objects outside the release. `prune` and `deletionPolicy`: a missing file or a deleted object takes no product away."""
    applies = {"apiVersion": "kustomize.toolkit.fluxcd.io/v1", "kind": "Kustomization", "metadata": {"name": name, "namespace": RELEASES}, "spec": {
        "sourceRef": {"kind": "OCIRepository", "name": name}, "path": "./", "interval": "10m", "retryInterval": "1m", "timeout": "2m",
        "prune": False, "deletionPolicy": "Orphan", "force": False, "suspend": False, "serviceAccountName": ACCOUNT,
        "decryption": {"provider": "sops", "secretRef": {"name": "sops-age"}}}}
    return [oci(name, "releases/" + name, digest), applies]


def dumps_folder(name):
    """As `up` makes it. The chart asks for a folder that is there, or no copy could be made before the second version."""
    try:
        for folder in (Path(DUMPS), Path(DUMPS) / name):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as error:
        raise Stop(PACK, "pack", "there is no folder for its dumps", error, lasting=False)


def pack(program, name, tag, values, secrets, copy, folder):
    """Step 7. Gives the digests of the release and of the chart in it; Flux learns nothing of them yet."""
    dumps_folder(name)
    chart = push_chart(program, folder)
    files = objects(name, values, chart, copy)
    top = folder / "release"
    top.mkdir()
    for file, content in files.items():
        (top / file).write_text(json.dumps(content, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    if secrets is not None:
        (top / "secrets.yaml").write_bytes(secrets)
    (top / "kustomization.yaml").write_text(json.dumps({"apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization",
                                                        "resources": sorted(files) + ["secrets.yaml"] * (secrets is not None)}) + "\n", encoding="utf-8")
    try:
        flux = sealed.tool("flux")
    except sealed.Stop as stop:
        raise Stop(PACK, "pack", "the program flux is not here", stop, lasting=False)
    said = run([flux, "push", "artifact", "oci://%s/releases/%s:%s" % (scan.REGISTRY, name, tag), "--path", top, "--source", "main",
                "--revision", "main@sha1:" + tag, "--reproducible", "--insecure-registry", "--output", "json"],
               "pack", PACK, "the release was not pushed", lasting=False, env=few("DOCKER_CONFIG"))
    try:
        digest = json.loads(said.decode("utf-8"))["digest"]
    except (ValueError, KeyError, TypeError):
        digest = None
    if not isinstance(digest, str) or not re.fullmatch("sha256:[0-9a-f]{64}", digest):
        raise Stop(PACK, "pack", "flux did not say what it pushed", scan.last_words(said), lasting=False)
    return digest, chart


# --- the chart

def fetch(path):
    """Out of the registry; None when it is not there."""
    asked = urllib.request.Request("http://%s/v2/%s" % (scan.REGISTRY, path), headers={"Accept": ", ".join(scan.MANIFESTS)})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(asked, timeout=60) as answer:
            return answer.read()
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise Stop(PACK, "pack", "the registry does not do its part", error, lasting=False)
    except (OSError, ValueError) as error:
        raise Stop(PACK, "pack", "the registry does not do its part", error, lasting=False)


def push_chart(program, folder):
    """The digest of our chart in the registry; it goes there once for each version of it."""
    version = re.search(r"^version: (\S+)$", (CHART / "Chart.yaml").read_text(encoding="utf-8"), re.M).group(1)
    there = fetch("charts/product/manifests/" + version)
    if there is None:
        run([program, "package", CHART, "--destination", folder], "pack", PACK, "helm does not pack the chart", lasting=False, env=few())
        run([program, "push", folder / ("product-%s.tgz" % version), "oci://%s/charts" % scan.REGISTRY, "--plain-http"],
            "pack", PACK, "the chart was not pushed", lasting=False, env=few("DOCKER_CONFIG"))
        there = fetch("charts/product/manifests/" + version)
        if there is None:
            raise Stop(PACK, "pack", "the registry does not give the chart back", lasting=False)
    try:
        layer = [one["digest"] for one in json.loads(there.decode("utf-8"))["layers"] if one["mediaType"] == HELM_LAYER][0]
        with tarfile.open(fileobj=io.BytesIO(fetch("charts/product/blobs/" + layer) or b"")) as archive:
            pushed = {one.name: archive.extractfile(one).read() for one in archive if one.isfile()}
    except (ValueError, KeyError, IndexError, TypeError, tarfile.TarError) as error:
        raise Stop(PACK, "pack", "the chart in the registry cannot be read", error, lasting=False)
    ours = {"product/" + str(path.relative_to(CHART)): path.read_bytes() for path in CHART.rglob("*") if path.is_file()}
    for files in (pushed, ours):
        files.pop("product/Chart.yaml", None)          # helm writes it anew
    if pushed != ours:
        raise Stop(PACK, "pack", "the chart was changed without a new version", "raise `version` in %s" % (CHART / "Chart.yaml"), lasting=False)
    return "sha256:" + hashlib.sha256(there).hexdigest()
