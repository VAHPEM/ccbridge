# A merge brings a product's new version by itself

Design of 27 December 2026. Built: steps 1 to 9 at the end; 10, the product with the database on the real machine, comes next. The place itself: `deploy/products/README.md`. Ve chose Flux with SOPS.
[S1] and so on are the sources at the end. "Not tried" means read in the source, never run.

1. A merge into main, on this machine. A user timer sees the commit within a minute and runs `products.sh ship NAME`.
2. `ship` builds that commit, scans and pushes the image, packs the release and tells Flux its digest. The first failure stops it.
3. Flux decrypts the secrets and starts the helm upgrade. First a copy of database and files is made; no copy, no upgrade.
4. The new version must become ready and pass its own check; else helm puts the old version back.
5. `ship` reads the end and tells the phone when it is not good.

**Verdict.** On one machine Flux is not worth its three controllers now: the build, the copy, the way back and the message are
ours or helm's either way, and a script with helm's own rollback does the rest. SOPS is worth it with or without Flux, so the
build steps put first what both ways share, and Flux last.

Ve has read this and chosen Flux again (question 1), so the design is complete for Flux. Section 8 has the comparison.

## 1. Where Flux reads from
**Decision: an OCI artifact in the machine's own registry, named by its digest.** `ship` runs `flux push artifact` [S1] and
writes the digest into the product's `OCIRepository` (`spec.ref.digest`, which wins over a tag [S2]). The source is
`oci://registry.machine.svc.cluster.local:5000/releases/NAME` with `insecure: true` (plain HTTP inside the machine [S2]).

Why no moving tag: every program on this machine can write to `localhost:5000`, it has no password. With a tag, a push would be
a deployment; with a digest, only somebody with `kubectl` rights deploys. Image and chart are named by digest in the release too.

| Turned down | Why |
|---|---|
| a moving tag, signed with cosign | works (Flux checks a public key offline [S3]), but costs one more tool and key |
| a bare git repository on the machine | Flux takes only `http(s)://` and `ssh://` [S4], no folder: a git server, a key, an open port |
| a new private GitHub repository | Ve must make it and a key; Flux needs the internet; no deployment while GitHub is away |

A release is a folder that `ship` makes; one Flux `Kustomization` per product applies it, namespace first, then the secrets
before the `HelmRelease` [S6]:

| File | Content |
|---|---|
| `namespace.yaml` | the namespace NAME with the chart's two labels, and `kustomize.toolkit.fluxcd.io/ssa: IfNotPresent` [S5]: an existing one is not touched |
| `chart.yaml` | `OCIRepository` NAME-chart: the chart by digest, `layerSelector` for helm's media type, `operation: copy` [S9] |
| `release.yaml` | `HelmRelease` NAME: the product's values, the image by digest, and what `up` sets today (`database.dump.folder`, `.user`, `.group`) |
| `secrets.yaml` | the product's encrypted file, unchanged |

In a product's repository: `Dockerfile`, `deploy/values.yaml` (without `image`), `deploy/secrets.sops.yaml`, `.sops.yaml`.

## 2. What starts the build
**Decision: a systemd user timer, each minute, that runs `products.sh ship --all`** as the account that has `kubectl`. It compares
`refs/heads/main` of each followed repository with the last commit it handled. Installed as `watch/nightly.sh --install` does it;
it runs without a login only after `loginctl enable-linger`.

| Turned down | Why |
|---|---|
| a git hook (`post-merge`) | runs only after `git merge` in that folder [S7], once, inside the merging program: a restart loses it |
| a call from the merge queue | ties products to ccbridge; a merge by hand would be missed |

`ship NAME` is one step with one lock (`flock`) per product, and stops at the first failure:
1. Read `refs/heads/main`. Already handled: only look at the state (section 4). A file `deploy/HOLD` in it: stop, "held".
2. The commit must descend from the last shipped one; else history was rewritten, and a person looks.
3. The files of the commit into a new folder under `~/.local/share/products/build`, removed at the end: nothing uncommitted or from
   another branch gets in. As built, with `git ls-tree` and `git cat-file`: `git archive` obeys git's configuration and `.gitattributes`. **There is no option for a branch**; a commit that is not in main is refused (`git merge-base --is-ancestor`).
