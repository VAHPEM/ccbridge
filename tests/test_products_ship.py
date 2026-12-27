"""deploy/products/ship.py: only what was merged becomes an image, and each failure stops before the next step. docker, helm, sops,
kubectl, systemctl and Alertmanager are stand-ins, git is real; no network."""
import contextlib
import fcntl
import hashlib
import http.server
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
import threading
import time
import unittest
from pathlib import Path

import tmp_owner

PLACE = Path(__file__).resolve().parent.parent / "deploy" / "products"
PARTS = ("products.sh", "cluster.py", "deploy.py", "follow.py", "release.py", "sealed.py", "ship.py", "ship_base.py", "ship_git.py", "ship_tell.py", "ship_timer.py")
SEALED = "ENC[AES256_GCM,data:c2VhbGVk,iv:%s=,tag:%s==,type:str]" % ("A" * 43, "B" * 22)
SECRETS = """apiVersion: v1
kind: Secret
metadata:
    name: keys
    namespace: shop
stringData:
    TOKEN: %s
sops:
    age:
        - enc: |
            -----BEGIN AGE ENCRYPTED FILE-----
            QUJD
            -----END AGE ENCRYPTED FILE-----
          recipient: age1%s
    encrypted_regex: ^(data|stringData)$
    lastmodified: "2026-12-27T01:00:00Z"
    mac: %s
    version: 3.13.3
""" % (SEALED, "q" * 58, SEALED)
MANIFEST = b'{"a": "manifest"}'


def chart():
    """Our chart as the registry has it: (manifest, layer)."""
    raw, top = io.BytesIO(), PLACE / "chart/product"
    with tarfile.open(fileobj=raw, mode="w:gz") as archive:
        for path in sorted(top.rglob("*")):
            if path.is_file():
                archive.add(str(path), "product/" + str(path.relative_to(top)))
    layer = raw.getvalue()
    return json.dumps({"layers": [{"mediaType": "application/vnd.cncf.helm.chart.content.v1.tar+gzip",
                                   "digest": "sha256:" + hashlib.sha256(layer).hexdigest()}]}).encode(), layer


CHART, LAYER = chart()


class Server(http.server.ThreadingHTTPServer):
    """The registry (one manifest, and our chart) and Alertmanager in one."""

    def __init__(self):
        self.alerts, self.away = [], False
        super().__init__(("127.0.0.1", 0), Answer)


class Answer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.answer(200, LAYER if "/charts/product/blobs/" in self.path else CHART if "/charts/product/" in self.path else MANIFEST)

    def do_POST(self):
        said = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode())
        if self.server.away or self.path != "/api/v2/alerts":
            return self.answer(503, b"")
        self.server.alerts.append(said)
        self.answer(200, b"")

    def answer(self, code, raw):
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_):
        pass


