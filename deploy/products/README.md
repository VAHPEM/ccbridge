# A place for products

k3s on one machine, one namespace per product. ccbridge itself, its workers, the lab machines and the graphics cards
stay outside.

## Once, with administrator rights

    ./admin.sh --check        # no rights, changes nothing, says what would be done
    sudo ./admin.sh           # run it from your own account; a second run does only what is missing
    sudo ./admin.sh --undo    # takes k3s away; products, databases and dumps stay on the disk

**Run what was reviewed.** `admin.sh` refuses when a file in `machine/` is not the reviewed one, but it cannot vouch for
itself, and other programs of your account can write to this folder. So take the reviewed commit, and the sum of `admin.sh`
that was noted in the review, and in this order copy, compare, run the copy:

    sudo install -d -m 700 /root/products
    git -C REPOSITORY archive COMMIT deploy/products | sudo tar -x -C /root/products
    sudo sha256sum /root/products/deploy/products/admin.sh      # the same as in the review?
    sudo /root/products/deploy/products/admin.sh

After a wanted change in `machine/`: `sha256sum *` there gives the new `SUMS` for `admin.sh`; a test compares them.

`--undo` stops before it changes anything when it cannot read all firewall rules (its message shows the error), when another
Kubernetes is here, or when nothing of this script is.

It installs one checked program (k3s), the files in `machine/` and three small forwarders. Whoever may use `kubectl`
can become administrator of the machine, as with the group `docker`: that is you and nobody else.

## A product

    docker build -t localhost:5000/hello:1 hello
    ./products.sh push hello:1                    # scans it first; the only way into the registry
    ./products.sh up hello hello/values.yaml      # http://hello.localhost:8480
    ./products.sh status                          # all; with a name: one in detail
    ./products.sh logs hello
    ./products.sh secret hello keys < keys.env    # KEY=VALUE lines; named under `secrets:` in the values file
    ./products.sh dump hello
    ./products.sh remove hello                    # a last dump and copy, then everything but these is deleted

`chart/product/values.yaml` lists everything a values file may say. A product gets `PORT`, `DATABASE_URL`,
`OTEL_EXPORTER_OTLP_ENDPOINT` and, with `models: true`, `MODELS_URL`. Give a new build a new tag, or the old one stays.
A secret can only be made when the product exists: `up` says that it is missing, make it, and the pod starts.

**An image is scanned before it goes into the registry.** `push` looks for known holes with Grype. A serious one (high or
critical) for which a fixed version exists stops it, and the message names the package, the version you have, the one you
need, and the next step. Everything else is counted in one line. Never push a product with docker itself: nothing would look at
the image. What goes up is what was scanned, also when the tag moves meanwhile; the registry keeps a second tag
`scanned-...` for it.

- **Even a base image of today has holes with a fix**, so a Dockerfile starts with `RUN apk upgrade --no-cache` (Debian:
  `RUN apt-get update && apt-get -y upgrade`), and `docker build --pull --no-cache` runs it anew.
