import re
import unittest

import hold


class HoldTest(unittest.TestCase):
    def test_default_and_release(self):
        apps = hold.applications()
        hold_all, = hold.patches([], apps)
        self.assertNotIn("name", hold_all["target"])
        self.assertIn("value: true", hold_all["patch"])
        self.assertIn("openbao", apps)
        first, release = hold.patches(["coredns"], apps)
        self.assertEqual(hold_all, first)
        self.assertEqual(release["target"]["name"], "^(coredns)$")
        self.assertIn("value: false", release["patch"])

    def test_storage_stage(self):
        apps = hold.applications()
        allow = [
            "coredns", "prometheus-operator-crds", "gateway-api-crds",
            "external-snapshotter-crds", "kyverno", "kyverno-policies",
            "longhorn", "local-path-provisioner", "cert-manager",
        ]
        _, release = hold.patches(allow, apps)
        selector = re.compile(release["target"]["name"])
        self.assertEqual(set(filter(selector.match, apps)), set(allow))
        self.assertFalse(selector.match("longhorn-jobs"))
        hold.patches([*allow, "openbao"], apps)

    def test_immich_stage(self):
        allow = [
            "coredns", "prometheus-operator-crds", "gateway-api-crds",
            "external-snapshotter-crds", "kyverno", "kyverno-policies",
            "longhorn", "local-path-provisioner", "cert-manager", "openbao",
            "external-secrets", "external-secrets-stores", "cert-manager-issuers",
            "cloudnative-pg", "plugin-barman-cloud", "keda", "keda-add-ons-http",
            "garage", "immich-cnpg", "node-feature-discovery", "dragonfly-operator",
            "immich-dragonfly", "generic-device-plugin", "immich",
        ]
        hold.patches(allow, hold.applications())

    def test_refuse_incomplete_allowlist(self):
        apps = {"db": {"dependsOn": [{"name": "storage"}]}, "held": {"suspend": True}}
        for name in ["db", "held", ".*"]:
            with self.subTest(name=name), self.assertRaises(SystemExit):
                hold.patches([name], apps)
