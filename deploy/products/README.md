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

    docker build -t localhost:5000/hello:1 hello && docker push localhost:5000/hello:1
    ./products.sh up hello hello/values.yaml      # http://hello.localhost:8480
    ./products.sh status                          # all; with a name: one in detail
    ./products.sh logs hello
    ./products.sh secret hello keys < keys.env    # KEY=VALUE lines; named under `secrets:` in the values file
    ./products.sh dump hello
    ./products.sh remove hello                    # a last dump, then everything but the dumps is deleted

`chart/product/values.yaml` lists everything a values file may say. A product gets `PORT`, `DATABASE_URL`,
`OTEL_EXPORTER_OTLP_ENDPOINT` and, with `models: true`, `MODELS_URL`. Give a new build a new tag, or the old one stays.
A secret can only be made when the product exists: `up` says that it is missing, make it, and the pod starts.

**Dumps**: every night at 02:10 UTC into `/backup/postgres/products/NAME`, 14 are kept; the one made at take-away is
never cleaned up. When that last dump fails, nothing is deleted, and the message says how to go on without one. To bring
a dump back into a running product:

    kubectl -n hello exec -i db-0 -- pg_restore -U product -d product --clean --if-exists --no-owner < FILE.dump

The backup leaves out all of `/var/lib/rancher/k3s`. After a lost disk: `admin.sh`, push the images, `up`, restore the
dumps, and enter the secrets again (they are in no backup).

**Switching the database off** in the values file is refused while its data is there; the message says how to delete the
data first. `remove` refuses in the same way when it finds data that it cannot dump.

**Disk**: a product that writes more than `resources.disk` (2 GB; its files outside the database, and its log) is stopped and
started anew. The size of a database volume is only asked for, not enforced: k3s keeps it in a plain folder. `status NAME`
shows the real size. The dumps have no limit either. If that is not enough, give `/var/lib/rancher` a file system of its own.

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
