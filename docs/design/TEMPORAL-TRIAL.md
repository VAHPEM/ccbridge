# Trial: can Temporal supervise ccbridge's jobs?

**Yes, it can: every measured case passed. Decided by the owner on 2026-12-31: Temporal is built, with 4 shards, and it goes on only after a week in
shadow beside today's recovery. The trial's own recommendation was the other way, to extend today's recovery; it was not taken, because the owner
chose the way that was measured over the one that was only read.**

Measured on 2026-12-31 by `tests/vm/temporal/run.sh`, in a machine that was thrown away, with a fake job. Every run is in
`tests/vm/temporal/result.json`; `check.py CASE...` says whether it is complete. No run was repeated or left out of it.

## What was tried

- Temporal server 1.33.0 (the newest release on that day), Python SDK 1.38.0, PostgreSQL 18.7 in a container without a network.
- One Temporal server process, one worker, everything as services that start with the machine. Mutual TLS, no web page.
- One workflow for each job, its id is the job's id. One activity starts an attempt when nobody has, then looks every 2 s
  whether the runner lives. Only ids, attempt numbers and times go to Temporal.
- The runner is detached as in `jobs.spawn_runner`: a session of its own, no pipe, it outlives the worker. It writes
  "started" and "ended" to append-only files, on the disk before anything else. **"Once" is counted there.**
- Interrupting = `kill -9` of the runner; a reset = the kernel's immediate restart, without a word to any service.

**Limit of this trial:** measured on a host with KVM, in a machine with 8 processors and 12 GB. Other virtual machines ran on that host at the
same time, so durations and processor time may be a little too high; the counts (lost, doubled) are not touched by that. An earlier measurement
in an emulated machine (same cases, 32 runs passed) is not used for any number here, nor is a KVM run on older files that was stopped before its end.

## Results

| case | runs passed | what was seen |
|---|---|---|
| database | 1 of 1 | PostgreSQL 18.7 over the socket, no TCP port open. PostgreSQL 16 was not needed |
| runner | 4 of 4 | 46 runners killed: each job went on once. A death was noticed after 0.1 to 2.0 s, median 1.0 s (24 jobs) and 0.7 s (8 jobs); with the worker off for 60 s, after 60.3 s |
| servers | 8 of 8 | 208 jobs, `kill -9` of Temporal (4) and PostgreSQL (4) with 7 to 13 jobs running, each once away for 5 minutes: none lost, none doubled |
| worker | 7 of 7 | worker restarted twice, killed once: the same runners went on. Frozen for 2 minutes, four ways: Temporal timed its attempts out, no job started again |
| reboot | 3 of 3 | hard reset with 10 jobs running, 10 waiting, 5 just submitted: each went on once. Running jobs 30 to 32 s after the boot; the first login came after 177 s |
| limit | 3 of 3 | machine on: 1.0 to 1.3 s after T, never before. Machine off at T (16 of 22 jobs): once, at most 64 s after T, the boot included |
| access | 6 of 6 | without TLS, without a certificate, with a foreign one, all as a second account: 0 of 15 operations answered. Eight ways past Temporal: none worked |

What the numbers do not say by themselves:

- **How fast a job goes on.** With the worker alive the next attempt began 0.2 to 2.1 s after the kill. When the worker itself was frozen and a
  second one took over, it took up to 10.5 s. After a reset it is about 30 s, most likely the heartbeat limit of 30 s that the trial chose.
- **After a server's death** Temporal answered again 2.5 to 3.0 s after its own kill and 1.1 to 1.2 s after PostgreSQL's. When a server came back
  after 5 minutes it answered within 1.1 s. Jobs whose runner had died at the start of those 5 minutes went on 302 to 308 s after that: while
  Temporal is away, nothing is continued. In the earlier emulated measurement Temporal once stayed away much longer than PostgreSQL; that did not
  happen here, and its cause was not found.
- **A start that is asked for while Temporal is away must be repeated by us.** In each of the two
  absences of 5 minutes that was so for 10 of 26 jobs. The job's row would be what is asked for again.
