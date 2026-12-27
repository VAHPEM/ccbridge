"""Steps 8 and 9 of `ship`: Flux is told the digest of the release, and what became of it is noted, not what one hopes.

The note of a product (ship_base.write_note) has here: `told`, what Flux was told last; `live`, what became of that; and `good`, the
last versions that ran, the newest last: `back` takes one of them. While `result` is `deploying` nothing is known yet: any later
run goes on from the note, so a killed ship loses nothing."""
import cluster
from cluster import BACK, BROKEN, ELSE, MOVING, REFUSED, RUNS
from ship_base import DOWN, OTHER, WENT_BACK, Stop, now, write_note
from ship_tell import tell

CODES = {RUNS: 0, BACK: WENT_BACK, BROKEN: DOWN, REFUSED: OTHER, ELSE: OTHER, MOVING: 0}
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


def finish(name, note, follows, wait=True):
    """Step 9. Gives the exit code. Without `wait` (the timer, which has other products too) one look, and the next minute the next."""
    entry = note["told"]
    while True:
        state, why = cluster.judge(name, entry)
        age = now().timestamp() - entry["since"]
        if state == MOVING and age > LONGEST:
            raise Stop(OTHER, "deploy", "there is no end: %s" % why, "look: kubectl -n products describe helmrelease %s" % name, lasting=False)
        if state != MOVING and not (state == REFUSED and age < REFUSED_FOR):
            return ended(name, note, state, why, follows)
        if not wait:
            print("%s %s: %s" % (name, short(entry), why), flush=True)
            return 0
        cluster.time.sleep(cluster.TICK)


def ended(name, note, state, why, follows):
    entry, good = note["told"], note.get("good") or []
    if state == RUNS:
        same = [number for number, one in enumerate(good) if one["release"] == entry["release"]]
        kept = {key: entry.get(key) for key in ("commit", "release", "chart", "image")}
        good = (good[:same[0]] if same else good) + [kept]          # after `back` the versions that came later count no more
    note.update(good=good[-KEEP:], live=state, result=state, why=why or None, step=None if state == RUNS else "deploy", code=CODES[state],
                lasting=True, tries=0, at=now().timestamp())
    write_note(name, note)
    print("%s %s: %s" % (name, short(entry), sentence(name, note)), flush=True)
    tell(name, note, None if state == RUNS else key(entry), follows)
    return CODES[state]


def look(name, note, follows):
    """Nothing new on main: is it still as noted? A repair by hand ends the alert, and what somebody else changed is told."""
    entry = note["told"]
    state, why = cluster.judge(name, entry)
    if state in (MOVING, REFUSED) or state == note["live"]:         # a look at the wrong moment, or nothing new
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
    return {
        RUNS: "runs",
        BACK: "WENT BACK by itself, the version before runs again: %s" % why,
        BROKEN: "is DOWN and NEEDS YOU: %s" % why,
        REFUSED: "was not taken, nothing was changed: %s" % why,
        ELSE: "nobody knows its end: %s" % why,
        MOVING: "is on its way",
    }[note["live"]]
