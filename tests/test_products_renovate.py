"""deploy/products/renovate: every pinned version of the place is looked for, and an old one is told once. No network, no
container: docker and systemctl are fakes, Alertmanager and a registry are small servers of the test."""
import contextlib
import datetime
import http.client
import http.server
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
PLACE = HERE / "deploy" / "products"
SCRIPT = PLACE / "renovate" / "renovate.py"
CONFIG = json.loads((SCRIPT.parent / "config.json").read_text(encoding="utf-8"))

spec = importlib.util.spec_from_file_location("products_renovate", str(SCRIPT))
renovate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(renovate)

NOW = datetime.datetime(2026, 12, 27, 12, tzinfo=datetime.timezone.utc)
SUM = "ab" * 32

# Left out on purpose. (file, pattern in the line): why nobody needs to look for a newer one. Our own versions with any number.
LEFT_OUT = {
    ("hello/values.yaml", r"^image: localhost:5000/hello:\d+$"): "built here, from hello/Dockerfile",
    ("start/template/deploy/values.yaml", r"^image: localhost:5000/__NAME__:\d+$"): "the new product builds it, from its Dockerfile",
    ("chart/product/Chart.yaml", r"^version: [\d.]+$"): "our own chart; one it depends on stands further in",
    ("try/versions.sh", r"^BEFORE=[0-9a-f]{40}\b"): "a commit of our own, the last one with the old chart",
    ("scan.py", r"So that 3\.5\.10 comes after 3\.5\.9"): "an example in a comment",
    ("scan.py", r"may each have a fix \(3\.8\.12, 3\.9\.5\)"): "an example in a comment",
}
LEFT_OUT.update({
    ("flux/install.yaml", r"^# Flux Version: v|^ *app\.kubernetes\.io/version: v|^ *image: ghcr\.io/fluxcd/(source|kustomize|helm)-controller:v"):
        "the export of `flux`, whose version in sealed.py is looked for; tests/test_products_flux.py holds them together",
    ("flux/install.yaml", r"^ *controller-gen\.kubebuilder\.io/version: v"): "written by Flux into its own export",
    ("flux/install.yaml", r'^ *Examples: "refs/heads/main"|^ *appended to the chart version e\.g\.'): "an example in a description",
    ("flux/kustomization.yaml", r"^    (newTag: v|digest: sha256:)"): "the controllers of that export",
    ("release.py", r"name: reader\\nversion: 0\.0\.1"): "a chart of our own that only reads a values file",
    ("try/beside.py", r'"name": "(stand-in|alpine)", "version": "\d"'): "made up, in place of a scan",
})
if (PLACE / "headlamp").is_dir():
    LEFT_OUT[("headlamp/headlamp.yaml", r"image: ghcr\.io/headlamp-k8s/headlamp@sha256:")] = \
        "the digest of the version in the comment at the top, which is looked for"
# The sums of our own files in machine/, compared by another test.
OWN_SUMS = re.compile(r"^[0-9a-f]{64}  [a-z0-9.-]+$")

# What looks like a pinned version. Wider than the patterns of config.json on purpose, and not made from them.
LOOKS_PINNED = [re.compile(one) for one in (
    r"(?i)(?:\b|_)image[\"']?\s*[:=]\s*[\"']?[a-z0-9][\w./-]*(?::\d+/[\w./-]+)?:[\w][\w.-]*",         # image: name:tag, IMAGE=name:tag
    r"^\s*FROM\s+\S+",
    r"(?<![\w-])(?:tag|digest|targetRevision|appVersion|version)[\"']?:\s*[\"']?v?\d[\w.+-]*",          # of a chart or a manifest
    r"\b\w*VERSION\w*[\"']?\s*[:=]\s*[\"']?v?\d[\w.+-]*",
    r"(?<![\w.])[A-Za-z][\w-]*(?:\[[\w,]+\])?[=~]=\d[\w.]*",                                                          # a Python package
    r"\b(?:sha256:)?[0-9a-f]{64}\b",
    r"\bv?\d+\.\d+\.\d+(?:[+-][\w.]+)?\b(?!\.\d)",                                             # any three numbers
)]
ADDRESS = re.compile(r"\b\d{1,3}(?:\.(?:\d{1,3}|x)){3}\b")


def place_files():
    files = {}
    for path in sorted(PLACE.rglob("*")):
        if path.is_file() and path.suffix not in (".md", ".pyc") and path.parent != SCRIPT.parent:
            files["deploy/products/" + path.relative_to(PLACE).as_posix()] = path.read_text(encoding="utf-8", errors="replace")
    files["deploy/products/renovate/renovate.py"] = "\nIMAGE = \"%s\"\n" % renovate.IMAGE
    return files


def not_found(files, left_out=LEFT_OUT):
    """(what looks pinned and no manager finds, the entries of left_out that were needed)"""
    covered = {}
    for path, _, _, (start, end) in renovate.pins(CONFIG, files):
        covered.setdefault(path, []).append((start, end))
    missing, used = [], set()
    for path, text in files.items():
        start = 0
        for line in text.splitlines(True):
            for pattern in LOOKS_PINNED:
                for match in pattern.finditer(ADDRESS.sub(lambda one: "_" * len(one.group()), line)):
                    begin, end = start + match.start(), start + match.end()
                    if any(a < end and begin < b for a, b in covered.get(path, [])) or OWN_SUMS.match(line.rstrip("\n")):
                        continue
                    why = [one for one in left_out if "deploy/products/" + one[0] == path and re.search(one[1], line)]
                    used.update(why)
                    if not why:
                        missing.append("%s: %s" % (path, line.strip()))
            start += len(line)
    return sorted(set(missing)), used


