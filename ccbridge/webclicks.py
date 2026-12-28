# -*- coding: utf-8 -*-
"""A click on a task, a plan or a run's steps (`/api/task|plan|run/<id>.json`, `webapi.route`) is answered without standing behind the pages
that are made by the clock. Config `store` off: as ever, each request makes its page itself.

- **One look for each person** (`Look`): what the Plans page tells of all tasks (`webplans.Facts`), with the jobs' records and the decisions books
  it needs, made in the same page of the store as that person's runs.json (`look_with`) and so as old as that one. A click's page is made from it on the request's own thread; the store is not
  asked. It is replaced as a whole, never changed. One of other tasks than this person may see now (`sight`: one was hidden, deleted,
  made private or added; or another repository is closed to them now), or older than `LIMIT` s, is not used: that click waits for a
  new one (`_fresh`), which the clicks after it share. Looks are made on a thread of their own (`boardpages.LOOKS`).
- **The Map** of today (`map_page`) is made on its own thread, for a person whose looks are being made: again behind the look that finds it older
  than `RENEW` s. It is given under the same two conditions as a look; any other range, and one that is too old, is made at the click.
- **Files are read at the click**, each by its own time and size: a run's graph.json, findings.json, the last writes of a job that died.
- **git** is not waited for (`webplans_git.soon`): the page gets `changes: {pending}` and asks again; a page kept for an
  outage gets what git said since.
- **Whose page it is** the store says at each click, before anything else, in one question on a thread of its own (`boardpages.CLICKS`):
  somebody else's private one is 403, a hidden or deleted one 404, whatever the look still has. When the store cannot say it, the look is not used: `boardpages.answer` then gives this person's last page or 503."""
import copy
import json
import sys
import threading
import time
from pathlib import Path

from . import boardpages, boardrows, config, tasks, webpeople, webplans, webplans_git, webwriter

LIMIT = 2.8                       # s from the beginning of a look to a page made from it: with that page's time under 3 s
IDLE = 60.0                       # s: a look nobody renewed is thrown away
RENEW, TODAY = 1.4, "range=today"
_looks, _guard = {}, threading.Lock()          # (runs root, person, home) -> (begun (monotonic), its Look)
_maps = {}                                     # the same key -> (begun, its sight, the body of the Map of today, the web folder)


class Look(webplans.Facts):
    """`Facts` that hold what they need of the store: any thread may read them."""
    changes = staticmethod(webplans_git.soon)

    def __init__(self, root, person, body):
        self.sight = boardrows.sight()            # first: never newer than what is read
        super().__init__(root, person=person, body=body)
        ids = [j for d in self.data.values() for j in d.get("jobs") or () if isinstance(j, str)]
        read = boardrows.meta_reader(ids, str(config.jobs_dir()))
        self.meta = {j: read(j) for j in ids}.get
        self.log = {t: boardrows.log(t) for t in self.of_task}.get
        self.shown = {o: super(Look, self).shown(o) for o in {webplans._s(d.get("owner")) for d in self.data.values()}}.get

    def at(self, now):
        f = copy.copy(self)
        f.now = now
        return f


def _key(root, person):
    return str(root), person, str(config.home())


def look_with(root, person, make):
    """`make()`, this person's runs.json; the look with it. Without the one there is not the other."""
    if not (tasks.on() and webwriter.ENABLED):
        return make()
    key, began, look = _key(root, person), time.monotonic(), None
    try:
        with webpeople.viewing(person), boardrows.page():      # raises when the store failed anywhere in it: never a look with rows missing
            boardrows.sight()                     # kept in the page: the look's, not newer than this body
            body = make()
            try:
                look = Look(root, person, body)
            except Exception as e:  # noqa: BLE001 - runs.json goes out; a click makes its page itself
                print(f"the look for clicks failed: {type(e).__name__}: {' '.join(str(e).split())[:200]}", file=sys.stderr, flush=True)
        return body
    except BaseException:
        look = None
        raise
    finally:
        _hold(key, began, look)
        if look is not None:
            _renew(root, person)


def _hold(key, began, look):
    with _guard:
        for k in [k for k, (at, _l) in _looks.items() if began - at > IDLE or k == key]:
            del _looks[k]
        if look is not None:
            _looks[key] = began, look


def _fresh(root, person):
    """A look made now, for this click and those that come while it is made. Raises when the store did not answer: then the old one stays closed.
    With a runs.json of its own: the writer's last one may be as old as the look that was refused."""
    from . import webapi                          # late: it imports this module
    def make():
        began, _kept = time.monotonic(), boardrows.sight()      # as in `look_with`
        return began, Look(root, person, webapi.build_runs(root, person))
    began, look = boardpages.run(make, ("look", str(root)), boardpages.LOOKS)
    if webwriter.ENABLED:
        _hold(_key(root, person), began, look)
    return look.at(time.time())


