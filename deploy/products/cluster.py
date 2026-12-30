"""The cluster as `ship` sees it: the objects of Flux for one product, who owns it, and what became of a new version (steps 8 and 9).

Everything is asked with kubectl, by the person or the timer; Flux itself is never asked to report."""
import base64
import datetime
import hashlib
import json
import os
import re
import subprocess
import time

import scan
from release import ACCOUNT, RELEASES, follower, helm, holds, namespace
from ship_base import CHECK, OTHER, Stop, now, run

os.environ.setdefault("KUBECONFIG", "/etc/rancher/k3s/k3s.yaml")
SOURCE, APPLIES, RELEASE = ("ocirepositories.source.toolkit.fluxcd.io", "kustomizations.kustomize.toolkit.fluxcd.io",
                            "helmreleases.helm.toolkit.fluxcd.io")
MANAGER = "--field-manager=products"   # not `kubectl`: what that one wrote, the kustomize-controller takes back
MOVING, RUNS, BACK, BROKEN, REFUSED, ELSE = "deploying", "runs", "back", "down", "refused", "other"
NOT_STARTED = "no copy could be made before it, so it was not started"
LATE = "it became ready too late"        # with RUNS: a first version, so nobody asked its check
NO_WAY_BACK = "it runs, but it became ready too late: Flux calls it failed, and had no version to go back to"
HELM, FLUX = "helm", "helm-controller"             # who holds the fields of a product's objects


