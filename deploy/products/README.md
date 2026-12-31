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

Until the `objectset.rio.cattle.io/prune: "false"` label on the two Services in `machine/cluster.yaml` is applied, `k3s` may lose the two targets (the page at 127.0.0.1:8480 and the registry) at a start, and another start of k3s brings them back.

## A product

    docker build -t localhost:5000/hello:2 hello
    ./products.sh push hello:2                    # scans it first; the only way into the registry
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
  says so. `./products.sh holes hello:2` shows every serious hole of one local image and pushes nothing.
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

A lost connection does not stop an `up` half-way: it still asks the check and goes back; `status` shows whether the product
runs. Of one product only one `up` runs at a time. When no version ever ran there is nothing to copy, and `up` goes on
without. `secretsRevision` is a checksum of the product's secrets: another value starts the product anew, with copy and
check. `try/versions.sh` shows all this in a cluster of its own that it throws away.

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

## A new AI product from the start kit

    python3 start/new.py NAME FOLDER       # FOLDER: not there yet, or empty; it becomes a git repository of its own

It makes a small web service that asks the shared model server (`models: true`), with its prompt in a file, a set of
questions that measures it (`evaluate.py`, also the `check` of the values file), a trace in Langfuse for each model call,
a Dockerfile, the values file and tests that need no model. Python's standard library only. Read the `README.md` it
makes, one page: start, change the prompt, measure, ship, go back, and **what is missing before other people get its
address (it has no sign-in)**. The template is `start/template/`; after a change of it: `start/CHECKS.md`.

## Secrets beside the code, and `ship`

A product belongs either to `up`, as above, or to its main: then a merge brings the new version by itself, and a broken one goes
back (next section, "A product that follows its main"). `ship` builds, scans, pushes and checks what is on main. When the product
follows main, Flux brings it; else nothing is deployed. Why it is made like this: `docs/design/PRODUCTS-DEPLOY.md`.

In a product's repository: `Dockerfile`, `deploy/values.yaml`, and if needed `deploy/secrets.sops.yaml` with `.sops.yaml`, and
`deploy/holes.txt` (exceptions for the scan, as in `holes.txt` above).

**Your key, once**: `./products.sh key` makes it, says where it lies and never shows it. **Put a copy of that file into the
password manager at once**: without a copy a lost disk loses all secrets. A second run changes nothing.

**A secret**, in the product's working tree (any branch), then commit and merge:

    products.sh secrets hello                        # all of them, in your editor: vim, nvim, nano or emacs
    products.sh secrets hello keys TOKEN < value     # one value; without `<` it asks, and shows nothing

- The first call makes `.sops.yaml`; it says who can read the secrets, for now only you.
- Open text is only in memory (`$XDG_RUNTIME_DIR`). Without such a folder the command refuses: log in with a session of your
  own. The editor runs without your own settings, because those can bring back a copy, an undo file or a history.
- The file has one allowed shape: secrets of this product's namespace, each value a text (a number needs quotes), no comments,
  no empty value, no secret `db`. A message names the line, never what is on it.
- `secrets hello SECRET KEY` changes only the first secret in the file; for another one use the editor.
- A value that was committed open counts as known: replace it where it came from. Taking it out of the file is not enough.

**What is on main**: `./products.sh ship hello REPOSITORY`. It takes the last commit of main out of git, so nothing uncommitted and no other
branch gets in, and there is no option for a branch. Each file is built as it was committed: no filter and no `.gitattributes` changes
it, a file in Git LFS is only its pointer, and a submodule stops. The first failure stops it:

| Exit code | Stopped because | Next |
|---|---|---|
| 3 | the new version did not become ready, its check failed, or no copy could be made; the version before runs | repair, merge |
| 4 | **it needs you**: the version before does not start either, or it runs and fails its `check` too, on data that the new one changed | `status hello`; a person decides: repair forward, or bring back the copy that the message names |
| 40 | main holds a file `deploy/HOLD`, or its automatic is off | take it away with a merge; `auto hello on` |
| 41 | another ship of this product is running, or an `up` | wait |
| 42 | the commit is not in main, or main was rewritten after the last time | look at main; the message names the note to delete when it is right |
| 43 | a file is missing, or a name or link in the commit leads out of it | repair, merge |
| 44, 45 | the build or the scan failed | repair, merge; after new versions of packages: `ship hello --again` |
| 46 | the secrets file or `deploy/values.yaml` is not right | repair, merge |
| 47 | the release could not be packed or pushed | the message says it; it is tried again |
| 1, 2 | something else on this machine; wrong words | the message says it |

- A commit that failed by itself is not tried twice; `--again` does it, and builds with fresh base images. What may pass by
  itself (no network, no registry, no docker) is tried again, at most 10 minutes apart.
- `--commit COMMIT` takes an older commit of main, if it comes after the last one that went through.
- The build gets no secret and no variable of your account.
- The notes lie in `~/.local/share/products/ship`: per product the last commit, its image and the result.

