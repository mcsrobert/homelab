import re
import runpy
import unittest

import repo

task = runpy.run_path(str(repo.ROOT / "mise-tasks/recovery/hold"))


class HoldTest(unittest.TestCase):
    def test_default_and_release(self):
        apps = task["applications"]()
        hold, = task["patches"]([], apps)
        self.assertNotIn("name", hold["target"])
        self.assertIn("value: true", hold["patch"])
        self.assertIn("openbao", apps)
        first, release = task["patches"](["coredns"], apps)
        self.assertEqual(hold, first)
        self.assertEqual(release["target"]["name"], "^(coredns)$")
        self.assertIn("value: false", release["patch"])

    def test_storage_stage(self):
        apps = task["applications"]()
        allow = [
            "coredns", "prometheus-operator-crds", "gateway-api-crds",
            "external-snapshotter-crds", "kyverno", "kyverno-policies",
            "longhorn", "local-path-provisioner", "cert-manager",
        ]
        _, release = task["patches"](allow, apps)
        selector = re.compile(release["target"]["name"])
        self.assertEqual(set(filter(selector.match, apps)), set(allow))
        self.assertFalse(selector.match("longhorn-jobs"))
        task["patches"]([*allow, "openbao"], apps)

    def test_refuse_incomplete_allowlist(self):
        apps = {"db": {"dependsOn": [{"name": "storage"}]}, "held": {"suspend": True}}
        for name in ["db", "held", ".*"]:
            with self.subTest(name=name), self.assertRaises(SystemExit):
                task["patches"]([name], apps)