class Pins(unittest.TestCase):
    def test_every_pinned_version_of_the_place_is_found(self):
        self.assertEqual([], not_found(place_files())[0], "\nadd a manager to deploy/products/renovate/config.json (or, with "
                                                          "the reason, a line to LEFT_OUT in this test)")

    def test_a_part_added_later_is_not_forgotten(self):
        for name, text in (("new/a.yaml", "        image: quay.io/some/thing:v1.2\n"),
                           ("new/b.yaml", "        image: ghcr.io/some/thing:0.41.0\n"),
                           ("new/values.yaml", "thing:\n  image: {tag: \"3.1\"}\n"),
                           ("products.sh", "FLUX_VERSION=v2.10.2\nFLUX_SHA256=%s\n" % SUM),
                           ("new/get.sh", "curl -fsSLO https://example.org/thing-1.4.2.tgz\n"),
                           ("new/more.py", "THING_VERSION = \"7\"\n"),
                           ("new/Dockerfile", "FROM ghcr.io/some/base\n"),
                           ("new/setup.sh", "pip install thing==4\n"),
                           ("watch/versions.env", "A_IMAGE=a/b:1.0\nDB_IMAGE=ghcr.io/some/thing:1.2\n")):
            with self.subTest(text):
                self.assertTrue(not_found({"deploy/products/" + name: text})[0])

    def test_images_in_lines_that_follow_each_other_are_all_found(self):
        for name, text in (("watch/versions.env", "A_IMAGE=a/b:1.0\nDB_IMAGE=postgres:18.7\nC2_IMAGE='c/d:3'\n"),
                           ("new/Dockerfile", "FROM a/b:1.0\nFROM postgres:18.7\nFROM c/d:3\n")):
            files = {"deploy/products/" + name: text}
            self.assertEqual([("a/b", "1.0"), ("postgres", "18.7"), ("c/d", "3")],
                             [one[1:3] for one in renovate.pins(CONFIG, files)])
            self.assertEqual([], not_found(files)[0])

    def test_the_parts_ve_named_are_found_with_their_version(self):
        found = {(name, path[len("deploy/products/"):]) for path, name, _, _ in renovate.pins(CONFIG, place_files())}
        for one in (("k3s", "admin.sh"), ("helm", "products.sh"), ("grype", "scan.py"),
                    ("sops", "sealed.py"), ("age", "sealed.py"), ("headlamp", "headlamp/headlamp.yaml"),
                    ("library/postgres", "chart/product/values.yaml"), ("library/postgres", "files-pod.yaml"),
                    ("library/postgres", "watch/langfuse/values.yaml"), ("langfuse chart", "watch/versions.env"),
                    ("langfuse/langfuse", "watch/langfuse/values.yaml"), ("valkey/valkey", "watch/langfuse/values.yaml"),
                    ("chrislusf/seaweedfs", "watch/langfuse/values.yaml"), ("rclone/rclone", "watch/versions.env"),
                    ("clickhouse/clickhouse-server", "watch/langfuse/clickhouse.yaml"), ("library/registry", "machine/cluster.yaml"),
                    ("kube-state-metrics", "watch/prometheus/kube-state-metrics.yaml"),
                    ("library/python", "hello/Dockerfile"), ("psycopg", "hello/Dockerfile"),
                    ("renovate/renovate", "renovate/renovate.py")):
            self.assertIn(one, found)

    def test_sops_age_and_flux_are_found_with_the_version_and_the_sum_that_are_used(self):
        path = "deploy/products/sealed.py"
        text = place_files()[path]
        spec = importlib.util.spec_from_file_location("products_sealed_pins", str(PLACE / "sealed.py"))
        sealed = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sealed)
        found = {name: (version, text[start:end]) for _, name, version, (start, end) in renovate.pins(CONFIG, {path: text})}
        self.assertEqual({"sops", "age", "flux"}, set(found))
        for name, tool in (("sops", "sops"), ("age", "age-keygen"), ("flux", "flux")):
            version, line = found[name]
            address, wanted = sealed.TOOLS[tool][3:]
            self.assertIn("/download/%s/" % version, address)
            self.assertIn('"%s"' % wanted, line)
            rule = next(one for one in CONFIG["customManagers"] if one["depNameTemplate"] == name)
            self.assertIn("(?<currentDigest>", rule["matchStrings"][0])        # without it no new sum is offered
            self.assertIn('"digest": $substringAfter(', CONFIG["customDatasources"][name]["transformTemplates"][0])

    def test_k3d_is_offered_with_its_sum(self):
        path = "deploy/products/try/versions.sh"
        text = place_files()[path]
        self.assertIn("/releases/download/$K3D_VERSION/k3d-linux-amd64", text)
        (_, name, version, (start, end)), = renovate.pins(CONFIG, {path: text})
        self.assertEqual("k3d", name)
        self.assertRegex(text[start:end], r"K3D_VERSION=%s\nK3D_SHA256=[0-9a-f]{64}$" % re.escape(version))
        rule = next(one for one in CONFIG["customManagers"] if one["depNameTemplate"] == "k3d")
        self.assertIn("(?<currentDigest>", rule["matchStrings"][0])
        self.assertIn('name="k3d-linux-amd64"', CONFIG["customDatasources"]["k3d"]["transformTemplates"][0])

    def test_our_own_versions_are_left_out_whatever_their_number_and_nothing_else(self):
        for name, text, left in (("chart/product/Chart.yaml", "version: 1.12.3\n", True),
                                 ("chart/product/Chart.yaml", "dependencies:\n  - name: redis\n    version: 1.2.3\n", False),
                                 ("hello/values.yaml", "image: localhost:5000/hello:17\n", True),
                                 ("hello/values.yaml", "image: ghcr.io/some/hello:17\n", False),
                                 ("start/template/deploy/values.yaml", "image: localhost:5000/__NAME__:17\n", True),
                                 ("start/template/deploy/values.yaml", "image: ghcr.io/some/thing:17\n", False),
                                 ("try/versions.sh", "BEFORE=%s      # the chart (0.3.1)\n" % ("ab" * 20), True),
                                 ("try/versions.sh", "THING_VERSION=0.3.1\n", False)):
            with self.subTest(text):
                self.assertEqual(left, not not_found({"deploy/products/" + name: text})[0])

    def test_headlamp_is_found_by_the_version_in_its_comment(self):
        text = ("# Version 0.47.0 of 2026-12-21, https://github.com/kubernetes-sigs/headlamp/releases/tag/v0.47.0 (looked up).\n"
                "# The digest is that of ghcr.io/headlamp-k8s/headlamp:v0.47.0, all platforms.\n"
                "image: ghcr.io/headlamp-k8s/headlamp@sha256:%s\n" % SUM)
        files = {"deploy/products/headlamp/headlamp.yaml": text}
        self.assertEqual([("headlamp", "v0.47.0")], [one[1:3] for one in renovate.pins(CONFIG, files)])
        self.assertEqual(["deploy/products/headlamp/headlamp.yaml: " + text.splitlines()[2]], not_found(files, {})[0],
                         "only the digest, which LEFT_OUT explains")
        self.assertEqual(1, renovate.github_needs(CONFIG, files))

    def test_an_image_of_this_machine_is_not_taken_for_one_of_docker_hub(self):
        files = {"deploy/products/x.yaml": "image: localhost:5000/hello:1\nimage: ghcr.io/a/b:1.0\n"}
        self.assertEqual([], renovate.pins(CONFIG, files))

    def test_no_entry_is_left_out_without_need(self):
        needed = not_found(place_files())[1]
        gone = {one for one in LEFT_OUT if not any(re.search(one[1], text, re.M) for path, text in place_files().items()
                                                   if path == "deploy/products/" + one[0])}
        self.assertEqual((set(), set()), (gone, set(LEFT_OUT) - needed - gone))