@unittest.skipUnless(sys.platform.startswith("linux"), "the place for products is a Linux machine")
class ShipCase(unittest.TestCase):
    def setUp(self):
        holder = tmp_owner.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.top = Path(holder.name).resolve()
        for name in ("bin", "home", "share", "repo/deploy", "place"):
            (self.top / name).mkdir(parents=True)
        self.server = Server()
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        # The scan has its own tests: here a stand-in for scan.py's push, beside the real rest.
        for name in PARTS:
            shutil.copy(str(PLACE / name), str(self.top / "place" / name))
        shutil.copytree(str(PLACE / "chart"), str(self.top / "place/chart"))
        (self.top / "place/scan.py").write_text((PLACE / "scan.py").read_text(encoding="utf-8").replace(
            'if __name__ == "__main__":', 'if __name__ == "__main__":\n'
            '    code = subprocess.call(["fakescan"] + sys.argv[1:])\n'
            '    if not code and "PRODUCTS_DIGEST_FD" in os.environ and not os.path.exists(os.environ["FAKE"] + "/no-digest"):\n'
            '        os.write(int(os.environ["PRODUCTS_DIGEST_FD"]), digest(io.BytesIO(registry(*sys.argv[2].split(":"))[0])).encode())\n'
            '    sys.exit(code)\nif 0:'),
            encoding="utf-8")
        os.symlink(sys.executable, str(self.top / "bin/python3"))
        self.fake("docker", 'echo "docker $1" >> T/log; [ "$1" = build ] || { [ ! -e T/no-docker ]; exit; }\n'
                            'env | sort > T/env; printf "%s\\n" "$@" > T/words; for last; do :; done; rm -rf T/context; cp -a "$last" T/context\n'
                            '[ ! -e T/meanwhile ] || . T/meanwhile\n[ ! -e T/no-build ] || { echo "hunter2 in the output"; exit 1; }')
        self.fake("fakescan", 'echo "scan $*" >> T/log; [ ! -e T/scan-code ] || exit "$(cat T/scan-code)"')
        # `template reader` is how release.py reads a values file: here `port: 80` is all there ever is in one.
        # `check` in a test's folder: the product has one, and this is how it ends: 0, 1 (the pod failed), or away (nobody could ask).
        # `claims` in a test's folder: what else the chart renders, `PersistentVolumeClaim files` or `StatefulSet db`, a line each.
        self.fake("helm", 'case "$1" in get) [ "$2" != hooks ] || { [ ! -e T/check ] || echo "    helm.sh/hook: test"; exit 0; } ;;\n'
                          'test) echo "$2" >> T/checks; exec python3 "%s" check "$2" "$(cat T/check)" ;; esac\n'
                          % (Path(__file__).resolve().parent / "products_cluster.py") +
                          'case "$1 $2" in "template reader") printf "data: {values: \\"%s\\"}\\n" "$(echo "{\\"port\\": 80}" | base64)"; exit ;; esac\n'
                          'echo "helm $1" >> T/log; for last; do :; done; cat "$last" > T/helm-values; [ ! -e T/no-helm ] || { echo "bad values" >&2; exit 1; }\n'
                          'printf -- "---\\nkind: Deployment\\nmetadata:\\n  name: app\\n"\n'
                          '[ ! -e T/claims ] || while read -r kind name; do printf -- "---\\nkind: $kind\\nmetadata:\\n  name: $name\\n"; done < T/claims')
        self.fake("sops", 'echo "sops $1" >> T/log; grep -q "^sops:" "$4" && echo "{\\"encrypted\\":true}" || echo "{\\"encrypted\\":false}"')
        # `flux push artifact` keeps the folder under its digest, where the stand-in for the cluster finds it.
        self.fake("flux", 'echo "flux $1" >> T/log; [ ! -e T/no-push ] || exit 1; d=$(cat "$5"/*.yaml | sha256sum | cut -d" " -f1); mkdir -p T/releases\n'
                          'rm -rf T/releases/$d; cp -r "$5" T/releases/$d; echo "{\\"digest\\": \\"sha256:$d\\"}"')
        self.fake("kubectl", 'exec python3 "%s" "$@"' % (Path(__file__).resolve().parent / "products_cluster.py"))
        self.env = {"PATH": "%s:/usr/bin:/bin" % (self.top / "bin"), "HOME": str(self.top / "home"), "PRODUCTS_SHARE": str(self.top / "share"),
                    "PRODUCTS_DUMPS": str(self.top / "dumps"),
                    "PRODUCTS_HELM": str(self.top / "bin/helm"), "PRODUCTS_SOPS": str(self.top / "bin/sops"),
                    "PRODUCTS_FLUX": str(self.top / "bin/flux"), "FAKE": str(self.top), "PRODUCTS_TICK": "0.02", "TOP_SECRET": "hunter2",
                    "PRODUCTS_REGISTRY": "localhost:%d" % self.server.server_port, "PYTHONDONTWRITEBYTECODE": "1",
                    "PRODUCTS_ALERTS": "http://127.0.0.1:%d" % self.server.server_port}
        self.repo = self.top / "repo"
        self.git("init", "-q", "-b", "main")
        self.put("Dockerfile", "FROM scratch\n")
        self.put("deploy/values.yaml", "port: 80\n")
        self.put("deploy/secrets.sops.yaml", SECRETS)
        self.first = self.commit("one")

    def fake(self, name, body):
        path = self.top / "bin" / name
        path.write_text("#!/bin/bash\n%s\n" % re.sub(r"(?<![\w.])T/", lambda _: "%s/" % self.top, body), encoding="utf-8")
        path.chmod(0o755)

    def flag(self, name, text=""):
        (self.top / name).write_text(text, encoding="utf-8")

    def git(self, *words, **more):
        done = subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"] + list(words),
                              stdout=subprocess.PIPE, check=True, env=dict(self.env, GIT_CONFIG_GLOBAL="/dev/null"), **more)
        return done.stdout.decode().strip()

    def put(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, text):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", text)
        return self.git("rev-parse", "HEAD")

    def words(self, *words):
        return ["bash", str(self.top / "place/products.sh"), "ship"] + list(words)

    def ship(self, *words, code=0, **env):
        with contextlib.suppress(FileNotFoundError):
            (self.top / "log").unlink()
        done = subprocess.run(self.words(*(words or ("shop", str(self.repo)))), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, env=dict(self.env, **env), timeout=60)
        said = done.stdout.decode()
        self.assertEqual(done.returncode, code, said)
        self.assertEqual(sorted(path.name for path in (self.top / "share/build").glob("*")), [], "something was left behind")
        return said

    def log(self):
        path = self.top / "log"
        return [line.split()[0] + " " + line.split()[1] for line in path.read_text().splitlines()] if path.exists() else []

    def note(self):
        return json.loads((self.top / "share/ship/shop.json").read_text())

    def follow(self):
        (self.top / "share/follow").mkdir(exist_ok=True)
        (self.top / "share/follow/shop.json").write_text(json.dumps({"repository": str(self.repo)}))

    BEFORE_BUILD = ["sops filestatus", "docker version"]
    ALL = BEFORE_BUILD + ["docker build", "scan push", "helm template"]


