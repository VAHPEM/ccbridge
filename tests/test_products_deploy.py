"""deploy/products: steps 7 to 9 of `ship`, and who owns a product: `follow`, `back`, `auto`, `status`, `remove`, `up`.

docker, helm, flux and sops are stand-ins; the cluster with its controllers is tests/products_cluster.py; git is real; no network."""
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

HERE = str(Path(__file__).resolve().parent)
sys.path.insert(0, HERE)
os.environ.setdefault("FAKE", HERE)
import products_cluster  # noqa: E402
import test_products_ship as base  # noqa: E402

sys.path.remove(HERE)
RUNNING = "sha256:" + hashlib.sha256(base.MANIFEST).hexdigest()        # the image the registry of the stand-ins has under each digest


class DeployCase(base.ShipCase):
    def setUp(self):
        super().setUp()
        # Each commit gets an image of its own, or two versions would look the same.
        real = base.Answer.do_GET
        self.addCleanup(setattr, base.Answer, "do_GET", real)

        def answer(handler):
            if "/shop/manifests/" in handler.path and "sha256:" not in handler.path:
                return handler.answer(200, json.dumps({"tag": handler.path.rpartition("/")[2]}).encode())
            return real(handler)
        base.Answer.do_GET = answer

    def products(self, *words, code=0):
        done = subprocess.run(["bash", str(self.top / "place/products.sh")] + list(words), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, env=self.env, timeout=60)
        said = done.stdout.decode()
        self.assertEqual(done.returncode, code, said)
        return said

    def begin(self, *more):            # a product that follows main, with these commits brought
        self.products("follow", "shop", str(self.repo))
        self.ship("shop")
        for one in more:
            self.commit(one)
            self.ship("shop")

    def asked(self):                   # what kubectl was told to change since the last call
        path = self.top / "asked"
        said = path.read_text().splitlines() if path.exists() else []
        if said:
            path.unlink()
        return said

    def world(self):
        return json.loads((self.top / "cluster.json").read_text())

    def change(self, world):
        (self.top / "cluster.json").write_text(json.dumps(world))

    def digest(self):
        return self.world()["OCIRepository/products/shop"]["spec"]["ref"]["digest"]

    def image(self):
        return self.world()["Deployment/shop/app"]["spec"]["template"]["spec"]["containers"][0]["image"]

    def summary(self):                 # what the phone heard last
        return self.server.alerts[-1][-1]["annotations"]["summary"]

    def stopped(self):
        world = self.world()
        return [world[kind + "/products/shop"]["spec"].get("suspend") for kind in ("Kustomization", "HelmRelease")]