def look_of(root, person, sight):
    """The look for `person` when it is young enough and of the tasks they may see now, else None."""
    if not webwriter.ENABLED:
        return None
    with _guard:
        began, look = _looks.get(_key(root, person)) or (0.0, None)
    return look.at(time.time()) if look is not None and look.sight == sight and time.monotonic() - began <= LIMIT else None


def forget():
    with _guard:
        _looks.clear()
        _maps.clear()


def answer(root, path, person, rid):
    """(status, body, headers) of the page `path` of `rid` for `person`."""
    from . import webapi                          # late: it imports this module
    key, kind = (str(root), path), path.split("/")[2]
    try:                                          # a store that is silent costs what a page's limit allows
        where, sight = boardpages.run(lambda: webpeople.place(person, rid), lane=boardpages.CLICKS, page=False)
    except Exception as e:  # noqa: BLE001 - the store is away: nothing is shown that might be private
        why = f"{path[5:]}: the store cannot say whether this is private, so it stays closed: {type(e).__name__}: {e}"
        return 503, json.dumps({"error": why, "store": "down"}, ensure_ascii=False).encode("utf-8"), boardpages.down(e)
    if where == "shut":
        boardpages.drop((person, key))            # the key of `boardpages.answer`
        return 403, b'{"error": "in a private repository of somebody else"}', ()

    def make():
        look = look_of(root, person, sight) if where == "seen" else None
        if where in ("away", "none") and kind != "run":
            return 404, json.dumps({"error": f"no such {kind}"}).encode("utf-8")
        if kind == "run":
            run = look and look.runs.get(rid)
            known = look.data.get(rid) if run else None
            if known and run["kind"] != "plan":
                return webapi.run_graph(root, rid, known)
            return boardpages.run(lambda: webapi.run_graph(root, rid, known), key, boardpages.CLICKS)
        if (look is None or rid not in look.runs) and tasks.on():
            look = _fresh(root, person)
        return webplans.answer(root, path, person, look)
    st, body, sent = boardpages.answer(key, make)
    if kind == "task" and boardpages.AS_OF in dict(sent) and b'"pending": true' in body:       # a kept page: git needs no store
        doc = json.loads(body)
        if isinstance(doc.get("changes"), dict) and doc["changes"].get("pending"):
            doc["changes"] = webplans_git.since(doc["changes"])
            body = json.dumps(doc, ensure_ascii=False).encode("utf-8")
    return st, body, sent


# --- the Map
def _map(root, person, query, web):
    """(status, body) of the Map, made now on its thread; that of today is held for the clicks to come."""
    from . import mapfacts                        # late: only that page needs it
    began, sight = time.monotonic(), boardrows.sight()
    st, body = mapfacts.body(query, web, root)
    if st == 200 and query == TODAY and tasks.on() and webwriter.ENABLED:
        def keep():                               # the rows it is made of are checked at the page's end: held after that
            with _guard:
                for k in [k for k, v in _maps.items() if began - v[0] > IDLE]:
                    del _maps[k]
                _maps[_key(root, person)] = began, sight, body, web
        return st, body, keep
    return st, body, None


def _renew(root, person):
    """The Map of today again, behind the look just made, when it is older than `RENEW` s; nobody waits for it."""
    with _guard:
        began, _sight, _body, web = _maps.get(_key(root, person)) or (0.0, None, None, None)
    if time.monotonic() - began > RENEW:
        def make():
            st, body, keep = _map(root, person, TODAY, web)
            return keep
        with webpeople.viewing(person):
            boardpages.MAP.post(make, ("map ahead", str(root)), then=lambda keep: keep and keep())


def map_page(root, path, query, web, person):
    """(status, body, headers) of `/api/map.json?query`."""
    web = None if web is not None and Path(web) == Path(__file__).resolve().parent / "web" else web
    def make():
        if query == TODAY and tasks.on() and webwriter.ENABLED:
            _where, sight = boardpages.run(lambda: webpeople.place(person, ""), lane=boardpages.CLICKS, page=False)
            with _guard:
                began, saw, body, of = _maps.get(_key(root, person)) or (0.0, None, None, None)
            if body is not None and saw == sight and of == web and time.monotonic() - began <= LIMIT:
                return 200, body
        st, body, keep = boardpages.run(lambda: _map(root, person, query, web), (str(root), f"{path}?{query}"), boardpages.MAP)
        if keep:
            keep()
        return st, body
    return boardpages.answer((str(root), f"{path}?{query}"), make)