class Steps(ShipCase):
    def test_what_was_merged_is_built_scanned_and_checked_and_nothing_is_deployed(self):
        said = self.ship()
        self.assertIn("NOTHING WAS DEPLOYED", said)
        self.assertEqual(self.log(), self.ALL)
        note = self.note()
        self.assertEqual((note["commit"], note["shipped"], note["result"]), (self.first, self.first, "built"))
        self.assertEqual(note["digest"], "sha256:" + hashlib.sha256(MANIFEST).hexdigest())
        self.assertIn("/shop@%s\"" % note["digest"], (self.top / "helm-values").read_text())
        self.assertIn("/shop:%s\n" % self.first[:12], (self.top / "words").read_text())

    def test_the_same_commit_is_not_built_twice_unless_asked(self):
        self.ship()
        self.assertIn("nothing was deployed", self.ship())
        self.assertEqual(self.log(), [])
        self.ship("shop", str(self.repo), "--again")
        self.assertEqual(self.log(), self.ALL)
        self.assertIn("--no-cache", (self.top / "words").read_text())

    def test_an_uncommitted_file_is_not_in_the_image(self):
        self.put("new.txt", "not committed")
        self.put("staged.txt", "only staged")
        self.git("add", "staged.txt")
        self.put("Dockerfile", "FROM changed\n")
        self.ship()
        self.assertEqual(sorted(path.name for path in (self.top / "context").iterdir()), ["Dockerfile", "deploy"])
        self.assertEqual((self.top / "context/Dockerfile").read_text(), "FROM scratch\n")

    def test_another_branch_that_is_checked_out_is_not_built(self):
        self.git("checkout", "-q", "-b", "work")
        self.put("other.txt", "x")
        self.commit("on a branch")
        self.ship()
        self.assertFalse((self.top / "context/other.txt").exists())
        self.assertEqual(self.note()["commit"], self.first)

    def test_a_commit_outside_main_stops_before_everything(self):
        self.git("checkout", "-q", "-b", "work")
        outside = self.commit("on a branch")
        said = self.ship("shop", str(self.repo), "--commit", outside, code=42)
        self.assertIn("not in main", said)
        self.assertEqual(self.log(), [])
        self.assertFalse((self.top / "share/ship/shop.json").exists(), "a wrong word of a person is no failure of main")

    def test_there_is_no_way_to_name_a_branch(self):
        self.git("branch", "deadbeef")
        self.ship("shop", str(self.repo), "--commit", "deadbeef", code=42)
        for words in (("--branch", "work"), ("--commit", "work"), ("--commit", "main"), ("work", "x")):
            self.ship("shop", str(self.repo), *words, code=2)
        self.assertEqual(self.log(), [])

    def test_a_rewritten_main_stops_before_the_build(self):
        self.ship()
        self.git("commit", "-q", "--amend", "-m", "another past")
        self.assertIn("rewritten", self.ship(code=42))
        self.assertEqual(self.log(), [])
        self.ship("shop", str(self.repo), "--again", code=42)
        self.assertEqual(self.note()["shipped"], self.first)

    def test_a_main_rewritten_during_the_build_is_not_pushed(self):
        self.commit("two")
        self.flag("meanwhile", 'git -C "%s" update-ref refs/heads/main %s' % (self.repo, self.first))
        self.assertIn("during the build", self.ship(code=42))
        self.assertEqual(self.log(), self.BEFORE_BUILD + ["docker build"])

    def test_hold_stops_before_everything(self):
        self.put("deploy/HOLD", "")
        self.commit("hold")
        self.assertIn("held", self.ship(code=40))
        self.assertIn("held", self.ship("shop", str(self.repo), "--commit", self.first, code=40))
        self.assertEqual(self.log(), [])

    def test_a_folder_of_the_repository_is_the_same_main(self):
        self.ship("shop", str(self.repo / "deploy"))
        self.assertEqual(self.log(), self.ALL)
        self.put("deploy/HOLD", "")
        self.commit("hold")
        self.assertIn("held", self.ship("shop", str(self.repo / "deploy"), code=40))
        self.assertEqual(self.log(), [])

    def test_a_failed_build_stops_before_the_scan_and_is_not_tried_again(self):
        self.flag("no-build")
        self.ship(code=44)
        self.assertEqual(self.log(), self.BEFORE_BUILD + ["docker build"])
        self.assertIn("--again", self.ship(code=44))
        self.assertEqual(self.log(), [])
        (self.top / "no-build").unlink()
        self.ship("shop", str(self.repo), "--again")
        self.assertEqual(self.note()["result"], "built")

    def test_a_failed_scan_stops_before_the_check(self):
        self.flag("scan-code", "10")
        self.assertIn("serious holes", self.ship(code=45))
        self.assertEqual(self.log(), self.BEFORE_BUILD + ["docker build", "scan push"])
        self.ship(code=45)
        self.assertEqual(self.log(), [])
        self.assertNotIn("shipped", self.note())

    def test_what_may_pass_by_itself_is_tried_again(self):
        self.flag("scan-code", "32")   # the registry is away
        self.ship(code=45)
        self.ship(code=45)
        self.assertEqual(self.log(), self.BEFORE_BUILD + ["docker build", "scan push"])
        (self.top / "scan-code").unlink()
        self.flag("no-docker")
        self.ship(code=44)
        self.assertEqual(self.log(), self.BEFORE_BUILD)
        (self.top / "no-docker").unlink()
        self.ship()

    def test_values_that_the_chart_refuses_stop(self):
        self.flag("no-helm")
        self.assertIn("deploy/values.yaml", self.ship(code=46))
        self.assertEqual(self.note()["step"], "check")

    def test_an_open_value_stops_before_the_build_and_is_not_shown(self):
        self.put("deploy/secrets.sops.yaml", SECRETS.replace(SEALED, "hunter2", 1))
        self.commit("open")
        said = self.ship(code=46)
        self.assertIn("line 7", said)
        self.assertNotIn("hunter2", said + json.dumps(self.note()))
        self.assertEqual(self.log(), [])

    def test_a_product_needs_no_secrets_and_brings_its_own_exceptions(self):
        self.git("rm", "-q", "deploy/secrets.sops.yaml")
        self.put("deploy/holes.txt", "")
        self.commit("without")
        self.ship()
        self.assertTrue((self.top / "log").read_text().splitlines()[2].endswith("/build/shop/deploy/holes.txt"))

    def test_the_build_gets_no_variable_of_the_account(self):
        self.ship(AWS_SECRET_ACCESS_KEY="hunter2", SSH_AUTH_SOCK="/x", DOCKER_HOST="unix:///d", HTTP_PROXY="http://u:hunter2@p")
        names = {line.split("=")[0] for line in (self.top / "env").read_text().splitlines()}
        self.assertEqual(names - {"PWD", "SHLVL", "_", "LANG"},
                         {"PATH", "HOME", "DOCKER_HOST", "BUILDX_NO_DEFAULT_ATTESTATIONS", "BUILDX_GIT_INFO"})
        self.assertNotIn("secret", (self.top / "words").read_text().replace("secrets.sops", ""))

    def test_git_variables_do_not_lead_to_another_repository(self):
        self.ship(GIT_DIR=str(self.top / "nowhere"), GIT_INDEX_FILE="/x")
        self.assertEqual(self.note()["commit"], self.first)

    def test_files_missing_or_replaced_by_links(self):
        for name in ("Dockerfile", "deploy/values.yaml", "deploy/secrets.sops.yaml"):
            with self.subTest(name):
                kept = (self.repo / name).read_text()
                (self.repo / name).unlink()
                os.symlink("other", str(self.repo / name))
                self.put(name + ".x", "")
                self.commit("a link")
                self.assertIn("no plain file", self.ship(code=43))
                (self.repo / name).unlink()
                self.put(name, kept)
        self.assertEqual(self.log(), [])
        self.git("rm", "-qf", "Dockerfile")
        self.commit("none")
        self.assertIn("not in the commit", self.ship(code=43))

    def test_git_settings_and_attributes_do_not_change_what_is_built(self):
        files = {"start.sh": b"#!/bin/sh\necho $Id$\n", "gone.txt": b"merged\n", "hidden/x": b"", "\u00e4 \n.bin": bytes(range(256)) * 9000,
                 "subst.txt": b"$Format:%H$\n", ".gitattributes": b"start.sh filter=local ident\nhidden export-ignore\nsubst.txt export-subst\n"}
        for name, raw in files.items():
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_bytes(raw)
        (self.repo / "start.sh").chmod(0o755)
        self.commit("files")
        self.git("config", "core.autocrlf", "true")
        self.git("config", "filter.local.smudge", "touch %s/ran; echo not-merged" % self.top)
        (self.repo / ".git/info").mkdir(exist_ok=True)
        (self.repo / ".git/info/attributes").write_text("gone.txt export-ignore\n")
        self.ship()
        for name, raw in files.items():
            self.assertEqual((self.top / "context" / name).read_bytes(), raw, name)
        self.assertFalse((self.top / "ran").exists(), "a command of the git configuration was run")
        self.assertEqual([(self.top / "context" / name).stat().st_mode & 0o777 for name in ("start.sh", "gone.txt")], [0o755, 0o644])

    def test_a_secrets_file_hidden_by_attributes_stops(self):
        self.put(".gitattributes", "deploy/secrets.sops.yaml export-ignore\n")
        self.put("deploy/secrets.sops.yaml", SECRETS.replace("TOKEN: " + SEALED, "TOKEN: hunter2"))
        self.commit("hidden and open")
        self.assertNotIn("hunter2", self.ship(code=46))
        self.assertEqual(self.log(), [])

    def test_a_submodule_and_a_lost_file_stop(self):
        self.git("update-index", "--add", "--cacheinfo", "160000,%s,sub" % self.first)
        self.git("commit", "-q", "-m", "a submodule")
        self.assertIn("submodule", self.ship(code=43))
        self.git("rm", "-q", "--cached", "sub")
        self.put("lost.txt", "lost")
        self.commit("lost")
        number = self.git("rev-parse", "HEAD:lost.txt")
        (self.repo / ".git/objects" / number[:2] / number[2:]).unlink()
        self.assertIn("cannot be unpacked", self.ship(code=43))
        self.assertEqual(self.log(), [])

    def test_a_link_that_leads_out(self):
        for target in ("/etc/passwd", "../../../home", "deploy/../../x"):
            with self.subTest(target):
                with contextlib.suppress(FileNotFoundError):
                    (self.repo / "way").unlink()
                os.symlink(target, str(self.repo / "way"))
                self.commit("out")
                self.assertIn("leads out", self.ship(code=43))
        (self.repo / "way").unlink()
        os.symlink("deploy/values.yaml", str(self.repo / "way"))
        self.commit("inside")
        self.ship()
        self.assertTrue((self.top / "context/way").is_symlink())