class Ends(DeployCase):
    """Step 9: what ship says is what became of it."""

    def test_deploy_it_runs(self):
        self.begin()
        note = self.note()
        self.assertEqual((note["commit"], note["result"], note["live"]), (self.first, "runs", "runs"))
        self.assertEqual(self.digest(), note["told"]["release"])
        self.assertEqual(self.image(), note["told"]["image"])
        self.assertEqual([one["commit"] for one in note["good"]], [self.first])
        self.assertEqual(self.server.alerts, [])
        self.asked()
        self.ship("shop")
        self.assertEqual((self.log(), self.asked()), ([], []), "a look changes nothing")

    def test_deploy_a_new_product_gets_its_folder_for_the_dumps(self):
        folder = Path(self.env["PRODUCTS_DUMPS"]) / "shop"
        self.assertFalse(folder.exists())
        self.begin()
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700, "the chart asks for a folder that is there")

    def test_deploy_the_release_holds_what_the_design_says(self):
        self.begin()
        files = self.top / "releases" / self.digest()[7:]
        self.assertEqual(sorted(path.name for path in files.iterdir()),
                         ["chart.yaml", "kustomization.yaml", "namespace.yaml", "release.yaml", "secrets.yaml"])
        self.assertEqual((files / "secrets.yaml").read_text(), base.SECRETS, "the encrypted file goes along unchanged")
        values = json.loads((files / "release.yaml").read_text())["spec"]["values"]
        self.assertRegex(values["image"], r"/shop@sha256:[0-9a-f]{64}$")
        self.assertEqual(values["secretsRevision"], hashlib.sha256(base.SECRETS.encode()).hexdigest()[:16])
        self.assertEqual(values["port"], 80)

    def test_deploy_it_went_back(self):
        self.begin()
        old = self.image()
        self.flag("outcome", "back")
        bad = self.commit("bad")
        self.assertIn("WENT BACK", self.ship("shop", code=3))
        self.assertEqual((self.note()["result"], self.image()), ("back", old))
        self.assertEqual([one["commit"] for one in self.note()["good"]], [self.first])
        self.assertIn("went back by itself", self.summary())
        self.ship("shop", code=3)      # the next look tries nothing again
        self.assertEqual(self.log(), [])
        self.flag("outcome", "runs")
        self.commit("repair")
        self.ship("shop")
        self.assertIn("over", self.summary())
        self.assertNotIn(bad, [one["commit"] for one in self.note()["good"]])

    def went_back(self, check):        # a broken version, for a product whose old version answers like this
        self.begin()
        self.flag("check", check)
        self.flag("outcome", "back")
        return self.commit("bad")

    def asks(self):                    # how often the check was asked
        path = self.top / "checks"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def test_deploy_the_old_version_is_asked_its_check_once(self):
        self.went_back("0")
        said = self.ship("shop", code=3)
        self.assertIn("WENT BACK by itself, the version before runs again", said)
        self.assertNotIn("nobody asked", said)
        self.ship("shop", code=3)
        self.assertEqual(self.asks(), 1)

    def test_deploy_the_old_version_fails_its_check_too(self):
        bad = self.went_back("1")
        folder = Path(self.env["PRODUCTS_DUMPS"]) / "shop"
        (folder / "2026-01-01-before.dump").write_text("of an earlier version")
        os.utime(str(folder / "2026-01-01-before.dump"), (1, 1))
        future = 4000000000            # the hook makes it after Flux was told
        (folder / "2026-12-27-before.dump").write_text("")
        os.utime(str(folder / "2026-12-27-before.dump"), (future, future))
        said = self.ship("shop", code=4)
        self.assertIn("the old version fails its check too and NEEDS YOU", said)
        self.assertIn("the copy from just before it: 2026-12-27-before.dump", said)
        self.assertNotIn("2026-01-01", said)
        self.assertEqual((self.note()["live"], [one["commit"] for one in self.note()["good"]]), ("wrong", [self.first]))
        self.assertIn("it needs you", self.summary())
        self.assertIn("2026-12-27-before.dump", self.server.alerts[-1][-1]["annotations"]["description"])
        self.assertEqual(self.server.alerts[-1][-1]["labels"]["commit"], bad[:12])
        self.ship("shop", code=4)      # the next look says the same, and does not ask again
        self.assertEqual(self.asks(), 1)
        self.assertIn("NEEDS YOU", self.products("status", "shop"))
        self.assertIn("runs already", self.products("back", "shop", code=1))
        self.flag("outcome", "runs")
        self.commit("repair")
        self.ship("shop")
        self.assertIn("over", self.summary())

    def test_deploy_nobody_could_ask_the_check_is_not_an_answer(self):
        self.went_back("1")
        world = self.world()           # the pod that asked the new version lies there, and says nothing about the old one
        world["Pod/shop/check"] = {"kind": "Pod", "metadata": {"name": "check", "namespace": "shop", "uid": "old", "generation": 1}, "status": {"phase": "Failed"}}
        self.change(world)
        self.flag("check", "away")
        self.assertIn("nobody could ask", self.ship("shop", code=1))
        self.assertEqual(self.note()["result"], "deploying", "its end is still open")
        self.flag("check", "0")
        self.assertIn("runs again", self.ship("shop", code=3))

    def test_deploy_without_a_check_it_says_that_nobody_asked(self):
        self.begin()
        self.flag("outcome", "back")
        self.commit("bad")
        self.assertIn("nobody asked whether the old version answers right", self.ship("shop", code=3))

    def test_deploy_a_version_that_never_started_needs_no_question(self):
        self.went_back("1")
        self.flag("outcome", "copy")
        self.ship("shop", code=3)
        self.assertEqual(self.asks(), 0)

    def test_deploy_the_old_version_gets_its_time_to_start(self):
        self.begin()                   # with a folder the old pod is gone, so after the way back the product is not there at once
        self.flag("outcome", "back")
        self.flag("slow", "6")
        self.commit("bad")
        self.assertIn("WENT BACK", self.ship("shop", code=3))
        self.assertEqual((self.top / "slow").read_text(), "0", "it was asked until it was ready")

    def test_deploy_the_old_version_does_not_start_either(self):
        self.flag("within", "1")
        self.begin()
        self.flag("outcome", "back")
        self.flag("slow", "1000000")
        self.commit("bad")
        self.assertIn("DOWN and NEEDS YOU", self.ship("shop", code=4))

    def test_deploy_it_is_down(self):
        self.begin()
        self.flag("outcome", "down")
        self.commit("bad")
        self.assertIn("DOWN and NEEDS YOU", self.ship("shop", code=4))
        self.assertIn("DOWN", self.summary())
        self.flag("no-build")
        self.commit("a repair that does not build")
        self.ship("shop", code=44)
        text = self.server.alerts[-1][-1]["annotations"]["description"]
        self.assertNotIn("was not touched", text)
        self.assertIn("not well before", text)

    def test_deploy_no_copy_no_upgrade(self):
        self.begin()
        self.flag("outcome", "copy")
        self.commit("bad")
        self.assertIn("no copy could be made", self.ship("shop", code=3))

    def test_deploy_without_copy_is_in_the_release(self):
        self.begin()
        self.commit("repair")
        self.ship("shop", "--without-copy")
        spec = json.loads((self.top / "releases" / self.digest()[7:] / "release.yaml").read_text())["spec"]
        self.assertIs(spec["upgrade"]["disableHooks"], True)

    def test_deploy_a_refused_release_and_a_foreign_version(self):
        self.begin()
        self.flag("outcome", "refused")
        self.commit("bad")
        self.assertIn("nothing was changed", self.ship("shop", code=1))
        self.flag("outcome", "foreign")
        self.commit("other")
        self.assertIn("another version runs than Flux says", self.ship("shop", code=1))

    def test_deploy_a_failed_push_leaves_the_product_alone(self):
        self.begin()
        told = self.digest()
        self.flag("no-push")
        self.commit("two")
        self.ship("shop", code=47)
        self.assertEqual((self.digest(), self.note()["step"], self.note()["lasting"]), (told, "pack", False))

    def test_deploy_the_timer_does_not_wait_and_the_next_minute_goes_on(self):
        self.begin()
        self.flag("outcome", "moving")
        two = self.commit("two")
        self.ship("--all")
        self.assertEqual((self.note()["result"], self.note()["told"]["commit"]), ("deploying", two))
        three = self.commit("three")
        self.ship("--all")
        self.assertEqual(self.log(), [], "the next version waits for the end of this one")
        self.flag("outcome", "runs")
        world = self.world()           # the helm-controller comes to it now
        world["HelmRelease/products/shop"]["metadata"].setdefault("annotations", {})["reconcile.fluxcd.io/resetAt"] = "begin"
        self.change(world)
        self.ship("--all")
        self.assertEqual([one["commit"] for one in self.note()["good"]], [self.first, two, three])

    def test_deploy_after_no_end_a_repair_is_shipped(self):
        self.begin()
        self.flag("outcome", "moving")
        self.commit("two")
        self.ship("--all")
        note = self.note()
        note["told"]["since"] -= 36000
        (self.top / "share/ship/shop.json").write_text(json.dumps(note))
        self.assertIn("no end in the time it had", self.ship("--all"))
        self.assertEqual((self.note()["result"], self.note()["live"]), ("other", "other"))
        self.assertIn("nobody knows", self.summary())
        self.ship("--all")
        self.assertEqual(self.log(), [], "the same commit is not built again")
        self.flag("outcome", "runs")
        repair = self.commit("repair")
        self.ship("--all")
        self.assertEqual((self.note()["told"]["commit"], self.note()["live"]), (repair, "runs"))
        self.assertIn("over", self.summary())

    def test_deploy_again_asks_flux_after_a_late_version_without_a_way_back(self):
        self.begin()
        self.flag("outcome", "late")
        self.commit("two")
        self.assertIn("no version to go back to", self.ship("shop", code=1))
        self.asked()
        self.ship("shop", code=1)
        self.assertEqual(self.asked(), [], "a look alone asks for nothing")
        self.flag("outcome", "runs")
        self.ship("shop", "--again")
        self.assertTrue([one for one in self.asked() if one.startswith("annotate")])
        self.assertEqual(self.note()["live"], "runs")

    def test_deploy_a_first_version_that_was_late_is_asked_its_check(self):
        self.products("follow", "shop", str(self.repo))
        self.flag("outcome", "late-install")
        self.flag("check", "1")
        self.assertIn("became ready too late, and its check fails", self.ship("shop", code=4))
        self.ship("shop", code=4)
        self.assertEqual((self.asks(), self.note()["good"]), (1, []), "asked once")
        self.flag("check", "0")
        self.commit("repair")
        self.ship("shop")
        self.assertEqual((self.asks(), self.note()["live"]), (2, "runs"))

    def test_deploy_a_late_upgrade_without_a_way_back_is_no_success(self):
        self.begin()
        self.flag("outcome", "late")
        self.commit("two")
        self.assertIn("had no version to go back to", self.ship("shop", code=1))
        self.assertEqual([one["commit"] for one in self.note()["good"]], [self.first])

    def test_deploy_a_merge_cannot_switch_the_data_off(self):
        for claim, item, what in (("files", "PersistentVolumeClaim files", "files"), ("data-db-0", "StatefulSet db", "database")):
            with self.subTest(claim):
                self.flag("claims", item + "\n")
                self.begin() if what == "files" else self.ship("shop", "--again")
                world = self.world()
                world["Claim/shop/" + claim] = {"kind": "Claim", "metadata": {"name": claim, "namespace": "shop"}, "spec": {}}
                self.change(world)
                self.commit("still on")
                self.ship("shop")
                told = self.digest()
                self.flag("claims")
                self.commit("off")
                self.assertIn("switches its %s off, but the data is still there" % what, self.ship("shop", code=46))
                self.assertEqual((self.digest(), "flux push" in self.log()), (told, False))
                world = self.world()
                del world["Claim/shop/" + claim]
                self.change(world)

    def test_deploy_no_end_rings(self):
        self.begin()
        self.flag("outcome", "moving")
        self.commit("two")
        self.env["PRODUCTS_TICK"] = "0.0001"
        self.assertIn("no end", self.ship("shop", code=1))
        self.ship("shop", code=1)
        self.assertIn("nobody knows", self.summary())

    def test_deploy_a_cluster_that_is_away_changes_no_note(self):
        self.begin()
        before = self.note()
        self.flag("no-cluster")
        self.ship("shop", code=1)
        self.ship("shop", code=1)
        after = self.note()
        self.assertEqual([after[key] for key in ("result", "commit", "good")], [before[key] for key in ("result", "commit", "good")])
        self.assertEqual(len(self.server.alerts), 1)
        missed = after["missed"] - 3600                        # an hour later: the same alert, with the start of the first miss
        (self.top / "share/ship/shop.json").write_text(json.dumps(dict(after, missed=missed)))
        self.ship("shop", code=1)
        self.assertEqual(self.server.alerts[-1][-1]["startsAt"], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(missed)))
        (self.top / "no-cluster").unlink()
        self.ship("shop")
        self.assertEqual(self.log(), [], "nothing is built again")
        self.assertNotIn("misses", self.note())