class Settings(unittest.TestCase):
    def test_the_waiting_time_is_one_number(self):
        self.assertEqual("%d days" % renovate.WAIT, CONFIG["minimumReleaseAge"])
        self.assertEqual(("timestamp-required", "strict"), (CONFIG["minimumReleaseAgeBehaviour"], CONFIG["internalChecksFilter"]))

    def test_it_only_looks(self):
        self.assertEqual(("local", "lookup", "file"), (CONFIG["platform"], CONFIG["dryRun"], CONFIG["reportType"]))
        self.assertNotIn("token", json.dumps(CONFIG).lower())

    def test_renovate_is_pinned_by_version_and_digest(self):
        self.assertRegex(renovate.IMAGE, r"^docker\.io/renovate/renovate:\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")

    def test_every_manager_has_a_source(self):
        for one in CONFIG["customManagers"]:
            kind = one["datasourceTemplate"]
            self.assertTrue(kind in ("docker", "pypi", "helm") or kind[7:] in CONFIG["customDatasources"], kind)


def update(new, days, kind="minor", **more):
    return dict({"newValue": new, "updateType": kind, "newDigest": SUM,
                 "releaseTimestamp": (NOW - datetime.timedelta(days=days)).isoformat().replace("+00:00", ".000Z")}, **more)


def dep(name, current, *updates, source="docker", file="deploy/products/x.yaml", **more):
    return {"packageFile": file, "deps": [dict({"depName": name, "currentValue": current, "datasource": source,
                                                "updates": list(updates), "warnings": []}, **more)]}


HELM = dep("helm", "v4.3.3", source="custom.helm")


