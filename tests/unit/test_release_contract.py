from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from lib.release_contract import artifact_key, contract, release_tag  # noqa: E402


class ReleaseContractTests(unittest.TestCase):
    def test_every_component_kind_has_immutable_coordinates(self) -> None:
        components = [
            ({"kind": "package", "name": "app", "version": "1.2.3"}, "catalog/app"),
            ({"kind": "template", "name": "service", "version": "1.2.3"}, "templates/service"),
            ({"kind": "chart", "name": "app", "version": "1.2.3"}, "charts/app"),
            ({"kind": "smoke", "name": "app", "version": "1.2.3"}, "smoke/app"),
            ({"kind": "extension", "name": "extension", "version": "1.2.3"}, "extension"),
            ({"kind": "ui", "name": "ui", "version": "1.2.3"}, "extension-ui"),
        ]
        for component, suffix in components:
            with self.subTest(kind=component["kind"]):
                expected = contract(component, "app", "ghcr.io/7k-hiroba")
                self.assertEqual(expected["repository"], f"ghcr.io/7k-hiroba/app/{suffix}")
                self.assertEqual(expected["artifactTag"], "1.2.3")
                self.assertNotIn("channel", expected)

    def test_kind_qualified_release_identity_is_preserved(self) -> None:
        component = {"kind": "chart", "name": "argocd", "version": "0.1.0", "releaseComponent": "chart-argocd"}
        self.assertEqual(release_tag(component), "chart-argocd-v0.1.0")
        self.assertEqual(contract(component, "app", "ghcr.io/7k-hiroba")["releaseTag"], "chart-argocd-v0.1.0")

    def test_artifact_keys_are_stable(self) -> None:
        self.assertEqual(artifact_key({"kind": "template", "name": "service"}), "templates-service")
        self.assertEqual(artifact_key({"kind": "ui", "name": "ui"}), "extension-ui")


if __name__ == "__main__":
    unittest.main()