class Alone(ShipCase):
    def start(self, *words):
        return subprocess.Popen(self.words(*words), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=self.env,
                                start_new_session=True)

    def wait_for(self, name):
        for _ in range(600):
            if (self.top / name).exists():
                return
            time.sleep(0.05)
        self.fail("%s did not come" % name)

    def test_two_at_once_do_not_mix(self):
        self.flag("meanwhile", "touch T/inside; for n in {1..600}; do [ ! -e T/on ] || break; sleep 0.05; done".replace("T/", "%s/" % self.top))
        one = self.start("shop", str(self.repo))
        self.addCleanup(one.stdout.close)
        self.wait_for("inside")
        second = subprocess.run(self.words("shop", str(self.repo)), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=self.env)
        self.assertEqual(second.returncode, 41, second.stdout)
        self.assertIn(b"another ship", second.stdout)
        self.assertEqual(self.log().count("docker build"), 1)
        self.flag("on")
        self.assertEqual(one.wait(60), 0)
        self.assertEqual(self.note()["result"], "built")

    def test_a_killed_ship_is_made_up_for_and_waits_for_its_build(self):
        self.follow()
        self.flag("meanwhile", "touch T/inside; for n in {1..600}; do [ ! -e T/on ] || break; sleep 0.05; done".replace("T/", "%s/" % self.top))
        one = self.start("--all")
        self.addCleanup(one.stdout.close)
        self.wait_for("inside")
        os.kill(one.pid, signal.SIGKILL)               # the program alone (exec: it is python itself); its docker goes on
        one.wait(60)
        self.assertFalse((self.top / "share/ship/shop.json").exists())
        again = subprocess.run(self.words("--all"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=self.env)
        self.assertEqual((again.returncode, self.log().count("docker build")), (0, 1), "a second build began beside the first")
        (self.top / "meanwhile").unlink()
        self.flag("on")
        with open(str(self.top / "share/ship/shop.lock")) as file:
            fcntl.flock(file, fcntl.LOCK_EX)           # until the docker that was left is done
        self.ship("--all")
        self.assertEqual(self.log(), self.ALL + ["flux push"])
        self.assertEqual(self.note()["result"], "runs")

    def test_a_stopped_ship_leaves_no_folder_and_no_note(self):
        self.flag("meanwhile", "touch T/inside; sleep 30".replace("T/", "%s/" % self.top))
        one = self.start("shop", str(self.repo))
        self.addCleanup(one.stdout.close)
        self.wait_for("inside")
        os.killpg(one.pid, signal.SIGTERM)
        self.assertEqual(one.wait(60), 143)
        self.assertEqual([path.name for path in (self.top / "share/build").iterdir()], [])
        self.assertFalse((self.top / "share/ship/shop.json").exists())


class Telling(ShipCase):
    def setUp(self):
        super().setUp()
        self.follow()

    def round(self):
        self.server.alerts.clear()
        self.ship("--all")
        return [(one["labels"]["commit"], one["endsAt"] > time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 60)))
                for said in self.server.alerts for one in said]

    def test_a_failed_build_rings_once_and_ends_after_the_repair(self):
        self.flag("no-build")
        self.assertEqual(self.round(), [(self.first[:12], True)])
        labels = self.server.alerts[0][0]["labels"]
        self.assertNotIn("hunter2", json.dumps(self.server.alerts), "output of a build")
        self.assertIn("--again", self.server.alerts[0][0]["annotations"]["description"])
        for _ in range(2):             # each minute the same alert, so Alertmanager rings no second time
            self.assertEqual(self.round(), [(self.first[:12], True)])
            self.assertEqual(self.server.alerts[0][0]["labels"], labels)
            self.assertEqual(self.log(), [])
        (self.top / "no-build").unlink()
        self.commit("repair")
        self.assertEqual(self.round(), [(self.first[:12], False)])
        self.assertEqual(self.server.alerts[0][0]["labels"], labels)
        self.assertEqual(self.round(), [])

    def test_an_alert_says_when_it_began_and_the_same_again_each_time(self):
        """Without a start Alertmanager takes the end for it, and that is hours ahead."""
        def start():
            one = self.server.alerts[-1][-1]
            self.assertLessEqual(one["startsAt"], min(one["endsAt"], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
            return one["startsAt"]
        path = self.top / "share/ship/shop.json"
        self.flag("no-build")
        self.server.away = True
        self.round()                   # nobody heard of it for an hour
        path.write_text(json.dumps(dict(self.note(), at=self.note()["at"] - 3600)))
        began = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.note()["at"]))
        self.server.away = False
        self.round()
        self.assertEqual(start(), began)
        path.write_text(json.dumps(dict(self.note(), at=time.time())))         # the same failure, seen again
        self.round()
        self.assertEqual(start(), began)
        (self.top / "no-build").unlink()
        self.commit("repair")
        self.round()
        self.assertEqual(start(), began, "its end belongs to the same alert")
        self.flag("no-build")
        self.commit("another failure")
        self.round()
        self.assertGreater(start(), began)

    def test_a_repair_by_hand_ends_it_too(self):
        self.flag("no-build")
        self.round()
        (self.top / "no-build").unlink()
        self.server.alerts.clear()
        self.ship("shop", "--again")
        self.assertEqual(len(self.server.alerts), 1)
        self.assertEqual(self.round(), [])

    def test_hold_ends_it(self):
        self.flag("no-build")
        self.round()
        self.put("deploy/HOLD", "")
        self.commit("hold")
        self.assertEqual(self.round(), [(self.first[:12], False)])
        self.assertEqual(self.round(), [])

    def test_an_alertmanager_that_is_away_is_told_later(self):
        self.flag("no-build")
        self.server.away = True
        self.assertEqual(self.round(), [])
        self.server.away = False
        self.assertEqual(self.round(), [(self.first[:12], True)])
        (self.top / "no-build").unlink()
        self.commit("repair")
        self.server.away = True
        self.round()
        self.server.away = False
        self.assertEqual(self.round(), [(self.first[:12], False)])

    def test_what_may_pass_by_itself_rings_at_the_second_time_and_waits_between(self):
        self.flag("scan-code", "32")
        self.assertEqual(self.round(), [])
        self.assertEqual(self.round(), [])
        self.assertEqual(self.log(), [], "tried again before its time")
        note = self.note()
        note["at"] -= 60
        (self.top / "share/ship/shop.json").write_text(json.dumps(note))
        self.assertEqual(self.round(), [(self.first[:12], True)])
        self.assertIn("docker build", self.log())

    def test_a_product_that_follows_nothing_tells_nobody(self):
        (self.top / "share/follow/shop.json").unlink()
        self.flag("no-build")
        self.ship(code=44)
        self.assertEqual(self.server.alerts, [])

    def test_a_note_that_cannot_be_read_rings_and_stays(self):
        (self.top / "share/ship").mkdir()
        (self.top / "share/ship/shop.json").write_text("{half")
        self.server.alerts.clear()
        self.ship("--all", code=1)
        self.assertEqual(self.server.alerts[0][0]["labels"]["commit"], "unknown")
        self.assertEqual((self.top / "share/ship/shop.json").read_text(), "{half")

    def test_a_note_that_cannot_be_read_keeps_the_same_start(self):
        path, mark = self.top / "share/ship/shop.json", self.top / "share/ship/shop.unusable"
        path.parent.mkdir()
        path.write_text("{half")
        self.ship("--all", code=1)
        began = time.time() - 3600     # an hour of rounds goes by
        os.utime(str(mark), (began, began))
        self.ship("--all", code=1)
        self.assertEqual(self.server.alerts[-1][0]["startsAt"], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(began)))
        path.unlink()
        self.round()
        self.assertFalse(mark.exists(), "a later trouble has a start of its own")

    def test_a_later_failed_look_does_not_keep_the_start_of_an_old_one(self):
        path, away = self.top / "share/ship/shop.json", self.top / "repo-away"

        def later(works):              # one look fails, 30 days go by, a look works, then the looks fail again
            self.repo.rename(away)
            self.ship("--all")
            self.assertEqual(self.note()["misses"], 1)
            path.write_text(json.dumps(dict(self.note(), missed=self.note()["missed"] - 30 * 86400)))
            away.rename(self.repo)
            works()
            self.assertEqual([key for key in ("misses", "missed") if key in self.note()], [])
            self.repo.rename(away)
            self.assertEqual(self.round(), [], "the first miss does not ring")
            self.assertEqual(self.round(), [("unknown", True)])
            start = self.server.alerts[0][0]["startsAt"]
            self.assertGreater(start, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600)))
            away.rename(self.repo)
            self.round()

        def new_commit():
            self.commit("two")
            self.round()

        def paused():
            follows = self.top / "share/follow/shop.json"
            before = follows.read_text()
            follows.write_text(json.dumps(dict(json.loads(before), auto="off")))
            self.round()
            follows.write_text(before)

        self.round()
        for works in (new_commit, self.round, paused):
            later(works)

    def test_one_broken_product_does_not_stop_the_others(self):
        (self.top / "share/follow/a.json").write_text('{"repository": "/nowhere"}')
        self.round()
        self.assertEqual(self.note()["result"], "runs")


