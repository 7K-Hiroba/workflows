from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.unit.test_validate_repository import make_valid_repo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from lib.release_selection import validate_component_path  # noqa: E402


class FilteredReleaseSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "consumer"
        make_valid_repo(self.root)
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/sync-release-please-config.py"), "--root", str(self.root)],
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_exact_discovered_package_path_is_accepted(self) -> None:
        self.assertEqual(validate_component_path(self.root, "charts/workflows-scaffold"), "charts/workflows-scaffold")
        self.assertEqual(validate_component_path(self.root, "packages/app"), "packages/app")

    def test_invalid_outside_unknown_and_component_only_paths_fail_closed(self) -> None:
        cases = (
            "", ".", "..", "/charts/workflows-scaffold", "../workflows-scaffold",
            "charts/../charts/workflows-scaffold", "charts//workflows-scaffold",
            "charts/./workflows-scaffold", "charts/workflows-scaffold/", "charts\\workflows-scaffold",
            " charts/workflows-scaffold", "charts/workflows-scaffold ", "charts/unknown",
            "chart-workflows-scaffold", "workflows-scaffold", "packages", "extension.yaml",
        )
        for value in cases:
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "exact|path|component"):
                    validate_component_path(self.root, value)

    def test_normalized_or_duplicate_package_keys_are_ambiguous(self) -> None:
        path = self.root / "release-please-config.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        config["packages"]["charts/./workflows-scaffold"] = config["packages"]["charts/workflows-scaffold"]
        path.write_text(json.dumps(config), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "exact|ambiguous"):
            validate_component_path(self.root, "charts/workflows-scaffold")

        original = path.read_text(encoding="utf-8")
        duplicate = original.replace(
            '"charts/workflows-scaffold": {',
            '"charts/workflows-scaffold": {"release-type": "simple"},\n    "charts/workflows-scaffold": {',
            1,
        )
        path.write_text(duplicate, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate|ambiguous"):
            validate_component_path(self.root, "charts/workflows-scaffold")


if __name__ == "__main__":
    unittest.main()
