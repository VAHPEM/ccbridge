# -*- coding: utf-8 -*-
"""Both people at work at once, `work.py SECONDS`, and `work.py after` once the machine has started anew. Each person has a thread that does what an
orchestrator and its person do: tasks with questions, reviews, merges, panes, a bare job. Between them, at set times: a pause of one, a Stop all of one, "pause this
person", a restart of the core. At the end all is counted from what the stand-ins wrote down, the store's rows and the core's git copies; no count is
taken from a program's own word that it worked."""
import itertools
import json
import threading
import time
import traceback

from common import MAIL, PEOPLE, SLOW, SRV, WITNESS, Fault, ccb, home, main, result, rows, run, say, wait

GIVEN = ["--model", "sonnet", "--model-why", "the trial's stand-in answers"]
ENDED = ("done", "abandoned")
BOARD = """import json, sys
from ccbridge import boardsock, termauth
login = termauth.new_login(ttl=600)
boardsock.CORE_WAIT *= int(sys.argv[4])              # an emulated machine starts the core as many times slower
st, _, body = boardsock.request(sys.argv[1], sys.argv[2], body=sys.argv[3].encode(), login=login, timeout=120, headers={"Content-Type": "application/json"})
print(json.dumps([st, json.loads(body)]))"""
free = {p: threading.Event() for p in PEOPLE}           # clear: this person is stopped or paused, nothing new is asked
idle = {p: threading.Event() for p in PEOPLE}           # set: this person's thread waits for `free`
seen, faults, lock = {"tasks": {}, "questions": {}, "events": []}, [], threading.Lock()


def note(text):
    say(text)
    with lock:
        seen["events"].append(f"{time.strftime('%H:%M:%S')} {text}")


def board(person, method, path, **doc):
    """A request to the board as that person's app sends it, once. -> (status, JSON). While the core starts anew it is `boardsock.request` that waits."""
    got = run(["/usr/bin/python3", "-c", BOARD, method, path, json.dumps(doc) if doc else "", str(SLOW)], PEOPLE[person], SRV / "app/ccbridge", check=True, limit=180)
    return tuple(json.loads(got.stdout))


def task(tid):
    return rows(f"SELECT state, owner, doc FROM tasks WHERE id = '{tid}'")[0]


def live(person=None):
    """The jobs that run, with their person's id."""
    got = rows("SELECT j.id, j.state, j.task_id, coalesce(j.doc ->> 'person', t.owner, '') AS owner FROM jobs j LEFT JOIN tasks t ON t.id = j.task_id "
               "WHERE j.ended IS NULL AND j.state <> 'queued'")
    return [r for r in got if person in (None, who(r["owner"]))]


def questions():
    return [r["doc"] for r in rows("SELECT doc FROM kv WHERE split_part(key, '/', 2) = 'askq'") if isinstance(r["doc"], dict) and r["doc"].get("id")]


def who(owner):
    return owner.split(":", 1)[0] if ":" in owner else owner if owner in PEOPLE else "ve"


# --- one person -----------------------------------------------------------------------------------------------------------
def new(person, repo, scene, n, *more):
    d = home(person) / "trial"
    run(["mkdir", "-p", d], PEOPLE[person], check=True)
    for name, text in ((f"spec-{n}.md", f"# Task {n} of {person}\nThe stand-in writes one file.\n"), (f"list-{n}.md", f"- [ ] P1: write the file {scene}\n")):
        run(["sh", "-c", 'cat >"$1"', "sh", d / name], PEOPLE[person], data=text, check=True)
    before = {r["id"] for r in rows("SELECT id FROM tasks")}
    title = f"{person} {n} {scene}".strip()
    ccb(person, "task", "new", "--repo", home(person) / "software" / repo, "--spec", d / f"spec-{n}.md", "--checklist", d / f"list-{n}.md", "--worktree", "yes",
        "--title", title, "--kind", "build", *GIVEN, *more, limit=300, check=True)
    tid = next(r["id"] for r in rows("SELECT id, title FROM tasks") if r["id"] not in before and r["title"] == title)
    with lock:
        seen["tasks"][tid] = {"person": person, "repo": repo, "scene": scene}
    return tid


def job_over(person, tid, more=1):
    """`tid` has had `more` jobs at least, and none runs. The orchestrator's `tick` starts what waits."""
    def look():
        if free[person].is_set():
            ccb(person, "tick", "--wait", "3", "--rows", limit=200)
        got = rows(f"SELECT state, ended FROM jobs WHERE task_id = '{tid}'")
        return len([g for g in got if g["ended"]]) >= more and all(g["ended"] for g in got)
    wait(f"the job of {tid}", look, 600)