class Owners(DeployCase):
    """One owner at each moment (section 3)."""

    def owner(self):
        done = subprocess.run([sys.executable, str(self.top / "place/follow.py"), "owner", "shop"], stdout=subprocess.PIPE, env=self.env)
        return done.stdout.decode().strip()

    def test_follow_what_was_built_before_goes_through(self):
        self.ship()
        self.assertEqual(self.note()["result"], "built")
        self.products("follow", "shop", str(self.repo))
        self.ship("shop")
        self.assertEqual((self.note()["result"], self.note()["commit"]), ("runs", self.first))

    def test_follow_twice_and_another_repository(self):
        self.begin()
        self.assertIn("already", self.products("follow", "shop", str(self.repo)))
        other = self.top / "other"
        other.mkdir()
        self.assertIn("another repository", self.products("follow", "shop", str(other), code=2))

    def test_follow_needs_flux(self):
        self.flag("no-flux")
        self.assertIn("flux install", self.products("follow", "shop", str(self.repo), code=1))
        self.assertFalse((self.top / "share/follow/shop.json").exists())

    def test_up_refuses_a_product_that_follows_main(self):
        self.begin()
        self.asked()
        said = self.products("up", "shop", str(self.repo / "deploy/values.yaml"), code=1)
        self.assertIn("follows main: merge, or `products.sh auto shop off` first", said)
        self.assertEqual(self.asked(), [])

    def test_owner_is_one_word(self):
        self.assertEqual(self.owner(), "up")
        self.begin()
        self.assertEqual(self.owner(), "flux")
        self.products("auto", "shop", "off")
        self.assertEqual(self.owner(), "off")
        self.products("auto", "shop", "on")
        self.assertEqual(self.owner(), "flux")

    def test_auto_off_stops_both_objects_and_the_timer(self):
        self.begin()
        self.products("auto", "shop", "off")
        self.assertEqual(self.stopped(), [True, True])
        self.commit("two")
        self.asked()
        self.ship("--all")
        self.assertEqual((self.log(), self.asked()), ([], []))
        self.assertIn("its automatic is off", self.ship("shop", code=40))
        self.assertIn("its automatic is off", self.products("back", "shop", code=1))

    def test_auto_on_brings_back_the_last_version_that_ran(self):
        self.begin()
        good = self.image()
        self.flag("outcome", "back")
        self.commit("bad")
        self.ship("shop", code=3)
        self.products("auto", "shop", "off")
        world = self.world()
        world["Deployment/shop/app"]["spec"]["template"]["spec"]["containers"][0]["image"] = "by/hand:1"
        self.change(world)
        self.flag("outcome", "runs")
        self.products("auto", "shop", "on")
        self.assertEqual((self.image(), self.note()["live"]), (good, "runs"))
        self.ship("shop")
        self.assertEqual(self.log(), [], "the bad commit is not tried again")

    def test_auto_on_refuses_a_version_without_the_folder_or_the_database_that_is_there(self):
        self.begin()
        for claim, what, item in (("files", "files", "PersistentVolumeClaim files\n"), ("data-db-0", "database", "StatefulSet db\n")):
            self.products("auto", "shop", "off")
            self.flag("claims", item)  # `helm get manifest` shows it too, as after an `up`
            world, before = self.world(), self.digest()
            world["Claim/shop/" + claim] = {"kind": "Claim", "metadata": {"name": claim, "namespace": "shop"}, "spec": {}}       # `up` made it
            self.change(world)
            said = self.products("auto", "shop", "on", code=46)
            self.assertIn("knows no %s, but the data is there" % what, said)
            self.assertIn("unfollow shop", said)
            self.assertEqual((self.stopped(), self.digest()), ([True, True], before))
            del world["Claim/shop/" + claim]
            self.change(world)
            (self.top / "claims").unlink()
            self.products("auto", "shop", "on")

    def test_auto_on_takes_the_version_that_runs_beside_a_kept_volume(self):
        self.begin()
        first = self.image()
        for outcome in ("back", "runs"):       # the version with the folder went back by itself, or it ran and `back` left it
            self.flag("claims", "PersistentVolumeClaim files\n")
            self.flag("outcome", outcome)
            self.commit("with a folder, " + outcome)
            self.ship("shop", code=0 if outcome == "runs" else 3)
            world = self.world()
            world["Claim/shop/files"] = {"kind": "Claim", "metadata": {"name": "files", "namespace": "shop"}, "spec": {}}
            self.change(world)
            (self.top / "claims").unlink()                 # what helm shows from here on is the version before
            if outcome == "runs":
                self.products("back", "shop")
            self.flag("outcome", "runs")
            self.products("auto", "shop", "off")
            self.products("auto", "shop", "on")
            self.assertEqual((self.image(), self.note()["live"], self.stopped()[1]), (first, "runs", False), outcome)

    def test_auto_on_takes_a_version_with_the_folder(self):
        self.flag("claims", "PersistentVolumeClaim files\n")
        self.begin()
        world = self.world()
        world["Claim/shop/files"] = {"kind": "Claim", "metadata": {"name": "files", "namespace": "shop"}, "spec": {}}
        self.change(world)
        self.assertEqual(self.note()["good"][-1]["keeps"], ["files"])
        self.products("auto", "shop", "off")
        self.products("auto", "shop", "on")
        self.assertEqual(self.note()["live"], "runs")

    def up_works(self):                # as the lock of `up` in products.sh; gives back what ends it
        folder = Path(self.env["PRODUCTS_DUMPS"]) / "shop"
        folder.mkdir(parents=True, exist_ok=True)
        handle = os.open(str(folder), os.O_RDONLY)
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lambda: os.close(handle)

    def test_auto_waits_for_the_end_of_an_up(self):
        self.begin()
        self.products("auto", "shop", "off")
        done = self.up_works()
        self.asked()
        for word in ("on", "off"):
            self.assertIn("an `up` of it is running", self.products("auto", "shop", word, code=41))
        self.assertEqual((self.stopped(), self.asked()), ([True, True], []))
        done()
        self.products("auto", "shop", "on")
        self.assertEqual(self.stopped(), [False, False])

    def test_auto_on_refuses_an_up_that_was_cut_off(self):
        self.begin()
        self.products("auto", "shop", "off")
        world = self.world()
        world["Secret/products/v2"] = {"kind": "Secret", "metadata": {"name": "v2", "namespace": "products", "labels": {
            "owner": "helm", "name": "shop", "status": "pending-install", "version": "2"}}}
        self.change(world)
        self.assertIn("one was cut off", self.products("auto", "shop", "on", code=1))
        self.assertEqual(self.stopped(), [True, True])

    def test_follow_and_ship_wait_for_the_end_of_an_up(self):
        done = self.up_works()
        self.products("follow", "shop", str(self.repo), code=41)
        self.assertFalse((self.top / "share/follow/shop.json").exists())
        done()
        self.products("follow", "shop", str(self.repo))
        done = self.up_works()
        self.ship("shop", code=41)
        self.assertNotIn("OCIRepository/products/shop", self.world())
        done()
        self.ship("shop")

    def test_up_asks_for_the_owner_under_its_lock(self):
        text = (self.top / "place/products.sh").read_text()
        text = text[text.index("\nup() {"):]
        self.assertLess(text.index("flock -n 9"), text.index('follow.py" owner'))

    def test_auto_off_hands_the_fields_to_helm(self):
        self.begin()
        world = self.world()
        world["Deployment/shop/app"]["apiVersion"] = "apps/v1"
        world["Deployment/shop/app"]["metadata"]["managedFields"] = [
            {"manager": "helm-controller", "operation": "Apply"}, {"manager": "helm", "operation": "Apply"}, {"manager": "kcm", "operation": "Update"}]
        self.change(world)
        self.products("auto", "shop", "off")
        said = self.world()["Deployment/shop/app"]["metadata"]["managedFields"]
        self.assertEqual([one["manager"] for one in said], ["helm", "kcm"])

    def test_remove_stops_flux_then_lets_go_then_uninstalls(self):
        self.begin()
        self.asked()
        self.products("remove", "shop", code=1)            # the namespace of the stand-in does not go away; what counts is the order
        said = [one.split()[0] + " " + one.split()[1].split(".")[0] for one in self.asked() if one.startswith(("patch", "delete"))]
        self.assertEqual(said[:6], ["patch kustomizations", "patch helmreleases", "delete kustomizations", "delete helmreleases",
                                    "delete ocirepositories", "delete ocirepositories"])
        self.assertIn("helm uninstall", self.log_now())
        self.assertFalse((self.top / "share/follow/shop.json").exists())

    def log_now(self):
        return (self.top / "log").read_text()

    def test_unfollow_refuses_while_flux_works(self):
        self.begin()
        self.assertIn("not stopped", self.products("unfollow", "shop", code=1))
        self.products("auto", "shop", "off")
        self.products("unfollow", "shop")
        self.assertEqual(self.owner(), "up")
        self.assertIn("Deployment/shop/app", self.world(), "the product runs on")

    def test_unfollow_touches_nothing_that_was_never_followed(self):
        self.products("unfollow", "shop")
        self.assertEqual([one for one in self.asked() if one.startswith("delete")], [])


