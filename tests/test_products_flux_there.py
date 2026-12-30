"""cluster.flux_there(): the /apis list says, and a broken answer stops, never 'not there'."""
import json, sys, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "deploy" / "products"))
import cluster
from ship_base import Stop
sys.path.remove(sys.path[0])

FLUX, OTHER = {"name": "helm.toolkit.fluxcd.io"}, {"name": "apps"}


def said(groups):
    return json.dumps({"kind": "APIVersions", "groups": groups}).encode()


class FluxThere(unittest.TestCase):
    def ask(self, answer):
        with mock.patch.object(cluster, "kubectl", return_value=answer) as called:
            return cluster.flux_there(), [call.args for call in called.call_args_list]

    def test_there_and_not_there(self):
        self.assertTrue(self.ask(said([OTHER, FLUX]))[0])
        self.assertFalse(self.ask(said([OTHER]))[0])

    def test_asks_apis_only(self):
        for groups in ([FLUX], []):
            _, calls = self.ask(said(groups))
            self.assertEqual(calls, [("get", "--raw", "/apis")])
            self.assertFalse(any("crd" in word or "customresourcedefinition" in word for call in calls for word in call))

    def test_kubectl_fails(self):
        with mock.patch.object(cluster, "kubectl", side_effect=Stop("x", "cluster", "away")), self.assertRaises(Stop):
            cluster.flux_there()

    def test_broken_answer(self):
        for answer in (b"not json", b'{"items": []}', b"", b'{"groups":["helm.toolkit.fluxcd.io"]}', b'{"groups":[null]}', b'{"groups":[{}]}'):
            with self.subTest(answer=answer), self.assertRaises(Stop):
                self.ask(answer)


if __name__ == "__main__":
    unittest.main()