- **Once a week, and when a big hole is in the news**: `./products.sh holes`. Holes become known after the push; this looks at
  the images that run now, and names those that need a new build. It does not scan images from elsewhere (the database's) and
  says so. `./products.sh holes hello:1` shows every serious hole of one local image and pushes nothing.
- **An exception**, when a hole cannot be repaired now: a line in the product's own `holes.txt`, with the last day it holds.
  After that day the push stops again. `push` finds the file in the folder beside this script that has the product's name;
  one from elsewhere, or for a name with a `/` in it, is named: `./products.sh push guard:3 ../guard/holes.txt`. An
  advisory about several holes needs a line for itself or for each of them. There is no switch that turns the scan off.

      # HOLE         LAST DAY   REASON
      CVE-2026-12345 2027-01-31 we never open files of strangers

- **Not scanned is never clean.** Without a scan that can be trusted nothing is pushed, and the exit code says why:

| Code | What happened | What to do |
|---|---|---|
| 10 | serious holes with a fix | what the message says |
| 11 | a line in the exceptions is wrong, or the file is missing | repair the line it names |
| 20, 21 | Grype cannot be fetched; its checksum is wrong | look at the network; never go around a wrong checksum |
| 22, 23 | no list of known holes; the list is older than 5 days | look at the network, the disk and the clock |
| 24, 25 | Grype failed; its report cannot be read | run it again; the message has Grype's own words |
| 26 | Grype recognised nothing in the image, or has no list for its system or release | build on a usual base image; keep its `/etc/os-release` |
| 30, 31 | docker has no such image; the tag moved during the scan | build it; run it again |
| 32 | the registry did not take it, or took something else | `./products.sh status`; build for one platform |

Grype and its list lie in `~/.local/share/products` (4 GB, up to 9 while it is renewed). Only the list is downloaded; nothing about
your images goes out, and Grype does not look for new versions of itself.

**Dumps**: every night at 02:10 UTC into `/backup/postgres/products/NAME`, 14 are kept; the one made at take-away is
never cleaned up. When that last dump fails, nothing is deleted, and the message says how to go on without one. To bring
a dump back into a running product:

    kubectl -n hello exec -i db-0 -- pg_restore -U product -d product --clean --if-exists --no-owner < FILE.dump

The backup leaves out all of `/var/lib/rancher/k3s`. After a lost disk: `admin.sh`, `products.sh push` for the images,
`up`, restore the dumps and files, and enter the secrets again (they are in no backup).

**Files**: a product that keeps its state in files gets a lasting folder with `files.path` (work-ai-guard: `/data`). Only
one pod runs then, so an update stops the product for some seconds. `files.dump` is a command of the product's own image
that writes one copy to standard output. It runs every night, and at take-away, into the same folder and with the same rules
as the dumps; the copies end in `.files`. When it fails or writes nothing, there is no new copy. **Without `files.dump` the
files are in no backup**; `up` and `status` say so. Never copy a live database file with `cp` or `tar`: SQLite has a
backup function for that. A command for one SQLite file and small secret files beside it, to be put into the image as
`/app/save_files.py`:

```python
import os, sqlite3, sys, tarfile, tempfile
folder, database, *others = sys.argv[1:]
with tempfile.TemporaryDirectory() as scratch:
    copy = os.path.join(scratch, database)
    source = sqlite3.connect("file:%s?mode=rw" % os.path.join(folder, database), uri=True, timeout=60)
    target = sqlite3.connect(copy)
    source.backup(target)
    target.close()
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as out:
        out.add(copy, database)
        for name in others:
            out.add(os.path.join(folder, name), name)
```

```yaml
files:
  path: /data
  dump: [python3, /app/save_files.py, /data, guard.db, session.key]
```

**How the command reaches the data**: a nightly pod of the product's image, with the product's user, mounts the same
folder beside the running product. `ReadWriteOnce` allows that, because it ties a folder to a machine and not to a pod, and
SQLite's locks hold between two containers of one machine. The command writes to a scratch folder of that pod; a second
container, with the user who owns the dumps, stores the result when the command ended well. So the product never sees the
dumps. The other way, `kubectl exec` from a nightly job, needs a pod that may run commands in other pods through the
Kubernetes API: no product gets such a right. On a second machine this would not hold (see below).

To bring a copy back, stop the product, put the files in place and start it. `user` in `files-pod.yaml` must be the one of
the product (10001 when its values file names none); what an old database left beside it must go, or SQLite mixes the two:

    tar -tf FILE.files                                             # readable, and what you expect?
    kubectl -n guard scale deployment/app --replicas=0
    kubectl -n guard wait --for=delete pod -l role=app --timeout=120s
    kubectl -n guard apply -f files-pod.yaml && kubectl -n guard wait --for=condition=Ready pod/files
    kubectl -n guard exec -i files -- sh -c 'cd /files && rm -f guard.db-* && tar -x' < FILE.files
    kubectl -n guard delete pod files
    kubectl -n guard scale deployment/app --replicas=1

After a lost disk `up` comes first; it makes the empty folder.

**Switching the database off** in the values file is refused while its data is there; the message says how to delete the
data first. `remove` refuses in the same way when it finds data that it cannot dump. Both hold for `files` too.

**Disk**: a product that writes more than `resources.disk` (2 GB; its files outside the database and `files.path`, and
its log) is stopped and started anew. The size of a database volume or of `files` is only asked for, not enforced: k3s keeps
it in a plain folder. `status NAME` shows the real size. The dumps have no limit either. If that is not enough, give
`/var/lib/rancher` a file system of its own.

**Through Tailscale**: the machine has one name there, so a port tells the products apart. Put
`address: {tailnet: "machine.example.ts.net:8451"}` into the values file; `status NAME` shows the one command to run.

**Out of a product** goes only: names (DNS), its database, the trace receiver (`traces:`), the model server when asked
(`models: true`), and what stands under `egress:`. `to: internet` never includes a private address. Rules know addresses,
not host names.

## Closed by default

1. **Settings.** All of k3s listens on 127.0.0.1 or on 10.41.0.1, an address on an interface of its own (`products0`).
   No service load balancer; node ports only on 10.41.0.1; no tunnel port. Product namespaces refuse host ports, host
   network and root. The ingress is reached at 127.0.0.1:8480 on the machine, and from there through Tailscale.
2. **One table of its own in the firewall**, `products_guard`, because settings are not enough: Linux answers for each of
   its addresses on every interface, and k3s accepts forwarding to its pods. Without the table a lab guest that sets a
   route reaches the Kubernetes API, the kubelet, the model server and the pods (measured). It drops such packets before any
   address translation, so the order of the rules of k3s, Docker and libvirt does not matter. k3s does not start without it.

A new pod gets its network rules some 20 to 40 ms after its start; the chart runs a waiting step first, so nothing of
the product runs in that gap.

## Extra parts, beyond what k3s brings (Traefik, storage class, DNS, metrics)

| Part | Why |
|---|---|
| registry (one pod, 32 MB) | an image built here runs here without administrator rights |
| three forwarders (systemd, idle without use) | loopback is closed to pods, and cluster addresses to the user's tools |
| Grype (one program in your own folder) | looks for known holes in an image before the registry gets it |
| helm (one program in your own folder) | renders the chart, notes what is installed, makes the last dump before a delete |

There is no database operator: one small PostgreSQL per product and a nightly job do the same here.

**Models**: `http://models.machine.svc.cluster.local:8000` leads to 127.0.0.1:8000 of the machine. Another server: a line
under `FORWARDS` in `admin.sh`, a port in `machine/cluster.yaml`, a port in the chart's network rule.

**A second machine** cannot join as it is: the address 10.41.0.1 exists only here. It would need the Tailscale addresses
as node addresses, `flannel-backend: wireguard-native` and a matching guard. That is a change of settings, not of the chart.

## After the first run on the real machine

The trials ran in a virtual machine with the same Docker version and settings, libvirt with the same `iptables` backend and
a lab network, and stand-ins for a lab guest and a neighbour. They could not show Tailscale, real lab guests, the
graphics cards' containers or the real network card. So check once:

1. `./products.sh status` answers; `docker ps` shows every stack as before; `curl http://127.0.0.1:8000/v1/models`.
2. `ss -Hltn | grep -vE '127\.|\[::1\]|10\.41\.0\.1'` shows nothing that was not there before.
3. From another computer in the local network, and from a lab guest: `nmap -Pn -p- MACHINE` shows the ports of before.
4. From the same two, as administrator: `ip route add 10.40.0.0/14 via MACHINE`, then `curl -k -m 5 https://10.41.0.1:6443`
   and `curl -m 5 http://10.43.0.80` must time out. Afterwards `sudo nft list table inet products_guard` has counted them.
5. A lab guest still reaches nothing outside its network.
6. `tailscale status` is as before, the pages served through it still open, and a product opens at its Tailscale address.
7. Reboot once; repeat 1 and 6.
8. With the first product that keeps files (its folder, copy and way back were tried without a cluster only): `dump NAME`
   while it is in use, `tar -tf` on the result, and the way back once, before there is anything to lose. When it had run
   without `files` before, see that `up` goes through: it changes how the product is replaced.

## Renovate: newer versions are proposed

`renovate/` looks once a week which pinned versions of the place are old, and tells. It changes nothing: you decide about
each one.

    renovate/renovate.py check        # the list now: part, version, the one offered, its age, checksum, release notes
    renovate/renovate.py --install    # a user timer, Mondays 07:30; run it in the repository itself, once
    renovate/renovate.py --remove     # takes the timer and the notes about earlier offers away

**What runs, with which rights.** [Renovate](https://docs.renovatebot.com/), pinned by version and digest, in a container
that ends after a minute or so. It is not root, has no key, no Docker socket and no kubeconfig, and sees a read-only copy of
the tracked files of `deploy/products`. The timer runs the files of the repository as they are on that day, so a new part
needs no second `--install`. What is new goes to Alertmanager (`PRODUCTS_ALERTS`, else `http://127.0.0.1:9093`) as one
message; the same offer is not sent again, nor the next build of a line already offered. One message names 20 at most, the
rest comes in the next one. When the check or a part of it fails, that is told once too, and again when something else fails.

**Why a report and no pull requests.** Renovate can also open pull requests, but needs a GitHub key that may write branches
and pull requests, and here changes come in by the merge queue: a pull request would only be a message. Run on local files
([`--platform=local`](https://docs.renovatebot.com/modules/platform/local/)) it makes no branch, needs no key, and still
[writes a report](https://docs.renovatebot.com/self-hosted-configuration/#reporttype) with versions, dates and digests.
Renovate calls this mode experimental; its image is pinned, so it can only change when Renovate itself is updated. Its own
GitHub sources want a key, so `config.json` reads GitHub's public lists of releases (at most seven requests a run). Read on
27 December 2026.

**GitHub's limit.** Without a key GitHub answers 60 requests an hour for the whole machine, and other programs use them too. The
check asks first how many are left. When there are too few, the timer waits until GitHub counts anew, at most an hour; by hand
it says when that is and ends with 1. If a lookup fails because of the limit all the same, the message says so.

**The rules**

- Nothing under 14 days is offered; it stands under "Not yet". The date is the one of Docker Hub, GitHub or PyPI
  (for the chart: of its own list; [minimumReleaseAge](https://docs.renovatebot.com/key-concepts/minimum-release-age/)). Without a
  date it waits.
- Docker builds its own images (`postgres`, `python`, `registry`) again and again, and each time the date is new. Such a version is
  also offered when this check has known it for 14 days; the note then says when the image was built.
- **No shorter time for a security fix**: Renovate knows holes of Python and other packages, not of images, k3s, helm or charts.
  When a hole is in the news, do not wait for the list. `./products.sh holes` looks at the images of products.
- A major version of PostgreSQL stands last, with a note: it needs a dump and a restore, never only a new tag.
- k3s goes one minor version at a time, and not past the Kubernetes the pinned helm is made for
  ([table](https://helm.sh/docs/topics/version_skew/), copied into `renovate.py`). **The charts say nothing that a program could
  check**: before a new minor version of k3s, read the notes of the Langfuse chart, and what Kubernetes takes away.
- ClickHouse stays on the lines that are kept for a year (March and August).
- What only measures (`watch/try/`) and Renovate itself are in the list, but send no message of their own.

**Taking an offer**: a normal task, one part at a time. Read the notes, put version **and** sum into the file named under
`in`, run the tests, merge, then bring it to the running place:

| Part | The sum again, by yourself | Tests (`python3 -m unittest`) | To the running place |
|---|---|---|---|
| k3s, `admin.sh` | `curl -fsSL ADDRESS \| sha256sum`, ADDRESS as in `put_k3s` | `tests.test_products_place_files` | `./admin.sh --check`, then as under "Once" |
| helm, `products.sh` | `curl -fsSL https://get.helm.sh/helm-VERSION-linux-amd64.tar.gz \| sha256sum` | `tests.test_products_place_files` | fetched at the next `products.sh up` |
| Grype, `scan.py` | `curl -fsSL ADDRESS \| sha256sum`, ADDRESS as `URL` there | `tests.test_products_place_scan` | fetched at the next `push` |
| sops, age | the same way, with the address in the script that fetches them | the tests of that script | fetched at the next use |
| chart of Langfuse, `watch/versions.env` | `helm pull langfuse --repo URL --version VERSION`, then `sha256sum` | `tests.test_products_watch_files`, `..._scripts` | `watch/backup.sh`, then `watch/install.sh` |
| images in `watch/` | `docker buildx imagetools inspect IMAGE:TAG` shows the digest | the same | the same |
| Headlamp, `headlamp/headlamp.yaml` | the same; version and digest in the comment at the top, the digest in both `image:` lines | `tests.test_products_headlamp` | `headlamp/headlamp.sh up` |
| PostgreSQL of the products, `chart/product/values.yaml` and `files-pod.yaml` | the same | `tests.test_products_place_chart` | `products.sh dump NAME`, then `up`, for each product |
| registry, `machine/cluster.yaml` | the same; then `SUMS` in `admin.sh` | `tests.test_products_place_files` | as k3s |
| `hello/` | the same | `tests.test_products_place_chart` | build under a new tag, `push`, `up` |
| Renovate, `renovate/renovate.py` | the same | `tests.test_products_renovate` | the next run |

`tests.test_products_renovate` belongs to each of them. An image pinned by its tag alone can become `TAG@sha256:...` in an
`image:` line; the check understands both. "THE SAME VERSION HAS ANOTHER CHECKSUM NOW" is no offer but a warning: ask the
maker first.

**A new part** of the place: when nothing in `renovate/config.json` finds its version, `tests.test_products_renovate` fails
and names the line. Add a manager there, or a line to `LEFT_OUT` in the test with the reason.