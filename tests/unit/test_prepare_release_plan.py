from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from tests.unit.test_validate_repository import make_valid_repo

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/prepare-release-plan.py"
SOURCE = "a" * 40


class PrepareReleasePlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "consumer"
        make_valid_repo(self.root)
        synchronized = subprocess.run(
            [sys.executable, str(ROOT / "scripts/sync-release-please-config.py"), "--root", str(self.root)],
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(synchronized.returncode, 0, synchronized.stdout + synchronized.stderr)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.name", "CI"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.email", "ci@example.invalid"], check=True)
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(self.root), "commit", "-m", "fixture"], check=True, capture_output=True)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def run_plan(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(self.root), "--source-sha", SOURCE, *args],
            text=True, capture_output=True, check=False,
        )

    def test_native_aggregate_selects_all_untagged_components(self) -> None:
        result = self.run_plan()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        plan = json.loads(result.stdout)
        config = json.loads((self.root / "release-please-config.json").read_text())
        self.assertEqual(plan["count"], len(config["packages"]))
        self.assertGreater(plan["count"], 1)
        self.assertEqual({item["path"] for item in plan["components"]}, set(config["packages"]))
        self.assertNotIn("tests/smoke", {item["path"] for item in plan["components"]})
        chart = next(item for item in plan["components"] if item["kind"] == "chart")
        self.assertEqual(chart["repository"], "ghcr.io/7k-hiroba/workflows-scaffold/charts/workflows-scaffold")
        self.assertEqual(chart["releaseTag"], "workflows-scaffold-v0.1.0")
        self.assertTrue(plan["shouldPublish"])

    def test_existing_tags_filter_only_their_own_components(self) -> None:
        subprocess.run(["git", "-C", str(self.root), "tag", "workflows-scaffold-v0.1.0"], check=True)
        result = self.run_plan()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        plan = json.loads(result.stdout)
        paths = {item["path"] for item in plan["components"]}
        self.assertNotIn("charts/workflows-scaffold", paths)
        self.assertIn("packages/app", paths)
        self.assertEqual(plan["count"], 6)

    def test_all_components_already_tagged_is_a_native_noop(self) -> None:
        first = json.loads(self.run_plan().stdout)
        for component in first["components"]:
            subprocess.run(["git", "-C", str(self.root), "tag", component["releaseTag"]], check=True)
        result = self.run_plan()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        plan = json.loads(result.stdout)
        self.assertEqual(plan["components"], [])
        self.assertFalse(plan["shouldPublish"])

    def test_duplicate_release_identity_fails_closed(self) -> None:
        path = self.root / ".hiroba.yaml"
        config = yaml.safe_load(path.read_text())
        config["releaseComponents"] = {
            "charts/workflows-scaffold": "shared",
            "packages/app": "shared",
        }
        path.write_text(yaml.safe_dump(config, sort_keys=False))
        result = self.run_plan()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("duplicate", result.stdout + result.stderr)

    def test_source_sha_must_be_immutable(self) -> None:
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(self.root), "--source-sha", "main"],
            text=True, capture_output=True, check=False,
        )
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