class Judgement(unittest.TestCase):
    def judge(self, *parts, seen=None):
        return renovate.judge(CONFIG, {"regex": list(parts)}, {} if seen is None else seen, NOW)

    def test_a_version_under_the_waiting_time_is_never_offered(self):
        for days, pending, taken in ((13, False, 0), (13, True, 0), (14, False, 1), (30, True, 0)):
            offers, waiting, _ = self.judge(dep("a/b", "1.0", update("1.1", days, pendingChecks=pending)))
            self.assertEqual((taken, 1 - taken), (len(offers), len(waiting)), (days, pending))

    def test_a_version_without_a_date_waits(self):
        one = update("1.1", 0)
        del one["releaseTimestamp"]
        offers, waiting, _ = self.judge(dep("a/b", "1.0", one))
        self.assertEqual(([], "its registry gives no date"), (offers, waiting[0].remark))

    def test_an_image_docker_builds_again_and_again_does_not_wait_for_ever(self):
        for name, days, taken in (("library/postgres", 14, 1), ("library/postgres", 13, 0), ("a/b", 40, 0)):
            seen = {"%s@18.8" % name: (NOW - datetime.timedelta(days=days)).isoformat()}
            offers, _, _ = self.judge(dep(name, "18.7", update("18.8", 2, "patch", pendingChecks=True)), seen=seen)
            self.assertEqual(taken, len(offers), (name, days))
            if taken:
                self.assertIn("built again 2 days ago", offers[0].remark)

    def test_a_major_postgres_is_marked_and_stands_last(self):
        offers, _, _ = self.judge(dep("library/postgres", "17.6", update("18.6", 40, "major"), update("17.11", 40, "patch")),
                                  dep("zzz/z", "1.0", update("1.1", 40)))
        with contextlib.redirect_stdout(io.StringIO()) as said:
            renovate.show(offers, [], [], NOW)
        lines = [one for one in said.getvalue().splitlines() if "->" in one]
        self.assertIn("17.6 -> 18.6", lines[-1])
        self.assertEqual(1, said.getvalue().count("needs a dump and a restore"))

    def test_k3s_goes_one_minor_version_at_a_time(self):
        offers, waiting, _ = self.judge(HELM, dep("k3s", "v1.35.9+k3s1", update("v1.35.11+k3s1", 23, "patch"),
                                                  update("v1.36.7+k3s1", 23), update("v1.37.3+k3s1", 23), source="custom.k3s"))
        self.assertEqual(["v1.35.11+k3s1", "v1.36.7+k3s1"], [one.new for one in offers])
        self.assertEqual("one minor version at a time", waiting[0].remark)

    def test_k3s_does_not_go_past_what_helm_is_made_for(self):
        part = dep("k3s", "v1.37.4+k3s1", update("v1.38.1+k3s1", 23), update("v1.37.5+k3s1", 23, "patch"), source="custom.k3s")
        for helm in ("v4.3.3", "v4.9.0"):                  # an unknown helm counts as the newest known one
            offers, waiting, _ = self.judge(dep("helm", helm, source="custom.helm"), part)
            self.assertEqual((["v1.37.5+k3s1"], 1), ([one.new for one in offers], len(waiting)))
            self.assertIn("up to 1.37: raise helm first", waiting[0].remark)
        with mock.patch.dict(renovate.HELM_KUBERNETES, {(4, 4): 38}):
            self.assertEqual(2, len(self.judge(dep("helm", "v4.4.0", source="custom.helm"), part)[0]))

    def test_another_checksum_of_the_same_version_is_a_warning(self):
        offers, _, _ = self.judge(dep("k3s", "v1.37.4+k3s1", update(None, 1, "digest"), source="custom.k3s"), HELM)
        self.assertIn("ANOTHER CHECKSUM", offers[0].remark)
        offers, waiting, _ = self.judge(dep("library/python", "3.14", update(None, 1, "digest", pendingChecks=True)))
        self.assertEqual((0, 1), (len(offers), len(waiting)))

    def test_what_could_not_be_looked_up_is_named(self):
        _, _, problems = self.judge(dep("a/b", "1.0", warnings=[{"message": "no-result"}]), dep("c", "x", skipReason="invalid-value"))
        self.assertEqual(["a/b 1.0: no-result", "c x: invalid-value"], [one.text for one in problems])

    def test_one_part_in_two_files_is_one_offer(self):
        offers, _, _ = self.judge(*[dep("library/postgres", "18.7", update("18.8", 20), file="deploy/products/" + one)
                                    for one in ("b.yaml", "a.yaml")])
        self.assertEqual([["deploy/products/a.yaml", "deploy/products/b.yaml"]], [one.files for one in offers])

    def test_the_short_name_of_an_image_of_docker_counts_as_the_whole_one(self):
        for name in ("postgres", "library/postgres"):
            seen = {"%s@18.8" % name: (NOW - datetime.timedelta(days=14)).isoformat()}
            offers, _, _ = self.judge(dep(name, "18.7", update("19.1", 40, "major"), update("18.8", 2, pendingChecks=True)), seen=seen)
            self.assertEqual(2, len(offers), name)
            self.assertIn("dump and a restore", offers[0].remark)
            self.assertEqual(renovate.NOTES["library/postgres"], offers[0].notes)
        offers, _, _ = self.judge(dep("postgres", "1.0", update("2.0", 40, "major"), source="pypi"))
        self.assertEqual("", offers[0].remark, "a Python package of that name is no database")

    def test_another_checksum_is_seen_in_whichever_file_it_is(self):
        plain = dep("a/b", "1.0", file="deploy/products/a.yaml")
        pinned = dep("a/b", "1.0", update(None, 1, "digest"), file="deploy/products/b.yaml", currentDigest="sha256:" + "cd" * 32)
        for parts in ((plain, pinned), (pinned, plain)):
            offers, _, _ = self.judge(*parts)
            self.assertEqual(1, len(offers))
            self.assertIn("ANOTHER CHECKSUM", offers[0].remark)

    def test_a_problem_in_a_later_file_is_named_once(self):
        wrong = [dep("a/b", "1.0", file="deploy/products/" + one, warnings=[{"message": "no-result"}]) for one in ("b.yaml", "c.yaml")]
        _, _, problems = self.judge(dep("a/b", "1.0", file="deploy/products/a.yaml"), *wrong)
        self.assertEqual([("a/b", "a/b 1.0: no-result")], [tuple(one) for one in problems])

    def test_the_release_notes(self):
        self.assertEqual("https://github.com/k3s-io/k3s/releases/tag/v1.37.5%2Bk3s1", renovate.notes_of(
            CONFIG, {"depName": "k3s", "datasource": "custom.k3s"}, "v1.37.5+k3s1"))
        self.assertEqual("https://github.com/anchore/grype/releases/tag/v0.125.0", renovate.notes_of(
            CONFIG, {"depName": "grype", "datasource": "custom.grype"}, "0.125.0"))

    def test_text_from_outside_cannot_steer_the_terminal(self):
        self.assertEqual("a[2Jb", renovate.plain("a\x1b[2J\nb"))


