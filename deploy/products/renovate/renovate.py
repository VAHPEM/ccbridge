#!/usr/bin/env python3
"""Which pinned versions of the products' place are old? Reads and tells; it changes no version and writes to no repository.

    ./renovate.py check          runs Renovate once and prints what may be taken, and what still waits
    ./renovate.py check --tell   the same, and what is new goes to Alertmanager as one message (the timer runs this)
    ./renovate.py --install      a systemd user timer, Mondays at 07:30
    ./renovate.py --remove       takes the timer and the notes about earlier offers away

Renovate runs in a container: pinned by digest, not root, without a key, and it sees a read-only copy of the tracked files of
deploy/products. What it looks for is in config.json.
"""
import collections
import contextlib
import datetime
import fcntl
import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLACE = "deploy/products"
IMAGE = "docker.io/renovate/renovate:45.30.9@sha256:c629fe4df855f503a728a2c7ff8c23e4587212fb1b59707d38683aa89cc9dcf7"
WAIT = 14                              # days; the same number stands in config.json, a test compares them
RUN_LIMIT = 1200                       # s, for one run of Renovate
SHARE = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "products" / "renovate"
UNITS = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"
UNIT = "products-renovate"
ALERTS = os.environ.get("PRODUCTS_ALERTS") or "http://127.0.0.1:9093"

# The newest Kubernetes 1.x each helm is made for; read on 27 Dec 2026. A helm that is not here counts as the one before it.
HELM_TABLE = "https://helm.sh/docs/topics/version_skew/"
HELM_KUBERNETES = {(4, 0): 34, (4, 1): 35, (4, 2): 36, (4, 3): 37}

# Without a key GitHub answers 60 requests an hour for the whole machine; other programs use them too. To ask for this costs none.
GITHUB = "https://api.github.com/"
GITHUB_LIMIT = "https://api.github.com/rate_limit"
GITHUB_WAIT = 3600                     # s; GitHub counts anew every hour. TimeoutStartSec has room for this and RUN_LIMIT

HUB = "registry-1.docker.io"
# What Renovate cannot say: where the sum of the packed helm and the digest of an image outside Docker Hub are.
HELM_SUM = "https://get.helm.sh/helm-%s-linux-amd64.tar.gz.sha256sum"
ELSEWHERE = {"kube-state-metrics": ("registry.k8s.io", "kube-state-metrics/kube-state-metrics"),
             "headlamp": ("ghcr.io", "headlamp-k8s/headlamp")}
NOTES = {"library/postgres": "https://www.postgresql.org/docs/release/", "library/python": "https://docs.python.org/3/whatsnew/",
         "clickhouse/clickhouse-server": "https://clickhouse.com/docs/whats-new/changelog"}
# Offers for these alone are in the list but send no message: nothing of the place runs them.
QUIET = (PLACE + "/watch/try/", PLACE + "/renovate/")


class Stop(Exception):
    """The check could not be made."""


class UsedUp(Stop):
    """The same, because GitHub answers no more for now."""


Offer = collections.namedtuple("Offer", "name now new kind released digest notes files remark")
Problem = collections.namedtuple("Problem", "part text")
WHOLE = "the whole check"              # what failed when it is not only some parts
LIMITED = "GitHub's limit"             # the same, but it passes by itself: it must not silence the other
NAMED = 20                             # so many offers or parts in one message; a message has to stay readable on a phone


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def moment(text):
    """A date of the report; None when there is none that can be read."""
    try:
        found = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=datetime.timezone.utc)


def plain(text):
    """Text from outside, without what a terminal would obey."""
    return "".join(one for one in str(text) if one.isprintable())[:300]


def short(text):
    """The same for one part of a message, so that a long one cannot push the others out."""
    return plain(text)[:100]


def whole(name, source="docker"):
    """The whole name of an image: Docker Hub's own ones are also written without "library/"."""
    return "library/" + name if source == "docker" and "/" not in name else name


def in_days(count):
    return "%d day%s" % (count, "" if count == 1 else "s")


def numbers(version):
    return [int(one) for one in re.findall(r"\d+", version)]


# --- what is pinned: the same patterns as Renovate, so that a run and a test can compare

def pins(config, files):
    """[(file, name, version, (start, end))] for files = {path: text}: what the managers of config.json find."""
    found = []
    for manager in config["customManagers"]:
        for path, text in sorted(files.items()):
            if not any(re.search(one.strip("/"), path) for one in manager["managerFilePatterns"]):
                continue
            for pattern in manager["matchStrings"]:
                for match in re.finditer(pattern.replace("(?<", "(?P<"), text):
                    name = manager.get("depNameTemplate") or match.group("depName")
                    found.append((path, name, match.group("currentValue"), match.span()))
    return found