4. `docker build` there, tag `localhost:5000/NAME:COMMIT` (12 characters). The build gets no secret.
5. `products.sh push NAME:COMMIT`: scan, then push. The scan says the digest of what it compared; the tag is never asked
   for it, because every program on the machine can write it.
6. Check the values with `helm template` (the chart has a schema) and the secrets file (section 5). As built, the secrets file is
   looked at before the build already: else an open value would lie in the pushed image of a `COPY . .`. A merge that switches the
   folder or the database off while its volume is there stops here, as in `up`.
7. Push the chart if this version is not there yet (`helm push --plain-http`), pack the release, `flux push artifact`.
8. Write the digest into the `OCIRepository`. Until here the running product was not touched.
9. Wait for the end; note commit, digest and result in `~/.local/share/products/ship/NAME.json` (whole file, then rename).

As built: which products follow main is in `~/.local/share/products/follow/NAME.json` (`{"repository": "/path"}`), for `follow` to write;
the timer refuses to be installed while there is none. For a product that follows no main, the note's result is `built` after step 6:
checked, never deployed. After `follow` such a commit goes through steps 7 to 9 as well.

A version that has no end after 50 minutes is noted as "nobody knows its end", and the next merge goes through: else no repair could.

A failed build, scan or check is not tried again for the same commit without `--again`; an unreachable cluster or registry is. After
a crash the note is missing, so the commit is built again.

## 3. One owner of each release
**Rule: Flux owns a product, or `up` does, never both.** `products.sh follow NAME REPOSITORY` changes the owner, once. After that
`up NAME` refuses: "NAME follows main: merge, or `auto NAME off` first". Why so strict: when somebody else changed the release,
the helm-controller **forgets its history** and upgrades again [S8]; the hand change is gone, and the version to go back to as well.

The `HelmRelease` lies in the namespace `products` with `releaseName: NAME`, and no `targetNamespace` or `storageNamespace` (both
default to its own namespace [S9]). `up` keeps its releases there today, so Flux upgrades the running release and installs no second
one. **Changing one of these three names later uninstalls the product** [S9].

| Setting that keeps data safe | Reason |
|---|---|
| `Kustomization`: `prune: false`, `deletionPolicy: Orphan` [S5] | else a missing file or a deleted `Kustomization` takes the product away |
| `upgrade.remediation: {retries: 0, remediateLastFailure: true, strategy: rollback}` | one try, then back [S9]; a second try would run a database change twice |
| `rollback.disableWait: true` | the way back only applies; `ship` waits for the old version (section 4) |
| `install.remediation` and drift correction left at their defaults (off) | a failed first install stays to be looked at; a product stopped to bring a copy back is not started |

**Moving the two running products**, first the one with the SQLite folder (smaller), then the one with the database:
1. `products.sh dump NAME`, and see that the copy is new. With the first product also practise the way back (README).
2. `helm get values NAME -n products` must equal `deploy/values.yaml` plus what `ship` adds. Note the UIDs of `kubectl -n NAME get
   pods,pvc` and a checksum of the secret `db`.
3. `follow NAME REPOSITORY --image DIGEST_THAT_RUNS`, without a secrets file: **the version that already runs** goes to Flux. If
   `up` named the image by tag, this changes the pods' template: one restart. The volumes must stay the same.
4. Same volume UIDs, same checksum, `HelmRelease` is `Ready`? If not: `auto NAME off`, then `helm rollback NAME -n products`.
5. Then the first real merge; and in a merge of its own the secrets file, under the names the secrets have today.

Step 3 also matters because **after a takeover Flux has nothing to go back to** until it made one good release itself
("MissingRollbackTarget" [S8]). The chart keeps the password of `db` by reading it from the cluster (`lookup`); without the right to
read, helm fails and makes no new password [S10] (not tried, hence the checksum).

As built, `follow` and `auto` also change who holds the fields of the product's objects (helm's name or the helm-controller's): else a
setting that a later version leaves out would stay in the running product for ever. `unfollow NAME`, after `auto NAME off`, lets Flux
forget a product that runs on. `ship` makes the product's folder for the dumps, as `up` does: without it no copy could be made.

