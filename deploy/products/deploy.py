"""Steps 8 and 9 of `ship`: Flux is told the digest of the release, and what became of it is noted, not what one hopes.

The note of a product (ship_base.write_note) has here: `told`, what Flux was told last; `live`, what became of that; and `good`, the
last versions that ran, the newest last: `back` takes one of them. While `result` is `deploying` nothing is known yet: any later
run goes on from the note, so a killed ship loses nothing."""
from pathlib import Path

import cluster
from cluster import BACK, BROKEN, ELSE, MOVING, REFUSED, RUNS
from ship_base import DOWN, DUMPS, OTHER, WENT_BACK, Stop, now, write_note
from ship_tell import tell

LATE_AND_WRONG = "it became ready too late, and its check fails"
CHANGED = "changed"                    # the takeover ended well, but the data is not what it was
WRONG = "wrong"                        # it went back, and the version before fails its check too
CODES = {RUNS: 0, BACK: WENT_BACK, WRONG: DOWN, BROKEN: DOWN, REFUSED: OTHER, ELSE: OTHER, CHANGED: OTHER, MOVING: 0}
KEEP = 5                               # versions that ran; whoever cleans the registry keeps their images
# A refusal may pass: the kustomize-controller tries again each minute. And nothing takes longer than three times 15 minutes.
REFUSED_FOR, LONGEST = 50 * cluster.TICK, 1000 * cluster.TICK


def start(name, note, entry, **more):
    """Step 8. The note first: whoever finds it after a crash tells Flux the same once more, which changes nothing."""
    last = note.get("told") or {}
    entry = dict(entry, since=now().timestamp())
    note.update(more, told=entry, live=MOVING, result=MOVING, step="deploy", why=None, code=0, lasting=False, tries=0, at=now().timestamp())
    write_note(name, note)
    cluster.point(name, entry["release"])
    if last.get("release") == entry["release"]:
        mark = cluster.once_more(name, entry)
        if mark:
            entry["mark"] = mark
            write_note(name, note)


def not_taken(note):
    """Did Flux get the version that `up` had brought, and make no good release of it yet? Then it has nothing to go back to."""
    told = note.get("told") or {}
    return bool(told) and told.get("commit") is None and not note.get("good")


def finish(name, note, follows, wait=True):
    """Step 9. Gives the exit code. Without `wait` (the timer, which has other products too) one look, and the next minute the next."""
    entry = note["told"]
    while True:
        state, why = cluster.judge(name, entry)
        age = now().timestamp() - entry["since"]
        if state == MOVING and age > LONGEST:
            # An end all the same, or no repair could ever be shipped. When the version comes after all, the next look notes it.
            return ended(name, note, ELSE, "no end in the time it had: %s" % why, follows)
        if state != MOVING and not (state == REFUSED and age < REFUSED_FOR):
            return ended(name, note, state, why, follows)
        if not wait:
            print("%s %s: %s" % (name, short(entry), why), flush=True)
            return 0
        cluster.time.sleep(cluster.TICK)


def ended(name, note, state, why, follows):
    entry, good = note["told"], note.get("good") or []
    if state == BACK and why != cluster.NOT_STARTED:           # the new version ran, so it may have changed the data
        state, why = old_one(name, entry, why)
    if state == RUNS and why == cluster.LATE:                  # Flux gave up before it asked the check
        state, why = (BROKEN, LATE_AND_WRONG) if cluster.answers(name) is False else (RUNS, "")
    if state == RUNS and not_taken(note) and entry.get("before") and not cluster.same_data(entry["before"]["data"], cluster.data(name)):
        state, why = CHANGED, "a volume or the password of the database is another one"      # whoever looks: follow, ship, the timer, auto off
    if state == RUNS:
        same = [number for number, one in enumerate(good) if one["release"] == entry["release"]]
        kept = {key: entry.get(key) for key in ("commit", "release", "chart", "image", "keeps")}
        good = (good[:same[0]] if same else good) + [kept]          # after `back` the versions that came later count no more
    note.update(good=good[-KEEP:], live=state, result=state, why=why or None, step=None if state == RUNS else "deploy", code=CODES[state],
                lasting=True, tries=0, at=now().timestamp())
    write_note(name, note)
    print("%s %s: %s" % (name, short(entry), sentence(name, note)), flush=True)
    tell(name, note, None if state == RUNS else key(entry), follows)
    return CODES[state]


def old_one(name, entry, why):
    """Once after each way back: does the version before answer right on the data as it is now?"""
    right = cluster.answers(name)
    if right is None:
        return BACK, why + "; there is no `check`, so nobody asked whether the old version answers right"
    if right:
        return BACK, why
    copies = [one for kind in ("dump", "files") for one in (Path(DUMPS) / name).glob("*-before." + kind)]
    copies = sorted(one.name for one in copies if one.stat().st_mtime >= entry["since"])
    return WRONG, "%s; the copy from just before it: %s" % (why, ", ".join(copies) or "none was made")


def look(name, note, follows):
    """Nothing new on main: is it still as noted? A repair by hand ends the alert, and what somebody else changed is told."""
    entry = note["told"]
    state, why = cluster.judge(name, entry)
    known = state == note["live"] or (state, note["live"]) == (BACK, WRONG) or (why, note.get("why")) == (cluster.LATE, LATE_AND_WRONG)
    if known or state in (MOVING, REFUSED):                    # nothing new, or a look at the wrong moment
        state = note["live"]
        print("%s %s: %s" % (name, short(entry), sentence(name, note)))
        tell(name, note, None if state == RUNS else key(entry), follows)
        return CODES[state]
    return ended(name, note, state, why, follows)


def key(entry):                        # which failure it is, for the phone
    return entry.get("commit") or "unknown"


def short(entry):
    return entry["commit"][:12] if entry.get("commit") else "(taken over)"


def sentence(name, note):
    why = note.get("why")
    if (note["live"], why) == (BACK, cluster.NOT_STARTED):
        return "did not come, the version before runs on: %s" % why
    return {
        RUNS: "runs",
        BACK: "WENT BACK by itself, the version before runs again: %s" % why,
        WRONG: "WENT BACK by itself, but the old version fails its check too and NEEDS YOU: %s" % why,
        BROKEN: "is DOWN and NEEDS YOU: %s" % why,
        CHANGED: "runs, but A VOLUME OR THE PASSWORD IS NOT THE SAME AS BEFORE, so it NEEDS YOU: %s" % why,
        REFUSED: "was not taken, nothing was changed: %s" % why,
        ELSE: "nobody knows its end: %s" % why,
        MOVING: "is on its way",
    }[note["live"]]
