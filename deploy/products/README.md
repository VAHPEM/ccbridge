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

    docker build -t localhost:5000/hello:2 hello && docker push localhost:5000/hello:2
    ./products.sh up hello hello/values.yaml      # http://hello.localhost:8480
    ./products.sh status                          # all; with a name: one in detail
    ./products.sh logs hello
    ./products.sh secret hello keys < keys.env    # KEY=VALUE lines; named under `secrets:` in the values file
    ./products.sh dump hello
    ./products.sh remove hello                    # a last dump and copy, then everything but these is deleted

`chart/product/values.yaml` lists everything a values file may say. A product gets `PORT`, `DATABASE_URL`,
`OTEL_EXPORTER_OTLP_ENDPOINT` and, with `models: true`, `MODELS_URL`. Give a new build a new tag, or the old one stays.
A secret can only be made when the product exists: `up` says that it is missing, make it, and the pod starts.

**A new version** is the same `up` with another `image`. It first copies the database and the files as they are; without a
good copy there is no new version. Then it waits until the new version is ready, asks its `check`, and says how it ended:

| What happens | What `up` does | Ends with |
|---|---|---|
| the new version runs, and its check is content | nothing more | 0 |
| no copy could be made (the folder is full, the database is broken), or helm refuses | nothing was changed, the old version runs on | 1 |
| it is not ready within `startWithin` (180 s), or its check fails | the old version comes back, and is asked its check too | 3 |
| the old version does not run or answers wrong as well; or there was none that ran | it says so and stops: **a person decides** | 4 |
| it breaks an hour later, is slow, writes wrong data | **nothing notices** | 0 |

What a product must do for that:

- **Only add to its database.** Going back brings the old program, not the old data. A version that removes or renames
  something leaves the old one with a database it does not know. Remove one version later.
- **Be ready only when it works**: `health` is a path that answers 200 then, and a change of the database at the start fits
  into `startWithin`. With `files.path` a product is down from the start of the update until one version is ready.
- **Have a `check`**: a command of its image that asks the running product, at `APP_URL`, one real question, compares the
  answer and fails when it is wrong (`hello/app.py` has one). It gets `env` but no `secrets`, reaches the product and
  nothing else, and has two minutes. Without it, "ready" is all that counts.

**The copies from before a version** lie beside the nightly ones and end in `-before.dump` and `-before.files`; the newest 5 of
each stay. The version that runs makes them, with its own image. They never come back by themselves, because what was written
after them would be lost; below is how to do it by hand. Files without `files.dump` are in no copy, and `up` warns. When a broken
database cannot be copied and the new version is the repair: `up NAME VALUES.yaml --without-copy`. A product that does not run has
no version to go back to: `up` only goes forward then. A changed `database.image` is not a new version of the product; going
back from one may need a person.

A lost connection does not stop an `up` half-way; `status` shows whether the product runs. `secretsRevision` is a checksum of the
product's secrets: another value starts the product anew, with copy and check. `try/versions.sh` shows all this in a cluster
of its own that it throws away.

**Dumps**: every night at 02:10 UTC into `/backup/postgres/products/NAME`, 14 are kept; the one made at take-away is
never cleaned up. When that last dump fails, nothing is deleted, and the message says how to go on without one. To bring
a dump back into a running product:

    kubectl -n hello exec -i db-0 -- pg_restore -U product -d product --clean --if-exists --no-owner < FILE.dump

The backup leaves out all of `/var/lib/rancher/k3s`. After a lost disk: `admin.sh`, push the images, `up`, restore the
dumps and files, and enter the secrets again (they are in no backup).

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