def merge(person, tid):
    def ask():
        return free[person].wait(1) and ccb(person, "merge", "enqueue", tid, limit=300).returncode == 0 or task(tid)["state"] in ENDED
    wait(f"{tid} is queued", ask, 240, 3)
    looks = itertools.count(1)

    def closed():
        if task(tid)["state"] in ENDED:
            return True
        if next(looks) % 10 == 0:                           # refused for good: said now, not when the time is up
            told = [x for x in ccb(person, "merge", "status").stdout.splitlines() if f" {tid}: merge_" in x]
            if told and "merge_done" not in told[-1]:
                raise Fault(told[-1].strip()[-400:])
        return False
    wait(f"{tid} is merged and closed", closed, 600, 2)


def review(person, tid):
    before = {r["id"] for r in rows("SELECT id FROM tasks")}
    ccb(person, "review", "new", tid, "--model", "opus", "--model-why", "the trial's stand-in answers", "--no-window", limit=300, check=True)
    rid = next(r["id"] for r in rows(f"SELECT id FROM tasks WHERE review_of = '{tid}'") if r["id"] not in before)
    with lock:
        seen["tasks"][rid] = {"person": person, "repo": "", "scene": "review"}
    job_over(person, rid)
    ccb(person, "review", "apply", tid, "--review", rid, "--no-window", limit=300, check=True)
    wait(f"the review {rid} is closed", lambda: task(rid)["state"] in ENDED, 120)


def question(person, n):
    """A question of the person's orchestrator: their page shows it, the other's does not, and they answer it there."""
    other = next(p for p in PEOPLE if p != person)
    ccb(person, "--as", "app:trial", "ask", "new", f"Which way, {person} {n}?", "--option", "left|the one way", "--option", "right|the other way", check=True)
    qid = next(d["id"] for d in questions() if d["text"] == f"Which way, {person} {n}?")
    text = f"Which way, {person} {n}?"
    wait(f"{person}'s page shows the question", lambda: text in json.dumps(board(person, "GET", "/api/runs.json")[1]), 60, 2)
    if text in json.dumps(board(other, "GET", "/api/runs.json")[1]):
        raise Fault(f"{other}'s page shows {person}'s question")
    st, said = board(person, "POST", "/api/term/ask", id=qid, choice=["right"], words="")
    if st != 200:
        raise Fault(f"{person} could not answer in the app: {st} {said}")
    with lock:
        seen["questions"][qid] = person


def pane(person):
    st, doc = board(person, "GET", "/api/term/repos")
    if st != 200:
        raise Fault(f"{person}'s page has no list of repositories: {st} {doc}")
    key = next(r["key"] for r in doc["repos"] if r["name"] == "shared")
    st, doc = board(person, "POST", "/api/term/start", repo=key, pane=1)
    if st != 200:
        raise Fault(f"no pane for {person}: {st} {doc}")
    wait(f"{person}'s pane", lambda: any(w["what"] == "pane" and w["account"] == PEOPLE[person] for w in witnesses()), 60)
    time.sleep(3)
    board(person, "POST", "/api/term/stop", repo=key, pane=1)


def bare(person, n):
    d = home(person) / "trial" / f"bare-{n}"
    run(["mkdir", "-p", d], PEOPLE[person], check=True)
    ccb(person, "run", "--cwd", d, "--prompt", "SLEEP2 say hello", "--title", f"{person} bare {n}", *GIVEN, "--no-window", "--wait", "120", limit=240, check=True)
    got = rows(f"SELECT state FROM jobs WHERE doc ->> 'title' = '{person} bare {n}'")
    if [r["state"] for r in got] != ["done"]:
        raise Fault(f"the bare job of {person} did not end well: {got}")


def settle_reviews(person, tid):
    """The open reviews of a round that was cut: `pause off` starts such a review again, and nobody applies it any more. Given up once its job is over."""
    for rid in [r["id"] for r in rows(f"SELECT id, state FROM tasks WHERE review_of = '{tid}' ORDER BY id") if r["state"] not in ENDED]:
        job_over(person, rid, 0)                            # 0: the cut may have come before its first job
        if task(rid)["state"] not in ENDED:
            ccb(person, "task", "abandon", rid, "--why", "its round was cut", limit=300, check=True)
        say(f"{person}: the review {rid} of the round that was cut is {task(rid)['state']}")