def kubectl(*words, given=None, why="the cluster does not answer", step="cluster", timeout=90):
    try:
        done = subprocess.run(["kubectl"] + [str(word) for word in words], input=given if given is not None else b"",
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Stop(OTHER, step, why, type(error).__name__, lasting=False)
    if done.returncode:
        raise Stop(OTHER, step, why, scan.last_words(done.stderr), lasting=False)
    return done.stdout


def get(*words, namespace=RELEASES, fields=False):
    """Objects, as a list; one that is not there is left out."""
    said = kubectl("-n", namespace, "get", *words, "--ignore-not-found", "-o", "json", *["--show-managed-fields"] * fields)
    try:
        found = json.loads(said.decode("utf-8")) if said.strip() else {}
    except ValueError:
        raise Stop(OTHER, "cluster", "the cluster gives no clear answer", lasting=False)
    return found["items"] if "items" in found else [found] if found else []


def one(*words, namespace=RELEASES, fields=False):
    return (get(*words, namespace=namespace, fields=fields) or [None])[0]


def flux_there():
    try:
        found = json.loads(kubectl("get", "--raw", "/apis").decode("utf-8"))
    except ValueError:
        raise Stop(OTHER, "cluster", "the cluster gives no clear answer", lasting=False)
    if not isinstance(found, dict) or not isinstance(found.get("groups"), list) or not all(
            isinstance(group, dict) and isinstance(group.get("name"), str) for group in found["groups"]):
        raise Stop(OTHER, "cluster", "the cluster gives no clear answer", lasting=False)
    return any(group["name"] == "helm.toolkit.fluxcd.io" for group in found["groups"])


def parts(name):
    """The three objects that say how far a new version is: source, Kustomization, HelmRelease; None for each that is not there."""
    kinds = {"OCIRepository": 0, "Kustomization": 1, "HelmRelease": 2}
    found = [None, None, None]
    for item in get("%s/%s" % (SOURCE, name), "%s/%s" % (APPLIES, name), "%s/%s" % (RELEASE, name)):
        found[kinds[item["kind"]]] = item
    return found


def owner(name):
    """`flux`, `off` (its objects are there, both suspended) or `up`."""
    if not flux_there():
        return "up"
    there = [item for item in parts(name)[1:] if item]
    if not there:
        return "up"
    return "off" if all(stopped(item) for item in there) else "flux"


def suspend(name, yes=True):
    """The Kustomization first: a running one would write the HelmRelease anew."""
    patch = json.dumps({"spec": {"suspend": yes}})
    for kind, item in zip((APPLIES, RELEASE), parts(name)[1:]):
        if item:
            kubectl("-n", RELEASES, "patch", kind, name, "--type=merge", MANAGER, "-p", patch, why="Flux could not be stopped for it" if yes else
                    "Flux could not be started for it")


def quiet(name, limit=2400):
    """Waits until Flux has ended what it was doing when it was suspended."""
    calm, end = 0, time.monotonic() + limit
    while calm < 2:
        release = parts(name)[2]
        busy = condition(release, "Reconciling").get("status") == "True" or get(
            "secret", "-l", "owner=helm,name=%s,status in (pending-install,pending-upgrade,pending-rollback)" % name)
        calm = 0 if busy else calm + 1
        if busy and time.monotonic() > end:
            raise Stop(OTHER, "cluster", "Flux is still busy with it", "look: kubectl -n %s get helmrelease %s" % (RELEASES, name), lasting=False)
        if calm < 2:
            time.sleep(TICK)


TICK = float(os.environ.get("PRODUCTS_TICK") or 3)         # s between two looks


# --- a change of the owner

def manifest(name, program):
    return run([program, "get", "manifest", name, "--namespace", RELEASES], "owner", OTHER, "helm does not know the release", lasting=False)


def hand_over(name, program, old, new):
    """Who wrote the fields of the product's objects. Without this a setting that a later version leaves out would stay in the
    running product for ever: the API keeps a field as long as one of its writers has not taken it back."""
    made = manifest(name, program)
    said = kubectl("get", "-f", "-", "--ignore-not-found", "--show-managed-fields", "-o", "json", given=made)
    found = json.loads(said.decode("utf-8")) if said.strip() else {}
    for item in found.get("items", [found] if found else []):
        for _ in range(5):
            words = ["-n", item["metadata"]["namespace"]] if item["metadata"].get("namespace") else []
            group = item["apiVersion"].split("/")[0] if "/" in item["apiVersion"] else ""
            words += ["%s%s/%s" % (item["kind"].lower(), "." + group if group else "", item["metadata"]["name"])]
            fields = item["metadata"].get("managedFields") or []
            if not any(one.get("manager") == old and one.get("operation") == "Apply" for one in fields):
                break
            fields = [dict(one, manager=new) if one.get("manager") == old and one.get("operation") == "Apply" else one for one in fields
                      if not (one.get("manager") == new and one.get("operation") == "Apply")]
            patch = [{"op": "test", "path": "/metadata/resourceVersion", "value": item["metadata"]["resourceVersion"]},
                     {"op": "replace", "path": "/metadata/managedFields", "value": fields}]
            try:
                kubectl("patch", *words, "--type=json", MANAGER, "-p", json.dumps(patch), step="owner", why="the owner of its objects could not be changed")
                break
            except Stop:               # somebody wrote it in between: read it again
                item = one(words[-1], namespace=item["metadata"].get("namespace") or RELEASES, fields=True)
                if not item:
                    break
        else:
            raise Stop(OTHER, "owner", "the owner of its objects could not be changed", item["kind"], lasting=False)


def allow(name, new):
    """`deployer` may work in the product's namespace. A new product gets the namespace here, as the chart will want it."""
    binding = {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding", "metadata": {"name": "products-deployer", "namespace": name},
               "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "products-deployer"},
               "subjects": [{"kind": "ServiceAccount", "name": ACCOUNT, "namespace": RELEASES}]}
    if new:
        kubectl("apply", "--server-side", MANAGER, "-f", "-", given=json.dumps(namespace(name)).encode("utf-8"), step="follow", why="no namespace for it")
    kubectl("apply", "--server-side", "--force-conflicts", MANAGER, "-f", "-", step="follow", why="`deployer` gets no rights there",
            given=json.dumps(binding).encode("utf-8"))


def let_go(name):
    """Flux forgets the product, and the product runs on. Only objects that are stopped: a HelmRelease that is not would uninstall it."""
    if owner(name) == "flux":
        raise Stop(OTHER, "owner", "Flux is not stopped for it", lasting=False)
    for kind, item in ((APPLIES, name), (RELEASE, name), (SOURCE, name), (SOURCE, name + "-chart")):
        kubectl("-n", RELEASES, "delete", kind, item, "--ignore-not-found", "--timeout=60s", why="Flux does not let go of it")
    kubectl("-n", name, "delete", "rolebinding", "products-deployer", "--ignore-not-found", why="Flux does not let go of it")


def data(name):
    """What a takeover must never change: the volumes, their names, and the password of the database (its checksum)."""
    secret = one("secret", "db", namespace=name)
    volumes = sorted([one["metadata"]["name"], one["metadata"].get("uid"), one["spec"].get("volumeName")] for one in get("pvc", namespace=name))
    return [volumes, hashlib.sha256(base64.b64decode(((secret or {}).get("data") or {}).get("password", ""))).hexdigest()]


def same_data(before, then):
    """Is all that data() saw `before` still there, unchanged? What was only added is no loss: a new volume, or a first password."""
    return all(volume in then[0] for volume in before[0]) and before[1] in (then[1], hashlib.sha256(b"").hexdigest())


# --- step 6, for a product that deploys

DATA = {"files": ("files", "PersistentVolumeClaim", "files"), "database": ("data-db-0", "StatefulSet", "db")}


def keeping(shown):
    """Which of the two places for data this version has. shown: what helm rendered. It is noted with each version."""
    return [what for what, (_, kind, item) in sorted(DATA.items()) if holds(shown, kind, item)]


def left_out(name, entry):
    """The places whose data is in the cluster, but which this version would run without."""
    return [what for what, (claim, _, _) in sorted(DATA.items()) if what not in (entry.get("keeps") or []) and one("pvc", claim, namespace=name)]


def switched_off(name, program, entry):
    """Of these, what the version that runs now has: a volume alone also stays behind after a version that went back."""
    left = left_out(name, entry)
    return [what for what in keeping(manifest(name, program)) if what in left] if left else []


def keeps(name, entry):
    """As `up` does: a merge must not switch off the folder or the database while the data is there."""
    for what in left_out(name, entry):
        raise Stop(CHECK, "check", "deploy/values.yaml switches its %s off, but the data is still there" % what,
                   "Nothing was changed. Merge a repair. If the data shall go: products.sh auto %s off, then `up` with that file names the steps"
                   % name)


# --- step 8

def point(name, digest):
    """From here on Flux works. The digest is the only thing that changes from one version to the next."""
    given = json.dumps({"apiVersion": "v1", "kind": "List", "items": follower(name, digest)}).encode("utf-8")
    kubectl("apply", "--server-side", "--force-conflicts", MANAGER, "-f", "-", given=given, step="deploy", why="Flux could not be told the new version")
    if not stopped(parts(name)[2]):
        return
    # It was stopped by `auto NAME off`. It must not wake up with the old version, so that one is written over first.
    for _ in range(100):
        _, applies, release = parts(name)
        if applies and newest(applies) and digest in str((applies.get("status") or {}).get("lastAppliedRevision")):
            break
        time.sleep(TICK)
    else:
        raise Stop(OTHER, "deploy", "Flux did not take the release", lasting=False)
    kubectl("-n", RELEASES, "patch", RELEASE, name, "--type=merge", MANAGER, "-p", '{"spec":{"suspend":false}}', step="deploy",
            why="Flux could not be started for it")


def stopped(item):
    return bool(item and item["spec"].get("suspend"))


def once_more(name, entry):
    """The same release after a failure: nothing in it changed, so the helm-controller must be asked. Gives the mark to wait for."""
    for _ in range(40):
        state, why = judge(name, entry)
        release = parts(name)[2]
        if state in (BACK, BROKEN) or why == NO_WAY_BACK:
            mark = str(int(time.time()))
            kubectl("-n", RELEASES, "annotate", RELEASE, name, "--overwrite", MANAGER, "reconcile.fluxcd.io/requestedAt=" + mark,
                    "reconcile.fluxcd.io/resetAt=" + mark, step="deploy", why="Flux could not be asked once more")
            return mark
        if state != MOVING or release and newest(release) and condition(release, "Ready").get("status") == "Unknown":
            return None
        time.sleep(TICK)
    return None


# --- step 9

def condition(item, kind):
    said = ((item or {}).get("status") or {}).get("conditions") or []
    return ([one for one in said if one.get("type") == kind] or [{}])[0]


def newest(item):                      # has the controller seen what is written there now?
    return (item.get("status") or {}).get("observedGeneration") == item["metadata"].get("generation")


def plain_why(text):                   # a message of a controller, for the terminal only
    return re.sub(r"\s+", " ", str(text or ""))[:400]


def judge(name, entry):
    """What became of this release: (state, why). `why` is one of our own sentences. Only the new state counts, never an older one."""
    source, applies, release = parts(name)
    if not source or not applies or source["spec"].get("ref", {}).get("digest") != entry["release"]:
        return ELSE, "Flux was told another version meanwhile"
    if stopped(applies) or stopped(release):
        return ELSE, "Flux is stopped for it"
    if entry["release"] not in str(((source.get("status") or {}).get("artifact") or {}).get("revision")):
        return MOVING, "the source-controller has not fetched the release yet"
    status = applies.get("status") or {}
    if not newest(applies) or entry["release"] not in str(status.get("lastAppliedRevision")):
        if condition(applies, "Ready").get("status") == "False" and entry["release"] in str(status.get("lastAttemptedRevision")):
            return REFUSED, "Flux cannot apply the release"
        return MOVING, "the kustomize-controller has not applied the release yet"
    if not release or (release["spec"].get("values") or {}).get("image") != entry["image"]:
        return MOVING, "the kustomize-controller has not applied the release yet"
    if entry.get("mark") and (release.get("status") or {}).get("lastHandledResetAt") != entry["mark"]:
        return MOVING, "the helm-controller has not begun yet"
    if not newest(release) or condition(release, "Reconciling").get("status") == "True":
        return MOVING, "the helm-controller is at work"
    if entry.get("chart") and (release.get("status") or {}).get("lastAttemptedRevisionDigest") != entry["chart"]:
        return MOVING, "the helm-controller has not taken the chart yet"         # a new chart alone changes nothing in the HelmRelease
    ready = condition(release, "Ready")
    if ready.get("status") == "True":
        return (RUNS, "") if image(name) == entry["image"] else (ELSE, "another version runs than Flux says")
    if ready.get("status") != "False" or condition(release, "Stalled").get("status") != "True":
        return MOVING, "the helm-controller waits"
    return ended_badly(name, entry, release)


def ended_badly(name, entry, release):
    failed = condition(release, "Released").get("message", "")
    if "pre-upgrade" in failed:
        why = NOT_STARTED
    elif condition(release, "TestSuccess").get("status") == "False":
        why = "it was ready, but its check failed"
    else:
        why = "it did not become ready in time"
    back = condition(release, "Remediated").get("status") == "True"
    if back and not available(name) and not late(name, condition(release, "Remediated")):
        return MOVING, "the version before is starting again"          # `rollback.disableWait`, see release.py
    if why == NOT_STARTED:             # nothing was changed, also when Flux has no version to go back to, as after a takeover
        return (BACK if available(name) else BROKEN), why
    if not back and image(name) == entry["image"] and available(name) and condition(release, "TestSuccess").get("status") != "False":
        if condition(release, "Released").get("reason") == "InstallFailed":
            return RUNS, LATE          # a first version that was only late, for example until its secret was there
        return ELSE, NO_WAY_BACK
    return (BACK if back and available(name) else BROKEN), why


def late(name, said):
    """Has the version before had its time to start, since the helm-controller put it back?"""
    try:
        then = datetime.datetime.strptime(said["lastTransitionTime"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except (KeyError, ValueError):
        return True
    limit = ((deployment(name) or {}).get("spec") or {}).get("progressDeadlineSeconds") or 180
    return (now() - then).total_seconds() > limit + 10 * TICK


def answers(name):
    """After a way back: does the old version pass its own `check`? None: it has none. Asked with helm, as `up` does, not by Flux."""
    program, there = helm(), ["--namespace", RELEASES]
    why = "nobody could ask the version before its check"
    if not re.search(rb"helm\.sh/hook[\"']?: *[\"']?test\b", run([program, "get", "hooks", name] + there, "deploy", OTHER, why, lasting=False)):
        return None
    before = one("pod", "check", namespace=name)       # the one that asked the new version may still lie there
    try:
        run([program, "test", name, "--timeout", "4m"] + there, "deploy", OTHER, why, lasting=False)
        return True
    except Stop:
        pod = one("pod", "check", namespace=name)
        fresh = pod and pod["metadata"].get("uid") != (before or {"metadata": {}})["metadata"].get("uid")
        if fresh and (pod.get("status") or {}).get("phase") == "Failed":
            return False
        raise                          # no answer is not a wrong one: the next look asks again


def deployment(name):
    return one("deployment", "app", namespace=name)


def image(name):
    app = deployment(name)
    return app["spec"]["template"]["spec"]["containers"][0]["image"] if app else None


def available(name):
    """Is the wanted version there, ready, and no other pod left? As `came` in products.sh."""
    app = deployment(name) or {}
    status, wanted = app.get("status") or {}, (app.get("spec") or {}).get("replicas")
    return bool(wanted) and newest(app) and all(status.get(one) == wanted for one in ("replicas", "updatedReplicas", "availableReplicas"))