"Never both" is kept by one lock, the one `up` holds to its very end: `follow`, `auto` and step 8 of `ship` hold it too while they
change the owner or tell Flux something, and `up` asks for the owner under it. The automatic is `off` until Flux was told the version
that runs, so a takeover that was cut off never gives main to Flux first; `follow` again finishes it. A takeover whose copy
fails is no success: helm changed nothing, the product runs on, `follow` ends with 3, and after the repair `auto NAME on` goes on
(when it fails again, the automatic is off again). `ship` asks too: while the version of the takeover is not noted as good, it does not
build main, also when `follow` was cut off while it waited. The volumes and the password from before are in the note, and whoever
sees the end of the takeover compares them (`follow` again, `ship`, the timer, `auto off`): when they differ, the version does not count
as good, main does not come, the phone rings, and `follow` again names the way back.
After a takeover that failed, `auto NAME on` still compares with the data from before the first try. Only when a difference was told
does the next `auto NAME on` take the data as it is, and it says so. A difference is what is missing or changed; a volume that was
only added is none. The way back in the note counts only while Flux was never stopped: after that an `up` may have run, so it is asked anew.

Each version is noted with whether it has the folder and the database. `auto NAME on` refuses one that lacks what the
running version has and whose data is there (`up` brought it since; a volume alone also stays behind after a way back); the way is a merge of these settings, `unfollow`, `follow`. `back` only warns: a person asked for that version.

`remove NAME` of a followed product: suspend both objects, delete the `Kustomization`, then the `HelmRelease` (a suspended one is
deleted without uninstalling [S8]), then today's way with its last dump.

## 4. "Goes back by itself"
**Helm's rollback** applies the objects of the last good release again: image, settings, limits, rules. **It does not** touch what is
in the database or the folder, nor a changed secret, nor what the new version sent out. So an old program may meet a new database:
- **A rule for products**: a version may only add to the database. Removing or renaming comes one version later. Then going back is safe.
- **A copy before every new version**: a `pre-upgrade` hook in the chart, with the pods that make the nightly copies. Helm runs it
  before it changes anything; when it fails, the upgrade stops [S11]. Bringing a copy back loses what was written after it, so **that
  never happens by itself**. For the builder:
  - names end in `-before.dump` / `-before.files`; the newest 5 of each are kept, apart from the 14 nightly ones;
  - the files are copied with the image that **runs now** (`lookup`), and the hook is only rendered when the volume exists;
  - no hook before a rollback, or a broken database blocks the way back;
  - `ship NAME --without-copy`, by hand only, or a broken database could never be repaired by a merge.

| What happens | Noticed? | By itself | A person |
|---|---|---|---|
| build, scan, check of the files or copy fails | yes | the old version runs on, untouched | repairs, merges |
| the new version does not start, or not in time | yes | the old version comes back | repairs, merges |
| and the old version does not start on the changed database | yes: "down, needs you" | nothing more | **decides**: repair forward, or the copy, losing what came after |
| the old version starts, but answers wrong on the changed database | only what `check` asks: `ship` asks it once after the way back, "needs you" | nothing more | **decides**, as above; the message names the copy |
| it is ready but answers wrong | only what the product's `check` asks | the old version comes back | if `check` is silent: sees it, goes back |
| it breaks an hour later, is slow, writes wrong data | **no** | nothing | sees it, goes back |

**In time**: `progressDeadlineSeconds` in the chart, value `startWithin` (180 s); the helm-controller stops waiting when an object
reports failure [S12]. A database change at the start must fit in it. A product with a folder has only one pod, so a broken version
means it is **down** for up to that time; without a folder the old pod stays until the new one is ready. `HelmRelease.timeout` is
15 minutes, because it also holds for the copy.

**The way back does not wait in the helm-controller.** Kubernetes tells "deadline exceeded" about the broken version until the old one has
made progress. A rollback that waits reads this as its own failure and ends at once, "rollback failed", while the old version is still
starting (seen in the first trial; read in [S20]). With a folder this happens each time, because the one old pod starts only when the broken one is gone; `ship` then said
"DOWN" about a product that came back. So Flux only applies the old objects, and `ship` gives the old version its own `startWithin`.

**`check`**, new and optional: a command of the product's image, like `files.dump`, run as a `helm test` pod with `APP_URL` after each
upgrade (`test.enable: true`; a failed test is a failed release [S9]). A network rule lets pods with `role: check` reach `app`, nothing
else. A good check asks one real question and compares the answer.

