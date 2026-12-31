"""The cases, in the machine, as root: `drive.py STEP`. Each run becomes one line of /root/out/CASE.jsonl at once, passed or not; nothing is
tried a second time. The proof is `starts.log` and `ends.log` of the fake job. The host does the resets between two steps."""
import asyncio
import collections
import contextlib
import json
import os
import pwd
import random
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, "/opt/trial")
from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest, RegisterNamespaceRequest  # noqa: E402
from temporalio.client import Client, WorkflowExecutionStatus  # noqa: E402
from temporalio.common import WorkflowIDReusePolicy  # noqa: E402
from temporalio.exceptions import WorkflowAlreadyStartedError  # noqa: E402
from temporalio.service import RPCError, RPCStatusCode  # noqa: E402

import job  # noqa: E402
import spin  # noqa: E402
import worker  # noqa: E402

OUT = Path("/root/out")
TRIAL = pwd.getpwnam("trial")
DOWN = (RPCError, RuntimeError)         # no answer; the second: the first connection of a client could not be made
rnd = random.Random(20261231)           # the moments differ from job to job and are the same in every trial


def sh(*argv, check=True):
    return subprocess.run(argv, check=check, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, timeout=600).stdout.strip()


def say(text):
    print(f"{time.strftime('%H:%M:%S')} {text}", flush=True)


def record(case, what, ok, numbers, evidence):
    OUT.mkdir(exist_ok=True)
    line = {"run": what, "ok": bool(ok), "numbers": numbers, "evidence": evidence}
    say(json.dumps(line))
    job.append(OUT / f"{case}.jsonl", json.dumps(line))


@contextlib.contextmanager
def as_trial():
    os.setegid(TRIAL.pw_gid)
    os.seteuid(TRIAL.pw_uid)
    try:
        yield
    finally:
        os.seteuid(0)
        os.setegid(0)


# --- jobs ------------------------------------------------------------------------------------------------------------------
async def connect(namespace=worker.NAMESPACE):
    return await Client.connect(worker.ADDRESS, namespace=namespace, tls=worker.tls(), lazy=True)


async def submit(client, job_id, delay=0, tries=None):
    """Asks until the server has it: the same id is never taken twice. In ccbridge the table's row would be what is asked for again."""
    while True:
        try:
            await client.start_workflow(worker.Supervise.run, job_id, id=job_id, task_queue=worker.QUEUE, start_delay=timedelta(seconds=delay) or None,
                                        id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE, rpc_timeout=timedelta(seconds=10))
            return
        except WorkflowAlreadyStartedError:
            return
        except DOWN:
            if tries is not None:
                tries[job_id] += 1
            await asyncio.sleep(1)


def create(job_id, seconds, limits=()):
    with as_trial():
        job.create(job_id, seconds, limits)
    return job_id


def lines(path):
    """{job id: [(attempt, time, the last words)]}"""
    out = collections.defaultdict(list)
    if path.exists():
        for ln in path.read_text().splitlines():
            w = ln.split()
            out[w[1]].append((int(w[2]), float(w[3]), w[4:]))
    return out


def finished(ids):
    ends = lines(job.ENDS)
    return [i for i in ids if any(w[0] == "done" for _, _, w in ends[i])]


async def until(what, limit, step=1.0):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if what():
            return True
        await asyncio.sleep(step)
    return False


def judge(ids, broken):
    """`broken`: how often each job was interrupted. Right = each attempt started once, one end, the last attempt is the one after the interruptions."""
    starts, ends = lines(job.STARTS), lines(job.ENDS)
    lost, doubled, wrong = [], [], []
    for i in ids:
        nums = [n for n, _, _ in starts[i]]
        done = [w for _, _, w in ends[i] if w[0] == "done"]
        if not done:
            lost.append(i)
        if len(nums) != len(set(nums)) or len(done) > 1:
            doubled.append(i)
        elif done and max(nums, default=0) != 1 + broken.get(i, 0):
            wrong.append(f"{i}: {max(nums, default=0)} attempts, {broken.get(i, 0)} interruptions")
    numbers = {"jobs": len(ids), "interrupted": sum(broken.values()), "starts": sum(len(starts[i]) for i in ids),
               "ended": len(ids) - len(lost), "lost": len(lost), "doubled": len(doubled), "wrong_attempts": len(wrong)}
    return not (lost or doubled or wrong), numbers, "; ".join(wrong[:3] + [f"lost {i}" for i in lost[:3]] + [f"doubled {i}" for i in doubled[:3]])