def copy_tracked(to):
    """The tracked files of the place as they are now, nothing else: no .git, no untracked file, no link. {path: text}"""
    def git(*words):
        ran = subprocess.run(["git", "-C", str(HERE)] + list(words), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if ran.returncode:
            raise Stop("git: " + plain(ran.stderr.decode("utf-8", "replace").strip()))
        return ran.stdout.decode("utf-8", "surrogateescape")
    root = Path(git("rev-parse", "--show-toplevel").rstrip("\n"))
    files = {}
    for name in filter(None, git("-C", str(root), "ls-files", "-z", "--", PLACE).split("\0")):
        source = root / name
        if source.is_symlink() or not source.is_file():
            continue
        target = to / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(str(source), str(target))
        files[name] = target.read_text(encoding="utf-8", errors="replace")
    if not files:
        raise Stop("no tracked file under %s" % PLACE)
    return files


# --- the run

def command(tree, out, name):
    if os.getuid() == 0:
        raise Stop("not as root: run it from your own account")

    def mount(source, target, *more):
        return ["--mount", ",".join(["type=bind,source=%s,target=%s" % (source, target)] + list(more))]
    return (["docker", "run", "--rm", "--name", name, "--user", "%d:%d" % (os.getuid(), os.getgid()),
             "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "512",
             "--memory", "2g", "--tmpfs", "/tmp:rw,nosuid,nodev,size=1g,mode=1777"]
            + mount(tree, "/work", "readonly") + mount(HERE / "config.json", "/config.json", "readonly") + mount(out, "/out")
            + ["--workdir", "/work", "--env", "HOME=/tmp", "--env", "RENOVATE_CONFIG_FILE=/config.json",
               "--env", "RENOVATE_BASE_DIR=/tmp/renovate", "--env", "LOG_LEVEL=warn", IMAGE])


def run(tree, out):
    """Renovate's report about the files in tree."""
    name = "products-renovate-%d" % os.getpid()
    try:
        ran = subprocess.run(command(tree, out, name), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, timeout=RUN_LIMIT)
    except FileNotFoundError:
        raise Stop("docker is not here")
    except BaseException as error:     # a time-out or a signal ends the client, not the container
        subprocess.run(["docker", "rm", "--force", name], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        if isinstance(error, subprocess.TimeoutExpired):
            raise Stop("Renovate did not end within %d minutes" % (RUN_LIMIT // 60))
        raise
    try:
        if ran.returncode:
            raise ValueError("exit code %d" % ran.returncode)
        with open(str(out / "report.json"), encoding="utf-8") as f:
            return json.load(f)["repositories"]["local"]["packageFiles"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        said = ran.stdout.decode("utf-8", "replace").splitlines()[-15:]
        raise Stop("Renovate gave no report (%r)\n%s" % (error, "\n".join("  " + plain(one) for one in said)))


def fetch(request):
    with urllib.request.urlopen(request, timeout=30) as answer:
        return answer.headers, answer.read(1 << 20)


# --- GitHub's limit

def github_left():
    """(requests left, when it counts anew); None when GitHub does not say: then the run itself has to show it."""
    try:
        core = json.loads(fetch(GITHUB_LIMIT)[1].decode("utf-8"))["resources"]["core"]
        return int(core["remaining"]), datetime.datetime.fromtimestamp(int(core["reset"]), datetime.timezone.utc)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, http.client.HTTPException):
        return None


def github_needs(config, files):
    """How many requests a run makes there: one for each list of releases that a part of the place is looked up in."""
    used = {one["datasourceTemplate"][len("custom."):] for one in config["customManagers"]
            if one["datasourceTemplate"].startswith("custom.") and pins({"customManagers": [one]}, files)}
    return sum(config["customDatasources"][one]["defaultRegistryUrlTemplate"].startswith(GITHUB) for one in used)


def used_up(reset):
    return "GitHub's limit without a key (60 requests an hour for the whole machine) is used up; it is free again at %s" % (
        reset.astimezone().strftime("%H:%M %Z"))


def wait_for_github(needs, patient):
    """Returns when enough requests are left. Else it stops: by hand at once, the patient timer after an hour."""
    end = now() + datetime.timedelta(seconds=GITHUB_WAIT)
    while needs:
        left = github_left()
        if not left or left[0] >= needs:
            return
        rest = (end - now()).total_seconds()
        if not patient or rest <= 0:
            raise UsedUp(used_up(left[1]))
        print("waiting: " + used_up(left[1]), flush=True)
        # A minute at least: the clocks may differ, and another program may have been faster.
        time.sleep(min(rest, max(60, (left[1] - now()).total_seconds() + 5)))


def image_digest(host, name, tag):
    """The digest a registry has for a tag; without an account."""
    def ask(token=None):
        headers = {"Accept": "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, "
                             "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        url = "https://%s/v2/%s/manifests/%s" % (host, name, urllib.parse.quote(tag))
        return fetch(urllib.request.Request(url, headers=headers, method="HEAD"))[0]["Docker-Content-Digest"]
    try:
        return ask()
    except urllib.error.HTTPError as error:
        if error.code != 401:
            raise
        wants = dict(re.findall(r'(\w+)="([^"]*)"', error.headers.get("WWW-Authenticate") or ""))
        realm = wants.pop("realm", "")
        if not realm.startswith("https://"):
            raise
    wants.pop("error", None)
    token = json.loads(fetch(realm + "?" + urllib.parse.urlencode(wants))[1].decode("utf-8"))
    return ask(token.get("token") or token.get("access_token"))


def sum_of(name, version, source, given):
    """The checksum or digest that belongs to an offered version. "" for a Python package: those are pinned without."""
    if source == "pypi":
        return ""
    if not given and name == "helm":
        given = fetch(HELM_SUM % urllib.parse.quote(version))[1].decode("ascii", "replace").split()[0]
    elif not given and name in ELSEWHERE:
        given = image_digest(*ELSEWHERE[name], version)
    elif not given and source == "docker":
        given = image_digest(HUB, whole(name), version)
    bare = (given or "").replace("sha256:", "", 1)
    if not re.match(r"[0-9a-f]{64}$", bare):
        raise ValueError("no SHA-256 for it")
    return "sha256:" + bare if source == "docker" or name in ELSEWHERE else bare


# --- the judgement

def notes_of(config, dep, version):
    """The address of the release notes."""
    name = whole(dep["depName"], dep.get("datasource"))
    if name in NOTES:
        return NOTES[name]
    kind = dep.get("datasource", "")
    if kind.startswith("custom."):
        address = config["customDatasources"][kind[7:]]["defaultRegistryUrlTemplate"]
        tag = version if version.startswith("v") else "v" + version
        return "https://github.com/%s/releases/tag/%s" % (re.search(r"/repos/([^/]+/[^/]+)/", address).group(1),
                                                          urllib.parse.quote(tag))
    source = dep.get("sourceUrl") or ""
    if source.startswith("https://github.com/"):
        return source.rstrip("/") + "/releases"
    return dep.get("changelogUrl") or source or dep.get("homepage") or "not known"


def k3s_limit(version, helm):
    """Why a k3s must wait although it is old enough; "" when it need not. helm: the pinned version, or None."""
    fitting = [minor for of, minor in HELM_KUBERNETES.items() if helm and of <= tuple(numbers(helm)[:2])]
    newest = max(fitting) if fitting else 0
    if numbers(version)[1] <= newest:
        return ""
    return "helm %s is made for Kubernetes up to 1.%d: raise helm first, and HELM_KUBERNETES in renovate.py (%s)" % (
        helm, newest, HELM_TABLE)


def judge(config, report, seen, at):
    """(offers, waiting, problems) of a report. seen: {name@version: the day it was first seen here}; it is brought up to date."""
    offers, waiting, problems, grouped = {}, {}, [], {}
    for part in (one for files in report.values() for one in files):
        for dep in part.get("deps") or []:
            grouped.setdefault((dep.get("depName"), dep.get("currentValue")), []).append((part["packageFile"], dep))
    helm = next((now_ for name, now_ in grouped if name == "helm"), None)
    for (name, current), places in sorted(grouped.items(), key=lambda one: str(one[0])):
        files, why = sorted({path for path, _ in places}), []
        for _, dep in places:
            why += [dep["skipReason"]] if dep.get("skipReason") else [
                one.get("message", "") for one in dep.get("warnings") or []
                if "Could not determine new digest" not in one.get("message", "")]  # with_sums looks at that, offer by offer
        if why:
            problems.append(Problem(name, "%s %s: %s" % (name, current, "; ".join(sorted(set(why))))))
        # Each place has updates of its own: only one with a digest is told that the digest is another one now.
        for dep, update in ((dep, update) for _, dep in places for update in dep.get("updates") or []):
            image = whole(name, dep.get("datasource"))
            kind, new = update.get("updateType"), update.get("newValue") or update.get("newVersion") or current
            if kind in ("pin", "pinDigest", "rollback", "replacement"):
                continue
            if kind == "digest":
                usual = image.startswith("library/")               # Docker builds these again with newer system packages
                young = usual and update.get("pendingChecks")
                (waiting if young else offers)[(name, current, "digest")] = Offer(
                    name, current, current, kind, None, update.get("newDigest") or "", notes_of(config, dep, current), files,
                    "the image was built again, too short a time ago" if young else "the image was built again" if usual else
                    "THE SAME VERSION HAS ANOTHER CHECKSUM NOW. Do not take it before you know why.")
                continue
            released, remark, held = moment(update.get("releaseTimestamp")), "", ""
            days = (at - released).days if released else None
            first = moment(seen.setdefault("%s@%s" % (name, new), at.isoformat())) or at
            if days is None:
                held = "its registry gives no date"
            elif days < WAIT or update.get("pendingChecks"):
                # Docker builds its own images again and again, and the tag gets a new date each time: PostgreSQL would wait for ever.
                if image.startswith("library/") and (at - first).days >= WAIT:
                    remark = "known here for %d days; the image was built again %d days ago" % ((at - first).days, days)
                else:
                    held = "%s old" % in_days(days)
            if not held and name == "k3s":
                steps = numbers(new)[1] - numbers(current)[1]
                if numbers(new)[0] != numbers(current)[0] or steps > 1:
                    held = "one minor version at a time"
                elif steps:
                    held = k3s_limit(new, helm)
            if image == "library/postgres" and kind == "major":
                remark = "; ".join(filter(None, ("A MAJOR VERSION: needs a dump and a restore, never only a new tag", remark)))
            offer = Offer(name, current, new, kind, released, update.get("newDigest") or "", notes_of(config, dep, new), files,
                          held or remark)
            (waiting if held else offers)[(name, current, new)] = offer
    return list(offers.values()), list(waiting.values()), problems


def with_sums(offers, sources, problems):
    done = []
    for one in offers:
        try:
            done.append(one if one.kind == "digest" else
                        one._replace(digest=sum_of(one.name, one.new, sources.get(one.name, ""), one.digest)))
        except (OSError, ValueError, IndexError, AttributeError, http.client.HTTPException) as error:
            problems.append(Problem(one.name, "%s %s: its checksum could not be read: %s" % (one.name, one.new, error)))
            done.append(one._replace(digest="NOT KNOWN: do not take it yet"))
    return done


def age(offer, at):
    return in_days((at - offer.released).days) if offer.released else "no date"


def show(offers, waiting, problems, at):
    offers = sorted(offers, key=lambda one: (one.kind == "major" and whole(one.name) == "library/postgres", one.name, one.new))
    print("%d newer version%s may be taken" % (len(offers), "" if len(offers) == 1 else "s"))
    for one in offers:
        print("\n%-32s %s -> %s   (%s)" % tuple(map(plain, (one.name, one.now, one.new, age(one, at)))))
        for title, text in (("note", one.remark), ("sum", one.digest), ("read", one.notes),
                            ("in", ", ".join(path[len(PLACE) + 1:] for path in one.files))):
            if text:
                print("    %-5s %s" % (title, plain(text)))
    if waiting:
        print("\nNot yet:")
        for one in sorted(waiting, key=lambda one: (one.name, one.new)):
            print("    %s %s -> %s: %s" % tuple(map(plain, (one.name, one.now, one.new, one.remark))))
    for one in problems:
        print("\nNOT CHECKED: " + plain(one.text))
    sys.stdout.flush()


# --- the message

def key(offer):
    """What makes an offer a new one: the next build of a line that is already offered (26.8.63, 26.8.70) does not."""
    if offer.kind == "digest":
        return "%s %s %s" % (offer.name, offer.now, offer.digest)
    return "%s %s -> %s" % (offer.name, offer.now, ".".join(map(str, numbers(offer.new)[:2])))


def send(name, summary, at):
    """One alert that ends by itself, before Alertmanager would send it a second time."""
    body = [{"labels": {"alertname": name, "severity": "warning"}, "annotations": {"summary": summary},
             "startsAt": at.isoformat(), "endsAt": (at + datetime.timedelta(minutes=30)).isoformat()}]
    try:
        fetch(urllib.request.Request(ALERTS.rstrip("/") + "/api/v2/alerts", data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST"))
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise Stop("Alertmanager did not take the message: %s" % error)


def tell(offers, state, at):
    fresh = [one for one in offers if key(one) not in state["told"] and not all(path.startswith(QUIET) for path in one.files)]
    if not fresh:
        return
    fresh.sort(key=lambda one: (one.kind != "digest", one.kind != "major"))        # what must not wait comes first
    named = fresh[:NAMED]
    names = [short("%s %s -> %s" % (one.name, one.now, one.new)) + (
        " (major)" if one.kind == "major" else " (OTHER CHECKSUM)" if one.kind == "digest" else "") for one in named]
    more = "" if len(fresh) == len(named) else " and %d more, named in the next message" % (len(fresh) - len(named))
    send("ProductsNewVersions", "Newer versions for the products' place: %s%s. Nothing was changed. The list with checksums: "
         "%s/renovate/renovate.py check" % (", ".join(names), more, PLACE), at)
    for one in named:                  # only these: what was not named is still to be told
        state["told"][key(one)] = at.isoformat()


def tell_failed(parts, state, at, cause=""):
    """Once for each part, until it can be checked again: silence must not look like "everything is new"."""
    parts = sorted({str(one) for one in parts})            # a part of the report can lack a name
    whole = WHOLE in parts or LIMITED in parts
    if any(one not in state["failed"] for one in parts):
        if whole:
            what = "failed"
        else:
            what = "failed for " + ", ".join(map(short, parts[:NAMED])) + (
                " and %d more" % (len(parts) - NAMED) if len(parts) > NAMED else "")
        send("ProductsVersionsNotChecked", "The weekly look for newer versions of the products' place %s. %sSee: "
             "journalctl --user -u %s" % (what, cause and cause + ". ", UNIT), at)
    # A check that gave no report says nothing about the parts: what was told of them stays.
    kept = dict(state["failed"]) if whole else {}
    state["failed"] = dict(kept, **{one: state["failed"].get(one, at.isoformat()) for one in parts})


@contextlib.contextmanager
def notebook():
    """What was told and seen before; written back at the end. One run at a time."""
    SHARE.mkdir(parents=True, exist_ok=True)
    with open(str(SHARE / "lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        file, state = SHARE / "state.json", {}
        with contextlib.suppress(FileNotFoundError, ValueError):
            state = json.loads(file.read_text(encoding="utf-8"))
        state = state if isinstance(state, dict) else {}
        for name in ("told", "seen", "failed"):
            state[name] = state[name] if isinstance(state.get(name), dict) else {}
        try:
            yield state
        finally:
            old = now() - datetime.timedelta(days=400)
            for name in ("told", "seen", "failed"):
                state[name] = {what: day for what, day in state[name].items() if (moment(day) or old) > old}
            fresh = SHARE / "state.json.new"
            fresh.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
            os.replace(str(fresh), str(file))


def before(telling):
    """Waits for GitHub if need be. Outside the notebook, so that a check by hand meanwhile gets its answer."""
    SHARE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="run-", dir=str(SHARE)) as scratch:
        files = copy_tracked(Path(scratch))
    wait_for_github(github_needs(json.loads((HERE / "config.json").read_text(encoding="utf-8")), files), telling)


def check(telling):
    early = None
    try:
        before(telling)
    except Exception as error:         # told below, like every other reason
        early = error
    with notebook() as state:
        at, cause = now(), str(early) if isinstance(early, UsedUp) else ""
        failed = [LIMITED if cause else WHOLE]
        try:
            if early:
                raise early
            with tempfile.TemporaryDirectory(prefix="run-", dir=str(SHARE)) as scratch:
                tree, out = Path(scratch) / "tree", Path(scratch) / "out"
                tree.mkdir()
                out.mkdir()
                files = copy_tracked(tree)
                config = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
                report = run(tree, out)
            deps = [(part["packageFile"], dep) for parts in report.values() for part in parts for dep in part.get("deps") or []]
            missed = (collections.Counter(one[:3] for one in pins(config, files))
                      - collections.Counter((path, dep.get("depName"), dep.get("currentValue")) for path, dep in deps))
            offers, waiting, problems = judge(config, report, state["seen"], at)
            problems += [Problem(name, "%s %s in %s: Renovate did not find it" % (name, version, path))
                         for path, name, version in sorted(missed)]
            offers = with_sums(offers, {dep.get("depName"): dep.get("datasource", "") for _, dep in deps}, problems)
            show(offers, waiting, problems, at)
            if telling:
                tell(offers, state, at)
            failed = [one.part for one in problems]
            if problems:
                left = github_left() if any("Failed to look up custom." in one.text for one in problems) else None
                cause = used_up(left[1]) if left and not left[0] else ""
                raise Stop("%d part%s could not be checked, see above%s" % (
                    len(problems), "" if len(problems) == 1 else "s", cause and ". " + cause))
            state["failed"] = {}
        except Exception as error:     # also one nobody thought of, such as a report in another form
            stop = error if isinstance(error, Stop) else Stop("%s: %s" % (type(error).__name__, error))
            if telling:
                try:
                    tell_failed(failed, state, at, cause)
                except Stop as second:
                    if str(second) != str(stop):
                        raise Stop("%s\n%s" % (stop, second))     # the journal is the only place left for the first reason
            raise stop


# --- the timer

def systemctl(*words):
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    try:
        ran = subprocess.run(["systemctl", "--user"] + list(words), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except FileNotFoundError:
        raise Stop("systemd is not here")
    if ran.returncode:
        raise Stop("systemctl %s: %s" % (" ".join(words), plain(ran.stdout.decode("utf-8", "replace").strip())))


def quoted(text):
    """A word for a unit file. ExecStart also expands $, but not Environment: only paths that need neither are taken."""
    if re.search(r"[\"'\\$\n]", text):
        raise Stop("a path with a quote, a backslash, a dollar or a line break: %r" % text)
    return '"%s"' % text.replace("%", "%%")


def install():
    where = subprocess.run(["git", "-C", str(HERE), "rev-parse", "--git-dir", "--git-common-dir"], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL).stdout.decode("utf-8", "replace").splitlines()
    if len(where) != 2 or (HERE / where[0]).resolve() != (HERE / where[1]).resolve():
        raise Stop("install it from the repository itself, not from a second working tree or a copy: the timer reads the files there")
    docker = shutil.which("docker")
    if not docker:
        raise Stop("docker is not here")
    path = quoted("PATH=%s:/usr/local/bin:/usr/bin:/bin" % os.path.dirname(docker))
    alerts = quoted("PRODUCTS_ALERTS=" + ALERTS)
    start = "%s %s check --tell" % (quoted(sys.executable), quoted(str(HERE / "renovate.py")))
    systemctl("show-environment")
    UNITS.mkdir(parents=True, exist_ok=True)
    (UNITS / (UNIT + ".service")).write_text(
        "[Unit]\nDescription=Newer versions for the products' place\nStartLimitIntervalSec=1d\nStartLimitBurst=4\n\n"
        "[Service]\nType=oneshot\nEnvironment=%s\nEnvironment=%s\nExecStart=%s\n"
        "Nice=19\nTimeoutStartSec=100min\nRestart=on-failure\nRestartSec=1h\n" % (path, alerts, start), encoding="utf-8")
    (UNITS / (UNIT + ".timer")).write_text(
        "[Unit]\nDescription=Newer versions for the products' place, Mondays at 07:30\n\n[Timer]\nOnCalendar=Mon *-*-* 07:30:00\n"
        "Persistent=true\n\n[Install]\nWantedBy=timers.target\n", encoding="utf-8")
    systemctl("daemon-reload")
    systemctl("enable", UNIT + ".timer")
    systemctl("restart", UNIT + ".timer")
    print("installed: a look every Monday at 07:30, with the files of %s as they are then" % HERE.parent)
    print("It runs only while you are logged in, unless 'loginctl enable-linger' was run once.")


def remove():
    timer, service = UNITS / (UNIT + ".timer"), UNITS / (UNIT + ".service")
    if timer.exists():
        systemctl("disable", "--now", timer.name)
    if service.exists():
        systemctl("stop", service.name)
    for file in (timer, service):
        with contextlib.suppress(FileNotFoundError):
            file.unlink()
    systemctl("daemon-reload")
    shutil.rmtree(str(SHARE), ignore_errors=True)
    print("removed. The image stays until: docker image rm %s" % IMAGE)


def main(words):
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))        # so that the container and the folder of this run go too
    todo = {("check",): lambda: check(False), ("check", "--tell"): lambda: check(True),
            ("--install",): install, ("--remove",): remove}.get(tuple(words))
    if not todo:
        print("use: renovate.py check [--tell] | --install | --remove", file=sys.stderr)
        return 2
    try:
        todo()
    except Stop as stop:
        print("renovate: %s" % stop, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
