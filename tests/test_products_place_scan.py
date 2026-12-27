"""deploy/products/scan.py: no image reaches the registry unscanned. docker, Grype, curl and kubectl are fakes, the registry
is a small server in this process; no network."""
import contextlib
import datetime
import hashlib
import http.server
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path

PLACE = Path(__file__).resolve().parent.parent / "deploy" / "products"
LINUX = sys.platform.startswith("linux")
NOW = datetime.datetime.now(datetime.timezone.utc)
KIND = "application/vnd.oci.image.manifest.v1+json"


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def day(shift):
    return (datetime.date.today() + datetime.timedelta(days=shift)).isoformat()


def hole(name="CVE-2026-1000", severity="High", fixed=("1.10",), package="openssl", version="1.9", kind="apk", **more):
    return {"vulnerability": {"id": name, "severity": severity, "fix": {"state": "fixed" if fixed else "unknown", "versions": list(fixed)}},
            "relatedVulnerabilities": [{"id": one} for one in more.get("related", ())],
            "matchDetails": [{"fix": {"suggestedVersion": more["suggested"]}}] if "suggested" in more else [{}],
            "artifact": {"name": package, "version": version, "type": kind}}


class Registry(http.server.ThreadingHTTPServer):
    """Manifests only. The fake docker leaves a note about its push in a file; the registry has that tag from then on."""

    def __init__(self, note):
        self.blobs, self.tags, self.note = {}, {}, note
        super().__init__(("127.0.0.1", 0), Answer)

    def look(self):
        if self.note.exists():
            tag, which = self.note.read_text().split()
            self.tags[tag] = which