def pick_up(person, tid):
    """The task of a round that was cut: its open reviews are settled, then it is merged when its work is done, else given up."""
    try:
        settle_reviews(person, tid)
        if task(tid)["state"] in ENDED:
            return
        if task(tid)["state"] in ("review", "queued"):
            merge(person, tid)
        else:
            ccb(person, "task", "abandon", tid, "--why", "its round was cut", limit=300, check=True)
        say(f"{person}: {tid} of the round that was cut is {task(tid)['state']}")
    except Exception as e:  # noqa: BLE001 - judged at the end
        with lock:
            faults.append(f"{person}, the round that was cut: {type(e).__name__}: {e}"[:600])


def person_works(person, end):
    own = {"ve": "ccbridge", "bo": "notes"}[person]
    kinds = [("shared", ""), ("shared", "[ask]"), ("shared", "[sleep 20]"), (own, "")]
    n, left = 0, None
    while time.monotonic() < end or left:
        if not free[person].is_set():
            idle[person].set()
            free[person].wait()
            idle[person].clear()
        if left:
            pick_up(person, left)
            left = None
        n += 1
        repo, scene = kinds[(n - 1) % len(kinds)]
        t = time.monotonic()
        tid = None
        try:
            tid = new(person, repo, scene, n)
            job_over(person, tid)
            if scene == "[ask]":
                ccb(person, "answer", tid, "1", f"name-{n}", "--why", "the trial's answer", check=True)
                ccb(person, "task", "continue", tid, limit=300, check=True)
                job_over(person, tid, 2)
            if n % 4 == 1:
                review(person, tid)
                question(person, n)
            if n % 4 == 3:
                pane(person)
                bare(person, n)
            merge(person, tid)
            say(f"{person}: round {n} {repo} {scene} in {time.monotonic() - t:.0f} s")
        except Exception as e:  # noqa: BLE001 - kept and judged at the end; the person goes on
            if not free[person].is_set():
                say(f"{person}: round {n} was cut by what was asked for: {e}")
                left = tid
                continue
            with lock:
                faults.append(f"{person} round {n}: {type(e).__name__}: {e}"[:600])
            say(f"FAULT {person} round {n}\n{traceback.format_exc()}")
            time.sleep(2)
    with lock:
        seen[f"rounds_{person}"] = n


# --- between them ------------------------------------------------------------------------------------------------------------
def slow_task(person, n, seconds=300):
    """A task whose job runs until it is stopped, or for that long."""
    tid = new(person, "shared", f"[sleep {seconds}]", n)
    wait(f"{tid} runs", lambda: ccb(person, "tick", "--wait", "1", "--rows", limit=200) and [r for r in live() if r["task_id"] == tid], 180)
    return tid


def held(person, stop, go, what):
    """`person` is held by `stop` and let go by `go`; the other's running job must not end by it."""
    other = next(p for p in PEOPLE if p != person)
    mine, theirs = slow_task(person, f"{what}-own"), slow_task(other, f"{what}-other")
    free[person].clear()
    note(f"{what} of {person}")
    stop()
    if what != "pause this person":                         # who is shut out keeps the jobs that run
        wait(f"{what}: {person}'s jobs end", lambda: not live(person), 240)
    if not any(r["task_id"] == theirs for r in live()):
        raise Fault(f"{what} of {person} ended the job of {other}")
    before = len(rows("SELECT id FROM jobs WHERE state <> 'queued'"))
    ccb(person, "tick", "--wait", "1", "--rows", limit=200)
    time.sleep(5)
    if what != "pause this person" and live(person):
        raise Fault(f"a job of {person} started during the {what}")
    go()
    note(f"{what} of {person} is over ({before} jobs until then)")
    free[person].set()
    for p, tid in ((person, mine), (other, theirs)):
        ccb(p, "task", "abandon", tid, "--why", "the trial needs it no more", limit=300)


def shut_out():
    """Pause this person, and what bo gets to hear meanwhile."""
    ccb("ve", "person", "bo", "--pause", check=True)
    if ccb("bo", "task", "list").returncode == 0 and ccb("bo", "ask", "list").returncode == 0:
        raise Fault("a person who is paused could read tasks and questions")
    if board("bo", "GET", "/api/runs.json")[0] != 403:
        raise Fault("the board answers a person who is paused")


def core_again():
    note("the core starts anew")
    was = run(["systemctl", "show", "-P", "MainPID", "factory.service"]).stdout.strip()
    run(["systemctl", "restart", "factory.service"], check=True)
    now = run(["systemctl", "show", "-P", "MainPID", "factory.service"]).stdout.strip()
    if was == now:
        raise Fault("the core did not start anew")