async def settle(client, ids, limit, broken, quiet=15):
    """Waits for the end of all, then for a late second start, then judges. Also: how many workflows are still open though the job has ended."""
    await until(lambda: len(finished(ids)) == len(ids), limit)
    await asyncio.sleep(quiet)
    ok, numbers, words = judge(ids, broken)
    still = 0
    for i in ids:
        try:
            d = await client.get_workflow_handle(i).describe(rpc_timeout=timedelta(seconds=30))
            still += d.status != WorkflowExecutionStatus.COMPLETED
        except DOWN as e:
            still += 1
            words = words or f"describe: {str(e)[:100]}"
    numbers["workflows_not_completed"] = still
    return ok and not still, numbers, words or "starts.log and ends.log: every attempt once, one end for each job"


def kill_runner(job_id):
    """SIGKILL to the runner of the newest attempt. -> (attempt, time)"""
    r = job.read(job.JOBS / job_id / "runner.json")
    os.kill(r["pid"], 9)
    return r["attempt"], time.time()


def spread(values):
    v = sorted(values)
    return {"min": round(v[0], 1), "median": round(statistics.median(v), 1), "max": round(v[-1], 1)} if v else {}


async def running(ids, limit=300):
    return await until(lambda: all(lines(job.STARTS)[i] for i in ids), limit, 0.5)


async def killer(ids, moments, rounds=1):
    """Each job's runner is killed so many seconds after its start line. -> {job: [(attempt, time)]}"""
    out = collections.defaultdict(list)

    async def one(i, after):
        for n in range(1, rounds + 1):
            if not await until(lambda: any(a == n for a, _, _ in lines(job.STARTS)[i]), 600, 0.2):
                return
            await asyncio.sleep(max(0.0, next(t for a, t, _ in lines(job.STARTS)[i] if a == n) + after - time.time()))
            out[i].append(kill_runner(i))
    await asyncio.gather(*(one(i, m) for i, m in zip(ids, moments)))
    return out


def times(kills):
    """From the kill until it was noticed, and until the next attempt had started."""
    seen, starts = lines(job.NOTICED), lines(job.STARTS)
    a = [min(t for m, t, _ in seen[i] if m == n) - at for i, ks in kills.items() for n, at in ks if any(m == n for m, _, _ in seen[i])]
    b = [t - at for i, ks in kills.items() for n, at in ks for m, t, _ in starts[i] if m == n + 1]
    return {"noticed_after_s": spread(a), "continued_after_s": spread(b)}


# --- the cases ---------------------------------------------------------------------------------------------------------------
async def namespace():
    client = await connect()
    end = time.monotonic() + 900
    while True:
        try:
            await client.workflow_service.register_namespace(RegisterNamespaceRequest(
                namespace=worker.NAMESPACE, workflow_execution_retention_period=timedelta(days=3)), timeout=timedelta(seconds=20))
        except DOWN as e:
            if getattr(e, "status", None) != RPCStatusCode.ALREADY_EXISTS:
                if time.monotonic() > end:
                    raise
                await asyncio.sleep(3)
                continue
        with contextlib.suppress(*DOWN):
            await client.workflow_service.describe_namespace(DescribeNamespaceRequest(namespace=worker.NAMESPACE), timeout=timedelta(seconds=20))
            await asyncio.sleep(15)                         # the server's own cache of namespaces
            return
        await asyncio.sleep(3)


def sql(db, statement):
    return sh("sh", "/root/trial/sql.sh", db, statement)


def pg_pid():
    return int(sh("docker", "inspect", "-f", "{{.State.Pid}}", "pg") or 0)