**The timer**: `./products.sh ship --install` looks each minute at every product that follows its main, `--uninstall` takes it
away. While no product follows its main `--install` refuses. It runs a copy of these scripts: `--install` again after a change of them. It
goes on without a login only after `loginctl enable-linger`; the output is in `journalctl --user -u products-ship`. A failure goes to
Alertmanager (`PRODUCTS_ALERTS`, `http://127.0.0.1:9093` when not set) and ends after the repair. A timer that does not run cannot say so.

## A product that follows its main

What is merged into main runs some minutes later. Flux, three small controllers in the cluster, fetches what `ship` packed and
does the upgrade with the same chart as `up`: first the copy, then the new version, then its `check`; when one of them fails, the
version before comes back. The phone rings then, and stays quiet when all is well.

| | The second person (needs no account here) | The person with `kubectl` |
|---|---|---|
| bring a version | merge into main | the same; or at once `./products.sh ship hello` |
| look | the product's page; the phone when something is wrong | `./products.sh status hello`: commit live, commit on main, last result, last look; after `back`, that a person went back |
| go back | revert the commit, merge | the same; or at once `./products.sh back hello` |
| stop the automatic | merge a file `deploy/HOLD`, later take it away | the same; or `./products.sh auto hello off`, later `on` |
| change a secret | `sops edit deploy/secrets.sops.yaml`, merge | the same; or `./products.sh secrets hello`, merge |

- **`back`** goes one version back, with the settings **and the secrets of then**; the data stays. A copy is made first. The next merge
  brings main again, so revert the bad commit before it.
- **`auto hello off`** stops the timer and Flux for this product. Then `up` may be used. `auto hello on` brings back what main
  brought last, and drops what `up` changed. When `up` brought a folder or a database that this version does not know, it refuses: merge
  the settings that run, then `unfollow hello` and `follow hello REPOSITORY --image DIGEST`. `back` only warns of it.
- **What Flux does not see**: a version that is ready, and that `check` is content with, stays, also when it breaks an hour later.
- **After going back** `ship` asks the version before its `check` once, because the new one may have changed the data. When the
  product has no `check`, the message says that nobody asked: look at the product then.
- **Only the state `runs` is success.** `status` also shows when the timer looked last; a timer that does not run cannot ring.

**Flux, once**: `./products.sh flux install`. It makes a key of the cluster's own and prints the public half (later: `flux key`). For
each product with secrets, add this to `age:` in `.sops.yaml` after a comma, run the `sops updatekeys` that it names, commit, merge.
Your own private key never goes into the cluster.

**A new product**: its repository with a `Dockerfile` and `deploy/values.yaml` (without `image`), then

    ./products.sh follow hello REPOSITORY
    ./products.sh ship --install                  # the timer, when it is not there yet

**A product that `up` made** changes its owner without loss. First only the version that already runs goes to Flux:

    ./products.sh dump hello                                     # and see that the copy is new
    ./products.sh follow hello REPOSITORY --image DIGEST         # leave --image away: it names the one that runs, and does nothing

It refuses when `deploy/values.yaml` on main is not what runs now, and names the settings that differ. The pod starts anew once. It
compares the volumes and the password of the database before and after. When something is wrong, the automatic is off and it prints the
way back; when only the copy failed, repair that and go on with `auto hello on`; when that fails too, the automatic
is off again. It compares with the data from before the first try. After "A VOLUME OR THE PASSWORD IS NOT THE SAME" look first:
the next `auto hello on` takes the data as it is, and says so. A volume that was only added is no difference. When `follow` itself was cut off, run it again: it goes on, with the same comparison (the timer makes it too, and rings
when something differs). Until Flux has a good version, `ship` does not bring main: a broken main would have nothing to go back to.
The secrets file comes later, in a merge of its own, with the names that the secrets have now.

**Give a product back to `up`**: `auto hello off`, then `unfollow hello`. It runs on. `remove hello` works for both kinds.

**Take Flux away**: both commands above for each product, then `./products.sh ship --uninstall` and `./products.sh flux remove`. It
refuses while a product still belongs to Flux. The products run on, and `up` owns them. The cluster's key stays.

**Bring a copy back** into a product that follows main: `auto hello off` first, so that nothing starts it meanwhile, and `dump hello`.
Then as described above for files; before a dump of the database the database must be **empty**, because `pg_restore --clean` drops only
what is in the dump. At the end `auto hello on`.

**After a lost disk**: `admin.sh`, your key from its copy, `flux install`, the new public key into each product's `.sops.yaml` (above),
merge, `follow` and `ship` for each product, then the dumps and files.

**A newer Flux**, by hand, about three times a year and before a new minor version of k3s:

