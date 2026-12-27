"""An image goes into this machine's registry only after a scan. Called by products.sh, which has the words `push` and `holes`.

Grype looks for known holes. A serious one (high or critical) for which a fixed version exists stops the push. When the
scan itself went wrong nothing is pushed either, and the exit code says what it was: the numbers are below and in README.md.
"""
import contextlib
import datetime
import fcntl
import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
VERSION = "0.124.0"
SHA256 = "eac3d7bfde660dcf286c32da3e470e1dd957fe5fe31bf4b32967587b35fb28fe"
URL = "https://github.com/anchore/grype/releases/download/v%s/grype_%s_linux_amd64.tar.gz" % (VERSION, VERSION)
SHARE = Path(os.environ.get("PRODUCTS_SHARE") or Path.home() / ".local/share/products")
GRYPE = Path(os.environ.get("PRODUCTS_GRYPE") or SHARE / ("grype-v" + VERSION))
REGISTRY = os.environ.get("PRODUCTS_REGISTRY") or "localhost:5000"
MAX_AGE = datetime.timedelta(days=5)   # of the database, which is made anew every day

OTHER, USE, HOLES, EXCEPTIONS = 1, 2, 10, 11
NO_GRYPE, WRONG_SUM, NO_DATABASE, OLD_DATABASE, GRYPE_ERROR, BAD_REPORT, NOTHING_SEEN = 20, 21, 22, 23, 24, 25, 26
NO_IMAGE, MOVED, NOT_PUSHED = 30, 31, 32

SERIOUS = {"critical": 0, "high": 1}
SEVERITIES = set(SERIOUS) | {"medium", "low", "negligible", "unknown"}
UPGRADE = {"apk": "RUN apk upgrade --no-cache", "deb": "RUN apt-get update && apt-get -y upgrade", "rpm": "RUN dnf -y upgrade"}
SYSTEM_PACKAGES = {"apk", "deb", "rpm", "alpm", "portage"}
# Grype's own words. With "falling back to the distro it is like" behind them it did compare, with a related system.
NO_DATA = re.compile(r"no vulnerability data for this distro release(?!, falling back)")
SHOWN = 10                             # packages in the message of a push; `holes NAME:TAG` shows all
MANIFESTS = ("application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json",
             "application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json")