class Back(DeployCase):
    def test_back_goes_to_the_version_before_and_main_is_not_shipped_again(self):
        self.begin("two", "three")
        good = self.note()["good"]
        self.assertIn("revert the bad commit", self.products("back", "shop"))
        self.assertEqual((self.image(), self.digest()), (good[1]["image"], good[1]["release"]))
        self.ship("--all")
        self.assertEqual((self.log(), self.image()), ([], good[1]["image"]))
        self.products("back", "shop")
        self.assertEqual(self.image(), good[0]["image"])
        self.assertIn("no version before", self.products("back", "shop", code=1))
        four = self.commit("four")
        self.ship("shop")
        self.assertEqual([one["commit"] for one in self.note()["good"]], [self.first, four], "what was left behind counts no more")

    def test_back_warns_of_a_version_without_the_folder(self):
        self.begin()
        self.flag("claims", "PersistentVolumeClaim files\n")
        self.commit("two")
        self.ship("shop")
        world = self.world()
        world["Claim/shop/files"] = {"kind": "Claim", "metadata": {"name": "files", "namespace": "shop"}, "spec": {}}
        self.change(world)
        self.assertIn("CAREFUL: that version runs without its files", self.products("back", "shop"))

    def test_back_after_it_went_back_by_itself_refuses(self):
        self.begin("two")
        self.flag("outcome", "back")
        self.commit("bad")
        self.ship("shop", code=3)
        self.assertIn("went back by itself", self.products("back", "shop", code=1))

    def test_back_out_of_a_product_that_is_down(self):
        self.begin("two")
        two = self.image()
        self.flag("outcome", "down")
        self.commit("bad")
        self.ship("shop", code=4)
        self.flag("outcome", "runs")
        self.products("back", "shop")
        self.assertEqual(self.image(), two)
        self.assertIn("over", self.summary())


