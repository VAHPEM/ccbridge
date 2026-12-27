"""Who owns a product: its main, through Flux, or `up`. Never both. Called by products.sh.

    products.sh follow NAME REPOSITORY [--image DIGEST]   from now on what is merged into main there runs; DIGEST: of the image that
                                                          runs now, when `up` brought the product
    products.sh back NAME              the version before runs again, at once
    products.sh auto NAME off|on       nothing comes by itself any more, and `up` may be used; or as before
    products.sh status NAME            here the part about main and Flux; for products.sh: owner, stop, forget

docs/design/PRODUCTS-DEPLOY.md, sections 3 and 7."""
import contextlib
import datetime
import json
import os
import re
import shutil
import subprocess
import sys

import cluster
import deploy
import release
import scan
import sealed
from cluster import BACK, FLUX, HELM, MOVING, RUNS
from ship_base import BUILDS, CHECK, FOLLOWS, NOTES, OTHER, USE, Stop, followed, lock, paused, plain, read_json, up_lock, write_note
from ship_git import Repository, own_file
from ship_tell import tell

USAGE = "use: products.sh follow NAME REPOSITORY [--image DIGEST] | back NAME | auto NAME off|on"


def note_of(name):
    return read_json(NOTES / (name + ".json"))


def set_auto(name, repository, word):
    FOLLOWS.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_note(name, {"repository": repository, "auto": word}, FOLLOWS)


# --- follow

def follow(name, path, image):
    path = os.path.realpath(path)
    with lock(name):
        before = followed(name)
        if before and os.path.realpath(before) != path:
            raise Stop(USE, "follow", "it follows another repository", before)
        repository = Repository(path)
        head = repository.main()
        if not cluster.flux_there():
            raise Stop(OTHER, "follow", "Flux is not in the cluster", "products.sh flux install")
        if cluster.owner(name) != "up":
            if not before:             # the file about it was lost; the objects of Flux are there
                raise Stop(OTHER, "follow", "Flux has it already, but nobody here follows a main for it", "products.sh remove, or look at %s" % FOLLOWS)
            note = note_of(name)
            if deploy.not_taken(note):         # whatever `ship` noted meanwhile: only a good end is the end of a takeover
                if cluster.owner(name) != "flux" or paused(name) and note.get("result") != MOVING:
                    raise Stop(OTHER, "follow", "Flux has not taken over the version that runs, and it is stopped",
                               "products.sh auto %s on" % name)
                print("%s: the takeover was cut off, it goes on ..." % name, flush=True)
                with up_lock(name):
                    cluster.point(name, note["told"]["release"])
                    set_auto(name, path, "on")
                return settle(name, path, note, note["told"].get("before") or before_it(name))
            print("%s follows main of %s already, automatic %s" % (name, path, "off" if paused(name) else "on"))
            return 0
        runs = cluster.get("secret", "-l", "owner=helm,name=" + name)
        if runs:
            return take_over(name, path, repository, head, image)
        if image:
            raise Stop(USE, "follow", "it does not run yet, so there is no image to name", "leave --image away")
        there = cluster.one("namespace", name)
        if there and (there["metadata"].get("labels") or {}).get("products/product") != "true":
            raise Stop(OTHER, "follow", "the namespace belongs to something else", name)
        with up_lock(name):
            if cluster.get("secret", "-l", "owner=helm,name=" + name):
                raise Stop(OTHER, "follow", "an `up` brought it just now", "once more: products.sh follow %s %s" % (name, path))
            cluster.allow(name, new=True)
            set_auto(name, path, "on")
        print("%s follows main of %s. Its first version comes with: products.sh ship %s, or by the timer within a minute" % (name, path, name))
        return 0