def new_version(until, most=4):
    """A task of the first person changed ccbridge itself: the core takes that version, everybody's commands run from it, and it goes back again. That
    once, and up to `most` times while there is time: what is cut when the core is replaced shows only now and then."""
    app = SRV / "app/ccbridge"
    was = app.resolve()
    tid = new("ve", "ccbridge", "", "a new version")
    job_over("ve", tid)
    merge("ve", tid)
    for n in range(1, most + 1):
        for word, what in ((["update"], "a new version of ccbridge"), (["update", "--back"], "the version before")):
            note(f"{what}, time {n}")
            ccb("ve", "factory", *word, limit=600, check=True)
            if (app.resolve() == was) != (len(word) == 2):
                raise Fault(f"{what}: {app} is {app.resolve().name}")
            for p in PEOPLE:
                wait(f"{p} works with {what}", lambda p=p: ccb(p, "task", "list").returncode == 0, 90, 2)
        if time.monotonic() >= until:
            break


def steps(end, seconds):
    """The events at their share of the time, each once; a fault in one keeps none of the others from it."""
    def control(person, **doc):
        st, said = board(person, "POST", "/api/term/control", **doc)
        if st != 200 or said.get("errors"):
            raise Fault(f"{doc} of {person}: {st} {json.dumps(said)[:300]}")
    plan = [(0.1, "a pause", "ve", lambda: ccb("ve", "pause", "on", check=True, limit=300), lambda: ccb("ve", "pause", "off", check=True, limit=300)),
            (0.3, "Stop all", "bo", lambda: control("bo", action="stop", mode="now"), lambda: control("bo", action="restart")),
            (0.5, "the core", None, core_again, None),
            (0.55, "Stop all", "ve", lambda: control("ve", action="stop", mode="now"), lambda: control("ve", action="restart")),
            (0.75, "pause this person", "bo", shut_out, lambda: ccb("ve", "person", "bo", "--continue", check=True)),
            (0.8, "a new version", None, lambda: new_version(end - 0.1 * seconds), None),
            (0.95, "the core", None, core_again, None)]
    began = end - seconds
    for share, what, person, stop, go in plan:
        time.sleep(max(0, began + share * seconds - time.monotonic()))
        try:
            if go is None:
                stop()
            else:
                held(person, stop, go, what)
        except Exception as e:  # noqa: BLE001 - judged at the end
            with lock:
                faults.append(f"{what} of {person}: {type(e).__name__}: {e}"[:600])
            say(f"FAULT {what}\n{traceback.format_exc()}")
            if go:
                try:
                    go()
                except Exception as e2:  # noqa: BLE001
                    say(f"and it could not be taken back: {e2}")
        finally:
            for f in free.values():
                f.set()


# --- the counts ---------------------------------------------------------------------------------------------------------------
def witnesses():
    out = []
    for d in (WITNESS, *(home(p) for p in PEOPLE)):
        for f in run(["find", d, "-name", "witness-*.json", "-not", "-path", "*/proc/*"]).stdout.splitlines():
            try:
                with open(f, encoding="utf-8") as fh:
                    out.append(dict(json.load(fh), file=f))
            except (OSError, ValueError):
                pass                                            # a worktree that goes just now
    return out


def wrong_logins(found, owners):
    """The stand-ins that ran under another account, home or login than those of the person whose task it was. A `--help` is
    asked by the person's program from the program's folder: there the folder says nothing, the rest is judged the same."""
    bad = []
    for w in found:
        a = w["account"]
        h = f"/home/{a}/"
        mine = next((p for p, x in PEOPLE.items() if x == a), None)
        if mine is None or w["home"] + "/" != h or not w["login"].startswith(h) or w["login_says"] != f"login of {a}" or w["what"] != "help" and not (w["cwd"] + "/").startswith(h) \
                or w.get("run") in owners and who(owners[w["run"]]) != mine:
            bad.append(w)
    return bad