class Answer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.look()
        name = self.path.split("/")[-1]
        raw = self.server.blobs.get(self.server.tags.get(name, name))
        self.send_response(200 if raw else 404)
        self.send_header("Content-Type", KIND)
        self.end_headers()
        self.wfile.write(raw or b"")

    def do_PUT(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.blobs[digest(raw)] = raw
        self.server.tags[self.path.split("/")[-1]] = digest(raw)
        self.send_response(201)
        self.end_headers()

    def log_message(self, *_):
        pass


@unittest.skipUnless(LINUX, "the place for products is a Linux machine")
class ScanCase(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.top = Path(holder.name)
        (self.top / "bin").mkdir()
        (self.top / "share").mkdir()
        self.registry = Registry(self.top / "pushed")
        threading.Thread(target=self.registry.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.registry.server_close)
        self.addCleanup(self.registry.shutdown)
        self.host = "localhost:%d" % self.registry.server_port
        self.image, self.config = self.build(b'{"os": "linux"}')
        self.put("id", self.image)
        self.put("push", self.image)
        self.put("status", json.dumps({"built": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "valid": True}))
        self.put("parts", json.dumps({"components": [{"type": "library"}, {"type": "file"}]}))
        self.report()
        self.fake("docker", 'case "$1 $2" in\n"image inspect") [ -s T/id ] || { echo "No such image" >&2; exit 1; }; cat T/id ;;\n'
                  '"image save") cp "T/tar-${5#sha256:}" "$4" ;;\n"image "*) ;;\n'
                  'push*) [ ! -e T/no-push ] || { echo "refused by the registry" >&2; exit 1; }; echo "${2##*:} $(cat T/push)" > T/pushed ;;\nesac')
        self.fake("grype", 'env | cut -d= -f1 | sort > T/env; pwd > T/cwd; shift; cp "$1" T/config; shift\n'
                  'case "$1 $2" in\n"db update") [ ! -e T/offline ] || { echo "no route to host" >&2; exit 1; } ;;\n'
                  '"db status") cat T/status; ! grep -q "false" T/status ;;\n'
                  '*) [ ! -e T/grype-fails ] || { echo "Grype has a bad day" >&2; exit 1; }\n'
                  '   cp T/report "${2#json=}"; cp T/parts "${4#cyclonedx-json=}"; [ ! -e T/warning ] || cat T/warning >&2; echo "$5" >> T/scanned; [ ! -e T/meanwhile ] || . T/meanwhile ;;\nesac')
        self.fake("curl", 'echo "$*" >> T/curl; [ -e T/download ] || exit 22; cp T/download "$3"')
        self.fake("kubectl", 'case "$1 $2" in\n"get namespaces") cat T/namespaces ;;\n"get pods") cat T/pods ;;\nversion*) ;;\nesac')

    def put(self, name, text):
        (self.top / name).write_text(text, encoding="utf-8")

    def fake(self, name, body):
        path = self.top / "bin" / name
        path.write_text("#!/bin/bash\n%s\n" % body.replace("T/", "%s/" % self.top))
        path.chmod(0o755)

    def build(self, config, copies=1):
        """An image as docker saves it, and its manifest in the registry's store: (id, digest of the config)."""
        manifest = json.dumps({"config": {"digest": digest(config)}, "layers": []}).encode()
        listed = json.dumps([{"Config": "config.json", "Layers": []}] * copies).encode()
        with tarfile.open(str(self.top / ("tar-" + digest(manifest)[7:])), "w") as archive:
            for path, raw in (("config.json", config), ("manifest.json", listed)):
                entry = tarfile.TarInfo(path)
                entry.size = len(raw)
                archive.addfile(entry, io.BytesIO(raw))
        self.registry.blobs[digest(manifest)] = manifest
        return digest(manifest), digest(config)

    def report(self, *matches):
        self.put("report", json.dumps({"matches": list(matches), "descriptor": {"name": "grype"}, "distro": {"name": "alpine", "version": "3.23"},
                                       "source": {"target": {"imageID": self.config}}}))

    def products(self, *words, place=PLACE, **env):
        """products.sh with the fakes: (exit code, what it said)."""
        full = {"PATH": "%s/bin:%s" % (self.top, os.environ["PATH"]), "HOME": str(self.top), "LC_ALL": "C",
                "PRODUCTS_REGISTRY": self.host, "PRODUCTS_SHARE": str(self.top / "share"),
                "PRODUCTS_GRYPE": str(self.top / "bin" / "grype")}
        full.update(env)
        done = subprocess.run(["bash", str(place / "products.sh")] + [str(word) for word in words], env=full, cwd=str(self.top),
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        return done.returncode, done.stdout

    def system(self, name, version, warning="", kind="deb"):
        """An image with packages of a system, as Grype 0.124.0 tells of it: a warning, no failure, and no purl without a system."""
        said = json.loads((self.top / "report").read_text())
        said["distro"] = {"name": name, "version": version, "idLike": None}
        self.put("report", json.dumps(said))
        self.put("parts", json.dumps({"components": [{"type": "library", "name": "openssl", "version": "3.0.7-1", "properties": [
            {"name": "syft:package:foundBy", "value": "a-cataloger"}, {"name": "syft:package:type", "value": kind}]}]}))
        self.put("warning", warning)

    def assert_stops(self, code, *texts, words=("push", "hello:1"), **env):
        """The push ends with this code and these words, and the registry was given nothing."""
        done, said = self.products(*words, **env)
        self.assertEqual(code, done, said)
        for text in texts:
            self.assertIn(text, said)
        self.assertNotIn("Traceback", said)
        self.assertEqual({}, self.registry.tags)
        self.assertFalse((self.top / "pushed").exists(), "docker push ran")
        self.assertEqual([], list((self.top / "share").glob("scan-*")), "the scratch folder stayed")
        return said


class TestPush(ScanCase):
    def test_products_place_scan_a_clean_image_is_pushed(self):
        self.report(hole(fixed=()), hole(severity="Medium"), hole(severity="Unknown"))
        done, said = self.products("push", "hello:1")
        self.assertEqual(0, done, said)
        self.assertEqual({"scanned-" + self.image[7:19]: self.image, "1": self.image}, self.registry.tags)
        self.assertIn("is scanned and pushed", said)
        self.assertIn("1 serious without a fixed version, 2 less serious", said)
        self.assertRegex((self.top / "scanned").read_text(), r"^docker-archive:/")

    def test_products_place_scan_ship_learns_the_digest_from_the_scan(self):
        """The tag is open to every program of the machine; what `ship` deploys must not come from there."""
        self.report()
        place = "import sys\nsys.path.insert(0, %r)\nimport os, ship\n" % str(PLACE) + (
            "class Main:\n    main = lambda self: None\n    comes_after = lambda self, *_: True\n"
            "work = ship.Work('hello', Main(), 'abcdef012345' + '0' * 28, ship.BUILDS / 'hello', os.open(os.devnull, 0), False, True, True)\n"
            "work.holes = None\nwork.push()\nprint(work.digest)")
        real = Answer.do_PUT
        self.addCleanup(setattr, Answer, "do_PUT", real)

        def put(handler):              # somebody else writes the same tag right behind
            real(handler)
            if handler.path.endswith("/abcdef012345"):
                handler.server.tags["abcdef012345"] = "sha256:" + "f" * 64
        Answer.do_PUT = put
        env = {"PATH": "%s/bin:%s" % (self.top, os.environ["PATH"]), "HOME": str(self.top), "LC_ALL": "C", "PRODUCTS_REGISTRY": self.host,
               "PRODUCTS_SHARE": str(self.top / "share"), "PRODUCTS_GRYPE": str(self.top / "bin/grype"), "PYTHONDONTWRITEBYTECODE": "1"}
        done = subprocess.run([sys.executable, "-c", place], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(done.stdout.decode().splitlines()[-1], self.image, done.stdout.decode())

    def test_products_place_scan_a_serious_hole_with_a_fix_stops(self):
        self.report(hole("CVE-2026-1", "High", ["1.9"]), hole("CVE-2026-2", "Critical", ["1.10"]), hole("CVE-2026-1", "High", ["1.9"]),
                    hole("GHSA-aaaa-bbbb-cc22", "High", ["3.8.12", "3.9.5"], "pip", "3.9.0", "python", suggested="3.8.12"),
                    hole("CVE-2026-3", "High", ["3.14.9"], "python", "3.14.0", "binary"))
        said = self.assert_stops(10, "NOT pushed: 3 packages", "openssl 1.9 -> 1.10 ", "CVE-2026-2 (critical) and 1 more",
                                 "pip 3.9.0 -> 3.8.12 ", "GHSA-aaaa-bbbb-cc22 (high)", "apk upgrade", "python: a newer base image",
                                 "pip: raise the version", "Next step:")
        self.assertLess(len(said.splitlines()), 20)

    def test_products_place_scan_many_packages_stay_few_lines(self):
        self.report(*[hole(package="p%02d" % number) for number in range(40)])
        said = self.assert_stops(10, "NOT pushed: 40 packages", "and 30 more packages", "./products.sh holes hello:1")
        self.assertLess(len(said.splitlines()), 25)
        done, said = self.products("holes", "hello:1")
        self.assertEqual(10, done)
        self.assertIn("p39 ", said)

    def test_products_place_scan_a_fix_without_a_version_stops_too(self):
        match = hole()
        match["vulnerability"]["fix"]["versions"] = []
        self.report(match)
        self.assert_stops(10, "openssl 1.9 -> a newer one")

    def test_products_place_scan_an_exception_holds_until_its_day(self):
        self.report(hole("GHSA-aaaa-bbbb-cc22", related=["CVE-2026-7"]))
        self.put("holes.txt", "# ours\n\nCVE-2026-7 %s nobody can reach it\n" % day(0))
        done, said = self.products("push", "hello:1", self.top / "holes.txt")
        self.assertEqual(0, done, said)
        self.assertIn("let through by an exception: CVE-2026-7 until %s" % day(0), said)

    def test_products_place_scan_an_expired_exception_stops_and_says_so(self):
        self.report(hole("CVE-2026-7"))
        self.put("holes.txt", "CVE-2026-7 %s nobody can reach it\n" % day(-1))
        self.assert_stops(10, "the exception for CVE-2026-7 ended on %s (nobody can reach it)" % day(-1),
                          words=("push", "hello:1", self.top / "holes.txt"))

    def test_products_place_scan_an_exception_is_for_one_hole(self):
        self.report(hole("CVE-2026-7"), hole("CVE-2026-70"))
        self.put("holes.txt", "CVE-2026-7 %s nobody can reach it\n" % day(9))
        said = self.assert_stops(10, "CVE-2026-70 (high)", words=("push", "hello:1", self.top / "holes.txt"))
        self.assertNotIn("and 1 more", said)

    def test_products_place_scan_a_wrong_exception_stops(self):
        for line in ("CVE-2026-7 %s" % day(9), "CVE-2026-7 soon because", "* %s all of them" % day(9), "CVE-* %s all of them" % day(9),
                     "CVE-2026-7 2026-02-30 no such day", "%s CVE-2026-7 the wrong way round" % day(9)):
            self.put("holes.txt", "# ours\n%s\n" % line)
            self.assert_stops(11, "line 2 is no exception", words=("push", "hello:1", self.top / "holes.txt"))
        self.assert_stops(11, "cannot read the exceptions", words=("push", "hello:1", self.top / "none.txt"))

    def test_products_place_scan_the_name_of_an_image(self):
        for name in ("hello", "Hello:1", "elsewhere.example/a:b/hello:1", "../x:1", "hello:1@sha256:00", "-x:1", ""):
            self.assert_stops(2, "an image is NAME:TAG", words=("push", name))
        self.assert_stops(2, "use:", words=("push",))
        done, said = self.products("push", self.host + "/hello:1")
        self.assertEqual(0, done, said)


class TestPushedIsScanned(ScanCase):
    def test_products_place_scan_a_tag_that_moves_during_the_scan(self):
        other, _ = self.build(b'{"os": "linux", "other": 1}')
        self.put("meanwhile", "echo %s > %s/id" % (other, self.top))
        self.assert_stops(31, "became another image during the scan")

    def test_products_place_scan_another_image_that_arrives_gets_no_tag(self):
        other, _ = self.build(b'{"os": "linux", "other": 1}')
        index = json.dumps({"manifests": [{"digest": self.image}, {"digest": other}]}).encode()
        self.registry.blobs[digest(index)] = index
        for arrives in (other, digest(index)):
            self.put("push", arrives)
            done, said = self.products("push", "hello:1")
            self.assertEqual(32, done, said)
            self.assertIn("is not only the scanned image", said)
            self.assertNotIn("1", self.registry.tags)

    def test_products_place_scan_an_index_with_the_notes_of_the_build_is_the_image(self):
        notes = {"digest": "sha256:" + "0" * 64, "annotations": {"vnd.docker.reference.type": "attestation-manifest"}}
        index = json.dumps({"manifests": [{"digest": self.image}, notes]}).encode()
        self.registry.blobs[digest(index)] = index
        self.put("push", digest(index))
        done, said = self.products("push", "hello:1")
        self.assertEqual(0, done, said)
        self.assertEqual(digest(index), self.registry.tags["1"])

    def test_products_place_scan_a_failed_push_and_a_missing_image(self):
        self.put("no-push", "")
        self.assert_stops(32, "docker push failed", "refused by the registry")
        self.put("id", "")
        self.assert_stops(30, "docker has no image", "docker build -t")

    def test_products_place_scan_a_file_with_several_images(self):
        self.build(b'{"os": "linux"}', copies=2)
        self.assert_stops(30, "it holds 2 images")


class TestNotScanned(ScanCase):
    def status(self, days=0, **more):
        built = (NOW - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.put("status", json.dumps(dict({"built": built, "valid": True}, **more)))

    def test_products_place_scan_no_database(self):
        self.put("offline", "")
        self.status(built="0001-01-01T00:00:00Z", valid=False, error="database does not exist")
        self.assert_stops(22, "nothing was scanned", "no route to host")
        self.put("status", "")
        self.assert_stops(22, "nothing was scanned", "no route to host")
        self.status(valid=False, error="the checksum is wrong")
        (self.top / "offline").unlink()
        self.assert_stops(22, "the checksum is wrong")

    def test_products_place_scan_an_old_database(self):
        for days in (6, -3):           # the second: a clock that is wrong
            self.status(days)
            self.assert_stops(23, "more than 5 days")
        self.put("offline", "")
        self.status(6, valid=False, error="too old")
        self.assert_stops(23, "no route to host")

    def test_products_place_scan_a_young_database_that_was_not_renewed_is_named(self):
        self.put("offline", "")
        self.status(2)
        done, said = self.products("push", "hello:1")
        self.assertEqual(0, done, said)
        self.assertIn("not renewed, the one of", said)

    def test_products_place_scan_grype_fails(self):
        self.put("grype-fails", "")
        self.assert_stops(24, "not scanned", "Grype has a bad day")

    def test_products_place_scan_a_report_that_cannot_be_read(self):
        strange = hole()
        strange["vulnerability"]["severity"] = "Terrible"
        whole = (self.top / "report").read_text()
        for text in ("", whole[:-9], "[]", "null", "{}", whole.replace('"matches": []', '"matches": null'),
                     whole.replace("grype", "other"), whole.replace(self.config, "sha256:" + "0" * 64),
                     whole.replace('"matches": []', '"matches": [{}]'), whole.replace("[]", json.dumps([strange]))):
            self.put("report", text)
            self.assert_stops(25, "cannot be read")

    def test_products_place_scan_an_image_in_which_nothing_is_recognised(self):
        self.put("parts", json.dumps({"components": [{"type": "file"}]}))
        self.assert_stops(26, "recognised no package")

    def test_products_place_scan_the_download_of_grype(self):
        self.assert_stops(20, "cannot download Grype", PRODUCTS_GRYPE="")
        self.assertIn("/v0.124.0/grype_0.124.0_linux_amd64.tar.gz", (self.top / "curl").read_text())
        self.put("download", "something else")
        self.assert_stops(21, "the checksum of Grype is wrong", PRODUCTS_GRYPE="")
        self.assertEqual([], list((self.top / "share").glob("grype-v*")))
        self.assert_stops(20, "is not there", PRODUCTS_GRYPE="/nonexistent/grype")

    def test_products_place_scan_the_users_own_grype_options_hide_nothing(self):
        self.put(".grype.yaml", "ignore: [{package: {type: apk}}]\n")
        done, said = self.products("push", "hello:1", GRYPE_ONLY_NOTFIXED="true", GRYPE_DB_VALIDATE_AGE="false", HTTPS_PROXY="http://proxy")
        self.assertEqual(0, done, said)
        env = (self.top / "env").read_text().split()
        self.assertEqual([], [name for name in env if name.startswith("GRYPE_")])
        self.assertIn("HTTPS_PROXY", env)
        self.assertNotEqual(str(self.top), (self.top / "cwd").read_text().strip())
        config = json.loads((self.top / "config").read_text())
        self.assertIs(False, config["check-for-app-update"])
        self.assertIs(False, config["external-sources"]["enable"])
        self.assertIs(False, config["db"]["auto-update"])
        self.assertEqual("120h", config["db"]["max-allowed-built-age"])


class TestRunning(ScanCase):
    def setUp(self):
        super().setUp()
        self.put("namespaces", json.dumps({"items": [{"metadata": {"name": "hello"}}]}))
        self.pods(("hello", self.host + "/hello:1", self.host + "/hello@" + self.image),
                  ("hello", "postgres:18", "docker.io/library/postgres@sha256:00"),
                  ("other", self.host + "/other:1", self.host + "/other@" + self.image))

    def pods(self, *pods):
        self.put("pods", json.dumps({"items": [
            {"metadata": {"namespace": space}, "spec": {"containers": [{"name": "app", "image": image}]},
             "status": {"phase": "Running", "containerStatuses": [{"name": "app", "imageID": which}]}} for space, image, which in pods]}))

    def test_products_place_scan_new_holes_of_running_images(self):
        done, said = self.products("holes")
        self.assertEqual(0, done, said)
        self.assertIn("hello:1: no serious hole", said)
        self.assertIn("postgres:18: not scanned", said)
        self.assertNotIn("other", said)
        self.assertEqual("registry:%s/hello@%s\n" % (self.host, self.image), (self.top / "scanned").read_text())
        self.report(hole("CVE-2026-9"))
        done, said = self.products("holes")
        self.assertEqual(10, done, said)
        self.assertIn("openssl 1.9 -> 1.10", said)
        self.assertEqual({}, self.registry.tags)

    def test_products_place_scan_running_images_keep_their_exceptions(self):
        self.report(hole("CVE-2026-9"))
        self.put("holes.txt", "CVE-2026-9 %s nobody can reach it\n" % day(3))
        self.assertEqual(0, self.products("push", "hello:1", self.top / "holes.txt")[0])
        done, said = self.products("holes")
        self.assertEqual(0, done, said)
        self.assertIn("let through by an exception: CVE-2026-9", said)
        kept = self.top / "share" / "accepted" / "hello"
        kept.write_text(kept.read_text().replace(day(3), day(-1)))
        done, said = self.products("holes")
        self.assertEqual(10, done, said)
        self.assertIn("ended on", said)

    def test_products_place_scan_a_running_image_that_was_not_scanned_is_not_clean(self):
        self.put("grype-fails", "")
        done, said = self.products("holes")
        self.assertEqual(24, done, said)
        self.assertIn("NOT SCANNED", said)
        (self.top / "grype-fails").unlink()
        self.pods(("hello", self.host + "/hello:1", ""), ("hello", self.host + "/hello:2", self.host + "/hello@" + self.image))
        self.report(hole())
        done, said = self.products("holes")
        self.assertEqual(30, done, said)
        self.assertIn("hello:2: 1 package with serious holes", said)
        self.pods()
        self.assertEqual((0, "no product runs\n"), self.products("holes"))
        self.put("pods", "")
        self.assertEqual(1, self.products("holes")[0])


@contextlib.contextmanager
def a_case():
    """The fakes for a test that is a plain function."""
    if not LINUX:
        raise unittest.SkipTest("the place for products is a Linux machine")
    case = ScanCase("products")
    try:
        case.setUp()
        yield case
    finally:
        case.doCleanups()


def test_products_place_scan_a_system_without_known_holes_data_is_not_clean():
    with a_case() as case:
        no_data = "[0002]  WARN no vulnerability data for this distro release%s distro=x@99"
        for kind in ("deb", "rpm", "apk"):
            case.system("", "", kind=kind)
            case.assert_stops(26, "cannot tell which system", "not scanned", "/etc/os-release")
        case.system("debian", "99", no_data % "")
        case.assert_stops(26, "knows no holes of the system debian 99", "not scanned")
        case.assertEqual(26, case.products("holes", "hello:1")[0])
        for name, version, warning, kind in (("debian", "12", "", "deb"), ("", "", "", "go-module"),
                                             ("houselinux", "9", no_data % ", falling back to the distro it is like", "rpm")):
            case.system(name, version, warning, kind)
            done, said = case.products("push", "hello:1")
            case.assertEqual(0, done, said)


def test_products_place_scan_an_exception_for_one_hole_of_an_advisory():
    with a_case() as case:
        file, words = case.top / "holes.txt", ("push", "hello:1", case.top / "holes.txt")
        case.report(hole("ELSA-2026-1000", "Critical", related=["CVE-2026-%d" % number for number in range(1, 9)], kind="rpm"))
        first = "CVE-2026-1 %s we never use that part\n" % day(9)
        rest = "".join("CVE-2026-%d %s nor these\n" % (number, day(5)) for number in range(2, 9))
        file.write_text(first)
        case.assert_stops(10, "ELSA-2026-1000 is also about CVE-2026-2, CVE-2026-3, CVE-2026-4, CVE-2026-5, CVE-2026-6 and 2 more: "
                          "no exception", words=words)
        case.assertIn("CVE-2026-7, CVE-2026-8: no exception", case.products("holes", *words[1:])[1])
        file.write_text(first + rest.replace(day(5), day(-1), 1))
        said = case.assert_stops(10, "the exception for CVE-2026-2 ended on", words=words)
        case.assertNotIn("CVE-2026-1 ended", said)
        case.assertNotIn("let through", said)
        for text in (first + rest, "ELSA-2026-1000 %s all of it\n" % day(1), first + "elsa-2026-1000 %s all of it\n" % day(1)):
            file.write_text(text)
            done, said = case.products(*words)
            case.assertEqual(0, done, said)
            case.assertIn("let through by an exception: ", said)


def test_products_place_scan_exceptions_are_of_one_product():
    with a_case() as case:
        place = case.top / "place"
        (place / "hello").mkdir(parents=True)
        for name in ("products.sh", "scan.py"):
            (place / name).write_bytes((PLACE / name).read_bytes())
        (place / "hello" / "holes.txt").write_text("CVE-2026-1 %s hello never opens files of strangers\n" % day(9))
        case.report(hole("CVE-2026-1"))
        for name in ("mail:1", "mail/hello:1", "hello/mail:1"):
            said = case.assert_stops(10, "a file of the product, then push %s FILE" % name, words=("push", name), place=place)
            case.assertNotIn("let through", said)
        done, said = case.products("push", "hello:1", place=place)
        case.assertEqual(0, done, said)
        case.assertIn("CVE-2026-1 until %s (in %s)" % (day(9), place / "hello" / "holes.txt"), said)


class TestTexts(unittest.TestCase):
    def test_products_place_scan_every_exit_code_is_in_the_readme(self):
        script, readme = (PLACE / "scan.py").read_text(encoding="utf-8"), (PLACE / "README.md").read_text(encoding="utf-8")
        rows = " ".join(line.split("|")[1] for line in readme.splitlines() if line.startswith("| ")).replace(",", " ").split()
        block = "OTHER, " + script.split("\nOTHER, ", 1)[1].split("\nSERIOUS", 1)[0]
        codes = [one for line in block.splitlines() if "=" in line for one in line.split("=")[1].replace(",", " ").split() if int(one) >= 10]
        self.assertEqual(12, len(codes))
        self.assertEqual(set(), set(codes) - set(rows))

    def test_products_place_scan_no_text_says_docker_push(self):
        for name in ("README.md", "products.sh"):
            self.assertNotIn("docker push", (PLACE / name).read_text(encoding="utf-8"), name)
        self.assertIn("./products.sh push hello:2", (PLACE / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
