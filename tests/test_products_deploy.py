"""deploy/products: steps 7 to 9 of `ship`, and who owns a product: `follow`, `back`, `auto`, `status`, `remove`, `up`.

docker, helm, flux and sops are stand-ins; the cluster with its controllers is tests/products_cluster.py; git is real; no network."""
import hashlib
import json
import os
import subprocess
import sys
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

    def test_take_over_cut_off_before_flux_had_it_gives_the_fields_back(self):
        world = self.world()
        world["Deployment/shop/app"]["apiVersion"] = "apps/v1"
        world["Deployment/shop/app"]["metadata"]["managedFields"] = [{"manager": "helm", "operation": "Apply"}]
        self.change(world)
        self.flag("no-point", "")
        self.assertIn("rollback shop 1 --namespace products", self.follow_it("--image", RUNNING, code=1))
        said = self.world()["Deployment/shop/app"]["metadata"]["managedFields"]
        self.assertEqual([one["manager"] for one in said], ["helm"])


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

    def test_status_goes_on_in_a_cluster_without_traefik(self):
        self.begin()
        self.flag("no-traefik")
        self.assertRegex(self.products("status", "shop"), r"commit live: +%s\n" % self.first[:12])


if __name__ == "__main__":
    unittest.main()