class TakeOver(DeployCase):
    """`up` brought the product; Flux gets the version that runs."""

    def setUp(self):
        super().setUp()
        self.place = "localhost:%d/shop" % self.server.server_port
        products_cluster.TOP = self.top
        world = products_cluster.World()
        world.put({"kind": "Namespace", "metadata": {"name": "shop", "labels": {"products/product": "true"}}})
        world.put({"kind": "Claim", "metadata": {"name": "files", "namespace": "shop"}, "spec": {"volumeName": "disk1"}})
        world.run("shop", "%s@%s" % (self.place, RUNNING))
        world.save()
        self.flag("claims", "PersistentVolumeClaim files\n")
        path = self.top / "bin/helm"
        path.write_text(path.read_text().replace(
            "#!/bin/bash\n", '#!/bin/bash\ncase "$1 $2" in "get values") cat "%s/live-values"; exit ;; "get manifest") exit ;; esac\n' % self.top))
        self.values()

    def values(self, **more):          # what helm says runs now
        self.flag("live-values", json.dumps(dict(more, port=80, image=self.place + ":tag", database={"dump": {
            "folder": self.env["PRODUCTS_DUMPS"], "user": os.getuid(), "group": os.getgid()}})))

    def follow_it(self, *more, code=0):
        return self.products("follow", "shop", str(self.repo), *more, code=code)

    def test_take_over_the_version_that_runs_and_then_main(self):
        self.ship()                    # an earlier ship built what is on main: it must go through afterwards
        before = self.world()["Claim/shop/files"]
        self.assertIn("belongs to Flux now", self.follow_it("--image", RUNNING))
        self.assertEqual(self.image(), "%s@%s" % (self.place, RUNNING))
        self.assertEqual(self.world()["Claim/shop/files"], before)
        self.assertFalse((self.top / "releases" / self.digest()[7:] / "secrets.yaml").exists())
        self.assertIn("(taken over)", self.products("status", "shop"))
        self.ship("shop")
        self.assertEqual((self.note()["commit"], self.note()["result"]), (self.first, "runs"))
        self.products("back", "shop")
        self.assertEqual(self.image(), "%s@%s" % (self.place, RUNNING))

    def test_take_over_needs_the_image_that_runs(self):
        self.assertIn("--image " + RUNNING, self.follow_it(code=2))
        self.assertIn("another image runs", self.follow_it("--image", "sha256:" + "0" * 64, code=2))
        self.assertFalse((self.top / "share/follow/shop.json").exists())
        self.assertEqual(self.asked(), [])

    def test_take_over_refuses_other_values_and_names_only_the_setting(self):
        self.values(env={"KEY": "hunter2"})
        said = self.follow_it("--image", RUNNING, code=46)
        self.assertIn("different: env", said)
        self.assertNotIn("hunter2", said)
        self.assertEqual(self.asked(), [])

    def test_take_over_that_fails_turns_the_automatic_off_and_names_the_way_back(self):
        self.flag("outcome", "down")
        self.assertRegex(self.follow_it("--image", RUNNING, code=4), r"rollback shop 1 --namespace products")
        self.assertEqual(self.stopped(), [True, True])
        self.asked()
        self.ship("--all")
        self.assertEqual((self.log(), self.asked()), ([], []))

    def test_take_over_without_a_copy_is_no_success(self):
        self.flag("outcome", "nocopy")
        said = self.follow_it("--image", RUNNING, code=3)
        self.assertIn("did not come, the version before runs on: no copy could be made", said)
        self.assertIn("rollback shop 1 --namespace products", said)
        self.assertEqual((self.note()["live"], self.note()["good"], self.stopped()), ("back", [], [True, True]))
        self.assertIn("no copy could be made", self.products("auto", "shop", "on", code=3))
        self.assertEqual(self.note()["good"], [])

    def test_take_over_that_was_killed_is_finished_by_follow(self):
        path, cut = self.top / "bin/helm", self.top / "cut"
        path.write_text(path.read_text().replace('"get manifest") exit', '"get manifest") [ -e %s ] || { touch %s; kill -9 $PPID; }; exit' % (cut, cut)))
        self.assertNotEqual(subprocess.run(["bash", str(self.top / "place/products.sh"), "follow", "shop", str(self.repo), "--image", RUNNING],
                                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self.env).returncode, 0)
        self.assertTrue(cut.exists())
        before = self.log()
        said = subprocess.run(self.words("--all"), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=self.env)
        self.assertEqual((said.stdout, self.log()), (b"", before), "main does not come first")
        self.assertIn("products.sh follow shop", self.products("auto", "shop", "on", code=1))
        self.assertIn("belongs to Flux now", self.follow_it("--image", RUNNING))
        self.ship("--all")
        self.assertEqual([one["commit"] for one in self.note()["good"]], [None, self.first])

    def automatic(self):
        return json.loads((self.top / "share/follow/shop.json").read_text())["auto"]

    def test_take_over_that_fails_again_with_auto_on_gives_flux_no_main(self):
        self.flag("outcome", "nocopy")
        self.follow_it("--image", RUNNING, code=3)
        self.assertIn("The way back", self.products("auto", "shop", "on", code=3))
        self.assertEqual((self.automatic(), self.stopped()), ("off", [True, True]))
        self.assertIn("auto shop on", self.follow_it("--image", RUNNING, code=1), "`follow` does not say that all is well")
        self.flag("outcome", "runs")
        self.assertIn("belongs to Flux now", self.products("auto", "shop", "on"))
        self.ship("--all")
        self.assertEqual([one["commit"] for one in self.note()["good"]], [None, self.first])

    def killed(self):                  # `follow` ends without a word right after Flux was told
        path, real, cut = (self.top / "bin" / one for one in ("kubectl", "kubectl-real", "cut"))
        path.rename(real)
        path.write_text('#!/bin/bash\n"%s" "$@"; code=$?\nif [ ! -e "%s" ] && grep -q "OCIRepository/products/shop\\"" "%s"; then touch "%s"; '
                        'kill -9 $PPID; fi\nexit $code\n' % (real, cut, self.top / "cluster.json", cut))
        path.chmod(0o755)
        self.assertNotEqual(subprocess.run(["bash", str(self.top / "place/products.sh"), "follow", "shop", str(self.repo), "--image", RUNNING],
                                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self.env).returncode, 0)
        self.assertTrue(cut.exists())
        self.assertEqual((self.automatic(), self.note()["result"]), ("off", "deploying"))

    def test_take_over_killed_after_flux_was_told_is_finished_by_follow(self):
        self.killed()
        self.assertIn("belongs to Flux now", self.follow_it("--image", RUNNING))
        self.assertEqual((self.automatic(), self.note()["result"]), ("on", "runs"))
        self.ship("--all")
        self.assertEqual([one["commit"] for one in self.note()["good"]], [None, self.first])

    def test_take_over_killed_after_flux_was_told_still_compares_the_volumes(self):
        self.killed()
        world = self.world()
        world["Claim/shop/files"]["spec"]["volumeName"] = "disk2"
        self.change(world)
        said = self.follow_it("--image", RUNNING, code=1)
        self.assertIn("A VOLUME OR THE PASSWORD IS NOT THE SAME", said)
        self.assertIn("rollback shop 1 --namespace products", said)
        self.assertEqual(self.automatic(), "off")

    def cut_while_it_waits(self, disk="disk2"):        # and meanwhile the volume is another one
        self.killed()
        (self.top / "share/follow/shop.json").write_text(json.dumps({"repository": str(self.repo), "auto": "on"}))
        world = self.world()
        world["Claim/shop/files"]["spec"]["volumeName"] = disk
        self.change(world)

    def test_take_over_cut_off_while_it_waited_still_compares_the_volumes(self):
        self.cut_while_it_waits()
        said = self.follow_it("--image", RUNNING, code=1)
        self.assertIn("A VOLUME OR THE PASSWORD IS NOT THE SAME", said)
        self.assertIn("rollback shop 1 --namespace products", said)
        self.assertEqual((self.automatic(), self.note()["good"]), ("off", []))

    def test_take_over_cut_off_and_seen_by_the_timer_first_brings_no_main(self):
        self.cut_while_it_waits()
        shutil.rmtree(str(self.top / "share/build/shop.own"))
        for _ in range(2):             # each minute the same, and the phone knows
            self.assertRegex(self.ship("--all"), r"main does not come[^\n]*\n  products.sh follow shop .* again compares once more")
            self.assertEqual((self.note()["told"]["commit"], self.note()["good"], self.note()["live"]), (None, [], "changed"))
        self.assertIn("is not the same as before", self.summary())
        self.assertNotIn("docker build", " ".join(self.log()))
        said = self.follow_it("--image", RUNNING, code=1)      # and `follow` does not say that all is well
        self.assertIn("rollback shop 1 --namespace products", said)
        self.assertEqual((self.automatic(), self.stopped()), ("off", [True, True]))

    def test_take_over_cut_off_while_it_waited_ends_well_with_the_same_volumes(self):
        self.cut_while_it_waits("disk1")
        self.assertIn("belongs to Flux now", self.follow_it("--image", RUNNING))
        self.assertEqual((self.automatic(), self.note()["live"]), ("on", "runs"))
        self.assertIn("follows main", self.follow_it("--image", RUNNING))

    def test_auto_off_after_a_cut_off_takeover_compares_the_volumes(self):
        self.cut_while_it_waits()
        self.assertIn("A VOLUME OR THE PASSWORD IS NOT THE SAME", self.products("auto", "shop", "off"))
        self.assertEqual((self.note()["live"], self.note()["good"]), ("changed", []))

    def test_ship_gives_flux_no_main_after_a_takeover_that_was_cut_off_and_failed(self):
        self.killed()
        (self.top / "share/follow/shop.json").write_text(json.dumps({"repository": str(self.repo), "auto": "on"}))       # cut while it waited
        shutil.rmtree(str(self.top / "share/build/shop.own"))        # Ctrl-C, unlike a kill, leaves nothing behind
        note, world = self.note(), self.world()
        self.flag("outcome", "nocopy")
        world["HelmRelease/products/shop"]["metadata"]["annotations"] = {"reconcile.fluxcd.io/resetAt": "x"}
        self.change(world)
        self.assertIn("main does not come", self.ship("shop", code=3))
        self.assertIn("main does not come", self.ship("shop", "--again", code=3))
        self.assertEqual((self.note()["told"], self.note()["good"]), (note["told"], []))
        self.assertNotIn("docker build", " ".join(self.log()))
        self.assertIn("was not started", self.summary())

    def test_take_over_cut_off_before_flux_had_it_gives_the_fields_back(self):
        world = self.world()
        world["Deployment/shop/app"]["apiVersion"] = "apps/v1"
        world["Deployment/shop/app"]["metadata"]["managedFields"] = [{"manager": "helm", "operation": "Apply"}]
        self.change(world)
        self.flag("no-point", "")
        self.assertIn("rollback shop 1 --namespace products", self.follow_it("--image", RUNNING, code=1))
        said = self.world()["Deployment/shop/app"]["metadata"]["managedFields"]
        self.assertEqual([one["manager"] for one in said], ["helm"])


