from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.unit.test_validate_repository import make_valid_repo

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tests/release-please-contract/contract.js"
NEWER = "1" * 40
BOUNDARY = "2" * 40
OLDER = "3" * 40
TAGS = {
    "extension-v0.1.0", "ui-v0.1.0", "workflows-scaffold-v0.1.0",
    "app-v0.1.0", "observability-pack-v0.1.0", "admission-example-v0.1.0", "service-v0.1.0",
}


class ReleasePleaseContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "consumer"
        make_valid_repo(self.root)
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/sync-release-please-config.py"), "--root", str(self.root)],
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.packages = set(json.loads((self.root / "release-please-config.json").read_text())["packages"])

    def tearDown(self) -> None:
        self.temp.cleanup()

    def commits(self) -> list[dict]:
        files = []
        for package in self.packages:
            if package == "extension":
                files.append("extension/internal/extplugin/version.go")
            elif package == "ui":
                files.append("ui/src/index.tsx")
            else:
                files.append(f"{package}/CHANGELOG.md")
        return [
            {"sha": NEWER, "message": "fix: aggregate-release-change", "files": files},
            {"sha": BOUNDARY, "message": "fix: previous-release", "files": files},
            {"sha": OLDER, "message": "fix: older-history", "files": files},
        ]

    def run_contract(self, *, tags: list[dict] | None = None) -> dict:
        scenario = self.root / "scenario.json"
        scenario.write_text(json.dumps({"root": str(self.root), "tags": tags or [], "commits": self.commits()}))
        result = subprocess.run(["node", str(SCRIPT), str(scenario)], text=True, capture_output=True, check=False, timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_native_manifest_builds_one_unfiltered_aggregate_pr(self) -> None:
        payload = self.run_contract()
        self.assertEqual(payload["version"], "17.6.0")
        self.assertEqual(set(payload["lookups"]), TAGS)
        self.assertEqual(set(payload["candidateCommits"]), self.packages)
        self.assertEqual(len(payload["pullRequests"]), 1)
        self.assertIn("aggregate-release-change", payload["pullRequests"][0]["body"])
        manifest = json.loads(payload["changes"][".release-please-manifest.json"]["content"])
        self.assertEqual(set(manifest), self.packages)
        self.assertTrue(all(version == "0.1.1" for version in manifest.values()))

    def test_native_selection_stops_at_existing_tag_boundary(self) -> None:
        payload = self.run_contract(tags=[{"name": tag, "sha": BOUNDARY} for tag in sorted(TAGS)])
        self.assertEqual(payload["history"], [NEWER, BOUNDARY])
        for commits in payload["candidateCommits"].values():
            self.assertEqual(commits, [NEWER])
        body = payload["pullRequests"][0]["body"]
        self.assertIn("aggregate-release-change", body)
        self.assertNotIn("previous-release", body)
        self.assertNotIn("older-history", body)

    def test_workflow_has_no_filtered_selector_or_reconciliation_path(self) -> None:
        workflow = (ROOT / ".github/workflows/release-please.yml").read_text()
        harness = SCRIPT.read_text()
        for forbidden in (
            "component-path", "reconcile-release", "actionPrNumber", "selectionProof",
            "derive-required-checks", "release-budget", "git push", "gh pr create",
        ):
            self.assertNotIn(forbidden, workflow)
        self.assertNotIn("scenario.path", harness)
        self.assertNotIn("scenario.component", harness)
        self.assertIn("googleapis/release-please-action@", workflow)


if __name__ == "__main__":
    unittest.main()