**Telling**: `ship` posts to Alertmanager (`/api/v2/alerts`; `PRODUCTS_ALERTS`, default `http://127.0.0.1:9093`), which sends to the
phone; again each minute while a product is bad, so the alert ends by itself. It judges only the new state: the `Kustomization` applied
this digest, the `HelmRelease` has seen its newest generation, the running image is the expected one. The text names product, commit,
step and next command, never output of a build. **Gap**: a timer that does not run cannot say so; `status` shows its last look.

## 5. Secrets: SOPS with age
Each person has an age key, and the cluster has one. A product's `.sops.yaml` names all their public keys and
`encrypted_regex: ^(data|stringData)$`, as Flux advises [S13]. Any one of the private keys opens the file.

| Private key | Where | Who can read it | Copy |
|---|---|---|---|
| a person's | `~/.config/sops/age/keys.txt` on Linux [S14], mode 600 | that person, root | **outside the machine** (question 2) |
| the cluster's | secret `sops-age` in `products`, entry `identity.agekey` [S13] | who has `kubectl`, root, the kustomize-controller | none: make a new one with a person's key |

The cluster's key goes from `age-keygen` straight into `kubectl create secret ... --from-file=identity.agekey=/dev/stdin`, never into a
file. **After a lost disk**: `admin.sh`, a person's key from its copy, a new cluster key, `sops updatekeys` in each product, merge. The
secret `db` stays outside SOPS: the chart makes it, and a dump is restored under a new password.

**One command to change a secret**: `products.sh secrets NAME` in the product's working tree. It runs `sops edit` and says "commit and
merge". `sops` writes the open text into a temporary folder [S14], so the command sets `TMPDIR` to `$XDG_RUNTIME_DIR` (memory, not
disk), refuses without it, and starts the editor without swap and backup files. One value without an editor: `sops set --value-stdin`,
never as an argument. `ship` writes the checksum of the encrypted file into the value `secretsRevision`, an annotation of the pod (none when
empty): a changed secret restarts the product in the same way as a new version, with copy and check.

**Open text reaches neither git nor a log**, by four stops:
1. nobody needs an open file: the command works on the encrypted one;
2. `ship` stops unless `sops filestatus` says encrypted, each object is a `Secret` of this namespace, and each line under `stringData`
   is `NAME: ENC[AES256_GCM,...`. Any other shape stops too. The message names the line, not its content;
3. the outgoing scan (`deploy/scan/`) looks at what is pushed to GitHub;
4. secrets are never helm values, so not in helm's history, and `ship` never decrypts.

Stops 2 and 3 come after the commit: a value committed open counts as known and is replaced at its source. When a person leaves: take
the key out, `sops updatekeys`, `sops rotate`, **and change the values**, because the old files stay in git.
Turned down: secrets by hand as today (in no backup, no history); one key for all (nobody can be taken out).

## 6. The parts of Flux
Flux 2.10.2 with three controllers: **source** (fetches release and chart), **kustomize** (decrypts, applies), **helm** (upgrade, copy,
test, rollback). Left out: notification (it can post to Alertmanager [S15], but pods do not reach the machine's own, and it never sees a
failed build), the image controllers (they search tags) and source-watcher.
- **Memory**: each asks for 64 MiB and may take 1 GiB [S16]. Measured with eleven products
  side by side, at most in three trials: source 60, kustomize 99, helm 84 MiB, no restart. The limit stays 512 MiB.
- **Rights**: as shipped, kustomize- and helm-controller are `cluster-admin` [S16] and use that to act as a named account [S17].
  Every `Kustomization` and `HelmRelease` names the account `deployer` in `products`.
  Flags [S17]: `--default-service-account=default` (no rights), `--no-cross-namespace-refs=true`, `--no-remote-bases=true`.
  As built, narrower than first planned, because no controller may change itself: they are not `cluster-admin`. They have their own
  objects, may act as `deployer` and as nobody else, and the kustomize-controller reads the one secret with the cluster's key.
  `--feature-gates=DisableConfigWatchers=true` takes away their wish to watch every secret. `deployer` has the kinds of the chart
  only in the namespaces where `follow` bound it, and no `delete` for namespace, volumes, database and secrets; in `products` it has
  `HelmRelease`, `OCIRepository` and helm's notes; in all of the cluster only the volumes for the dumps.
  One right was added: `list` (no other verb) for `replicasets`. The helm-controller looks there whether a version became ready.
  Measured with a real API server 1.37.4 and the three real controllers as plain processes: without it this was the only refusal in
  the audit log, and the upgrade did not end.