class Messages(unittest.TestCase):
    def setUp(self):
        self.sent, self.state = [], {"told": {}, "seen": {}, "failed": {}}
        patch = mock.patch.object(renovate, "send", lambda name, summary, at: self.sent.append(summary))
        patch.start()
        self.addCleanup(patch.stop)

    def offers(self, count, name="maker-%02d/some-image", kind="minor"):
        return [renovate.Offer(name % at, "1.0", "1.1", kind, NOW, "", "", ["deploy/products/x.yaml"], "") for at in range(count)]

    def test_every_offer_is_named_in_some_message(self):
        offers = self.offers(45) + self.offers(1, "last-%d/one", "digest")
        for _ in range(4):
            renovate.tell(offers, self.state, NOW)
        self.assertEqual(3, len(self.sent))
        for one in offers:
            self.assertEqual(1, sum(one.name + " 1.0 -> 1.1" in text for text in self.sent), one.name)
        self.assertIn("last-0/one 1.0 -> 1.1 (OTHER CHECKSUM)", self.sent[0], "what must not wait comes first")
        self.assertIn(" and 26 more", self.sent[0])
        self.assertNotIn(" more", self.sent[2])

    def test_a_long_name_does_not_push_the_others_out(self):
        renovate.tell(self.offers(1, "long%d" + "x" * 5000) + self.offers(2), self.state, NOW)
        self.assertIn("maker-01/some-image 1.0 -> 1.1", self.sent[0])
        self.assertLess(len(self.sent[0]), 1000)

    def test_another_failure_is_told_and_the_same_is_not(self):
        for parts, told in ((["a"], 1), (["a"], 1), ([renovate.WHOLE], 2), ([renovate.WHOLE], 2), (["a"], 2), (["a", "b"], 3),
                            (["b"], 3), ([renovate.WHOLE], 4), (["a", "b"], 5)):
            renovate.tell_failed(parts, self.state, NOW)
            self.assertEqual(told, len(self.sent), parts)
        self.assertIn("failed for a, b.", self.sent[4])
        renovate.tell_failed([None, "a"], self.state, NOW)
        self.assertIn("failed for None, a.", self.sent[5], "a part without a name is no reason to say nothing")


class Sums(unittest.TestCase):
    def test_the_sum_belongs_to_the_form_the_file_wants(self):
        self.assertEqual(SUM, renovate.sum_of("k3s", "v1", "custom.k3s", SUM))
        self.assertEqual("sha256:" + SUM, renovate.sum_of("a/b", "1", "docker", "sha256:" + SUM))
        self.assertEqual("", renovate.sum_of("psycopg", "3.3.10", "pypi", ""))
        with mock.patch.object(renovate, "fetch", return_value=({}, (SUM + "  helm.tar.gz\n").encode())) as fetch:
            self.assertEqual(SUM, renovate.sum_of("helm", "v4.3.4", "custom.helm", ""))
        self.assertEqual("https://get.helm.sh/helm-v4.3.4-linux-amd64.tar.gz.sha256sum", fetch.call_args[0][0])

    def test_an_offer_without_a_sum_says_so(self):
        one = renovate.Offer("helm", "v1", "v2", "minor", NOW, "", "", [], "")
        for wrong in (mock.Mock(side_effect=urllib.error.URLError("down")), mock.Mock(return_value=({}, b"<html>")),
                      mock.Mock(side_effect=http.client.IncompleteRead(b""))):
            problems = []
            with mock.patch.object(renovate, "fetch", wrong):
                done = renovate.with_sums([one], {"helm": "custom.helm"}, problems)
            self.assertEqual((1, "NOT KNOWN: do not take it yet"), (len(problems), done[0].digest))

    def test_a_registry_that_wants_a_token_first(self):
        asked = []

        def fetch(request):
            asked.append(request)
            if isinstance(request, str):
                return {}, b'{"token": "t"}'
            if "Authorization" not in request.headers:
                raise urllib.error.HTTPError(request.full_url, 401, "", {
                    "WWW-Authenticate": 'Bearer realm="https://auth.test/token",service="r",scope="repository:a/b:pull"'}, None)
            return {"Docker-Content-Digest": "sha256:" + SUM}, b""
        with mock.patch.object(renovate, "fetch", fetch):
            self.assertEqual("sha256:" + SUM, renovate.sum_of("a/b", "1.1", "docker", ""))
        self.assertEqual("https://auth.test/token?service=r&scope=repository%3Aa%2Fb%3Apull", asked[1])