def scene(act, kind=TakeOver):         # one scene of a takeover, outside of the class so that it is found by its bare name
    class One(kind):
        def runTest(self):
            act(self)
    result = unittest.TestResult()
    One().run(result)
    wrong = result.errors + result.failures + result.skipped
    assert not wrong and result.testsRun == 1, "\n".join(why for _, why in wrong)


def other_volume(case):
    world = case.world()
    world["Claim/shop/files"]["spec"]["volumeName"] = "disk2"
    case.change(world)


def test_auto_on_after_a_failed_takeover_compares_with_the_volumes_from_before():
    def act(case, outcome, code, live):
        case.flag("outcome", outcome)
        case.follow_it("--image", RUNNING, code=code)
        case.assertEqual(case.note()["live"], live)
        case.products("auto", "shop", "on", code=code)         # it fails once more: the data from before the first try stays noted
        other_volume(case)
        case.flag("outcome", "runs")
        said = case.products("auto", "shop", "on", code=1)
        case.assertIn("A VOLUME OR THE PASSWORD IS NOT THE SAME", said)
        case.assertNotIn("are the same", said)
        case.assertEqual((case.note()["live"], case.note()["good"], case.stopped()), ("changed", [], [True, True]))
        case.products("auto", "shop", "on")                    # it was told, so now it is the person's decision
        case.assertEqual((case.note()["live"], len(case.note()["good"])), ("runs", 1))
    for one in (("nocopy", 3, "back"), ("down", 4, "down")):
        scene(lambda case, one=one: act(case, *one))