- **Network**: Flux's own rules open every way out [S16]. Replace them in `flux-system`: nothing in or out except DNS, the API
  (`10.41.0.1/32`, port 6443), kustomize and helm to source (9090), source to the registry's pods (5000). No internet. One new rule in
  `machine`: of all pods only source reaches the registry.
- **Pinned**: `deploy/products/flux/` holds the output of `flux install --export --components=... --network-policy=false`, our changes
  as patches, images by digest. `products.sh` fetches `flux`, `sops` and `age` like helm: version and SHA-256 in the script, compared
  before use. The sums come from each release's list of checksums; Flux signs its list [S18].
- **Updated** by hand: new version and sums, export, read the difference, try it in a throwaway cluster, `kubectl apply --server-side`.
  Flux cares for its three newest minor versions and brings one at least every four months [S18]: about three updates a year, each
  before a new k3s minor version.

## 7. What each person sees and does
| | second person (no account on the machine needed) | Ve |
|---|---|---|
| ship | merge into main | the same; or `products.sh ship NAME` |
| look | the product's page; the phone when something is wrong | `products.sh status NAME`: commit live, commit on main, last result, last look; after `back`, that a person went back |
| go back | revert the commit, merge | the same; or at once `products.sh back NAME` |
| stop the automatic | merge a file `deploy/HOLD` | the same; or `products.sh auto NAME off` / `on` |
| a secret | `sops edit`, merge | the same, or `products.sh secrets NAME` |

- `back` writes the digest of the release before. It is an upgrade to old content: copy and check run, **the old secrets come back too**,
  the data stays. The next merge ships main again, so revert the bad commit before it. Whoever cleans the registry one day keeps 5 images.
- `auto NAME off` stops the timer for the product and suspends its two objects. Then `up` is allowed, with `--force-conflicts`, because the
  fields belong to the helm-controller. `on` brings back what main says, at first with nothing to go back to (section 3).

## 8. The simplest alternative: no Flux
`ship` up to step 6 is the same. Then `sops decrypt | kubectl apply -f -` and `helm upgrade --rollback-on-failure` (helm 4's name for
`--atomic` [S11]) with the same chart, so the same copy; `check` is `helm test`, then `helm rollback`.

| | Flux | script |
|---|---|---|
| goes back when not ready | yes, not at the first upgrade | yes |
| killed in the middle | the controller frees the release and goes on (tried: killed at once and asked to stop) | the release stays "pending"; the script must see it and roll back |
| secrets are decrypted | in the cluster | by `ship`, with a key on the disk |
| more to run and update | 3 controllers, 1 program, about 3 updates a year | nothing |

Flux really gives two things here: it finishes after a crash, and `ship` needs no private key. It pays off with a second machine.

## Build steps
Steps 1 to 6 are the same with and without Flux. Before step 9 all trials ran in a throwaway cluster (k3d, as for `watch/`).

| # | Build | Check |
|---|---|---|
| 1 | Chart: copy before, `startWithin`, `check` with its network rule, `secretsRevision`; new chart version | an upgrade leaves a `-before` copy that can be read; with a read-only dump folder it fails and the old pod keeps its UID |
| 2 | `hello` in four versions: good, never ready, ready but wrong, changes its database | with `helm upgrade --rollback-on-failure` and `helm test` the table of section 4 is true line by line |
| 3 | `sops` and `age` fetched and compared in `products.sh` | a wrong sum stops; nothing is installed |
| 4 | `products.sh secrets`, the shape check, `.sops.yaml` | an open value, a foreign namespace and an unencrypted file are refused, no value is in the output, no temporary file stays on the disk |
| 5 | `ship` 1 to 6 (needs `products.sh push`); stand-ins for docker and the cluster | a commit outside main, a rewritten main, a failed build and a failed scan each stop before the next step; an uncommitted file is not in the image |
| 6 | The message and the timer | a failed build rings the phone once and ends after the repair; a killed `ship` is made up for a minute later |
| 7 | **Question 1.** Without Flux: section 8 in place of step 8 | Answered: Flux, so step 8 is next |
| 8 | `deploy/products/flux/`; `follow`, `ship` 7 to 9, `back`, `auto`, `status`, `remove`, `up` refuses | `hello` in four versions again; a push to the registry alone changes nothing; source opens no internet address; memory noted; a restart in the middle of an upgrade ends well |
| 9 | The product with the SQLite folder, on the real machine (section 3) | volume UIDs and checksums as before; then one good merge, one broken one, `back` once. **Done on 27 December 2026**: taken over without loss, one good merge, one `back`, and one broken merge (its `check` failed) that went back by itself |
| 10 | The product with the database | the same; and a `-before` dump restored into a throwaway database |
| 11 | README: section 7, a lost disk, updating Flux, and bringing a copy back: `auto NAME off`, `dump NAME`, stop the app, **empty the database** (`pg_restore --clean` drops only what is in the dump [S19]), restore, start the old version | the second person ships and goes back with the README alone |

