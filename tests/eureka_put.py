# -*- coding: utf-8 -*-
"""What a test puts behind the back of `eureka_store`'s functions, in both settings of config `store`: a REQ's document as it is
(another time, a hand-made record), and a REQ that is gone."""
import json
import shutil

from ccbridge import eureka_store as store, jobs


def put_req(doc):
    """`doc` as the document of its REQ; made when there is none."""
    if not store.on():
        d = store.req_dir(doc["id"])
        d.mkdir(parents=True, exist_ok=True)
        jobs.write_json(d / "req.json", doc)
        return
    from ccbridge import store_eureka
    if not store_eureka.exists("req", doc["id"]):
        store_eureka.create("req", doc)
        return

    def change(d):
        d.clear()
        d.update(doc)
    store_eureka.update("req", doc["id"], change)


def drop_req(rid, db=None):
    """`db`: the test's database (store on): ccbridge itself may not delete a REQ."""
    if not store.on():
        shutil.rmtree(store.req_dir(rid))
        return
    db.admin("DELETE FROM reqs WHERE id = %s", (rid,))


def logged(home):
    """What was said in the log, one line each."""
    if not store.on():
        rows = [json.loads(x) for p in sorted((home / "logs").rglob("*.jsonl")) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
        return [x.get("msg") or x.get("message") or "" for x in rows]
    from ccbridge import store_tasks
    return [r["text"] for r in store_tasks.rows("SELECT text FROM events ORDER BY id")]