class Stop(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


def run(words, code, what, **more):
    return run_both(words, code, what, **more)[0]


def run_both(words, code, what, timeout=900, **more):
    """Run a program and give back (what it printed, its warnings); when it fails, stop with this code and its last words."""
    try:
        done = subprocess.run([str(word) for word in words], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout, **more)
    except subprocess.TimeoutExpired:
        raise Stop(code, "%s: no end after %d minutes" % (what, timeout // 60))
    except OSError as error:
        raise Stop(code, "%s: %s" % (what, error))
    if done.returncode:
        raise Stop(code, "%s: %s" % (what, last_words(done.stderr or done.stdout) or "exit code %d" % done.returncode))
    return done.stdout, done.stderr


def last_words(raw):
    text = re.sub(r"\x1b\[[0-9;]*m", "", raw.decode("utf-8", "replace"))
    return " ".join(" ".join(text.split("\n")[-4:]).split())[-400:]


# --- Grype and its database

def get_grype(scratch):                # the pinned Grype, fetched once into the user's own folder
    if os.access(str(GRYPE), os.X_OK):
        return
    if os.environ.get("PRODUCTS_GRYPE"):
        raise Stop(NO_GRYPE, "%s is not there" % GRYPE)
    print("fetching Grype %s, once ..." % VERSION, flush=True)
    packed, new = scratch / "grype.tgz", GRYPE.with_suffix(".new")
    run(["curl", "-fsSL", "-o", packed, URL], NO_GRYPE, "cannot download Grype, so nothing was scanned")
    if digest_of(packed) != "sha256:" + SHA256:
        raise Stop(WRONG_SUM, "the checksum of Grype is wrong, so it was not used and nothing was scanned.\n"
                              "  Try once more; if it stays wrong, do not go around it: ask who looks after this folder.")
    try:
        with tarfile.open(str(packed)) as archive, open(str(new), "wb") as out:
            shutil.copyfileobj(archive.extractfile("grype"), out)
        new.chmod(0o755)
        os.replace(str(new), str(GRYPE))
    except (OSError, KeyError, tarfile.TarError) as error:
        raise Stop(NO_GRYPE, "cannot unpack Grype, so nothing was scanned: %s" % error)


def digest_of(path):
    with open(str(path), "rb") as file:
        return digest(file)


def digest(file):
    total = hashlib.sha256()
    for part in iter(lambda: file.read(1 << 20), b""):
        total.update(part)
    return "sha256:" + total.hexdigest()


class Grype:
    """Grype with settings of ours only: a .grype.yaml or a GRYPE_ variable of the user could hide holes without a word."""

    def __init__(self, scratch):
        get_grype(scratch)
        self.scratch = scratch
        self.config = scratch / "grype.yaml"
        self.config.write_text(json.dumps({             # JSON is YAML too
            "check-for-app-update": False, "external-sources": {"enable": False},
            "registry": {"insecure-use-http": True},    # the registry of this machine, on 127.0.0.1
            "db": {"cache-dir": str(SHARE / "grype-db"), "auto-update": False, "validate-age": True,
                   "max-allowed-built-age": "%dh" % (MAX_AGE.total_seconds() // 3600)}}))
        keep = {"PATH", "SSL_CERT_FILE", "SSL_CERT_DIR"}
        self.env = {name: value for name, value in os.environ.items() if name in keep or name.lower().endswith("_proxy")}
        self.env.update(HOME=str(scratch), TMPDIR=str(scratch))
        self.renew()

    def ask(self, *words):
        return [GRYPE, "-c", self.config] + list(words)

    def renew(self):
        print("renewing the list of known holes ...", flush=True)
        trouble = ""
        try:
            run(self.ask("db", "update"), NO_DATABASE, "it could not be renewed", env=self.env, cwd=str(self.scratch))
        except Stop as stop:
            trouble = str(stop)
        # `db status` fails for an unusable database and still says in its answer why.
        try:
            done = subprocess.run([str(word) for word in self.ask("db", "status", "-o", "json")], env=self.env, timeout=300,
                                  cwd=str(self.scratch), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            state = json.loads(done.stdout.decode("utf-8"))
            built = str(state.get("built") or "")
            made = datetime.datetime.strptime(built[:19], "%Y-%m-%dT%H:%M:%S") if built and built[:4] != "0001" else None
        except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired) as error:
            raise Stop(NO_DATABASE, "the list of known holes cannot be read, so nothing was scanned: %s" % (trouble or error))
        if made:
            age = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - made
            if not -datetime.timedelta(days=1) <= age <= MAX_AGE:
                raise Stop(OLD_DATABASE, "the list of known holes is of %s, more than %d days from today, so nothing was scanned.\n"
                                         "  %s" % (built[:10], MAX_AGE.days, trouble or "Is the clock of this machine right?"))
        if not made or state.get("valid") is not True or done.returncode:
            raise Stop(NO_DATABASE, "there is no usable list of known holes, so nothing was scanned.\n  %s\n"
                                    "  It needs the internet once a day and up to 9 GB free in %s." % (trouble or state.get("error"), SHARE))
        if trouble:
            print("  not renewed, the one of %s is used (allowed: %d days). %s" % (built[:10], MAX_AGE.days, trouble))

    def scan(self, target, config=None):
        """The findings of one image, as a Report. config: the digest that the scanned image must have."""
        report, parts = self.scratch / "report.json", self.scratch / "parts.json"
        for old in (report, parts):
            with contextlib.suppress(FileNotFoundError):
                old.unlink()
        _, warnings = run_both(self.ask("-o", "json=%s" % report, "-o", "cyclonedx-json=%s" % parts, target), GRYPE_ERROR,
                               "Grype failed, so the image is not scanned", env=self.env, cwd=str(self.scratch))
        try:
            said = json.loads(report.read_text(encoding="utf-8"))
            seen = json.loads(parts.read_text(encoding="utf-8")).get("components") or []
            packages = sum(part["type"] in ("library", "application") for part in seen)
            # Not the `purl`: a system package has none when its system is not known.
            of_system = any(one["name"] == "syft:package:type" and one["value"] in SYSTEM_PACKAGES
                            for part in seen for one in part.get("properties") or [])
            found = Report(said)
            if said["descriptor"]["name"] != "grype" or (config and said["source"]["target"]["imageID"] != config):
                raise ValueError("it is about something else")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise Stop(BAD_REPORT, "the report of Grype cannot be read, so the image counts as not scanned: %s: %s"
                       % (type(error).__name__, error))
        if not packages:
            raise Stop(NOTHING_SEEN, "Grype recognised no package in this image, so it cannot say anything about it: not scanned.\n"
                                     "  Build it on a usual base image (alpine, debian), or keep the lists of packages in it.")
        # Grype compares the packages of a system with the list of that very release. Without one it finds little or nothing, ends well
        # and only warns.
        unknown = NO_DATA.search(warnings.decode("utf-8", "replace"))
        if unknown or (of_system and not found.system):
            raise Stop(NOTHING_SEEN, "%s, so the packages of the system could not be checked: not scanned.\n"
                                     "  Build it on a usual base image (alpine, debian) of a usual release, and keep its /etc/os-release."
                       % ("Grype knows no holes of the system %s" % (found.system or "in this image") if unknown
                          else "Grype cannot tell which system is in this image"))
        return found


class Report:
    def __init__(self, said):
        self.packages = {}             # (name, version, type) -> its serious holes with a fix: [(severity, ids, fixed version)]
        self.unfixed = self.lesser = 0
        if not isinstance(said["matches"], list):
            raise ValueError("no list of matches")
        for match in said["matches"]:
            hole, package = match["vulnerability"], match["artifact"]
            severity = hole["severity"].lower()
            if severity not in SEVERITIES:
                raise ValueError("unknown severity %s" % severity)
            fix = hole.get("fix") or {}
            if severity not in SERIOUS:
                self.lesser += 1
            elif fix.get("state") != "fixed" and not fix.get("versions"):
                self.unfixed += 1
            else:
                # Several lines of a package may each have a fix (3.8.12, 3.9.5): Grype suggests the one for this line.
                best = [(one.get("fix") or {}).get("suggestedVersion") for one in match.get("matchDetails") or []]
                best = [one for one in best if one] or fix.get("versions") or [""]
                ids = [hole["id"]] + [one["id"] for one in match.get("relatedVulnerabilities") or []]
                key = (package["name"], package["version"], package["type"])
                self.packages.setdefault(key, []).append((severity, ids, max(best, key=in_order)))
        distro = said.get("distro") or {}
        self.system = " ".join(filter(None, (distro.get("name"), distro.get("version"))))
        self.ended = any(alert.get("type") == "distro-eol" for one in said.get("alertsByPackage") or []
                         for alert in one.get("alerts") or [])


def in_order(version):
    """So that 3.5.10 comes after 3.5.9 and r13 after r9."""
    return [(1, int(part), "") if part.isdigit() else (0, 0, part) for part in re.findall(r"[0-9]+|[a-z]+", version.lower())]


# --- exceptions

def exceptions(path):
    """{hole: (last day, reason)} of a product's own file; each line: HOLE YYYY-MM-DD REASON."""
    held = {}
    if path is None:
        return held
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError) as error:
        raise Stop(EXCEPTIONS, "cannot read the exceptions: %s" % error)
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            hole, day, reason = line.split(None, 2)
            if not re.match(r"[A-Za-z]+-[A-Za-z0-9:._-]*[0-9][A-Za-z0-9:._-]*$", hole) or not re.match(r"\d{4}-\d\d-\d\d$", day):
                raise ValueError
            until = datetime.datetime.strptime(day, "%Y-%m-%d").date()
        except ValueError:
            raise Stop(EXCEPTIONS, "%s, line %d is no exception. It must be: HOLE YYYY-MM-DD REASON, as in\n"
                                   "  CVE-2026-12345 2027-01-31 we never open files of strangers" % (path, number))
        if hole.upper() not in held or held[hole.upper()][0] < until:
            held[hole.upper()] = (until, reason)
    return held


# --- what a person reads

def excepted(ids, held):
    """The exceptions that let a finding through, or would if none had ended: ([name], [name without an exception]).

    An advisory of a system may be one finding for many holes: one for it, or one for each of its holes, is needed."""
    own, related = ids[0], list(dict.fromkeys(ids[1:]))
    related = [one for one in related if one.upper().startswith("CVE-")] or related
    known = [one for one in related if one.upper() in held]
    ways = [[own]] if own.upper() in held else []
    if known and len(known) == len(related):
        ways.append(known)
    if ways:
        return max(ways, key=lambda names: min(held[one.upper()][0] for one in names)), []
    return known, [one for one in related if one not in known] if known else []


def judge(found, held, file=None, everything=False):
    """The lines to print about a report, and the packages that stop it. held: the exceptions of the product, from this file."""
    today, stopping, through, expired, missing = datetime.date.today(), {}, {}, {}, {}
    for key, holes in found.packages.items():
        for severity, ids, fixed in holes:
            names, without = excepted(ids, held)
            ended = [one for one in names if held[one.upper()][0] < today]
            if names and not ended and not without:
                through.update((one, "%s until %s" % (one, held[one.upper()][0])) for one in names)
                continue
            expired.update((one, "  the exception for %s ended on %s (%s)" % ((one,) + held[one.upper()])) for one in ended)
            if without:
                missing[ids[0]] = "  %s is also about %s: no exception" % (ids[0], ", ".join(without if everything else without[:5]) + (
                    " and %d more" % (len(without) - 5) if without[5:] and not everything else ""))
            stopping.setdefault(key, []).append((severity, ids[0], fixed))
    lines = []
    order = sorted(stopping, key=lambda key: (min(SERIOUS[hole[0]] for hole in stopping[key]), key))
    for key in order if everything else order[:SHOWN]:
        holes = sorted(set(stopping[key]), key=lambda hole: (SERIOUS[hole[0]], hole[1]))
        names = list(dict.fromkeys("%s (%s)" % (hole[1], hole[0]) for hole in holes))
        fixed = max((hole[2] for hole in holes), key=in_order)
        lines.append("  %-44s %s" % ("%s %s -> %s" % (key[0], key[1], fixed or "a newer one"), ", ".join(names) if everything else
                                     names[0] + (" and %d more" % (len(names) - 1) if names[1:] else "")))
    if len(order) > SHOWN and not everything:
        lines.append("  and %d more packages" % (len(order) - SHOWN))
    lines += [expired[name] for name in sorted(expired)] + [missing[name] for name in sorted(missing)]
    if through:
        lines.append("  let through by an exception: %s%s" % (", ".join(through[name] for name in sorted(through)),
                                                                      " (in %s)" % file if file else ""))
    if found.unfixed or found.lesser:
        lines.append("  also known, does not stop: %d serious without a fixed version, %d less serious" % (found.unfixed, found.lesser))
    if found.ended:
        lines.append("  %s gets no more repairs: take a newer base image (FROM)" % found.system)
    if not found.system:
        lines.append("  no operating system recognised: only the other packages were checked")
    return lines, order


def next_steps(packages, image, file):
    kinds, lines = {key[2] for key in packages}, ["Next step:"]
    for kind in sorted(kinds & set(UPGRADE)):
        lines.append("  packages of the system: put `%s` after FROM in the Dockerfile" % UPGRADE[kind])
    if "binary" in kinds:
        lines.append("  %s: a newer base image (FROM)" % ", ".join(sorted({key[0] for key in packages if key[2] == "binary"})))
    if kinds - set(UPGRADE) - {"binary"}:
        lines.append("  %s: raise the version where the product asks for it (requirements.txt, package.json, go.mod ...)"
                     % ", ".join(sorted({key[0] for key in packages if key[2] not in UPGRADE and key[2] != "binary"})[:5]))
    return lines + ["  then: docker build --pull --no-cache -t %s FOLDER, and the same push again" % image,
                    "  all holes: ./products.sh holes %s" % image[len(REGISTRY) + 1:],
                    "  if it cannot be repaired now: a line `HOLE YYYY-MM-DD REASON` in %s (README.md)" % file]


# --- images

def image_name(word):
    name = word[len(REGISTRY) + 1:] if word.startswith(REGISTRY + "/") else word
    if not re.match(r"[a-z0-9]+(?:(?:[._/]|__|-+)[a-z0-9]+)*:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$", name):
        raise Stop(USE, "an image is NAME:TAG, as in hello:1 (or %s/hello:1); not: %s" % (REGISTRY, word))
    return name.rsplit(":", 1)[0], REGISTRY + "/" + name


def exceptions_file(repository, words):
    """The file named after the image, or else holes.txt in the folder beside this script that has the product's name.
    A name with a / is another product, also when it ends alike (mail/hello): its file must be named."""
    usual = HERE / repository / "holes.txt"
    return Path(words[0]) if words else usual if "/" not in repository and usual.exists() else None


def local_id(image):
    said = run(["docker", "image", "inspect", "--format", "{{.Id}}", image], NO_IMAGE,
               "docker has no image %s here (docker build -t %s FOLDER)" % (image, image)).decode().strip()
    if not re.match(r"sha256:[0-9a-f]{64}$", said):
        raise Stop(NO_IMAGE, "docker gives no id for %s" % image)
    return said


def save(which, scratch):
    """The image as a file, taken by its id and not by its tag: (file, digest of its config, which names all its layers)."""
    path = scratch / "image.tar"
    run(["docker", "image", "save", "-o", path, which], NO_IMAGE, "docker cannot write the image into a file")
    try:
        with tarfile.open(str(path)) as archive:
            images = json.load(archive.extractfile("manifest.json"))
            if len(images) != 1:
                raise ValueError("it holds %d images; build it for one platform" % len(images))
            return path, digest(archive.extractfile(images[0]["Config"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, tarfile.TarError) as error:
        raise Stop(NO_IMAGE, "the image that docker saved cannot be read: %s" % error)


def registry(repository, name, body=None, kind=None):
    """Read a manifest (its bytes and its kind), or write one."""
    asked = urllib.request.Request("http://%s/v2/%s/manifests/%s" % (REGISTRY, repository, name), data=body,
                                   method="PUT" if body else "GET", headers={"Content-Type": kind} if body else {"Accept": ", ".join(MANIFESTS)})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(asked, timeout=60) as answer:
            return answer.read(), answer.headers.get("Content-Type", "")
    except (OSError, ValueError) as error:
        raise Stop(NOT_PUSHED, "the registry %s does not do its part: %s" % (REGISTRY, error))


def configs(repository, raw):
    """The configs of all images under a manifest; what docker adds about the build is no image."""
    said = json.loads(raw.decode("utf-8"))
    if "manifests" not in said:
        return [said["config"]["digest"]]
    return [one for child in said["manifests"]
            if (child.get("annotations") or {}).get("vnd.docker.reference.type") != "attestation-manifest"
            for one in configs(repository, registry(repository, child["digest"])[0])]


def push(words):
    if not 1 <= len(words) <= 2:
        raise Stop(USE, "use: products.sh push NAME:TAG [EXCEPTIONS]")
    repository, image = image_name(words[0])
    file = exceptions_file(repository, words[1:])
    held = exceptions(file)
    which = local_id(image)
    with workplace() as scratch:
        grype = Grype(scratch)
        path, config = save(which, scratch)
        print("scanning %s ..." % image, flush=True)
        found = grype.scan("docker-archive:%s" % path, config)
        path.unlink()
        lines, stopping = judge(found, held, file)
        if stopping:
            print("%s was NOT pushed: %d package%s with serious holes that a newer version closes" % (
                image, len(stopping), "s" * (len(stopping) > 1)))
            print("\n".join(lines + next_steps(stopping, image, file or "a file of the product, then push %s FILE" % words[0])))
            return HOLES
        if local_id(image) != which:
            raise Stop(MOVED, "%s became another image during the scan. Nothing was pushed; run it again." % image)
        # Docker pushes tags only, and a tag can move until the last moment. So the scanned image goes up under a tag made of
        # its own id; what arrived is compared; then the registry gives that very manifest the wanted tag.
        own = "scanned-" + which[7:19]
        run(["docker", "image", "tag", which, "%s/%s:%s" % (REGISTRY, repository, own)], NOT_PUSHED, "docker cannot tag the image")
        try:
            run(["docker", "push", "%s/%s:%s" % (REGISTRY, repository, own)], NOT_PUSHED, "docker push failed")
        finally:
            subprocess.run(["docker", "image", "rm", "%s/%s:%s" % (REGISTRY, repository, own)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        manifest, kind = registry(repository, own)
        try:
            same = set(configs(repository, manifest)) == {config}
        except (ValueError, KeyError, TypeError, AttributeError):
            same = False
        if not same:
            raise Stop(NOT_PUSHED, "what arrived in the registry is not only the scanned image, so it did not get the tag.\n"
                                   "  Build it for one platform, and push again.")
        remember(repository, file)     # before the tag: `holes` must know them as soon as the image can run
        registry(repository, image.rsplit(":", 1)[1], manifest, kind)
        if os.environ.get("PRODUCTS_DIGEST_FD"):                   # `ship` deploys this digest and never asks the tag, which others can write
            os.write(int(os.environ["PRODUCTS_DIGEST_FD"]), digest(io.BytesIO(manifest)).encode("ascii"))
    print("%s is scanned and pushed" % image)
    print("\n".join(lines), end="\n" if lines else "")
    return 0


# --- the images that run now

def accepted(repository):
    return SHARE / "accepted" / urllib.parse.quote(repository, safe="")


def remember(repository, file):
    """The exceptions with which an image went in, for `holes`: the running image does not say where its file lies."""
    kept = accepted(repository)
    kept.parent.mkdir(parents=True, exist_ok=True)
    new = kept.with_name(kept.name + ".new")
    new.write_text(file.read_text(encoding="utf-8") if file else "", encoding="utf-8")
    os.replace(str(new), str(kept))


def running():
    """[(product, image, image by digest or "")] of all pods of the products."""
    def ask(*words):
        said = run(["kubectl", "get"] + list(words) + ["-o", "json"], OTHER, "the cluster does not answer", timeout=60)
        try:
            return json.loads(said.decode("utf-8"))["items"]
        except (ValueError, KeyError, TypeError):
            raise Stop(OTHER, "the answer of the cluster cannot be read")
    products = {one["metadata"]["name"] for one in ask("namespaces", "-l", "products/product=true")}
    found = set()
    for pod in ask("pods", "--all-namespaces"):
        state = pod.get("status") or {}
        if pod["metadata"]["namespace"] not in products or state.get("phase") in ("Succeeded", "Failed"):
            continue
        ids = {one["name"]: one.get("imageID") or "" for one in state.get("containerStatuses") or []}
        for one in pod["spec"]["containers"]:
            by_digest = ids.get(one["name"], "").split("://")[-1]
            found.add((pod["metadata"]["namespace"], one["image"], by_digest if "@sha256:" in by_digest else ""))
    return sorted(found)


def holes(words):
    if len(words) > 2:
        raise Stop(USE, "use: products.sh holes [NAME:TAG [EXCEPTIONS]]")
    if words:                          # one image of docker, everything about it, no push
        repository, image = image_name(words[0])
        file = exceptions_file(repository, words[1:])
        held = exceptions(file)
        which = local_id(image)
        with workplace() as scratch:
            grype = Grype(scratch)
            path, config = save(which, scratch)
            return tell(image, grype.scan("docker-archive:%s" % path, config), held, file)
    images = running()
    if not images:
        print("no product runs")
        return 0
    ours = [one for one in images if one[1].startswith(REGISTRY + "/")]
    code, done = 0, {}
    if ours:
        with workplace() as scratch:
            grype = Grype(scratch)
            for product, image, by_digest in ours:
                try:
                    if not by_digest.startswith(REGISTRY + "/"):
                        raise Stop(NO_IMAGE, "it has not started, or the cluster does not say which image it is")
                    if by_digest not in done:
                        done[by_digest] = grype.scan("registry:" + by_digest)
                    held = accepted(by_digest[len(REGISTRY) + 1:].split("@")[0])
                    said = tell("%s: %s" % (product, image), done[by_digest], exceptions(held if held.exists() else None))
                    code = code or said
                except Stop as stop:   # the others are still worth a look; the exit code tells of the gap
                    print("%s: %s: NOT SCANNED\n  %s" % (product, image, stop))
                    code = stop.code if code in (0, HOLES) else code
    for product, image, _ in images:
        if not image.startswith(REGISTRY + "/"):
            print("%s: %s: not scanned, it was not built here; a newer tag brings its repairs" % (product, image))
    if code == HOLES:
        print("Next step: build and push the image again under a new tag, then `up`. The push says what to change.")
    return code


def tell(title, found, held, file=None):
    lines, stopping = judge(found, held, file, everything=True)
    print("%s: %s" % (title, "%d package%s with serious holes that a newer version closes" % (
        len(stopping), "s" * (len(stopping) > 1)) if stopping else "no serious hole that a newer version closes"))
    print("\n".join(lines), end="\n" if lines else "", flush=True)
    return HOLES if stopping else 0


@contextlib.contextmanager
def workplace():
    """A folder for this run, deleted at its end; not in /tmp, which may be small. One scan at a time: they share a database."""
    try:
        SHARE.mkdir(parents=True, exist_ok=True)
        with open(str(SHARE / "scan.lock"), "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("another scan is running, waiting for it ...", flush=True)
                fcntl.flock(lock, fcntl.LOCK_EX)
            with tempfile.TemporaryDirectory(prefix="scan-", dir=str(SHARE)) as scratch:
                yield Path(scratch)
    except OSError as error:
        raise Stop(OTHER, "cannot write in %s: %s" % (SHARE, error))


def main(words):
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))        # so that the folder of this run goes too
    try:
        return {"push": push, "holes": holes}[words[0]](words[1:])
    except Stop as stop:
        sys.stdout.flush()
        print("products: %s" % stop, file=sys.stderr)
        return stop.code
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