- **One certificate opens everything.** Without an authorizer the worker's own certificate may list, start, signal and stop every workflow. The
  second Linux account could not read it. A program under the same account could, so the worker would need an account that no job runs under.
- **Ports.** Temporal listens on 7233, 7234, 7235, 7239 (gRPC) and 6933, 6934, 6935, 6939 (membership), all on 127.0.0.1 only, all refuse a caller without
  a certificate. PostgreSQL: none. The machine's own: 22 (ssh, for the trial), 53 and 323 (names, clock, local), 68 (DHCP), one local port of containerd.

## The socket and PostgreSQL 18

- With `connectProtocol: unix`, 1.33.0 still makes the socket's folder a part of the database's name; `temporal-sql-tool` with the folder as
  its address failed in the trial. Pull request 13937 was merged a few hours after the release; no release has it yet.
- The way round works: any address in `connectAddr`, the folder in `connectAttributes.host`. It has to be tested again at the next upgrade.
- The schema tool made both databases on PostgreSQL 18 with `btree_gin`; schema 1.19 and 1.15. That it works here is measured;
  that Temporal supports 18 is not promised by all of its pages.

## Who does what for "exactly once"

Temporal promises that a step is done **at least** once. In every pass above, "at most once" is ours:

| part | done by |
|---|---|
| remembering that a job is due, over crashes, resets and hours | Temporal (its database) |
| looking again after the worker, the server or the machine died | Temporal (heartbeat of 30 s, then a new attempt of the activity) |
| waiting until T, also when the machine is off at T | Temporal (a timer in its database) |
| the same job submitted twice | Temporal (one workflow for each id, reuse refused) |
| **is the runner alive?** | ours: a kernel lock that the runner holds (in ccbridge: host, pid and start time) |
| **no second start of the same attempt** | ours: one claim file for each attempt, made once, before the job's work begins |
| going on where the last attempt stopped | ours: the job's own progress |
| starting Temporal, its database and the worker | systemd and the container's daemon |

The freeze shows it: the attempt timed out while the worker slept, a second attempt looked at the same job, and only the lock and the
claim kept it from starting again. Fifty calls to start ten jobs without Temporal gave ten starts. So we need the claim in any case, and
ccbridge has one already (`recover_jobs.claim_task`).

## Cost

Idle, each measured for 30 minutes after 5 minutes of rest. Per day = extrapolated from that half hour.

| | 4 shards | 512 shards | PostgreSQL alone (10 minutes) |
|---|---|---|---|
| memory: Temporal, worker, PostgreSQL (own pages, MB) | 114, 42, 90 | 258, 41, 97 | -, -, 6 |
| PostgreSQL with its cached files, MB | 216 | 498 | 131 |
| processor time per day: Temporal, worker, PostgreSQL | 2,021, 18, 186 s | 5,129, 25, 870 s | -, -, 31 s |
| the same together | 2,225 s, 2.6 % of a core | 6,024 s, 7.0 % of a core | 31 s |
| database calls | 3.8 per s, 330,000 per day | 15.6 per s, 1.3 million per day | 0 |
| WAL per day | 49 MB | 131 MB | 1 MB |

- 1,000 finished jobs in 75 s, all counted once: 118 MB of WAL, 89,000 database calls. The two databases grew from 46 to 115 MB; after `vacuum full`
  they had 44 MB, so most of the growth was empty space.
- The number of shards cannot be changed later. For one machine 4 is enough: 512 costs 2.7 times the processor time and brought nothing here.
- **To keep running:** 2 more services (server, worker) and 2 more databases, on a PostgreSQL that either is shared or is a third service;
  3 certificates and 2 authorities to renew; the server's binary, the SDK and its packages, which ccbridge has none of today (standard library only).
- **To upgrade:** one minor version at a time, each: newest patch release, backup, schema of both databases, new server, look whether the
  way round for the socket still holds, these cases again. The SDK apart from that. 1.32.1 came on 8 October, 1.33.0 on 17 December 2026.
