# Watching the products and the factory: model calls and logs

One namespace, `watch`, in the products' cluster:

| for | what | where on the machine |
|---|---|---|
| model calls (traces) | Langfuse v4, with PostgreSQL, ClickHouse, Valkey, SeaweedFS | pages: `http://10.43.0.203` |
| the address for traces | a small OpenTelemetry collector in front of Langfuse | `http://127.0.0.1:4318` |
| logs | VictoriaLogs, collector vlagent | `http://10.43.0.201:9428/select/vmui` |
| numbers and alerts | the Prometheus that already runs on the machine | [below](#prometheus) |

The 10.43 addresses are fixed ones from k3s's usual range (10.43.0.0/16). Only the machine itself reaches them, and
port 4318 is open on its loopback only. The products reach nothing here but the collector. To open the pages from another
device, put them behind what already guards the machine's other pages, and give Langfuse that address (`WATCH_URL`).

## Install, update

    WATCH_EMAIL=you@example.org ./install.sh        # first time; needs kubectl, helm, openssl

Safe to run again: it is also the update, after a change of a version. The secrets are made on the first run, live only
in the cluster (Secret `watch-secrets`) and are never printed; the script ends with the command that shows the first
password. With another address: `WATCH_URL=https://...`, **on every run**, else it goes back to the default.
Sign-up is closed, telemetry is off. More people: invite them in Langfuse's settings.

## What a product does

**Logs: nothing.** Write to standard output. Lines are found by namespace, container, text and time, also after the
container is gone. A line of JSON is split into fields (`level:error`, `trace_id:...`); its `msg` or `message` is the text.

**Traces: send them to `http://traces.watch.svc.cluster.local:4318`** (OpenTelemetry over HTTP, no key). As
`OTEL_EXPORTER_OTLP_ENDPOINT` any OpenTelemetry library finds it by itself. `try/traces.py` shows it for plain calls
(OpenAI library) and for a LangGraph flow. In one program use one of the two instrumentations per call: LangChain calls
through the OpenAI library, and with both on, a call is counted twice.

**A project of its own**, once per product, on the machine:

    ./project.sh NAMESPACE

From then on what comes from that namespace lands in the project of that name; until then in the shared project
`products`, with the namespace as *environment*. The address a call comes from decides, not what the product says about
itself, so none can write into another's project.

**When both are down the product keeps working.** Use `BatchSpanProcessor` (never `SimpleSpanProcessor`): it sends from
a thread of its own, gives up after 10 seconds and drops those traces. While only Langfuse is down, the collector holds
traces for up to 15 minutes, in memory. Logs are not lost: their collector goes on where it stopped.
What was measured is [below](#what-it-costs).

## The factory's own sessions

Claude Code sessions run outside the cluster. They send to the machine's loopback and land in the project `factory`,
which `install.sh` makes. The environment of a session:

    CLAUDE_CODE_ENABLE_TELEMETRY=1
    CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1        # traces are a beta of Claude Code
    OTEL_TRACES_EXPORTER=otlp
    OTEL_METRICS_EXPORTER=none
    OTEL_LOGS_EXPORTER=none
    OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
    OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318

Text stays out unless `OTEL_LOG_USER_PROMPTS`, `OTEL_LOG_TOOL_DETAILS` or `OTEL_LOG_TOOL_CONTENT` is set: Claude Code
decides that, the collector does not filter. It only copies the token counts to where Langfuse looks for them. Langfuse
shows a cost only for models it has a price for; add a new one under *Settings, Models*. Any program on this machine can
write into this project: loopback has no key. Tried with made-up spans of the documented names, not yet with a real session.

## How long things are kept

| what | how long | set in |
|---|---|---|
| logs | 14 days, or less once 20 GiB are full: the oldest day goes first, the last two days always stay | `logs/victorialogs.yaml` |
| traces of products | 90 days | `versions.env`, then `./keep-days.sh` |
| traces of the factory | 30 days, never above the products' | the same |
| raw copies of traces (only for a retry) | 14 days | the same |
| ClickHouse's logs about itself | the big ones off, three kept 7 days | `langfuse/clickhouse.yaml` |

Langfuse's own setting for this is a paid feature. `keep-days.sh` lets ClickHouse and the object store delete by age
instead; `install.sh` runs it every time, because an update can bring new tables. Pictures and files attached to traces
are not deleted by age.

## Backup and restore

    ./backup.sh /path/to/folder                                      # makes folder/DATE-TIME
    ./restore.sh --replace-everything /path/to/folder/DATE-TIME      # also on a new, empty machine

Saved: the secrets, PostgreSQL (people, keys, prompts), ClickHouse (traces, scores), attached files. **The folder holds
the keys: keep it private.** Not saved: the queue and the logs. Langfuse keeps running during a backup.
Projects made after the backup are made again by the restore, empty and with the keys they have; the days kept are
those in `versions.env`, not the backup's.

At night: `./nightly.sh --install` sets a systemd user timer (02:40) that runs a copy of the scripts: install again after
a change. It keeps the newest 14 whole backups in `/backup/postgres/watch`; a failed run deletes nothing. `--status`
shows the last and the next one, `--uninstall` removes the timer; the board's "Backup" row warns after 36 hours.

## Prometheus

It runs on the machine and reaches the fixed addresses without a key. Add the job in `prometheus/scrape.yml` to its
`scrape_configs`, copy `prometheus/alerts.yml` beside its own alerts and name it under `rule_files`. Five alerts: a part
is down, no numbers come, the log store is read-only, the disk is low, the traces are big. Langfuse itself has no
numbers to read; whether its parts are up comes from kube-state-metrics.

## What it costs

Measured on 25 December 2026 in a throwaway k3d cluster. Memory in MiB: what the programs hold themselves / with the
files they are using.

| part | at rest | 5 traces a second (25 spans a second) |
|---|---|---|
| Langfuse pages | 489 / 529 | 511 / 545 |
| Langfuse worker | 353 / 393 | 346 / 380 |
| ClickHouse | 154 / 169 | 156 / 175 |
| PostgreSQL | 72 / 108 | 88 / 129 |
| SeaweedFS | 100 / 102 | 42 / 43 |
| Valkey | 6 / 9 | 6 / 9 |
| **Langfuse together** | **1174 / 1310**, 0.10 cores | **1149 / 1281**, 0.12 cores |
| VictoriaLogs + vlagent | 9 / 12 when new, 125 / 135 after the outage test | 56 / 69 with 200 lines a second, 0.05 cores |
| kube-state-metrics | 14 / 16 | |

With the factory, in a new cluster (`try/factoryload.py`: a model call, a tool and a hook about every 4 seconds per session):

| | at rest | 24 sessions at once | 96 sessions |
|---|---|---|---|
| everything in `watch` | 1060 / 1218, 0.06 cores | 1128 / 1303, 0.12 cores | 1186 / 1368, 0.19 cores |
| of it the collector | 29 / 31 | 32 / 34 | 39 / 42 |
| slowest answer to a session | | 35 ms | 16 ms |

No span was refused or lost. These were runs of 50 and 30 seconds. A span without text takes about 0.4 KB in ClickHouse
and, for 14 days, 0.8 KB as a raw copy: 2400 jobs a month of 1000 spans each (a guess) are about 1 GB and 1 GB.

ClickHouse grows with the data and with big queries; its limit is 3 GiB. All limits of Langfuse's parts together:
7.8 GiB, the collector included. "At rest" was minutes after the load, not days.

What makes it small: ClickHouse as one plain server (`langfuse/clickhouse.yaml`) and not the chart's, which needs
cert-manager, an operator and Keeper; smaller caches; its logs about itself off.

Tried once:

- **Restart** of every part of Langfuse: 42 seconds, nothing lost.
- **Restore** onto an emptied cluster: 2 minutes 15 seconds with the installation; all 2532 spans (same checksum), the user,
  the keys and an attached file were back, and a product went on sending with its old key.
- **Langfuse away for 29 seconds under 24 sessions:** all 996 spans of that time arrived afterwards.
- **The same restore with the projects** `factory` and `shop`: 2 minutes 27 seconds, same checksums, all addresses worked again.
- **A restore over a running installation**, with a project made and the days changed after the backup: 70 seconds; the project
  is there again and takes traces, the changed days stay. Its traces since the backup are gone, as they must be.
- **Each `project.sh` restarts the collector**: in 3 of 3 tries a call right after it hung (given up after 5 seconds), the next
  one worked.
- **Another device on the network**, also one that sets a route to the cluster or to this machine's loopback: refused everywhere.
- **Both down** (before the collector existed): a product handed over a trace in at most 1.6 ms, as before. Traces of that time are lost. A Python
  program took 17 seconds to *end* (it tries to send what is left), so keep Kubernetes' usual 30 seconds for stopping.
  The log store was away twice for about 45 seconds under 200 lines a second: no line lost, none twice; the last ones
  arrived within half a minute after it was back.

## Why VictoriaLogs

Both read the same 20 containers at the same time: 200 lines a second for 15 minutes, plain Vietnamese text and JSON,
one container removed halfway (it had written 4494 lines). Loki 3.7 ran as a single binary with Fluent Bit.

| | VictoriaLogs + vlagent | Loki + Fluent Bit |
|---|---|---|
| lines of the removed container | 4494 of 4494 | 4494 of 4494 |
| found by product, time, text with accents, without, accents typed as separate marks | all | all |
| kept 14 days | yes | yes (setting, not waited for) |
| **limit by size** | **yes** (tried: the oldest days go) | **no**: a full disk is left to you, says its documentation |
| memory before the load | 9 MiB | 43 MiB |
| memory under load, average | 56 MiB | 114 MiB |
| memory under load, highest of each part | 84 MiB | 151 MiB |
| processor under load | 0.05 cores | 0.06 cores |
| disk after 175 000 lines | 3 MB | 20 MB, its write-ahead log included |
| a text search | 6-7 ms | 10-26 ms |
| all 4494 lines | 57 ms | 45 ms |
| searching without Grafana | own page | none |

Loki has no limit by size, so by the rule it is out; it also needs twice the memory.
After the load, the outage test and many big searches, which only VictoriaLogs got, the two were level (125 and 117 MiB).
What VictoriaLogs cannot do: a search finds text with accents only when they are typed; `don hang` does not find
`đơn hàng` (Loki neither). It finds whole words; for a part of a word write `don*` or `~"part"`.

## Files

`install.sh`, `keep-days.sh`, `project.sh`, `backup.sh`, `nightly.sh`, `restore.sh` (`objects.sh` helps backup and restore),
`versions.env`, and the manifests by part. `try/` is only for measuring again: made-up log lines and traces, the
sampler, the search comparison, Loki.
