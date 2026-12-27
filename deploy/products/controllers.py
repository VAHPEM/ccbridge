"""Flux itself: its three controllers and the cluster's own age key. Called by products.sh, by the person who has `kubectl`.

    products.sh flux install     the controllers as flux/ says, and the key when there is none; again after an update of flux/
    products.sh flux key         the public half of the cluster's key, for `.sops.yaml` of each product
    products.sh flux remove      takes the controllers away; refused while a product belongs to Flux"""
import json
import re
import subprocess
import sys
from pathlib import Path

import cluster
import sealed
from cluster import MANAGER, kubectl
from release import RELEASES
from ship_base import OTHER, USE, Stop, followers, plain

HERE = Path(__file__).resolve().parent
KEY, NOTE = "sops-age", "products/public-key"


def install():
    for name in (RELEASES, "machine"):
        if not cluster.one("namespace", name):
            raise Stop(OTHER, "flux", "the place for products is not there: no namespace %s" % name, "sudo ./admin.sh")
    print("the controllers ...", flush=True)
    kubectl("apply", "--server-side", "--force-conflicts", MANAGER, "-k", HERE / "flux", why="the controllers were not taken", timeout=180)
    if not cluster.one("secret", KEY):
        new_key()
    kubectl("-n", "flux-system", "rollout", "status", "deployment", "--timeout=240s", why="the controllers do not start", timeout=300)
    print("Flux runs. The public half of the cluster's key, for the `.sops.yaml` of each product:\n  %s" % public())
    return 0


def new_key():
    """From age-keygen straight into the cluster: the private half touches no file, no argument and no output."""
    made = subprocess.run([sealed.tool("age-keygen")], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    shown = re.search(rb"^# public key: (age1[a-z0-9]{20,4000})$", made.stdout, re.M)
    if made.returncode or not shown:
        raise Stop(OTHER, "flux", "age-keygen made no key")
    kubectl("-n", RELEASES, "create", "secret", "generic", KEY, MANAGER, "--from-file=identity.agekey=/dev/stdin", given=made.stdout,
            why="the cluster did not take its key")
    kubectl("-n", RELEASES, "annotate", "secret", KEY, MANAGER, "%s=%s" % (NOTE, shown.group(1).decode()), why="the cluster did not take its key")


def public():
    said = kubectl("-n", RELEASES, "get", "secret", KEY, "--ignore-not-found", "-o", "jsonpath={.metadata.annotations}")      # never the key itself
    try:
        found = json.loads(said.decode("utf-8")).get(NOTE)
    except ValueError:
        found = None
    if not found:
        raise Stop(OTHER, "flux", "the cluster has no key of its own", "products.sh flux install")
    return found


def key():
    print(public())
    print("  In `.sops.yaml` of the product add it to `age:`, after a comma. Then, in the working tree:\n  %s updatekeys %s\n  Commit and merge both."
          % (sealed.tool("sops"), sealed.FILE), file=sys.stderr)
    return 0


def remove():
    left = set(followers())
    if cluster.flux_there():
        left |= {item["metadata"]["name"] for item in cluster.get(cluster.APPLIES + "," + cluster.RELEASE)}
    if left:
        raise Stop(OTHER, "flux", "it still has products: %s" % ", ".join(sorted(left)),
                   "for each: products.sh auto NAME off, then products.sh unfollow NAME. The product runs on, and `up` owns it")
    kubectl("delete", "--ignore-not-found", "--timeout=180s", "-k", HERE / "flux", why="Flux did not go completely; run it again", timeout=240)
    print("Flux is gone. The cluster's key stays (secret %s in %s): without it a new Flux needs `sops updatekeys` in each product" % (KEY, RELEASES))
    return 0


def main(words):
    known = {"install": install, "key": key, "remove": remove}
    try:
        if len(words) != 1 or words[0] not in known:
            raise Stop(USE, "read", "use: products.sh flux install | key | remove")
        return known[words[0]]()
    except (Stop, sealed.Stop) as stop:
        sys.stdout.flush()
        detail = getattr(stop, "detail", "")
        print("products: %s%s" % (plain(getattr(stop, "why", stop)), "\n  " + plain(detail) if detail else ""), file=sys.stderr)
        return stop.code
    except (OSError, subprocess.SubprocessError) as error:
        print("products: %s" % error, file=sys.stderr)
        return OTHER
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