def test_auto_on_after_a_failed_takeover_ends_well_with_the_same_volumes():
    def act(case):
        case.flag("outcome", "nocopy")
        case.follow_it("--image", RUNNING, code=3)
        case.flag("outcome", "runs")
        case.assertIn("are the same", case.products("auto", "shop", "on"))
        case.assertEqual((case.note()["live"], len(case.note()["good"])), ("runs", 1))
    scene(act)


def test_auto_on_after_a_cut_off_takeover_names_the_release_of_up():
    def act(case):
        case.killed()
        world = case.world()           # Flux went on and made release 2; that of `up` is 1
        first = world["Secret/products/sh.helm.release.v1.shop.v1"]
        second = json.loads(json.dumps(first))
        first["metadata"]["labels"]["status"] = "superseded"
        second["metadata"]["name"] = "sh.helm.release.v1.shop.v2"
        second["metadata"]["labels"]["version"] = "2"
        world["Secret/products/sh.helm.release.v1.shop.v2"] = second
        case.change(world)
        other_volume(case)
        case.assertIn("rollback shop 1 --namespace products", case.products("auto", "shop", "on", code=1))
        case.assertEqual((case.note()["live"], case.note()["told"]["before"]["revision"]), ("changed", 1))
    scene(act)


def up_again(case):                    # an `up` while Flux was stopped: release 2 runs, release 1 is the one before it
    world = case.world()
    first = world["Secret/products/sh.helm.release.v1.shop.v1"]
    second = json.loads(json.dumps(first))
    first["metadata"]["labels"]["status"] = "superseded"
    second["metadata"].update(name="sh.helm.release.v1.shop.v2", labels=dict(second["metadata"]["labels"], version="2", status="deployed"))
    world["Secret/products/sh.helm.release.v1.shop.v2"] = second
    case.change(world)


def stopped_without_an_end(case):      # the takeover was cut off, Flux was stopped, nobody noted an end; then an `up`
    case.killed()
    world = case.world()
    for kind in ("Kustomization", "HelmRelease"):
        if kind + "/products/shop" in world:
            world[kind + "/products/shop"]["spec"]["suspend"] = True
    case.change(world)
    case.products("auto", "shop", "off")
    case.assertEqual(case.note()["live"], "deploying")
    up_again(case)


def test_auto_on_after_an_up_never_names_the_release_before_it():
    def act(case):
        stopped_without_an_end(case)
        other_volume(case)             # and it still compares with the volumes from before
        said = case.products("auto", "shop", "on", code=1)
        case.assertIn("A VOLUME OR THE PASSWORD IS NOT THE SAME", said)
        case.assertIn("rollback shop 2 --namespace products", said)
        case.assertNotIn("rollback shop 1 ", said)
    scene(act)