async def database():
    client, ids = await connect(), [create(f"db-{i}", 5) for i in range(5)]
    for i in ids:
        await submit(client, i)
    ok, numbers, words = await settle(client, ids, 600, {})
    net = Path(f"/proc/{pg_pid()}/net")
    tcp = sum(len((net / f).read_text().splitlines()) - 1 for f in ("tcp", "tcp6") if (net / f).exists())
    version = sql("postgres", "show server_version")
    listen = sql("postgres", "show listen_addresses")
    db_rows = sql("t4_temporal", "select count(*) from pg_stat_activity where usename = 'temporal' and client_addr is null")
    tables = int(sql("t4_temporal", "select count(*) from information_schema.tables where table_schema = 'public'"))
    versions = {p: sql(f"t4_{p}", "select curr_version from schema_version") for p in ("temporal", "visibility")}
    # the plain way, as documented: the folder in connectAddr
    env = dict(os.environ, SQL_PASSWORD=Path("/root/pgpass").read_text().strip())
    plain = subprocess.run(["./temporal-sql-tool", "--plugin", "postgres12_pgx", "--ep", "/run/pgtrial", "--port", "5432", "--user", "temporal", "--db",
                            "t4_temporal", "update-schema", "--schema-name", "postgresql/v12/temporal"], cwd="/opt/temporal", env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    numbers.update(postgres=version, temporal=sh("/opt/temporal/temporal-server", "--version").split()[-1], tcp_sockets_of_postgres=tcp,
                   connections_over_the_socket=int(db_rows), tables=tables, schema=versions, folder_as_address_exit=plain.returncode,
                   btree_gin=sql("t4_visibility", "select count(*) from pg_extension where extname = 'btree_gin'") == "1")
    record("database", "PostgreSQL 18 over the socket", ok and tcp == 0 and listen == "" and int(db_rows) > 0 and version.startswith("18."), numbers,
           words + "; container without a network, listen_addresses empty; the socket's folder as `connectAttributes.host`. The folder as the address: "
           + ("works" if plain.returncode == 0 else "fails: " + (plain.stderr or plain.stdout).strip().splitlines()[-1][-250:]))


async def runner():
    client = await connect()
    ids = [create(f"kill-{i}", 45) for i in range(24)]
    moments = [round(40 * i / 23 + rnd.random(), 1) for i in range(24)]
    task = asyncio.create_task(killer(ids, moments))
    await asyncio.gather(*(submit(client, i) for i in ids))
    kills = await task
    ok, numbers, words = await settle(client, ids, 900, {i: len(k) for i, k in kills.items()})
    record("runner", "24 jobs of 45 s, each runner killed once, 0 to 41 s after its start", ok and len(kills) == 24, {**numbers, **times(kills)}, words)

    ids = [create(f"twice-{i}", 45) for i in range(8)]      # an attempt goes on where the last one stopped: 2 x 18 s stay below 45
    task = asyncio.create_task(killer(ids, [rnd.uniform(0, 18) for _ in ids], 2))
    await asyncio.gather(*(submit(client, i) for i in ids))
    kills = await task
    ok, numbers, words = await settle(client, ids, 900, {i: len(k) for i, k in kills.items()})
    record("runner", "8 jobs, the runner killed in two attempts one after the other", ok and numbers["interrupted"] == 16, {**numbers, **times(kills)}, words)

    ids = [create(f"alone-{i}", 60) for i in range(6)]
    await asyncio.gather(*(submit(client, i) for i in ids))
    await running(ids)
    sh("systemctl", "stop", "trial-worker@1")
    kills = {i: [kill_runner(i)] for i in ids}
    await asyncio.sleep(60)
    sh("systemctl", "start", "trial-worker@1")
    ok, numbers, words = await settle(client, ids, 900, {i: 1 for i in ids})
    record("runner", "6 runners killed while Temporal's worker was off for 60 s", ok, {**numbers, **times(kills)}, words)

    ids = [create(f"claim-{i}", 5) for i in range(10)]          # our claim alone, without Temporal
    with ThreadPoolExecutor(50) as pool:
        list(pool.map(spawn_as_trial, [i for i in ids for _ in range(5)]))
    await until(lambda: len(finished(ids)) == len(ids), 300)
    await asyncio.sleep(25)
    ok, numbers, words = judge(ids, {})
    record("runner", "our claim alone: 10 jobs, attempt 1 of each started by 5 callers at once", ok, {**numbers, "calls": 50}, words or "one start each")


def spawn_as_trial(job_id):
    subprocess.run(["runuser", "-u", "trial", "--", "/opt/venv/bin/python", "-c",
                    f"import sys; sys.path.insert(0, '/opt/trial'); import job; job.spawn({job_id!r}, 1)"], check=True, cwd="/", timeout=300)


async def healthy(limit=900):
    """Seconds until the server answers again (a query that needs the database)."""
    client, t = await connect(), time.monotonic()
    while time.monotonic() - t < limit:
        with contextlib.suppress(*DOWN):
            await client.count_workflows("WorkflowId = 'nobody'", rpc_timeout=timedelta(seconds=5))
            return round(time.monotonic() - t, 1)
        await asyncio.sleep(0.5)
    raise RuntimeError("the server did not come back")


async def servers():
    client = await connect()
    for number, (who, away) in enumerate([("temporal", 0), ("postgres", 0)] * 3 + [("temporal", 300), ("postgres", 300)]):
        ids = [create(f"srv{number}-{i}", rnd.randint(8, 40)) for i in range(26)]
        tries = collections.Counter()

        async def later(i, wait):
            await asyncio.sleep(wait)
            await submit(client, i, tries=tries)
        t0 = time.monotonic()
        tasks = [asyncio.create_task(later(i, k * 1.5)) for k, i in enumerate(ids)]
        await asyncio.sleep(12 + 4 * (number // 2))

        def alive():
            done, starts = set(finished(ids)), lines(job.STARTS)
            return [i for i in ids if starts[i] and i not in done]
        await until(lambda: len(alive()) >= 4, 120)             # a kill with no job running would show nothing
        live, second = alive(), round(time.monotonic() - t0)
        done_before, struck, kills = len(finished(ids)), time.time(), {}
        if who == "temporal":
            sh("systemctl", "kill", "-s", "KILL", "--kill-whom=main", "temporal")
            if away:
                sh("systemctl", "stop", "temporal")
        else:
            if away:
                sh("docker", "update", "--restart=no", "pg")
            os.kill(pg_pid(), 9)
        if away:
            for i in alive()[-4:]:                                  # and four runners die while nobody can be told
                with contextlib.suppress(ProcessLookupError):
                    kills[i] = [kill_runner(i)]
            await asyncio.sleep(max(0, struck + away - time.time()))
            if who == "temporal":
                sh("systemctl", "start", "temporal")
            else:
                sh("docker", "update", "--restart=unless-stopped", "pg")
                sh("docker", "start", "pg")
        back = await healthy()
        await asyncio.gather(*tasks)
        ok, numbers, words = await settle(client, ids, 1200, {i: 1 for i in kills}, 35)
        numbers.update(times(kills) if kills else {}, away_s=away, answers_again_after_s=back, submissions_repeated=len(tries),
                       running_at_the_kill=len(live), ended_before=done_before, whole_run_s=round(time.monotonic() - t0))
        record("servers", f"kill -9 of {who}, " + (f"away for {away} s, four runners killed meanwhile" if away else f"at second {second}, "
                                                   "restarted by the machine"), ok and len(live) > 0 and (not away or len(kills) == 4), numbers, words)


async def attempts(client, ids):
    """Which attempt of the activity Temporal is at, for each job."""
    out = []
    for i in ids:
        d = await client.get_workflow_handle(i).describe(rpc_timeout=timedelta(seconds=30))
        out += [p.attempt for p in d.raw_description.pending_activities]
    return out


def pids(ids):
    return {i: job.read(job.JOBS / i / "runner.json")["pid"] for i in ids}


async def worker_case():
    client = await connect()
    for number, how in enumerate(["restart", "restart", "kill -9"]):
        ids = [create(f"wrk{number}-{i}", 100) for i in range(6)]
        await asyncio.gather(*(submit(client, i) for i in ids))
        await running(ids)
        await asyncio.sleep(10)
        was = pids(ids)
        if how == "restart":
            sh("systemctl", "restart", "trial-worker@1")
        else:
            sh("systemctl", "kill", "-s", "KILL", "--kill-whom=main", "trial-worker@1")
        await asyncio.sleep(20)
        same = pids(ids) == was and all(os.path.exists(f"/proc/{p}") for p in was.values())
        ok, numbers, words = await settle(client, ids, 900, {}, 35)
        record("worker", f"{how} of the worker while 6 jobs run", ok and same, {**numbers, "same_runner": same}, words)
    for number, (second, burst) in enumerate([(False, False), (True, False), (True, True), (False, True)]):
        ids = [create(f"frz{number}-{i}", 200) for i in range(20 if burst else 8)]
        main = int(sh("systemctl", "show", "-p", "MainPID", "--value", "trial-worker@1"))
        sending = asyncio.gather(*(submit(client, i) for i in ids))
        if burst:                                           # it freezes in the middle of its starts
            await until(lambda: any(lines(job.STARTS)[i] for i in ids), 300, 0.05)
        else:
            await sending
            await running(ids)
            await asyncio.sleep(5)
        os.kill(main, 19)
        t, at_freeze = time.monotonic(), sum(bool(lines(job.STARTS)[i]) for i in ids)
        if second:
            sh("systemctl", "start", "trial-worker@2")
        await sending
        kills = {}
        if second and not burst:
            await asyncio.sleep(50)
            kills = {i: [kill_runner(i)] for i in ids[:3]}      # the second worker continues them while the first one sleeps
        await asyncio.sleep(max(0, 120 - (time.monotonic() - t)))
        seen = await attempts(client, ids)
        os.kill(main, 18)
        frozen = round(time.monotonic() - t)
        ok, numbers, words = await settle(client, ids, 1200, {i: 1 for i in kills}, 45)
        if second:
            sh("systemctl", "stop", "trial-worker@2")
        timed_out = sum(a > 1 for a in seen)
        numbers.update(times(kills) if kills else {}, frozen_s=frozen, activity_attempts_timed_out=timed_out, started_at_the_freeze=at_freeze)
        record("worker", f"frozen for 2 minutes, {'in the middle of 20 starts' if burst else '8 jobs run'}, {'a second worker takes over' if second else 'no other worker'}"
               + (", three runners killed meanwhile" if kills else ""), ok and timed_out > 0, numbers, words)


def plan(name, value=None):
    p = OUT / f"plan-{name}.json"
    OUT.mkdir(exist_ok=True)
    if value is not None:
        job.write(p, value)
    return job.read(p)


async def reboot_before(number):
    client, now = await connect(), time.time()
    run = [create(f"rb{number}-run{i}", 60 + 10 * i) for i in range(10)]
    limit = [create(f"rb{number}-lim{i}", 10, [now + 600 + 5 * i]) for i in range(5)]
    wait = [create(f"rb{number}-wait{i}", 10) for i in range(5)]
    await asyncio.gather(*(submit(client, i) for i in run + limit), *(submit(client, i, 400) for i in wait))
    await running(run)
    await until(lambda: all(lines(job.ENDS)[i] for i in limit), 300)
    late = [create(f"rb{number}-late{i}", 20) for i in range(5)]
    plan(f"reboot{number}", {"run": run, "limit": limit, "wait": wait, "late": late, "at": time.time()})
    await asyncio.sleep(3 + 9 * number)
    await asyncio.gather(*(submit(client, i) for i in late))    # the machine goes down a moment after these were taken


def first_login():
    rows = sh("journalctl", "-b", "-u", "ssh.service", "-u", "ssh.socket", "-u", "sshd.service", "-o", "short-unix", "--no-pager", check=False).splitlines()
    return min([float(r.split()[0]) for r in rows if "Accepted" in r], default=time.time())


async def reboot_after(number):
    client, p = await connect(), plan(f"reboot{number}")
    ids, now_boot = p["run"] + p["limit"] + p["wait"] + p["late"], job.boot()
    await healthy()
    starts, ends = lines(job.STARTS), lines(job.ENDS)
    broken, half = {}, 0
    for i in ids:                                           # begun in the boot before, and no end of that attempt
        old = [n for n, _, w in starts[i] if w[0] != now_boot]
        broken[i] = sum(not any(m == n for m, _, _ in ends[i]) for n in old) + (i in p["limit"])
        if not starts[i] and (job.JOBS / i / "claim-1").exists():
            broken[i], half = broken[i] + 1, half + 1       # the machine went down between the claim and the start line
    up = time.time() - float(Path("/proc/uptime").read_text().split()[0])
    login = first_login()
    # still waiting = in the boot before, the attempt that ended at the limit and no other; of a job not yet due, nothing at all
    waited = [i for i in p["limit"] if [n for n, _, w in starts[i] if w[0] != now_boot] == [1] and any(m == 1 and w[0] == "limit" for m, _, w in ends[i])]
    waited += [i for i in p["wait"] if not broken[i] and all(w[0] == now_boot for _, _, w in starts[i])]
    ok, numbers, words = await settle(client, ids, 1500, broken, 35)
    starts = lines(job.STARTS)
    first = [min(t for _, t, w in starts[i] if w[0] == now_boot) for i in p["run"] if any(w[0] == now_boot for _, _, w in starts[i])]
    cut = [i for i in p["run"] if broken[i]]
    numbers.update(running_at_the_reset=len(cut), waiting_at_the_reset=len(waited), just_submitted=len(p["late"]), claimed_but_not_started=half,
                   continued_after_boot_s=spread([t - up for t in first]), login_after_boot_s=round(login - up),
                   continued_before_any_login=sum(t < login for t in first))
    record("reboot", f"hard reset {number}: running, waiting for a limit, not yet due, just submitted",
           ok and len(cut) >= 5 and len(waited) == len(p["limit"] + p["wait"]) and numbers["continued_before_any_login"] == len(cut), numbers, words)


async def limit_on():
    client, now = await connect(), time.time()
    due = {create(f"lim-{i}", 10, [now + 60 + 12 * i]): now + 60 + 12 * i for i in range(10)}
    await asyncio.gather(*(submit(client, i) for i in due))
    await limit_judge(client, due, "10 jobs, the machine stays on")


async def limit_judge(client, due, what, extra=None):
    ok, numbers, words = await settle(client, list(due), 1800, {i: 1 for i in due}, 35)
    starts = lines(job.STARTS)
    after = [t - due[i] for i in due for n, t, _ in starts[i] if n == 2]
    numbers.update(started_before_T=sum(a < 0 for a in after), continued_after_T_s=spread(after), **(extra or {}))
    record("limit", what, ok and len(after) == len(due) and not numbers["started_before_T"], numbers, words)


async def limit_off_before(number):
    client, now = await connect(), time.time()
    due = {create(f"off{number}-{i}", 6, [now + t]): now + t for i, t in enumerate([200 + 4 * k for k in range(8)] + [1100, 1110, 1120])}
    await asyncio.gather(*(submit(client, i) for i in due))
    await until(lambda: all(lines(job.ENDS)[i] for i in due), 180)
    plan(f"limit{number}", {"due": due, "off": time.time(), "over": now + 230})


async def limit_off_after(number):
    client, p = await connect(), plan(f"limit{number}")
    up = time.time() - float(Path("/proc/uptime").read_text().split()[0])
    await healthy()
    passed = sum(p["off"] < t < up for t in p["due"].values())
    await limit_judge(client, p["due"], f"off {number}: 11 jobs, the machine is off when {passed} of the limits end",
                      {"over_while_off": passed, "off_for_s": round(up - p["off"])})


# --- cost ----------------------------------------------------------------------------------------------------------------------
def groups():
    pg = sh("docker", "inspect", "-f", "{{.Id}}", "pg")
    base = Path("/sys/fs/cgroup/system.slice")
    w = sh("systemctl", "show", "-p", "ControlGroup", "--value", "trial-worker@1")
    return {"temporal": base / "temporal.service", "worker": Path("/sys/fs/cgroup" + w), "postgres": base / f"docker-{pg}.scope"}


def snapshot(which):
    out = {"t": time.time(), "calls": int(sql("postgres", "select coalesce(sum(calls), 0)::bigint from pg_stat_statements")),
           "wal": int(sql("postgres", "select pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0')::bigint"))}
    for name, g in groups().items():
        if name in which:
            stat = dict(ln.split() for ln in (g / "cpu.stat").read_text().splitlines())
            mem = dict(ln.split() for ln in (g / "memory.stat").read_text().splitlines())
            out[name] = (int(stat["usage_usec"]) / 1e6, int(mem["anon"]) / 1e6, (int(mem["anon"]) + int(mem["file"])) / 1e6)
    return out


async def idle(seconds, which):
    await asyncio.sleep(300)                                # what a start costs is over
    a, peak = snapshot(which), collections.defaultdict(float)
    while time.time() - a["t"] < seconds:
        await asyncio.sleep(30)
        for name, g in groups().items():
            if name in which:
                peak[name] = max(peak[name], int(dict(ln.split() for ln in (g / "memory.stat").read_text().splitlines())["anon"]) / 1e6)
    b = snapshot(which)
    s = b["t"] - a["t"]
    day = 86400 / s
    return {"minutes": round(s / 60, 1), "calls_per_s": round((b["calls"] - a["calls"]) / s, 1),
            "wal_mb_per_day_extrapolated": round((b["wal"] - a["wal"]) * day / 1e6),
            **{f"{n}_cpu_s_per_day_extrapolated": round((b[n][0] - a[n][0]) * day) for n in which},
            **{f"{n}_memory_mb": round(b[n][1]) for n in which}, **{f"{n}_memory_peak_mb": round(peak[n]) for n in which},
            **{f"{n}_memory_with_files_mb": round(b[n][2]) for n in which}}


def size(n):
    return sum(int(sql("postgres", f"select pg_database_size('t{n}_{p}')")) for p in ("temporal", "visibility")) / 1e6


async def cost():
    everything = ("temporal", "worker", "postgres")
    sh("systemctl", "stop", "trial-worker@1", "temporal")
    numbers = await idle(600, ("postgres",))
    record("cost", "PostgreSQL alone, for comparison", True, {**numbers, "loop_s": spin.seconds()}, "Temporal and its worker are off")
    for n in (4, 512):
        Path("/etc/temporal/current").write_text(f"SHARDS=s{n}\n")
        sh("systemctl", "start", "temporal")
        await namespace()
        sh("systemctl", "start", "trial-worker@1")
        numbers = await idle(1800, everything)
        shards = int(sql(f"t{n}_temporal", "select count(*) from shards"))
        record("cost", f"idle with {n} shards", numbers["minutes"] >= 30 and shards == n, {"shards": shards, **numbers},
               "one server process, one worker, no job; processor time from the control groups, calls from pg_stat_statements")
        if n == 4:
            client, before, w0, t = await connect(), size(n), snapshot(everything), time.time()
            ids = [create(f"many-{i}", 1) for i in range(1000)]
            gate = asyncio.Semaphore(20)

            async def one(i):
                async with gate:
                    await submit(client, i)
            await asyncio.gather(*(one(i) for i in ids))
            ok, numbers, words = await settle(client, ids, 5400, {}, 60)
            w1, after = snapshot(everything), size(n)
            sql("t4_temporal", "vacuum full")
            sql("t4_visibility", "vacuum full")
            record("cost", "1,000 finished jobs", ok, {**numbers, "disk_before_mb": round(before, 1), "disk_after_mb": round(after, 1), "disk_after_vacuum_full_mb": round(size(n), 1),
                                                      "wal_mb": round((w1["wal"] - w0["wal"]) / 1e6), "calls": w1["calls"] - w0["calls"],
                                                      "seconds": round(time.time() - t)}, words)
        sh("systemctl", "stop", "trial-worker@1", "temporal")
    Path("/etc/temporal/current").write_text("SHARDS=s4\n")
    sh("systemctl", "start", "temporal", "trial-worker@1")


def main(step, *args):
    todo = {"worker": worker_case}.get(step) or globals()[step.replace("-", "_")]
    asyncio.run(todo(*(int(a) for a in args)))


if __name__ == "__main__":
    main(*sys.argv[1:])
