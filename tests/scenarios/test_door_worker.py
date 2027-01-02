# -*- coding: utf-8 -*-
"""Door: what a worker reaches, the place in the merge queue, and what a refusal tells (docs/core/spec/door.md, "Greeting", "Who may do what", "Security")."""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cell  # noqa: E402
import doorkit  # noqa: E402
import merges  # noqa: E402
import storekit  # noqa: E402
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

WORDS = ("rename {t} Stolen", "pause on", "stop {t}", "stop-all", "task hold {t} card=1", "task abandon {t} --why no", "idea park --repo {repo} --text stolen",
         "goal new --repo {repo} --title stolen", "merge enqueue {t}", "plan priority {t} high --ve-words stolen")
NOTE = "SELECT count(*) AS n FROM events WHERE text = '{}'"


def ended(w, title="Alpha", *options, **how):
    t, _ = w.new(title, *options, **how)
    w.working(t)
    w.let_go(t)
    w.ended(t)
    return t


def worker(w, script):
    """A job whose worker runs this shell script when `go` is called -> (its folder, `go`, a function that gives what the script printed)."""
    t, _ = w.new("Worker", env={"FAKE_BEACON_SESSIONS": json.dumps([f"until [ -e go.go.txt ]; do sleep 0.05; done\n{{ {script}\n}} > said.go.txt 2>&1\n: > over.go.txt"])})
    here = w.path(w.tasks()[t]["workdir"])

    def go():
        (here / "go.go.txt").touch()
        world.until(lambda: (here / "over.go.txt").exists(), "the worker has done its script")
        return (here / "said.go.txt").read_text()
    return t, here, go


def line(w, act, path, *steps):
    return f"{cell.PYTHON} {doorkit.program(w)} {act} {path} '{json.dumps(steps)}'"


@checks("DOOR-11")
def test_a_worker_is_refused_at_the_greeting_also_when_it_reaches_the_socket():
    with doorkit.room() as w:
        g = doorkit.greeting(w)
        t, here, go = worker(w, line(w, "talk", "door.go.sock", {"say": g}, {"hear": 5}))
        os.link(w.path(doorkit.SOCKET), here / "door.go.sock")                  # its box shows it no door: this is a worker that got to one
        assert "ok" in doorkit.talk(w, {"say": g}, path=w.tasks()[t]["workdir"] + "/door.go.sock")[0]["got"], "the same way is open for a person"
        said = [json.loads(x) for x in go().splitlines()]
        assert said[0]["got"]["error"]["text"] and "ok" not in said[0]["got"] and "closed" in said[1], said


@differs("DOOR-11", "door", "a worker wrote over a line")
def test_a_worker_changes_nothing_over_a_line_that_was_handed_to_it():
    with doorkit.room() as w:
        with doorkit.relay(w) as seen:
            w.cc("log", "--kind", "decision", "a note")
            again = [{"say": m} for m in doorkit.said_again(seen())]
        greet = {"say": doorkit.greeting(w)}
        doorkit.talk(w, greet, *again)
        assert w.sql(NOTE.format("a note")) == [{"n": 2}], "the words of a person were not taken a second time"
        t, here, go = worker(w, line(w, "take", "line.go.sock", *again))
        giver = doorkit.begin(w, greet, {"hand": w.tasks()[t]["workdir"] + "/line.go.sock"})
        world.until((here / "line.go.sock").exists, "the line is offered")
        said = go()
        assert "ok" in doorkit.answers(giver)[0]["got"] and "Traceback" not in said, said
        assert w.sql(NOTE.format("a note")) == [{"n": 2}], f"a worker wrote over a line that was handed to it: {said}"


@checks("DOOR-12")
def test_a_worker_reads_logs_and_ends_through_the_door_and_runs_no_other_command():
    with doorkit.room() as w:
        a = ended(w)
        cc, mine = w.tree + "/bin/ccbridge", ("resources", "read -- echo hello", "log --kind idea a-thought")
        others = [c.format(t=a, repo=world.REPO) for c in WORDS]
        t, _, go = worker(w, "\n".join(f"{cc} {c} > out.go.txt 2>&1; echo \"$? {c}\"" for c in (*mine, *others)) + f"\n{cc} find slots 2>&1")
        rows = "SELECT id, doc::text AS doc, state FROM {} WHERE id " + f"= '{a}' ORDER BY 1"
        was = w.sql(rows.format("tasks"))
        said = go()
        codes = {ln.partition(" ")[2]: ln.partition(" ")[0] for ln in said.splitlines() if ln[:1].isdigit()}
        assert {c: codes.get(c) for c in mine} == dict.fromkeys(mine, "0"), said
        assert {c: codes.get(c) for c in others} == dict.fromkeys(others, "2"), said
        assert "not for the worker" not in said, "`find` is for a worker too"
        assert w.sql(rows.format("tasks")) == was and not w.sql("SELECT id FROM ideas UNION ALL SELECT id FROM goals")
        w.working(t)
        job = w.jobs_of(t)[0]["id"]
        kept = f"SELECT state, ended IS NOT NULL AS over FROM jobs WHERE id = '{job}'"
        assert w.sql(kept) == [{"state": "running", "over": False}], "its start was not recorded"
        w.let_go(t)
        w.ended(t)
        world.until(lambda: w.sql(kept) == [{"state": "done", "over": True}], "its end is recorded")