## Questions only Ve can answer
Answered on 27 December 2026.
1. **Flux now, or the script first?** Recommended was the script. **Answer: Flux with SOPS**, chosen again after reading the verdict.
2. **Where is the copy of your age key?** Without it a lost disk loses all secrets. Recommended was the password manager and one paper. **Answer: in the password manager.**
3. **Who else may read the secrets of which product?** It needs that person's public key. **Answer: for now only Ve.**

## Sources, and what was not checked
Read on 27 December 2026 in the source of these versions. HC, SC, KC: `https://github.com/fluxcd/` + `helm-controller/blob/v1.7.3/`,
`source-controller/blob/v1.10.3/`, `kustomize-controller/blob/v1.10.3/`. HELM: `https://github.com/helm/helm/blob/v4.3.3/pkg/`.

- [S1] https://github.com/fluxcd/flux2/blob/v2.10.2/cmd/flux/push_artifact.go; [S16] `install.yaml` of the release v2.10.2 there
- [S2] SC `docs/spec/v1/ocirepositories.md`; [S3] SC `internal/oci/cosign/cosign.go`; [S4] SC `docs/spec/v1/gitrepositories.md`
- [S5] KC `docs/spec/v1/kustomizations.md`, [S13] its "Decryption"; [S6] https://github.com/fluxcd/pkg/tree/ssa/v0.83.1/ssa (`manager_apply.go`, `sort.go`)
- [S8] HC `internal/reconcile/state.go`, `atomic_release.go`, `internal/controller/helmrelease_controller.go`; [S9] HC `docs/spec/v2/helmreleases.md`
- [S10] HELM `engine/lookup_func.go`; [S11] HELM `action/upgrade.go`, `cmd/upgrade.go`; [S12] HC `internal/action/wait.go`
- [S14] https://github.com/getsops/sops/tree/v3.13.3 (`cmd/sops/edit.go`, `cmd/sops/main.go`, `age/keysource.go`); [S7] https://git-scm.com/docs/githooks
- [S20] https://github.com/kubernetes/kubernetes/tree/v1.37.4/pkg/controller/deployment (`recreate.go`, `progress.go`), HC `internal/reconcile/rollback_remediation.go`
- [S15] https://github.com/fluxcd/notification-controller/blob/v1.10.2/docs/spec/v1beta3/providers.md; [S18] https://fluxcd.io/flux/releases/
- [S17] https://fluxcd.io/flux/security/ and https://fluxcd.io/flux/installation/configuration/multitenancy/; [S19] https://www.postgresql.org/docs/18/app-pgrestore.html

**Not checked when this was written; seen since in a throwaway cluster** (`deploy/products/try/flux.sh`):
- The takeover: one product with a folder and one with a database went from `up` to Flux and back to `up` with the same volumes, volume
  names and password; the counter went on and no copy was lost.
- "Deadline exceeded" ends the wait early: yes, a version with `startWithin: 25` was given up long before the 15 minutes; but it also ends
  the wait of the way back, hence `rollback.disableWait` (section 4). With it the product with a folder came back by itself.
- The network rule for the API: it works; the controllers did their work and reached no address and no name of the internet.
- The old version that answers wrong on the changed data: `ship` asked its `check` once after the way back, ended with 4, named the copy
  from just before and the phone rang; a second look said the same.
- The helm-controller killed in the middle of an upgrade: the upgrade ended well and the next merge went through.
- The memory: section 6.

**Seen on the real machine** on 27 December 2026: step 9, and Alertmanager's address (`127.0.0.1:9093`).

**Still not checked**: the repository of the product with the database was not looked at: whether it has a `Dockerfile` and how it changes
its database is seen in step 10.