def merges():
    """Every task that the core merged: is its commit in the core's copy and where that is pushed, with its person's address?"""
    out, table = [], json.loads(run(["cat", SRV / "copies.json"], check=True).stdout)
    for r in rows("SELECT id, owner, doc FROM tasks WHERE doc -> 'queue_merged' ->> 'commit' IS NOT NULL"):
        sha, mail = r["doc"]["queue_merged"]["commit"], MAIL[who(r["owner"] or "")]
        author, pushed = None, False
        for c in table.values():
            got = run(["git", "-C", SRV / "repos" / c["dir"], "log", "-1", "--format=%ae", sha], "factory")
            if got.returncode == 0:
                author = got.stdout.strip()
                pushed = run(["git", "-C", c["origin"], "merge-base", "--is-ancestor", sha, c["branch"]], "factory").returncode == 0
                break
        out.append({"task": r["id"], "owner": who(r["owner"] or ""), "author_right": author == mail, "in_the_copy": author is not None, "pushed": pushed})
    return out


FORGE = """import sys
from ccbridge import store_door_client as c, people_sums, boardpeople
import time
doc = people_sums.now_(boardpeople.own(), time.time())
print(c.call("store_sums.hand_in", "write", ("now", dict(doc, disk=[1, 100]), "ve"), {}))"""


def sums():
    """Each person's own program counts its home and hands in the sums (docs/design/STORE.md 3.2, "Sums"): the core's page shows them, to each what is
    theirs to see, and nobody can write another's."""
    began = time.time()
    for p in PEOPLE:
        d = home(p) / "trial" / "sums"
        run(["mkdir", "-p", d], PEOPLE[p], check=True)
        ccb(p, "run", "--cwd", d, "--prompt", "TOKENS say hello", "--title", f"{p} sums", *GIVEN, "--no-window", "--wait", "120", limit=240, check=True)
    after = time.time()

    def there():
        got = {(r["person"], r["kind"]): r for r in rows("SELECT person, kind, extract(epoch FROM at)::float8 AS at, doc FROM people_sums WHERE kind <> 'told'")}
        ok = all((p, k) in got for p in PEOPLE for k in ("use", "now")) and all(got[p, "use"]["at"] > after for p in PEOPLE)
        return got if ok else None
    got = wait("both programs hand in their sums", there, 720, 10)
    used = {p: sum(sum(r[4:8]) for r in got[p, "use"]["doc"]["rows"]["7"]) for p in PEOPLE}
    pages = {p: board(p, "GET", "/api/people.json?days=7") for p in PEOPLE}
    shown = {p: {x["id"]: (x["tokens"]["total"]["tokens"], x["notes"]) for x in (d["people"] if st == 200 else ())} for p, (st, d) in pages.items()}
    wrong = [f"{p} used nothing" for p in PEOPLE if not used[p]]
    if set(shown["ve"]) != set(PEOPLE) or set(shown["bo"]) != {"bo"}:
        wrong.append("the page shows the wrong people")
    wrong += [f"{p}'s page shows {i}: {x}" for p, d in shown.items() for i, x in d.items() if not x[0] or x[1]]
    forged = run(["/usr/bin/python3", "-c", FORGE], PEOPLE["bo"], SRV / "app/ccbridge")
    if not forged.returncode or [r for r in rows("SELECT person FROM people_sums WHERE doc -> 'disk' = '[1, 100]'")]:
        wrong.append("bo wrote sums under another name")
    note(f"the sums: {used} tokens counted, {shown} shown, forged: exit {forged.returncode} {forged.stderr.strip()[-160:]}, {time.time() - began:.0f} s")
    faults.extend(f"the sums: {x}" for x in wrong)


def count(reboot):
    wait("everything ends", lambda: not live(), 420, 3)
    owners = {r["id"]: r["owner"] or "" for r in rows("SELECT id, owner FROM tasks")}
    found = witnesses()
    wrong = wrong_logins(found, owners)
    # a job's end is lost when its row has none though nothing runs, or when it ended without its runner's word
    all_jobs = rows("SELECT id, state, ended, claimed, result IS NOT NULL AS said, doc FROM jobs")
    lost = [r["id"] for r in all_jobs if r["claimed"] and not r["ended"]] + [r["id"] for r in all_jobs if r["ended"] and r["state"] == "lost"]
    try:                                                    # the push comes after the merge
        wait("everything is pushed", lambda: all(m["pushed"] for m in merges()), 90, 3)
    except Fault as e:
        faults.append(str(e))
    merged = merges()
    wrong_author = [m for m in merged if not m["author_right"]]
    unfinished = [t for t, s in seen["tasks"].items() if owners.get(t) is not None and task(t)["state"] not in ENDED]
    asked = [q for q, p in seen["questions"].items() if not any(d["id"] == q and d.get("answered_by") == p for d in questions())]
    kinds = {}
    for w in found:
        kinds.setdefault(w["account"], {}).setdefault(w["what"], 0)
        kinds[w["account"]][w["what"]] += 1
    states = {}
    for r in all_jobs:
        states[r["state"]] = states.get(r["state"], 0) + 1
    per = {p: len([m for m in merged if m["owner"] == p]) for p in PEOPLE}
    enough = all(per.values()) and all({"beacon", "job", "pane"} <= set(kinds.get(a, {})) for a in PEOPLE.values())
    good = not (wrong or lost or wrong_author or faults or unfinished or asked) and enough and all(m["pushed"] for m in merged)
    return result(counts={"ok": good, "jobs": len(all_jobs), "job_states": states, "started": kinds, "jobs_under_the_others_login": len(wrong), "ends_lost": len(lost),
                          "merges": per, "merges_with_a_wrong_author": len(wrong_author), "not_pushed": [m["task"] for m in merged if not m["pushed"]],
                          "unfinished_tasks": unfinished, "questions_not_answered": asked, "after_a_reboot": reboot, "faults": faults,
                          "lost": lost[:20], "wrong": wrong[:20]}, seen=seen)