class Limit(unittest.TestCase):
    """GitHub's 60 requests an hour; the clock and GitHub are the test's own."""

    def setUp(self):
        self.now, self.slept, self.answers = NOW, [], []
        for name, value in (("now", lambda: self.now), ("fetch", self.fetch)):
            patch = mock.patch.object(renovate, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(renovate.time, "sleep", self.sleep)
        patch.start()
        self.addCleanup(patch.stop)

    def fetch(self, request):
        self.assertEqual("https://api.github.com/rate_limit", request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, bytes):
            return {}, answer
        left, minutes = answer
        reset = int((NOW + datetime.timedelta(minutes=minutes)).timestamp())
        return {}, json.dumps({"resources": {"core": {"limit": 60, "remaining": left, "reset": reset}}}).encode("ascii")

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.assertLess(len(self.slept), 100, "it waits for ever")
        self.now += datetime.timedelta(seconds=seconds)

    def wait(self, needs=4, patient=True):
        with contextlib.redirect_stdout(io.StringIO()):
            renovate.wait_for_github(needs, patient)

    def test_enough_under_the_limit_waits_for_nothing(self):
        self.answers = [(4, 30)]
        self.wait()
        self.wait(patient=False)
        self.assertEqual([], self.slept)

    def test_a_used_up_limit_is_waited_for_and_asked_again(self):
        self.answers = [(3, 14), (60, 74)]
        self.wait()
        self.assertEqual([14 * 60 + 5], self.slept)

    def test_by_hand_a_used_up_limit_stops_at_once_with_the_time(self):
        self.answers = [(3, 14)]
        with self.assertRaises(renovate.UsedUp) as stop:
            self.wait(patient=False)
        free = (NOW + datetime.timedelta(minutes=14)).astimezone().strftime("%H:%M")
        self.assertIn("free again at " + free, str(stop.exception))
        self.assertEqual([], self.slept)

    def test_the_wait_for_the_limit_ends_after_an_hour(self):
        for minutes in (-5, 30, 60, 600):                          # also with a clock that is wrong
            self.now, self.slept, self.answers = NOW, [], [(0, minutes)]
            with self.assertRaises(renovate.UsedUp):
                self.wait()
            self.assertEqual(3600, sum(self.slept), minutes)
            self.assertLessEqual(len(self.slept), 60, minutes)

    def test_a_limit_that_cannot_be_read_does_not_stop_the_run(self):
        for answer in (OSError("no network"), http.client.BadStatusLine(""), b"<html>", b"[]", b"{}", b"\xff",
                       b'{"resources": {"core": {"remaining": 0, "reset": 1e300}}}'):
            self.answers = [answer]
            self.wait(patient=False)

    def test_no_part_from_github_needs_no_limit(self):
        self.wait(needs=0)                                         # fetch would fail: there is no answer

    def test_the_need_is_one_request_for_each_list_of_releases(self):
        self.assertEqual(0, renovate.github_needs(CONFIG, {"deploy/products/requirements.txt": "thing==1.0\n"}))
        self.assertEqual(9, renovate.github_needs(CONFIG, place_files()),
                         "k3s, helm, Grype, sops, age, flux, k3d, Headlamp, kube-state-metrics")


DOCKER = r"""#!%s
import json, os, sys
fake = os.environ["FAKE"]
with open(fake + "/calls", "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
if sys.argv[1] == "run":
    where = {}
    for one in sys.argv:
        if one.startswith("type=bind,"):
            parts = dict(p.split("=") for p in one.split(",") if "=" in p)
            where[parts["target"]] = parts["source"]
    seen = [os.path.relpath(os.path.join(d, n), where["/work"]) for d, _, names in os.walk(where["/work"]) for n in names]
    with open(fake + "/seen", "w") as f:
        json.dump({"files": sorted(seen), "env": sorted(os.environ)}, f)
    if os.path.exists(fake + "/broken"):
        print("no network")
        sys.exit(1)
    if os.path.exists(fake + "/uses-up"):
        os.rename(fake + "/uses-up", fake + "/left")
    with open(fake + "/report") as f, open(where["/out"] + "/report.json", "w") as g:
        g.write(f.read())
""" % sys.executable
SYSTEMCTL = '#!/bin/sh\necho "$*" >> "$FAKE/units"\n'


class Alertmanager(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        """GitHub's answer about its limit: what stands in the file "left"."""
        reset = int(datetime.datetime.now(datetime.timezone.utc).timestamp()) + 1800
        body = json.dumps({"resources": {"core": {"remaining": int(self.server.left.read_text()), "reset": reset}}}).encode("ascii")
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
        self.server.got.append((self.path, body))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_):
        pass


class Whole(unittest.TestCase):
    """The script as it is run, in a repository of its own."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="renovate-test-"))
        self.addCleanup(shutil.rmtree, str(self.tmp))
        self.fake, self.repo = self.tmp / "fake", self.tmp / "repo"
        self.place = self.repo / "deploy" / "products"
        (self.place / "renovate").mkdir(parents=True)
        self.fake.mkdir()
        for name, text in (("docker", DOCKER), ("systemctl", SYSTEMCTL)):
            (self.fake / name).write_text(text, encoding="utf-8")
            (self.fake / name).chmod(0o755)
        for name in ("renovate.py", "config.json"):
            shutil.copy(str(SCRIPT.parent / name), str(self.place / "renovate" / name))
        (self.place / "requirements.txt").write_text("thing==1.0\n", encoding="utf-8")
        (self.repo / "elsewhere.txt").write_text("not of the place\n", encoding="utf-8")
        self.git("init", "-q")
        self.git("add", "-A")
        (self.place / "notes.env").write_text("SECRET=1\n", encoding="utf-8")       # untracked
        (self.place / "link").symlink_to("/etc/passwd")
        self.git("add", "deploy/products/link")
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Alertmanager)
        self.server.got, self.server.left = [], self.fake / "left"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.offer("1.1")

    def git(self, *words):
        subprocess.check_call(["git", "-C", str(self.repo)] + list(words), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def offer(self, *versions, file="requirements.txt", name="thing", now="1.0"):
        old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=20)).isoformat()
        number, digest = renovate.IMAGE.rsplit(":", 2)[1].split("@")[0], renovate.IMAGE.split("@")[1]
        parts = [dep(name, now, *[{"newValue": one, "updateType": "minor", "releaseTimestamp": old} for one in versions],
                     source="pypi", file="deploy/products/" + file),
                 dep("renovate/renovate", number, currentDigest=digest, file="deploy/products/renovate/renovate.py")]
        (self.fake / "report").write_text(json.dumps({"repositories": {"local": {"packageFiles": {"regex": parts}}}}),
                                          encoding="utf-8")

    def run_script(self, *words, **env):
        full = {"PATH": "%s:/usr/bin:/bin" % self.fake, "HOME": str(self.tmp), "FAKE": str(self.fake), "TMPDIR": str(self.tmp),
                "XDG_DATA_HOME": str(self.tmp / "data"), "XDG_CONFIG_HOME": str(self.tmp / "config"),
                "PRODUCTS_ALERTS": "http://127.0.0.1:%d" % self.server.server_port}
        full.update(env)
        ran = subprocess.run([sys.executable, str(self.place / "renovate" / "renovate.py")] + list(words), env=full,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=60)
        return ran.returncode, ran.stdout

    def summaries(self):
        return [one["annotations"]["summary"] for _, body in self.server.got for one in body]

    def test_the_list(self):
        code, said = self.run_script("check")
        self.assertEqual(0, code, said)
        self.assertRegex(said, r"thing +1\.0 -> 1\.1 +\(20 days\)")
        self.assertEqual([], self.server.got, "only --tell sends")

    def test_the_container_gets_no_right_and_no_secret(self):
        code, said = self.run_script("check", GITHUB_TOKEN="secret-1", KUBECONFIG="/secret-2")
        self.assertEqual(0, code, said)
        words = json.loads((self.fake / "calls").read_text().splitlines()[0])
        text = " ".join(words)
        self.assertEqual("%d:%d" % (os.getuid(), os.getgid()), words[words.index("--user") + 1])
        for one in ("--read-only", "--cap-drop ALL", "--security-opt no-new-privileges", "--rm"):
            self.assertIn(one, text)
        for one in ("docker.sock", "kube", "secret", "TOKEN", "--privileged", "--network", str(self.repo) + ",", "--volume", " -v "):
            self.assertNotIn(one, text)
        mounts = [one for one in words if one.startswith("type=")]
        self.assertEqual([True, True, False], [one.endswith(",readonly") for one in mounts], mounts)
        self.assertIn(",target=/out", mounts[2])
        self.assertEqual({"HOME", "RENOVATE_CONFIG_FILE", "RENOVATE_BASE_DIR", "LOG_LEVEL"},
                         {words[at + 1].split("=")[0] for at, one in enumerate(words) if one == "--env"})
        self.assertEqual(renovate.IMAGE, words[-1])

    def test_it_sees_only_the_tracked_files_of_the_place(self):
        self.run_script("check")
        self.assertEqual(["deploy/products/renovate/config.json", "deploy/products/renovate/renovate.py",
                          "deploy/products/requirements.txt"], json.loads((self.fake / "seen").read_text())["files"])
        self.assertEqual(["lock", "state.json"], sorted(one.name for one in (self.tmp / "data/products/renovate").iterdir()),
                         "the copy is gone")

    def test_root_is_refused(self):
        with mock.patch.object(renovate.os, "getuid", return_value=0), self.assertRaises(renovate.Stop):
            renovate.command(self.tmp, self.tmp, "x")

    def test_an_offer_is_told_once(self):
        self.assertEqual(0, self.run_script("check", "--tell")[0])
        path, body = self.server.got[0]
        self.assertEqual(("/api/v2/alerts", 1), (path, len(body)))
        self.assertLess(body[0]["startsAt"], body[0]["endsAt"])
        self.assertIn("thing 1.0 -> 1.1", self.summaries()[0])
        self.assertNotIn(str(self.tmp), json.dumps(body), "no path of this machine")
        self.offer("1.1.4")                                        # the next build of the same line
        self.assertEqual(0, self.run_script("check", "--tell")[0])
        self.assertEqual(1, len(self.server.got))
        self.offer("1.2")
        self.run_script("check", "--tell")
        self.assertEqual(2, len(self.server.got))
        self.assertIn("1.0 -> 1.2", self.summaries()[1])

    def test_a_message_that_was_not_taken_is_sent_again(self):
        code, said = self.run_script("check", "--tell", PRODUCTS_ALERTS="http://127.0.0.1:9")
        self.assertEqual(1, code)
        self.assertIn("did not take the message", said)
        self.assertEqual(0, self.run_script("check", "--tell")[0])
        self.assertEqual(1, len(self.server.got))

    def test_what_only_measures_sends_no_message(self):
        (self.place / "watch" / "try").mkdir(parents=True)
        (self.place / "requirements.txt").rename(self.place / "watch/try/requirements.txt")
        self.git("add", "-A", "deploy/products/watch")
        self.git("rm", "-q", "--cached", "deploy/products/requirements.txt")
        self.offer("1.1", file="watch/try/requirements.txt")
        code, said = self.run_script("check", "--tell")
        self.assertEqual((0, []), (code, self.server.got), said)
        self.assertIn("1.0 -> 1.1", said)

    def test_a_failed_check_is_told_once_until_one_works(self):
        (self.fake / "broken").touch()
        for _ in range(2):
            code, said = self.run_script("check", "--tell")
            self.assertEqual(1, code)
            self.assertIn("no network", said)
        self.assertEqual(1, len(self.server.got))
        self.assertIn("failed", self.summaries()[0])
        (self.fake / "broken").unlink()
        self.assertEqual(0, self.run_script("check")[0], "one by hand counts too")
        (self.fake / "broken").touch()
        self.run_script("check", "--tell")
        self.assertEqual(2, len(self.server.got))

    def test_a_part_that_fails_does_not_silence_a_check_that_fails(self):
        with (self.place / "requirements.txt").open("a", encoding="utf-8") as f:
            f.write("other==2.0\n")
        for _ in range(2):
            self.run_script("check", "--tell")
        self.assertEqual(2, len(self.server.got), "the offer, and the part that was not found")
        self.assertIn("failed for other.", self.summaries()[1])
        (self.fake / "broken").touch()
        for _ in range(2):
            self.run_script("check", "--tell")
        self.assertEqual(3, len(self.server.got))

    def test_the_reason_stays_when_the_message_cannot_be_sent(self):
        (self.fake / "broken").touch()
        code, said = self.run_script("check", "--tell", PRODUCTS_ALERTS="http://127.0.0.1:9")
        self.assertEqual(1, code)
        for one in ("gave no report", "no network", "did not take the message"):
            self.assertIn(one, said)

    def pin_helm(self, left):
        """A part from GitHub, which is the test's own server here and has so many requests left."""
        script = self.place / "renovate" / "renovate.py"
        text = script.read_text(encoding="utf-8")
        self.assertEqual(1, text.count('"https://api.github.com/rate_limit"'))
        script.write_text(text.replace("https://api.github.com/rate_limit", "http://127.0.0.1:%d/rate_limit"
                                       % self.server.server_port), encoding="utf-8")
        (self.place / "products.sh").write_text("HELM_VERSION=v4.3.3\nHELM_SHA256=%s\n" % SUM, encoding="utf-8")
        self.git("add", "deploy/products/products.sh")
        (self.fake / "left").write_text(str(left))

    def test_by_hand_a_used_up_limit_starts_no_container(self):
        self.pin_helm(0)
        code, said = self.run_script("check")
        self.assertEqual(1, code)
        self.assertRegex(said, r"GitHub's limit .* free again at \d\d:\d\d")
        self.assertFalse((self.fake / "calls").exists())

    def test_a_used_up_limit_does_not_silence_a_check_that_fails(self):
        self.pin_helm(0)
        script = self.place / "renovate" / "renovate.py"
        text, count = re.subn(r"(?m)^GITHUB_WAIT = [^#\n]*", "GITHUB_WAIT = 0 ", script.read_text(encoding="utf-8"))
        self.assertEqual(1, count)
        script.write_text(text, encoding="utf-8")                  # the hour is over at once
        (self.fake / "broken").touch()
        for left in (0, 0, 60, 60, 0, 60):
            (self.fake / "left").write_text(str(left))
            self.assertEqual(1, self.run_script("check", "--tell")[0])
        limit, broken = self.summaries()                           # each once, in whatever order they come back
        self.assertIn("GitHub's limit", limit)
        self.assertNotIn("GitHub's limit", broken)

    def test_a_lookup_that_fails_names_the_limit_only_when_it_is_the_cause(self):
        self.pin_helm(60)
        report = json.loads((self.fake / "report").read_text())
        report["repositories"]["local"]["packageFiles"]["regex"].append(dep(
            "helm", "v4.3.3", source="custom.helm", file="deploy/products/products.sh",
            warnings=[{"message": "Failed to look up custom.helm: no-result"}]))
        (self.fake / "report").write_text(json.dumps(report))
        code, said = self.run_script("check")
        self.assertEqual(1, code)
        self.assertIn("no-result", said)
        self.assertNotIn("GitHub's limit", said)
        (self.fake / "uses-up").write_text("0")                    # another program takes the rest during the run
        code, said = self.run_script("check", "--tell")
        self.assertEqual(1, code)
        self.assertIn("see above. GitHub's limit", said)
        self.assertRegex(self.summaries()[-1], r"failed for helm\. GitHub's limit .* is used up; .*\. See: ")

    def test_a_long_wait_for_the_limit_keeps_the_message_and_the_notebook_free(self):
        begun, order = NOW, []

        def before(telling):
            nonlocal begun
            with renovate.notebook():                              # would hang here if the check held it
                order.append("waited")
            begun += datetime.timedelta(hours=1)
        with mock.patch.object(renovate, "SHARE", self.tmp / "share"), mock.patch.object(renovate, "before", before), \
                mock.patch.object(renovate, "now", lambda: begun), \
                mock.patch.object(renovate, "copy_tracked", side_effect=renovate.Stop("x")), \
                mock.patch.object(renovate, "tell_failed") as told, self.assertRaises(renovate.Stop):
            renovate.check(True)
        self.assertEqual(["waited"], order)
        self.assertEqual(NOW + datetime.timedelta(hours=1), told.call_args[0][2], "an older time would be an alert that is over")

    def test_a_pin_renovate_did_not_report_is_named(self):
        with (self.place / "requirements.txt").open("a", encoding="utf-8") as f:
            f.write("other==2.0\n")
        code, said = self.run_script("check")
        self.assertEqual(1, code)
        self.assertIn("other 2.0 in deploy/products/requirements.txt: Renovate did not find it", said)

    def test_the_timer(self):
        code, said = self.run_script("--install")
        self.assertEqual(0, code, said)
        units = self.tmp / "config/systemd/user"
        service = (units / "products-renovate.service").read_text()
        self.assertIn('renovate.py" check --tell\n', service)
        self.assertIn('Environment="PRODUCTS_ALERTS=http://127.0.0.1:', service)
        minutes = int(re.search(r"TimeoutStartSec=(\d+)min", service).group(1))
        self.assertGreater(minutes * 60, renovate.GITHUB_WAIT + renovate.RUN_LIMIT, "time to wait for GitHub's limit, then to run")
        self.assertIn("OnCalendar=Mon ", (units / "products-renovate.timer").read_text())
        self.assertIn("enable products-renovate.timer", (self.fake / "units").read_text())
        self.run_script("check")
        self.assertEqual(0, self.run_script("--remove")[0])
        self.assertEqual([], list(units.iterdir()))
        self.assertFalse((self.tmp / "data/products/renovate").exists())
        self.assertEqual(0, self.run_script("--remove")[0], "a second time does no harm")

    def test_no_timer_from_a_second_working_tree(self):
        self.git("-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "x")
        self.git("worktree", "add", "-q", str(self.tmp / "second"))
        self.place = self.tmp / "second" / "deploy" / "products"
        code, said = self.run_script("--install")
        self.assertEqual(1, code)
        self.assertIn("second working tree", said)
        self.assertFalse((self.tmp / "config").exists())

    def test_wrong_words(self):
        self.assertEqual(2, self.run_script()[0])
        self.assertEqual(2, self.run_script("check", "--now")[0])


def test_a_used_up_limit_does_not_silence_a_check_that_fails():
    """The review of 27 Dec 2026 calls the test by this name, without the class."""
    Whole("test_a_used_up_limit_does_not_silence_a_check_that_fails").debug()


if __name__ == "__main__":
    unittest.main()