@checks("DOOR-26")
def test_a_new_entry_of_the_merge_queue_is_the_last_one_or_none():
    with doorkit.room(**merges.CONFIG, max_parallel=3) as w:
        merges.suite(w)
        b, c = (ended(w, n, "--worktree", "yes", env={"FAKE_BEACON_FILE": n + ".txt"}) for n in ("Bravo", "Charlie"))
        _, gate = merges.merging(w, "Alpha")
        w.cc("merge", "enqueue", b)
        with doorkit.relay(w, first=True) as seen:
            w.cc("merge", "enqueue", c, code=None)
            assert [m for m in seen() if "asked" in m], "nobody asked for the first place"

        def place(t):
            return w.cc("merge", "status").out.find(f". {t} ")
        assert place(b) > 0 and (place(c) < 0 or place(b) < place(c)), w.cc("merge", "status").out
        w.cc("merge", "enqueue", c, code=None)
        assert 0 < place(b) < place(c)
        gate.answer(0)


def secrets(w):
    """What no refusal may show: the store's passwords."""
    return [p.read_text().strip() for p in w.path(world.STATE + "/store").glob("*.pass")]


@checks("DOOR-34")
def test_a_refusal_shows_no_password_and_no_folder_of_another_person():
    with doorkit.room() as w:
        doorkit.second(w)
        t, said = ended(w), {}
        shown = [world.HOME, "SELECT ", "UPDATE ", "psycopg", "Traceback", *secrets(w)]
        assert len(shown) > 5, "the store has no passwords here"

        def refused(kind):
            r = w.cc("rename", t, "Beta", code=None)
            assert r.code and r.err.strip(), f"{kind}: {r}"
            said[kind] = [r.out, r.err]
        with doorkit.relay(w) as seen:
            with doorkit.is_now(w, "bo"):
                refused("refused")
            with doorkit.is_now(w, None):
                refused("nobody")
            w.sql("UPDATE people SET state = 'paused' WHERE id = 've'")
            refused("paused")
            w.sql("UPDATE people SET state = 'active' WHERE id = 've'")
            with storekit.held(w, f"SELECT 1 FROM tasks WHERE id = '{t}' FOR UPDATE"):
                refused("held")
            marker = w.path(world.STATE + "/store/freeze")
            marker.write_text('{"who": "ve", "why": "ccbridge store import", "since": "2027-01-02T08:00:00+00:00", "pid": 1, "start": 1, "stage": null}')
            refused("frozen")
            marker.unlink()
            w.store_away()
            refused("down")
            w.store_back()
            said["door"] = doorkit.refusals(seen())
        assert len(said["door"]) >= 4, said["door"]
        bad = {k: [x for x in shown if x in " ".join(texts)] for k, texts in said.items()}
        assert not any(bad.values()), (bad, said)
        w.cc("rename", t, "Beta")


@differs("DOOR-34", "door", "the text of the database")
def test_a_fault_of_the_database_is_told_without_its_text():
    with doorkit.room() as w:
        w.sql("""CREATE FUNCTION bad() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'inner-7731 %', NEW; END $$;
                 CREATE TRIGGER bad BEFORE INSERT ON ideas FOR EACH ROW EXECUTE FUNCTION bad()""")
        r = w.cc("idea", "park", "--repo", world.REPO, "--text", "a thought", code=None)
        assert r.code and r.err.strip() and not w.sql("SELECT id FROM ideas")
        assert "inner-7731" not in r.out + r.err, f"the person reads the text of the database: {r.err[:300]}"


OTHER = "the panes are not known: refused: only bodil's terminal server says which panes bodil has"


def logs(w):
    """{file: its text}"""
    return {p: p.read_text(errors="replace") for p in w.path(world.STATE).rglob("*.log")}


@checks("DOOR-35")
def test_what_a_refused_caller_said_is_in_no_log():
    _hundred_refusals()


@differs("DOOR-35", "door", "no log says that")
def test_refusals_are_logged_but_not_each_one():
    lines = _hundred_refusals()
    assert lines, "no log says that somebody was refused"
    assert len(lines) <= 2 * 11, f"{len(lines)} lines for 100 refusals"         # a minute may end between them
    bare = [ln for ln in lines if not set(re.findall("[a-z]{3,}", ln.lower())) - {"bodil", "task", "fly", "door", "refused"}]
    assert not bare, f"a refusal without its reason: {bare[0]}"


def _hundred_refusals():
    """Somebody is refused 100 times -> the lines that the logs got by it: they name the person and the request. None says what was asked.
    Other services of the room log too while the account is this person's, and may name the person: the terminal server does when it first comes to
    the door just then. Such a line is always there (`OTHER`), and is no refusal of a request."""
    with doorkit.room() as w:
        doorkit.second(w, "bodil")
        with doorkit.is_now(w, "bodil"):
            was = logs(w)
            w.write(world.STATE + "/another.log", OTHER + "\n")
            said = doorkit.talk(w, {"say": doorkit.greeting(w)}, *[{"say": {"command": "task.fly", "args": {"title": "mark-7731"}, "ref": f"r{n}"}} for n in range(100)])
            assert all("error" in a["got"] for a in said[1:])
            now = logs(w)
        assert all(now.get(p, "").startswith(old) for p, old in was.items()), "a log was cut meanwhile"
        new = [ln for p, text in now.items() for ln in text[len(was.get(p, "")):].splitlines()]
        assert OTHER in new, "the line of another service is not seen: the scenario looks at the wrong files"
        assert not [ln for ln in new if "mark-7731" in ln], "a log holds what the caller said"
        return [ln for ln in new if "bodil" in ln and "task.fly" in ln]