def take_over(name, path, repository, head, image):
    """The version that runs goes to Flux, and only that one, so that nothing else can be the reason when something is wrong."""
    folder = BUILDS / (name + ".own")
    if folder.exists():
        shutil.rmtree(str(folder))
    (folder / "main").mkdir(parents=True)
    try:
        program = release.helm()
        with up_lock(name):
            running = image_that_runs(name)
            if image != running:
                raise Stop(USE, "follow", "name the image that runs now" if not image else "another image runs than you named",
                           "products.sh follow %s %s --image %s" % (name, path, running))
            repository.unpack(head, folder / "main")
            said = release.read_values(program, own_file(folder / "main", "deploy/values.yaml"), folder)
            values = release.complete(said, "%s/%s@%s" % (scan.REGISTRY, name, running))
            now = json.loads(release.run([program, "get", "values", name, "--namespace", release.RELEASES, "--output", "json"], "follow", OTHER,
                                         "helm does not know its values", lasting=False).decode("utf-8")) or {}
            other = sorted(different(now, values))
            if other:                  # only the names: a value may be none of the terminal's business
                raise Stop(CHECK, "follow", "deploy/values.yaml on main is not what runs now",
                           "different: %s. Merge a repair, or run `up` with that file first" % ", ".join(other))
            then, keeps = before_it(name), cluster.keeping(release.render(program, name, values, folder))
            pushed, chart = release.pack(program, name, running[7:19], values, None, True, folder)
            cluster.allow(name, new=False)
            set_auto(name, path, "off")          # on when Flux was told: if this is cut off, no `ship` gives it main first
            told, note = False, dict(note_of(name), good=[])
            try:
                cluster.hand_over(name, program, HELM, FLUX)
                deploy.start(name, note, {"commit": None, "release": pushed, "chart": chart, "image": values["image"], "keeps": keeps,
                                          "before": then}, commit=None, digest=None)         # so what is on main goes through next, also when it was built before
                set_auto(name, path, "on")
                told = True
            except Stop as stop:
                complain(name, stop)
        return settle(name, path, note, then, told)        # `up` refuses now, so its lock is free again
    finally:
        shutil.rmtree(str(folder), ignore_errors=True)


def before_it(name):
    """What is compared at the end of a takeover (deploy.ended), and the way back. It is in the note too, for a `follow` that goes on with one that was cut off."""
    return {"data": cluster.data(name), "revision": max([int(one["metadata"]["labels"]["version"]) for one in cluster.get(
        "secret", "-l", "owner=helm,name=%s,status=deployed" % name)] or [0])}


def before_again(name, noted, live):
    """The same for a takeover that `auto on` repeats: only a good end compares the data, so until then that from before the first try counts."""
    if noted and live == MOVING and cluster.owner(name) == "flux":     # no end was noted, and Flux was never stopped, so no `up` ran:
        return noted                   # a release that came since is Flux's own, and that is no way back
    if noted and live != deploy.CHANGED:       # it failed or was stopped; an `up` may have run since, so the way back is asked anew
        return dict(noted, revision=before_it(name)["revision"])
    return dict(before_it(name), as_it_is=live == deploy.CHANGED)      # it was told: whoever types `auto on` now takes the data as it is


def settle(name, path, note, then, told=True):
    """The end of a takeover. A bad one turns the automatic off again and names the way back."""
    code = OTHER
    try:
        if told:
            code = deploy.finish(name, note, None)
        if code == 0:
            data = "its volumes and its password were taken as they are now, not compared with those from before the difference that was told" \
                if then.get("as_it_is") else "the volumes and the password from before are the same"
            print("%s belongs to Flux now; %s. What is on main comes next: products.sh ship %s, or the timer" % (name, data, name))
            return 0
    except Stop as stop:
        complain(name, stop)
        code = OTHER
    try:
        turn_off(name, path)
    finally:                           # the way back is named also when the cluster went away
        print("%s was not taken over well, so its automatic is off.%s" % (name, " The way back:\n  %s rollback %s %d --namespace %s --force-conflicts" % (
            release.helm(), name, then["revision"], release.RELEASES) if then["revision"] else ""), file=sys.stderr)
    return code or OTHER


def complain(name, stop):
    print("products: %s: %s\n  %s" % (name, plain(stop.why), plain(stop.detail)), file=sys.stderr)


def idle(name):
    if cluster.get("secret", "-l", "owner=helm,name=%s,status in (pending-install,pending-upgrade,pending-rollback)" % name):
        raise Stop(OTHER, "follow", "an up of it is running, or one was cut off", "when none is running: the same `up` again says what to do")


def image_that_runs(name):
    if not cluster.available(name):
        raise Stop(OTHER, "follow", "it does not run well now", "bring it up first: products.sh up %s VALUES.yaml" % name)
    idle(name)
    seen = {status.get("imageID", "").rpartition("@")[2] for pod in cluster.get("pods", "-l", "role=app", namespace=name)
            for status in pod.get("status", {}).get("containerStatuses", []) if status.get("name") == "app"}
    if len(seen) != 1 or not re.fullmatch("sha256:[0-9a-f]{64}", min(seen)):
        raise Stop(OTHER, "follow", "it is not clear which image runs", "products.sh push, then up with localhost:5000/NAME:TAG")
    digest = min(seen)
    if not cluster.image(name).startswith("%s/%s" % (scan.REGISTRY, name)) or release.fetch("%s/manifests/%s" % (name, digest)) is None:
        raise Stop(OTHER, "follow", "the image that runs is not in the registry of this machine", "products.sh push, then up with localhost:5000/NAME:TAG")
    return digest