def test_auto_on_that_is_killed_has_noted_the_new_way_back_first():
    """Else the next `ship` tells Flux the old note, and Flux owns the product with a way back from before the `up`."""
    def act(case):
        stopped_without_an_end(case)
        path = case.top / "bin/helm"
        path.write_text(path.read_text().replace('"get manifest") exit', '"get manifest") kill -9 $PPID; exit'))
        done = subprocess.run(["bash", str(case.top / "place/products.sh"), "auto", "shop", "on"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=case.env, timeout=60)
        case.assertNotEqual(done.returncode, 0)
        case.assertEqual(case.note()["told"]["before"]["revision"], 2)
    scene(act)


def test_auto_on_after_a_failed_takeover_takes_an_added_volume_for_no_difference():
    def act(case):
        case.flag("outcome", "nocopy")
        case.follow_it("--image", RUNNING, code=3)
        world = case.world()
        world["Claim/shop/more"] = {"kind": "Claim", "metadata": {"name": "more", "namespace": "shop"}, "spec": {"volumeName": "disk9"}}
        case.change(world)
        case.flag("outcome", "runs")
        case.assertIn("are the same", case.products("auto", "shop", "on"))
        case.assertEqual((case.note()["live"], len(case.note()["good"])), ("runs", 1))
    scene(act)


def test_same_data_means_that_nothing_from_before_is_missing_or_changed():
    sys.path.insert(0, str(base.PLACE))
    try:
        import cluster
    finally:
        sys.path.remove(str(base.PLACE))
    none, old, new = (hashlib.sha256(one).hexdigest() for one in (b"", b"old", b"new"))
    one, two = ["files", "u1", "disk1"], ["more", "u2", "disk2"]
    for before, then, same in (
            ([[one], old], [[one], old], True), ([[one], old], [[one, two], old], True), ([[one], none], [[one, two], new], True),
            ([[], none], [[two], none], True), ([[one, two], old], [[one], old], False), ([[one], old], [[], old], False),
            ([[one], old], [[one], new], False), ([[one], old], [[one], none], False), ([[one], old], [[["files", "u9", "disk1"]], old], False),
            ([[one], old], [[["files", "u1", "disk9"], two], old], False)):
        assert cluster.same_data(before, then) is same, (before, then)


def test_auto_on_after_a_told_difference_says_that_it_took_the_data_as_it_is():
    def act(case):
        case.cut_while_it_waits()
        case.follow_it("--image", RUNNING, code=1)
        case.flag("outcome", "nocopy")                         # the difference was told; this try fails for another reason
        case.assertNotIn("taken as they are now", case.products("auto", "shop", "on", code=3))
        case.flag("outcome", "runs")
        said = case.products("auto", "shop", "on")
        case.assertIn("belongs to Flux now", said)
        case.assertIn("taken as they are now", said)
        case.assertNotIn("are the same", said)
    scene(act)


def test_status_says_that_a_person_went_back_until_the_next_merge():
    def act(case):
        case.begin("two")
        two = case.note()["commit"]
        case.assertNotIn("went back", case.products("status", "shop"))
        case.products("back", "shop")
        case.ship("--all")             # the look of the timer changes nothing about it, and neither does off and on
        case.products("auto", "shop", "off")
        case.assertRegex(case.products("status", "shop"), r"went back: .*; after `auto shop on` the next merge brings main")
        case.products("auto", "shop", "on")
        said = case.products("status", "shop")
        case.assertRegex(said, r"commit live: +%s\n" % case.first[:12])
        case.assertRegex(said, r"last result: +%s runs\n" % case.first[:12])
        case.assertRegex(said, r"went back: +a person did, with `back`; the next merge brings main")
        case.assertNotIn("%s runs" % two[:12], said)
        three = case.commit("three")
        case.ship("shop")
        said = case.products("status", "shop")
        case.assertRegex(said, r"last result: +%s runs\n" % three[:12])
        case.assertNotIn("a person did", said)
        case.flag("outcome", "back")   # a `back` that did not come: main's version runs on
        case.products("back", "shop", code=3)
        case.assertNotIn("a person did", case.products("status", "shop"))
    scene(act, DeployCase)


class Status(DeployCase):
    def test_status_shows_live_main_result_and_look(self):
        self.begin()
        self.flag("outcome", "back")
        bad = self.commit("bad")
        self.ship("shop", code=3)
        said = self.products("status", "shop")
        self.assertRegex(said, r"commit live: +%s\n" % self.first[:12])
        self.assertRegex(said, r"commit on main: +%s\n" % bad[:12])
        self.assertRegex(said, r"last result: +%s WENT BACK" % bad[:12])
        self.assertRegex(said, r"last look: +20\d\d-\d\d-\d\d \d\d:\d\d")
        self.products("auto", "shop", "off")
        self.assertIn("automatic OFF", self.products("status", "shop"))

    def test_status_names_the_version_that_runs_when_the_one_that_went_back_has_the_same_image(self):
        self.begin()
        self.flag("outcome", "back")
        bad = self.commit("only the values")
        self.ship("shop", code=3)
        path, note = self.top / "share/ship/shop.json", self.note()
        note["told"]["image"] = note["good"][-1]["image"]
        path.write_text(json.dumps(note))
        said = self.products("status", "shop")
        self.assertRegex(said, r"commit live: +%s\n" % self.first[:12])
        self.assertRegex(said, r"last result: +%s WENT BACK" % bad[:12])
        path.write_text(json.dumps(dict(note, live="down", result="down")))        # this one did come
        self.assertRegex(self.products("status", "shop"), r"commit live: +%s\n" % bad[:12])

    def test_status_does_not_say_went_back_before_the_end(self):
        self.begin("two")
        self.products("back", "shop")
        path, note = self.top / "share/ship/shop.json", self.note()
        self.assertIn("a person did", self.products("status", "shop"))
        path.write_text(json.dumps(dict(note, live="deploying", result="deploying")))      # cut off, and the image is the same already
        self.assertNotIn("a person did", self.products("status", "shop"))

    def test_status_goes_on_in_a_cluster_without_traefik(self):
        self.begin()
        self.flag("no-traefik")
        self.assertRegex(self.products("status", "shop"), r"commit live: +%s\n" % self.first[:12])


if __name__ == "__main__":
    unittest.main()