def work(seconds):
    for f in free.values():
        f.set()
    end = time.monotonic() + seconds
    crew = [threading.Thread(target=person_works, args=(p, end)) for p in PEOPLE] + [threading.Thread(target=steps, args=(end, seconds))]
    for t in crew:
        t.start()
    for t in crew:
        t.join()
    try:
        sums()
    except Exception as e:  # noqa: BLE001 - a part of the trial that failed makes its result wrong, the rest is counted all the same
        traceback.print_exc()
        faults.append(f"the sums: {type(e).__name__}: {e}")
    d = count(False)["counts"]
    # over the reboot: one running task of each, and one that waits in the merge queue
    keep = {p: slow_task(p, "over-the-reboot") for p in PEOPLE}
    result(over=keep, faults_before=faults)
    say(json.dumps(d, indent=1))
    return 0


def by_itself(person):
    """A waiting task of `person` starts when their running job ends: nobody runs `tick` or `watch` (`queue_round` in the person's own program)."""
    ccb(person, "config", "max_parallel=1", check=True)
    first = slow_task(person, "has-the-place", 900)
    tid = new(person, "shared", "", "waits")
    if rows(f"SELECT 1 AS x FROM jobs WHERE task_id = '{tid}'"):
        raise Fault(f"{tid} of {person} did not wait for a free place")
    ccb(person, "stop", next(r["id"] for r in live() if r["task_id"] == first), limit=300)
    wait(f"{tid} starts by itself", lambda: rows(f"SELECT 1 AS x FROM jobs WHERE task_id = '{tid}'"), 180, 3)
    note(f"{tid} of {person} started without an orchestrator")
    ccb(person, "config", "max_parallel=4", check=True)
    job_over(person, tid)
    if len(rows(f"SELECT 1 AS x FROM jobs WHERE task_id = '{tid}'")) != 1:
        raise Fault(f"{tid} of {person} was started more than once")
    ccb(person, "task", "abandon", first, "--why", "the trial needs it no more", limit=300, check=True)
    merge(person, tid)


def after():
    before = json.loads(open("/root/result.json", encoding="utf-8").read())
    faults.extend(before["faults_before"])
    seen.update(before["seen"])
    for f in free.values():
        f.set()
    wait("the core", lambda: run(["systemctl", "is-active", "factory.service"]).returncode == 0 and ccb("ve", "factory", "status").returncode == 0, 300, 3)
    boot = float(next(x.split()[1] for x in open("/proc/stat", encoding="ascii") if x.startswith("btime")))
    for p, tid in before["over"].items():
        seen["tasks"][tid] = {"person": p, "repo": "shared", "scene": "over the reboot"}
        wait(f"{tid} runs again by itself", lambda tid=tid: [w for w in witnesses() if w.get("run") == tid and w["ts"] > boot], 900, 5)
        note(f"{tid} of {p} was brought back after the reboot")
        ccb(p, "stop", next(r["id"] for r in live() if r["task_id"] == tid), limit=300)
        ccb(p, "task", "abandon", tid, "--why", "the trial needs it no more", limit=300, check=True)
        tid = new(p, "shared", "", "after")
        job_over(p, tid)
        merge(p, tid)
    for p in PEOPLE:
        by_itself(p)
    d = count(True)["counts"]
    say(json.dumps(d, indent=1))
    return 0 if d["ok"] else 1


if __name__ == "__main__":
    main(lambda argv: after() if argv == ["after"] else work(int(argv[0])))
