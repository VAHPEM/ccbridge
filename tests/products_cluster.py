"""A stand-in for kubectl, the cluster behind it and the three controllers of Flux, for the tests of deploy/products.

Run as `kubectl`; the folder with its state is $FAKE. It answers like the real ones did on a real API server: a suspended object is
left alone, a new digest changes the HelmRelease, and its end is what the file `outcome` says: runs, back, down, copy, refused,
moving, foreign, nocopy (as copy, but there was no version to go back to), or late (up at last, but the helm-controller gave up;
`late-install`: the same with the very first version). After `back` the old version is ready at once, or after as many looks as the file `slow` says. Each call that changes something is a line in `asked`."""
import json
import os
import sys
import time
from pathlib import Path

TOP = Path(os.environ["FAKE"])
KINDS = {"ocirepositories": "OCIRepository", "kustomizations": "Kustomization", "helmreleases": "HelmRelease", "crd": "CRD", "pvc": "Claim",
         "secret": "Secret", "namespace": "Namespace", "deployment": "Deployment", "rolebinding": "RoleBinding", "pods": "Pod", "pod": "Pod",
         "customresourcedefinition": "CRD"}


def kind(word):
    return KINDS.get(word.split(".")[0], word.split(".")[0])


def on(type_, status, message="", reason=""):
    return {"reason": reason, "type": type_, "status": "True" if status else "False", "message": message,
            "lastTransitionTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


class World:
    def __init__(self):
        self.path = TOP / "cluster.json"
        self.all = json.loads(self.path.read_text()) if self.path.exists() else {}

    def save(self):
        self.path.write_text(json.dumps(self.all, indent=1))

    def key(self, item):
        return "%s/%s/%s" % (item["kind"], item["metadata"].get("namespace", ""), item["metadata"]["name"])

    def find(self, kind_, space, name):
        return self.all.get("%s/%s/%s" % (kind_, space, name)) or self.all.get("%s//%s" % (kind_, name))

    def put(self, item):
        old = self.all.get(self.key(item))
        item = json.loads(json.dumps(item))
        generation = 1
        if old:
            suspended = old.get("spec", {}).get("suspend")
            if item["kind"] == "HelmRelease" and suspended is not None:
                item["spec"].setdefault("suspend", suspended)          # another field manager wrote it
            generation = old["metadata"]["generation"] + (old.get("spec") != item.get("spec"))
            item.setdefault("status", old.get("status", {}))
            item["metadata"]["annotations"] = dict(old["metadata"].get("annotations", {}), **item["metadata"].get("annotations", {}))
        item["metadata"].update(generation=generation, resourceVersion="1", uid=self.key(item))
        self.all[self.key(item)] = item
        return item

    def reconcile(self, name):         # what the controllers do with one product
        outcome = (TOP / "outcome").read_text().strip() if (TOP / "outcome").exists() else "runs"
        source, applies = self.find("OCIRepository", "products", name), self.find("Kustomization", "products", name)
        if not source or not applies or applies["spec"]["suspend"]:
            return
        digest = source["spec"]["ref"]["digest"]
        source["status"] = {"artifact": {"revision": digest}}
        files = TOP / "releases" / digest[7:]
        status = applies["status"] = {"observedGeneration": applies["metadata"]["generation"], "lastAttemptedRevision": digest,
                                      "lastAppliedRevision": applies.get("status", {}).get("lastAppliedRevision", "")}
        if outcome == "refused":
            status["conditions"] = [on("Ready", False)]
            return
        self.put(json.loads((files / "chart.yaml").read_text()))
        before = json.dumps((self.find("HelmRelease", "products", name) or {}).get("spec"))
        release = self.put(json.loads((files / "release.yaml").read_text()))
        status.update(lastAppliedRevision=digest, conditions=[on("Ready", True)])
        annotations = release["metadata"].get("annotations", {})
        again = annotations.get("reconcile.fluxcd.io/resetAt") != release.get("status", {}).get("lastHandledResetAt")
        if release["spec"].get("suspend") or outcome == "moving" or before == json.dumps(release["spec"]) and not again:
            return
        self.upgrade(name, release, outcome, annotations)

    def upgrade(self, name, release, outcome, annotations):
        chart = self.find("OCIRepository", "products", name + "-chart")["spec"]["ref"]["digest"]
        app = self.find("Deployment", name, "app")
        image = release["spec"]["values"]["image"]
        if outcome == "foreign":
            image = "somebody/else:1"
        if outcome in ("back", "copy", "nocopy") and app:
            image = app["spec"]["template"]["spec"]["containers"][0]["image"]
        self.run(name, image, outcome != "down")
        release["status"] = {
            "observedGeneration": release["metadata"]["generation"], "lastAttemptedRevisionDigest": chart,
            "lastHandledResetAt": annotations.get("reconcile.fluxcd.io/resetAt"),
            "conditions": {
                "runs": [on("Ready", True), on("Released", True)], "foreign": [on("Ready", True)],
                "back": [on("Ready", False), on("Stalled", True), on("Released", False, "late"),
                         # a way back that waits reads the failure of the new version, which the deployment still tells, as its own
                         on("Remediated", release["spec"].get("rollback", {}).get("disableWait") is True, "Progress deadline exceeded")],
                "copy": [on("Ready", False), on("Stalled", True), on("Released", False, "pre-upgrade hooks failed"), on("Remediated", True)],
                "nocopy": [on("Ready", False), on("Stalled", True), on("Released", False, "pre-upgrade hooks failed", "UpgradeFailed")],
                "late": [on("Ready", False), on("Stalled", True), on("Released", False, "late", "UpgradeFailed")],
                "late-install": [on("Ready", False), on("Stalled", True), on("Released", False, "late", "InstallFailed")],
                "down": [on("Ready", False), on("Stalled", True), on("Released", False, "late"), on("Remediated", False)]}[outcome]}

    def run(self, name, image, up=True):
        count = 1 if up else 0
        self.put({"kind": "Deployment", "metadata": {"name": "app", "namespace": name}, "spec": {
            "replicas": 1, "progressDeadlineSeconds": int((TOP / "within").read_text()) if (TOP / "within").exists() else 180, "template": {"spec": {"containers": [{"name": "app", "image": image}]}}}})
        app = self.find("Deployment", name, "app")
        app["status"] = {"observedGeneration": app["metadata"]["generation"], "replicas": 1, "updatedReplicas": 1, "availableReplicas": count}
        self.put({"kind": "Secret", "metadata": {"name": "sh.helm.release.v1.%s.v1" % name, "namespace": "products",
                                                 "labels": {"owner": "helm", "name": name, "status": "deployed", "version": "1"}}})
        self.put({"kind": "Pod", "metadata": {"name": "app-1", "namespace": name, "labels": {"role": "app"}}, "status": {
            "containerStatuses": [{"name": "app", "imageID": image}]}})


def chosen(item, selector):
    labels = item["metadata"].get("labels", {})
    for part in selector.replace(", ", "|").split(","):
        name, _, value = part.partition("=")
        if " in (" in part:
            name, _, value = part.partition(" in (")
            if labels.get(name) not in value.rstrip(")").split("|") + value.rstrip(")").split(","):
                return False
        elif "=" in part and labels.get(name) != value:
            return False
    return True


def slow(app):                         # one look at a version that is still starting
    left = int((TOP / "slow").read_text()) if (TOP / "slow").exists() else 0
    if app and left:
        (TOP / "slow").write_text(str(left - 1))
        app["status"]["availableReplicas"] = 0


def helm_test(name, end):              # `helm test`: a new pod asks; `away`: helm fails before there is one
    world = World()
    if end != "away":
        pod = world.put({"kind": "Pod", "metadata": {"name": "check", "namespace": name}, "status": {"phase": "Failed" if end == "1" else "Succeeded"}})
        pod["metadata"]["uid"] = str(time.time_ns())
        world.save()
    sys.exit(0 if end == "0" else "pod check failed")


def main(words):
    if (TOP / "no-cluster").exists():
        sys.exit("the server is away")
    if words[0] == "check":
        return helm_test(*words[1:])
    world, space, rest, options = World(), "default", [], {}
    words = list(words)
    while words:
        word = words.pop(0)
        if word == "-n":
            space = words.pop(0)
        elif word in ("-o", "-p", "-f", "-k", "-l"):
            options[word] = words.pop(0)
        elif word.startswith("-"):
            options[word.split("=")[0]] = word.partition("=")[2]
        else:
            rest.append(word)
    verb, rest = rest[0], rest[1:]
    if verb not in ("get", "version", "logs", "exec", "wait", "top"):
        with open(str(TOP / "asked"), "a") as file:
            file.write(" ".join([verb] + rest + ([options["-p"][:60]] if "-p" in options else [])) + "\n")
    if verb == "get" and rest and rest[0] == "ingressroute" and (TOP / "no-traefik").exists():
        sys.exit('error: the server doesn\'t have a resource type "ingressroute"')          # also with --ignore-not-found
    if verb == "get" and rest == ["/apis"]:
        groups = [{"name": "apps", "versions": []}] + ([] if (TOP / "no-flux").exists() else [{"name": "helm.toolkit.fluxcd.io", "versions": []}])
        return print(json.dumps({"kind": "APIVersions", "apiVersion": "v1", "groups": groups}))
    if verb == "get" and "-f" in options:
        sys.stdin.read()
        found = [item for item in world.all.values() if item["metadata"].get("managedFields")]
        return print(json.dumps({"items": found}))
    if verb == "get" and not options.get("-o", "").startswith("json") or "=" in options.get("-o", ""):
        found = world.find(kind(rest[0]), space, rest[1]) if len(rest) == 2 else None
        return print("true" if "labels.products" in options.get("-o", "") else "found") if found else None
    if verb == "get":
        if kind(rest[0].split("/")[0]) == "CRD":
            return None if (TOP / "no-flux").exists() else print(json.dumps({"kind": "CRD", "metadata": {"name": rest[1]}}))
        if "/" in rest[0]:
            found = [world.find(kind(one.split("/")[0]), space, one.split("/")[1]) for one in rest]
            found = [one for one in found if one]
        elif len(rest) > 1:
            found = [one for one in [world.find(kind(rest[0]), space, rest[1])] if one]
        else:
            kinds = [kind(one) for one in rest[0].split(",")]
            found = [item for item in world.all.values() if item["kind"] in kinds and item["metadata"].get("namespace") == space]
        if rest[:2] == ["deployment", "app"] and (TOP / "outcome").exists() and (TOP / "outcome").read_text() == "back":
            slow(found and found[0])
        if "-l" in options:
            found = [item for item in found if chosen(item, options["-l"])]
        return print(json.dumps({"items": found}))
    name = None
    if verb == "apply":
        said = json.loads(sys.stdin.read())
        if "items" in said and (TOP / "no-point").exists():
            sys.exit("the server is away")
        for item in said.get("items", [said]):
            world.put(item)
            name = item["metadata"]["name"] if item["kind"] == "Kustomization" else name
    elif verb == "patch":
        kind_, _, name = rest[0].partition("/")
        name = name or rest[1]
        item, change = world.find(kind(kind_), space, name), json.loads(options["-p"])
        if isinstance(change, list):
            item["metadata"]["managedFields"] = change[1]["value"]
        else:
            item["spec"].update(change["spec"])
            item["metadata"]["generation"] += 1
            if item["kind"] == "HelmRelease" and not item["spec"]["suspend"]:
                world.upgrade(name, item, (TOP / "outcome").read_text().strip() if (TOP / "outcome").exists() else "runs", {})
    elif verb == "annotate":
        item, name = world.find(kind(rest[0]), space, rest[1]), rest[1]
        item["metadata"].setdefault("annotations", {}).update(one.split("=") for one in rest[2:])
    elif verb == "delete":
        world.all = {key: item for key, item in world.all.items() if key not in ("%s/%s/%s" % (kind(rest[0]), space, rest[1]), "%s//%s" % (kind(rest[0]), rest[1]))}
    if name:
        world.reconcile(name)
    world.save()


if __name__ == "__main__":
    main(sys.argv[1:])