- **Code:** the worker has 56 lines, the runner with its lock and claim 96. Submitting, repeating and showing the state in ccbridge come on top.

## The same cases with today's recovery, extended

Read, not built. File and line of each statement are in `result.json` (case `alternative`; "passed" there means only that the quoted lines
stand in the code). The extension is one small timer that runs the recovery pass and a round of the queue without an open orchestrator.

| case | today | needs about |
|---|---|---|
| 2 runner dies, machine stays on | not covered: `lost_before` (`recover_jobs.py:58`) only takes jobs from before the boot | 90 lines |
| 3 database away | covered: no job is judged, the next pass looks again (`recover.py:177`) | 0 |
| 3 the pass itself is killed | a pass killed between claim and start leaves the job lost, never doubled (`recover_jobs.py:144`) | 25 lines |
| 4 supervisor restarted or frozen | covered: the runner is detached (`jobs.py:334`), the pass holds a lock (`recover.py:109`). While a pass is frozen nothing recovers | 0 |
| 5 reboot, running jobs | covered, without a sign-in when lingering is on (`graphserver.py:420`, `person_runner.py:42`) | 0 |
| 5 reboot, waiting jobs | they start only in a round of `tick` or `watch` (`cli_watch.py:9`) | 15 lines |
| 6 limit over at T | a job that ended at a limit goes on only after `account use`; the time T is already read (`accountended.py:60`) | 70 lines |

Together about 200 lines and their tests, an estimate from reading. Nothing on the list is impossible. All of it is in Python's standard library, with no
new service, database, certificate or download.

## What the trial recommended, and what was decided

**Pass.** Cases 1 to 7 passed, case 1 on PostgreSQL 18 itself, in 32 runs without a failed one. **The trial recommended the extended recovery.**
Temporal does what goal criterion 13 asks, and the trial could not make it lose or double a job. But the part that makes a start happen once is ours
in both ways, and ccbridge has it already. What Temporal adds is a memory for "due" and "look again", and ccbridge has a table of jobs that can hold
both; what is missing is something that looks at it without an open orchestrator. By what works, the two should be equal: Temporal is measured, the
extension is only read, and that is the one real argument for Temporal. Temporal's idle load is small (about 250 MB, 3 % of a core) and does not
decide this. By what it costs to keep running for three people on one machine, the extension wins clearly: one timer and about 200 lines against two
services, two databases, five keys to renew and an upgrade every few months. So the trial advised to build the extension first and to keep Temporal as
the way out.

**Decided otherwise: Temporal is built.** The goal says so after a passed trial, and the owner gave the one real argument for Temporal, that it is
measured, more weight than the lower upkeep. The costs above are accepted with that. Today's recovery stays in charge during the week in shadow.

## What the build must keep

- **4 shards from the first start:** the number cannot be changed later. **The way round for the socket** is tested again at each upgrade.
- **Mutual TLS**, and the worker's certificate readable only by an account that no job runs under: that certificate opens everything.
- **A start asked for while Temporal is away** is asked again from the job's row. **The claim stays ours:** Temporal alone does not promise "once".
- **Only ids, attempt numbers and times** go to Temporal, no text of a job.

## Not proven

- No real job, no beacon, no Claude process: only the shape of one.
- Times and processor load on a host that does nothing else; more than one person's worker; an upgrade of Temporal with jobs open.
- PostgreSQL shared with ccbridge's own store: the trial gave Temporal a server of its own.
- The extended recovery is judged from code. Its line counts are estimates, and it has not been through these cases.

## Run it again

`tests/vm/temporal/run.sh` (all cases) or `run.sh CASE`. Downloads are pinned: Temporal by the sum in the release's `checksums.txt`, the wheels
by PyPI's hashes, the PostgreSQL image by its digest, the machine's image by the distribution's signed list. Ubuntu's own packages come from its
signed archive and are not pinned by version. The machine and its disk go at the end; the image and the raw logs stay in `tmp/vm-temporal`.