@unittest.skipUnless(sys.platform.startswith("linux"), "the place for products is a Linux machine")
class Trees(unittest.TestCase):
    """Trees that git itself would hardly make."""

    def refused(self, *files):
        sys.path.insert(0, str(PLACE))
        self.addCleanup(sys.path.remove, str(PLACE))
        import ship_git
        with tempfile.TemporaryDirectory() as top:
            (Path(top) / "in").mkdir()
            with self.assertRaises((ship_git.Stop, OSError)):
                ship_git.unpack([(mode, name, [raw]) for mode, name, raw in files], Path(top) / "in")
            self.assertEqual([path.name for path in Path(top).iterdir()], ["in"])

    def test_names_that_lead_out(self):
        for name in ("../x", "/tmp/ccb-never", "a/../../x", "a//b", "./x", ""):
            with self.subTest(name):
                self.refused(("100644", name, b""))

    def test_nothing_is_written_through_a_link(self):
        self.refused(("120000", "d", b".."), ("100644", "d/x", b""))

    def test_a_link_over_a_link(self):
        self.refused(("120000", "a/b/c", b"../.."), ("120000", "l", b"a/b/c/../x"))

    def test_other_modes(self):
        for mode in ("160000", "040000", "010644"):
            self.refused((mode, "x", b""))

    def test_the_same_name_twice(self):
        self.refused(("100644", "x", b""), ("100644", "x", b""))


if __name__ == "__main__":
    unittest.main()