1. Version and SHA-256 of the program in `sealed.py` (Renovate offers both; the sums are also in the release's list).
2. Make `flux/install.yaml` anew with the command that stands at the top of `flux/kustomization.yaml`; put the new versions and digests there.
3. Read the difference, above all rights and arguments. Run `python3 -m unittest tests.test_products_flux`, then `try/flux.sh`.
4. `./products.sh flux install`.

**Who may do what**: the controllers are not administrators. They can only act as the account `deployer`, which has rights in the
products that follow main and may delete no volume, no database, no secret and no namespace. They reach no internet address, only the
cluster and its registry. The registry has no password, but a push alone changes nothing: a release counts only by the digest that
somebody with `kubectl` rights wrote down. `try/flux.sh` shows all this in a cluster of its own that it throws away.

## Extra parts, beyond what k3s brings (Traefik, storage class, DNS, metrics)

| Part | Why |
|---|---|
| registry (one pod, 32 MB) | an image built here runs here without administrator rights |
| three forwarders (systemd, idle without use) | loopback is closed to pods, and cluster addresses to the user's tools |
| Grype (one program in your own folder) | looks for known holes in an image before the registry gets it |
| Flux (three controllers), only after `flux install` | brings what was merged, and goes back |
| flux, sops, age (programs in your own folder) | pack a release, encrypt secrets, make keys |
| helm (one program in your own folder) | renders the chart, notes what is installed, makes the last dump before a delete |

There is no database operator: one small PostgreSQL per product and a nightly job do the same here.

**Models**: `http://models.machine.svc.cluster.local:8000` leads to 127.0.0.1:8000 of the machine. Another server: a line
under `FORWARDS` in `admin.sh`, a port in `machine/cluster.yaml`, a port in the chart's network rule.

**A second machine** cannot join as it is: the address 10.41.0.1 exists only here. It would need the Tailscale addresses
as node addresses, `flannel-backend: wireguard-native` and a matching guard. That is a change of settings, not of the chart.

## A page that shows the cluster (Headlamp)

For looking from a browser: namespaces, pods, events, logs, and the settings of what runs. It changes nothing, and it
shows no Secret. Each person signs in with a token of their own; the page itself has no rights and holds no token.

    cd headlamp
    ./headlamp.sh up              # http://headlamp.localhost:8480
    ./headlamp.sh allow ann       # the token goes to a file only you can read; its path is printed, the token never
    ./headlamp.sh status          # is it up, where, who may sign in
    ./headlamp.sh deny ann        # takes a person away, at once
    ./headlamp.sh remove          # the page, the role and every sign-in

**Signing in**: open the page, paste the token. Hand it over on a safe way (not by mail or chat), then delete the file.
The browser forgets it after a day; paste it again.

**A token lives 7 days**: a stolen or forgotten copy is soon worth nothing, and a new one each week is little work for two
people. Nobody has to wait for that to take one back: `deny` deletes the person's account and rights, so the next request is
refused, and starts the page anew, so that a log or list that is still open ends too. `allow` for the same person does that as
well and makes a new token: use it when a token was lost or has run out. Each `allow` and `deny` cuts everybody's open pages
for a moment; they reconnect by themselves. Tokens are not stored in the cluster.

**What is seen, and what must not be written where.** Secrets are never shown, and neither are ConfigMaps, because nobody
can tell from outside whether one holds a password. What helm notes about an installed product lies in Secrets, so it stays
unseen. Settings are seen where a pod uses them: image, limits, volumes, network rules, and also **environment values, command,
arguments, labels and annotations, and every line of a log**. So never put a password, a key, a token or an address with a
password in it into `env:` of a values file, a command, an argument, an annotation or a log line. It belongs into
`products.sh secret`; the pod then names only the Secret. A test checks our own charts for this.

**Remote people** come through Tailscale. Give the name once; it is kept in the cluster, not in this repository:

    HEADLAMP_TAILNET=machine.example.ts.net:8452 ./headlamp.sh up
    tailscale serve --bg --https=8452 http://127.0.0.1:8480      # once, by the administrator; never `funnel`

Tailscale's headers that say who is asking are not used; only the token counts.

**The browser keeps the token in cookies, and all pages on the tailnet name share their cookies, whatever the port.** Headlamp's
go out with the paths `/clusters` and `/wsMultiplexer`. So no product is ever asked for these two paths through Tailscale (a
product cannot use them there), and Headlamp refuses what the page of another port asks of it. A product that was up before
this rule gets it with its next `products.sh up`; do that before the first person signs in from afar. **What remains**:
anything served on this name without the products' Traefik in front (another `tailscale serve`, a program with a port of its
own) can still get the token of a person who opens it, so never serve something there that is not trusted. The same holds
for the products' own sign-in cookies: they go to every other page of the name, other products too, and no rule here stops that.

**Rights** are in `headlamp/role.json`, every kind by name; a test holds the same list. Kubernetes' own role `view` is not
used: it shows ConfigMaps, and other parts can add to it. **The version** is pinned by digest in `headlamp/headlamp.yaml` with
its source; nothing updates it by itself, and it loads no plugins. The browser is told to talk to this page only. A
product cannot be called `headlamp`. What to check on the real cluster: `headlamp/CHECKS.md`.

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
GitHub sources want a key, so `config.json` reads GitHub's public lists of releases (at most eight requests a run). Read on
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
| sops, age, `sealed.py` | the same, ADDRESS as in `TOOLS` there | `tests.test_products_secrets` | fetched at the next use |
| k3d, `try/versions.sh` | `curl -fsSL ADDRESS \| sha256sum`, ADDRESS as in the script | `tests.test_products_renovate`, then `try/versions.sh` itself | nothing: only the trial uses it |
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