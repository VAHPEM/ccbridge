"""Temporal's part: one workflow for each job (its id is the job's id), one activity that starts an attempt when nobody has and then watches it.
Only ids, attempt numbers and times go to Temporal."""
import asyncio
import signal
import time
from datetime import timedelta
from pathlib import Path

from temporalio import activity, workflow
from temporalio.client import Client
from temporalio.common import RetryPolicy
from temporalio.service import TLSConfig
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

import job

QUEUE, NAMESPACE, ADDRESS = "jobs", "trial", "127.0.0.1:7233"
KEYS = job.HOME / "keys"
LOOK_S = 2                      # how often a runner is looked at
HEARTBEAT = timedelta(seconds=30)       # a worker that says nothing for so long has lost the activity
MOST = 10                       # attempts of one job


@activity.defn
async def watch(job_id: str, n: int) -> list:
    """Until attempt n is over: [done | died | limit, when it is over]. Safe to repeat and to run twice at once (see job.py)."""
    spawned = 0.0
    while True:
        what, at = job.state(job_id, n)
        if what == "new" and time.monotonic() - spawned > 30:
            await asyncio.to_thread(job.spawn, job_id, n)
            spawned = time.monotonic()
        elif what not in ("new", "runs"):
            if what == "died":
                job.append(job.NOTICED, "noticed", job_id, n, f"{time.time():.3f}")
            return [what, at]
        activity.heartbeat()
        await asyncio.sleep(LOOK_S)


@workflow.defn
class Supervise:
    @workflow.run
    async def run(self, job_id: str) -> int:
        for n in range(1, MOST + 1):
            what, at = await workflow.execute_activity(
                watch, args=[job_id, n], start_to_close_timeout=timedelta(days=7), heartbeat_timeout=HEARTBEAT,
                retry_policy=RetryPolicy(initial_interval=timedelta(seconds=1), maximum_interval=timedelta(seconds=10)))
            if what == "done":
                return n
            if what == "limit":
                await workflow.sleep(max(0.0, at - workflow.time()) + 1)
        raise RuntimeError("too many attempts")


def tls(keys=KEYS, cert="worker"):
    return TLSConfig(server_root_ca_cert=(Path(keys) / "callers.pem").read_bytes(), domain="temporal",
                     client_cert=(Path(keys) / f"{cert}.pem").read_bytes() if cert else None,
                     client_private_key=(Path(keys) / f"{cert}.key").read_bytes() if cert else None)


async def main():
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    client = await Client.connect(ADDRESS, namespace=NAMESPACE, tls=tls())
    async with Worker(client, task_queue=QUEUE, workflows=[Supervise], activities=[watch], max_concurrent_activities=200,
                      workflow_runner=UnsandboxedWorkflowRunner()):
        await stop.wait()


if __name__ == "__main__":
    asyncio.run(main())