def different(one, two, path=""):
    """The names of the settings that are not the same. The image and the checksum of the secrets are not compared."""
    if isinstance(one, dict) and isinstance(two, dict):
        return [found for key in set(one) | set(two) if path or key not in ("image", "secretsRevision")
                for found in different(one.get(key), two.get(key), (path + "." if path else "") + key)]
    return [] if one == two else [path]


# --- back

def back(name):
    with lock(name):
        need(name)
        note = note_of(name)
        if paused(name) or cluster.owner(name) != "flux":
            raise Stop(OTHER, "back", "its automatic is off", "products.sh auto %s on, or `up`" % name)
        if note.get("result") == MOVING:
            raise Stop(OTHER, "back", "a new version is on its way", "wait for its end: products.sh status %s" % name)
        told, good = note.get("told") or {}, note.get("good") or []
        if note.get("live") in (BACK, deploy.WRONG):
            raise Stop(OTHER, "back", "the version before runs already", "it went back by itself")
        older = [one for one in good if one["release"] != told.get("release")]
        if not older:
            raise Stop(OTHER, "back", "there is no version before it")
        print("%s: back to %s, with the secrets of then; the data stays ..." % (name, deploy.short(older[-1])))
        for what in cluster.left_out(name, older[-1]):
            print("  CAREFUL: that version runs without its %s; the volume stays" % what)
        deploy.start(name, note, dict(older[-1], by_hand=True))
        code = deploy.finish(name, note, True)
        if note.get("live") == RUNS:
            print("  The next merge ships main again: revert the bad commit before it.")
        return code


def need(name):
    if not followed(name):
        raise Stop(USE, "read", "it follows no main", "products.sh follow %s REPOSITORY" % name)


# --- auto

def auto(name, word):
    need(name)
    path = followed(name)
    if word == "off":
        set_auto(name, path, "off")    # before the lock: a ship that is building now sees it and stops before Flux
    with lock(name):
        if word == "off":
            turn_off(name, path)
            print("%s: nothing comes by itself any more. `up` may be used now; back to main: products.sh auto %s on" % (name, name))
            return 0
        if not paused(name) and cluster.owner(name) != "off":
            print("%s: the automatic is on already" % name)
            return 0
        note = note_of(name)
        told = note.get("told") or {}
        entry = (note.get("good") or [told])[-1]
        if entry and told.get("by_hand") and told.get("release") == entry["release"]:
            entry = dict(entry, by_hand=True)          # still the version that a person went back to
        with up_lock(name):
            idle(name)
            runs = cluster.get("secret", "-l", "owner=helm,name=" + name)
            if runs and cluster.owner(name) == "up":       # Flux never had it, or a takeover was cut off: main must not be its first version
                raise Stop(OTHER, "auto", "Flux has not taken over the version that runs", "products.sh follow %s %s" % (name, path))
            if not entry:
                set_auto(name, path, "on")
                print("%s: on; what is on main comes next" % name)
                return 0
            for what in cluster.switched_off(name, release.helm(), entry) if runs else ():     # `up` brought it since
                raise Stop(CHECK, "auto", "the version that Flux had last knows no %s, but the data is there" % what,
                           "Nothing was changed. Merge the settings that run now, then hand it over anew: products.sh unfollow %s, "
                           "then products.sh follow %s %s" % (name, name, path))
            first = deploy.not_taken(note)                     # then this is the takeover once more
            if first:
                entry = dict(entry, before=before_again(name, entry.get("before"), note.get("live")))
                note["told"] = entry                           # before Flux may have it again: whoever goes on after a kill reads this
                write_note(name, note)
            print("%s: back to what main brought last, %s ..." % (name, deploy.short(entry)))
            if runs:
                cluster.hand_over(name, release.helm(), HELM, FLUX)
            set_auto(name, path, "on")
            deploy.start(name, note, entry)
        return settle(name, path, note, entry["before"]) if first else deploy.finish(name, note, True)


def turn_off(name, path):
    """Flux ends what it does, then it is stopped, then helm owns the fields again, so that `up` can also take a setting away."""
    if path:
        set_auto(name, path, "off")
    note = note_of(name)
    if note.get("result") == MOVING and cluster.owner(name) == "flux":
        print("%s: a version is on its way, its end comes first ..." % name)
        with contextlib.suppress(Stop):
            deploy.finish(name, note, True)
    with up_lock(name):                # `up` is allowed from the moment both are stopped, but the fields come first
        if cluster.owner(name) != "up":
            cluster.suspend(name)
            cluster.quiet(name)
        if cluster.get("secret", "-l", "owner=helm,name=" + name):  # also when a takeover ended before Flux had its objects
            cluster.hand_over(name, release.helm(), FLUX, HELM)
    tell(name, note, None, True)


