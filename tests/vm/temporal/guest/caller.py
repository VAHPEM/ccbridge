"""`caller.py KIND TARGET`: one caller tries to read, start and stop. Prints {operation: "answered" | the refusal}. Run by access.py, mostly as the
second Linux account. KIND: right | plain | nocert | foreign."""
import asyncio
import json
import sys
from datetime import timedelta

sys.path.insert(0, "/opt/trial")
from temporalio.client import Client  # noqa: E402

import worker  # noqa: E402


async def main(kind, target, address=worker.ADDRESS):
    keys = {"right": (worker.KEYS, "worker"), "nocert": ("/srv/other", None), "foreign": ("/srv/other", "foreign"), "plain": None}[kind]
    tls, out, short = worker.tls(*keys) if keys else False, {}, timedelta(seconds=20)
    client = await Client.connect(address, namespace=worker.NAMESPACE, tls=tls, lazy=True)
    handle = client.get_workflow_handle(target)

    async def listing():
        return [w.id async for w in client.list_workflows("WorkflowId = '" + target + "'", rpc_timeout=short)]
    for name, call in {
            "list": listing,
            "history": lambda: handle.fetch_history(rpc_timeout=short),
            "start": lambda: client.start_workflow("Nothing", id=f"intruder-{kind}", task_queue="nobody", rpc_timeout=short),
            "signal": lambda: handle.signal("hello", rpc_timeout=short),
            "stop": lambda: client.get_workflow_handle(target + "-stop").terminate(rpc_timeout=short)}.items():
        try:
            await call()
            out[name] = "answered"
        except Exception as e:  # noqa: BLE001 - every kind of refusal is a result
            out[name] = f"{type(e).__name__}: {str(e)[:120]}"
    print(json.dumps(out))


asyncio.run(main(*sys.argv[1:]))
