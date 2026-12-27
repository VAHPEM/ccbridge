"""What the parts of `ship` share: how a step stops, the notes about each product, who follows main, one ship at a time."""
import contextlib
import datetime
import fcntl
import json
import os
import subprocess

import scan
import sealed

SHARE = sealed.SHARE
NOTES, FOLLOWS, BUILDS = SHARE / "ship", SHARE / "follow", SHARE / "build"
DUMPS = os.environ.get("PRODUCTS_DUMPS") or "/backup/postgres/products"

WENT_BACK, DOWN = 3, 4                 # as `products.sh up` ends
OTHER, USE, HELD, BUSY, HISTORY, FILES, BUILD, SCAN, CHECK, PACK = 1, 2, 40, 41, 42, 43, 44, 45, 46, 47
# Codes of scan.py that say something about the image itself. The others (no network, no registry) may be gone in a minute.
IMAGE_IS_BAD = {scan.HOLES, scan.EXCEPTIONS, scan.BAD_REPORT, scan.NOTHING_SEEN}
LONGEST_WAIT = 600                     # s between two tries of something that may pass by itself
ALERT_HOURS = 3                        # an alert ends by itself after this, when nobody repeats it: longer than any build


class Stop(Exception):
    """why: one fixed sentence, it also goes to the phone. detail: words of other programs, only printed.
    lasting: the same commit fails the same way again, so only --again tries it once more."""

    def __init__(self, code, step, why, detail="", lasting=True, noted=True):
        super().__init__(why)
        self.code, self.step, self.why, self.detail, self.lasting, self.noted = code, step, why, detail, lasting, noted


def plain(text):                       # for the terminal: no control characters out of a repository
    return "".join(one if one.isprintable() or one == "\n" else "?" for one in str(text))


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def few(*names):
    """An environment with only these variables of the account, for programs that work on what was merged."""
    return {name: os.environ[name] for name in ("PATH", "HOME", "LANG") + names if name in os.environ}


def run(words, step, code, why, lasting=True, timeout=600, **more):
    """A program that must succeed; gives what it printed."""
    try:
        done = subprocess.run([str(word) for word in words], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout, **more)
    except subprocess.TimeoutExpired:
        raise Stop(code, step, why, "no end after %d minutes" % (timeout // 60), lasting)
    except OSError as error:
        raise Stop(code, step, why, error, lasting=False)
    if done.returncode:
        raise Stop(code, step, why, scan.last_words(done.stderr or done.stdout) or "exit code %d" % done.returncode, lasting)
    return done.stdout


# --- notes: what was done last with each product, and who follows main

def read_json(path):
    try:
        said = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(said, dict):
            return said
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        pass
    raise Stop(OTHER, "note", "the note about it cannot be read", "%s: a person looks at it; without it the next run builds main again"
               % path, lasting=False, noted=False)


def write_note(name, note, folder=None):
    path = (folder or NOTES) / (name + ".json")
    new = path.with_name(path.name + ".new")
    with open(str(new), "w", encoding="utf-8") as file:
        json.dump(note, file, indent=1, sort_keys=True)
        file.write("\n")
        file.flush()
        os.fsync(file.fileno())
    os.replace(str(new), str(path))


def followed(name):
    """The repository whose main this product follows, or None. `follow` writes this file."""
    said = read_json(FOLLOWS / (name + ".json")).get("repository")
    return said if isinstance(said, str) and said.startswith("/") else None


def paused(name):                      # `auto NAME off`
    return read_json(FOLLOWS / (name + ".json")).get("auto") == "off"


def looked(name):                      # for `status`: the timer cannot say itself that it does not run
    with contextlib.suppress(OSError):
        (NOTES / (name + ".looked")).touch()


def unusable(name):
    """Since when its note cannot be used, or None. That time is the one of a file beside the note."""
    path = NOTES / (name + ".unusable")
    with contextlib.suppress(OSError):
        if not path.exists():
            path.touch()
        return path.stat().st_mtime


def usable(name):
    with contextlib.suppress(OSError):
        (NOTES / (name + ".unusable")).unlink()


def followers():
    names = sorted(path.name[:-5] for path in FOLLOWS.glob("*.json")) if FOLLOWS.is_dir() else []
    return [name for name in names if sealed.NAME.fullmatch(name)]


@contextlib.contextmanager
def lock(name):
    """One ship per product. The build and the push hold it too: when only this program is killed, no second one starts beside them."""
    for folder in (NOTES, BUILDS):
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(str(NOTES / (name + ".lock")), "w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop(BUSY, "lock", "another ship of it is running", noted=False)
        yield file.fileno()


@contextlib.contextmanager
def up_lock(name):
    """The lock that `up` holds to its very end (products.sh). Whoever changes the owner of a product, or tells Flux something, holds it
    too, so that no `up` is still at work then; `up` asks for the owner when it has the lock."""
    try:
        for folder in (DUMPS, os.path.join(DUMPS, name)):
            if not os.path.isdir(folder):
                os.makedirs(folder, mode=0o700)
        handle = os.open(folder, os.O_RDONLY)
    except OSError:                    # then no `up` can begin either, and Flux can be stopped all the same
        yield
        return
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop(BUSY, "lock", "an `up` of it is running", "try again when it has ended", noted=False)
        yield
    finally:
        os.close(handle)