# --- for products.sh

def owner(name):
    """`up`, `off` (then `up` is allowed too) or `flux`."""
    said = cluster.owner(name)
    if followed(name):
        said = "off" if paused(name) and said != "flux" else "flux"
    print(said)
    return 0


def halt(name):
    """Before `remove` begins: no new version in the middle of it."""
    if followed(name) or cluster.owner(name) != "up":
        with lock(name):
            turn_off(name, followed(name))
    return 0


def forget(name):
    """Flux lets go of a product that is stopped, and the notes about it go. The product itself runs on."""
    if followed(name) or cluster.owner(name) != "up":
        with lock(name):
            cluster.let_go(name)
            there = cluster.one("namespace", name)
            if there and (there["metadata"].get("labels") or {}).get("products/product") == "true" and not cluster.get(
                    "secret", "-l", "owner=helm,name=" + name) and not cluster.get("pvc", namespace=name):
                cluster.kubectl("delete", "namespace", name, "--wait=false")       # `follow` made it, and no version ever came
            for path in (FOLLOWS / (name + ".json"), NOTES / (name + ".json"), NOTES / (name + ".looked"),
                         NOTES / (name + ".unusable")):
                with contextlib.suppress(FileNotFoundError):
                    path.unlink()
    return 0


def status(name):
    path, note = followed(name), note_of(name)
    if not path:
        print("  main:             it follows none; `up` owns it" if cluster.owner(name) == "up" else "  main:             Flux has it, but not from this account")
        return 0
    image, good, last = cluster.image(name), note.get("good") or [], [note.get("told") or {}]
    # Two commits can have the same image, so the one that went back, or is not there yet, counts only when no good one fits.
    behind = note.get("live") in (BACK, deploy.WRONG, cluster.REFUSED, MOVING) or note.get("why") == cluster.NOT_STARTED
    known = last + good if behind else good + last
    live = [deploy.short(one) for one in known if image and one.get("image") == image]
    try:
        head = Repository(os.path.realpath(path)).main()[:12]
    except Stop as stop:
        head = "? (%s)" % plain(stop.why)
    print("  follows main of:  %s, automatic %s" % (path, "OFF (products.sh auto %s on)" % name if paused(name) else "on"))
    print("  commit live:      %s" % (live[-1] if live else "none" if not image else "none that ship knows: %s" % image))
    print("  commit on main:   %s" % head)
    result, commit, told = note.get("result"), (note.get("commit") or "")[:12], note.get("told") or {}
    if told.get("by_hand") and result in deploy.CODES:         # what the note says last is about that version, not about main's
        commit = deploy.short(told)
    if result == "failed":
        result = "stopped at step %s: %s" % (note.get("step"), note.get("why"))
    elif result in deploy.CODES:
        result = deploy.sentence(name, note)
    print("  last result:      %s %s" % (commit, result or "none yet"))
    if told.get("by_hand") and image == told["image"] and note.get("live") not in (BACK, deploy.WRONG, cluster.REFUSED, MOVING):
        print("  went back:        a person did, with `back`; %sthe next merge brings main" % ("after `auto %s on` " % name if paused(name) else ""))
    try:
        seen = datetime.datetime.fromtimestamp((NOTES / (name + ".looked")).stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    except OSError:
        seen = "never"
    print("  last look:        %s (each minute, when the timer runs)" % seen)
    return 0


def main(words):
    known = {"back": back, "owner": owner, "stop": halt, "forget": forget, "status": status}
    try:
        word, name = (words + ["", ""])[:2]
        if not sealed.NAME.fullmatch(name):
            raise Stop(USE, "read", USAGE)
        if word in known and len(words) == 2:
            return known[word](name)
        if word == "auto" and words[2:] in (["off"], ["on"]):
            return auto(name, words[2])
        if word == "follow" and len(words) in (3, 5) and os.path.isdir(words[2]) and (len(words) == 3 or words[3] == "--image"):
            digest = words[4].rpartition("@")[2] if len(words) == 5 else None
            if digest is None or re.fullmatch("sha256:[0-9a-f]{64}", digest):
                return follow(name, words[2], digest)
        raise Stop(USE, "read", USAGE)
    except (Stop, sealed.Stop) as stop:
        sys.stdout.flush()
        detail = getattr(stop, "detail", "")
        print("products: %s%s" % (plain(getattr(stop, "why", stop)), "\n  " + plain(detail) if detail else ""), file=sys.stderr)
        return stop.code
    except (OSError, subprocess.SubprocessError) as error:
        print("products: %s" % error, file=sys.stderr)
        return OTHER
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
