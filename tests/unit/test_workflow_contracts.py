from __future__ import annotations

import json
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
CI_PUBLIC = [
    "validate-packages.yml", "test-packages.yml", "test-stack.yml", "test-runtime-smoke.yml",
    "ci-go-extension.yml", "ci-ui-extension.yml", "ci-chart.yml", "test-observability.yml", "compat-check.yml",
]
INTERNAL = ["library-ci.yml", "scaffold-ci.yml", "nightly.yml"]


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


class WorkflowContractTests(unittest.TestCase):
    def test_all_workflows_exist_and_parse(self) -> None:
        for name in CI_PUBLIC + INTERNAL + ["release-please.yml", "release.yml", "library-release.yml", "library-release-please.yml"]:
            with self.subTest(name=name):
                data = load(WORKFLOWS / name)
                self.assertIsInstance(data.get("jobs"), dict)
                self.assertTrue(data["jobs"])

    def test_reusable_ci_lanes_expose_status_and_stable_result(self) -> None:
        for name in CI_PUBLIC:
            with self.subTest(name=name):
                data = load(WORKFLOWS / name)
                trigger = data.get("on", data.get(True, {}))
                self.assertIn("workflow_call", trigger)
                self.assertIn("status", trigger["workflow_call"]["outputs"])
                self.assertIn("result", data["jobs"])

    def test_reusable_ci_lanes_check_out_requested_exact_source(self) -> None:
        for name in CI_PUBLIC:
            data = load(WORKFLOWS / name)
            with self.subTest(name=name):
                inputs = data.get("on", data.get(True, {}))["workflow_call"]["inputs"]
                self.assertIn("source-sha", inputs)
                checkouts = [
                    step for job in data["jobs"].values() for step in job.get("steps", [])
                    if str(step.get("uses", "")).startswith("actions/checkout@") and step.get("with", {}).get("path") == "consumer"
                ]
                self.assertTrue(checkouts)
                for checkout in checkouts:
                    self.assertEqual(checkout["with"].get("ref"), "${{ inputs.source-sha }}")

    def test_library_scripts_use_resolved_same_commit_checkout(self) -> None:
        for path in WORKFLOWS.glob("*.yml"):
            text = path.read_text()
            if "scripts/" not in text:
                continue
            with self.subTest(name=path.name):
                self.assertIn("job.workflow_repository", text)
                self.assertIn("job.workflow_sha", text)
                self.assertIn("path: .hiroba/workflows", text)
                self.assertIn("path: consumer", text)

    def test_forbidden_dependencies_and_distribution_are_absent(self) -> None:
        for path in WORKFLOWS.glob("*.yml"):
            text = path.read_text()
            with self.subTest(name=path.name):
                for forbidden in ("inari-operator", "gh release upload", "releases/download", "helm repo add", "index.yaml"):
                    self.assertNotIn(forbidden, text)

    def test_browser_compat_uses_supported_runner_and_canonical_ui(self) -> None:
        data = load(WORKFLOWS / "compat-check.yml")
        self.assertEqual(data["jobs"]["test"]["runs-on"], "ubuntu-24.04")
        conditions = {
            "Run backend stable/previous or nightly matrix": "needs.plan.outputs.extension-path != ''",
            "Build canonical UI remote": "needs.plan.outputs.ui-path != ''",
            "Mount every declared slot in a real stable/edge UI host": "needs.plan.outputs.ui-path != ''",
            "Validate source-bound fresh compatibility evidence": "needs.plan.outputs.extension-path != ''",
        }
        for step in data["jobs"]["test"]["steps"]:
            if step.get("name") in conditions:
                self.assertEqual(step.get("if"), conditions[step["name"]])

    def test_non_default_component_paths_flow_through_ci(self) -> None:
        for name, output in (("ci-go-extension.yml", "extension-path"), ("ci-ui-extension.yml", "ui-path"), ("compat-check.yml", "extension-path")):
            data = load(WORKFLOWS / name)
            with self.subTest(workflow=name):
                self.assertIn(output, data["jobs"]["plan"]["outputs"])
                self.assertIn("plan", data["jobs"]["test"]["needs"])
        compat = load(WORKFLOWS / "compat-check.yml")
        self.assertIn("ui-path", compat["jobs"]["plan"]["outputs"])
        self.assertIn('"$ROOT/$EXTENSION_PATH"', (ROOT / "scripts/run-compat-backend.sh").read_text())
        self.assertIn('UI_DIR="$ROOT/$UI_PATH"', (ROOT / "scripts/run-compat-browser.sh").read_text())

    def test_chart_ci_uses_pinned_canonical_packaging(self) -> None:
        script = (ROOT / "scripts/release-chart.sh").read_text()
        self.assertIn("scripts/package-chart.py", script)
        self.assertNotIn("helm package ", script)
        chart_ci = (WORKFLOWS / "ci-chart.yml").read_text()
        self.assertIn("run-chart-tests.sh", chart_ci)
        self.assertIn("chart-lifecycle-evidence-${{ matrix.chart.name }}", chart_ci)
        self.assertNotIn("budget-deadline", chart_ci)
        self.assertNotIn("upload-lifecycle-evidence", chart_ci)

    def test_existing_kind_lanes_use_shared_pins(self) -> None:
        for name in ("test-packages.yml", "ci-chart.yml"):
            text = (WORKFLOWS / name).read_text()
            with self.subTest(workflow=name):
                self.assertIn("install-ci-tools.sh", text)
                self.assertIn("actions/cache@", text)
                self.assertNotIn("restore-keys", text)
                self.assertNotIn("helm/kind-action", text)
        packages = (WORKFLOWS / "test-packages.yml").read_text()
        self.assertIn("manifests", load(WORKFLOWS / "test-packages.yml")["jobs"])
        self.assertIn('select(.kind == "package" and .packageType == "manifests")', packages)

    def test_artifact_uploads_do_not_use_unnormalized_input_root(self) -> None:
        for path in WORKFLOWS.glob("*.yml"):
            data = load(path)
            for job in data.get("jobs", {}).values():
                for step in job.get("steps", []):
                    if str(step.get("uses", "")).startswith("actions/upload-artifact@"):
                        self.assertNotIn("inputs.root", str(step.get("with", {}).get("path", "")))

    def test_release_callers_are_thin_and_do_not_inherit_secrets(self) -> None:
        release = load(ROOT / "scaffold/.github/workflows/release.yml.template")
        caller = release["jobs"]["release"]
        self.assertEqual(caller["with"]["source-sha"], "${{ github.sha }}")
        self.assertNotIn("secrets", caller)
        self.assertNotIn("app-id", caller["with"])
        self.assertFalse((ROOT / "scaffold/.github/workflows/edge.yml.template").exists())
        self.assertFalse((ROOT / "scaffold/.github/workflows/chart-repair.yml.template").exists())
        propose = load(ROOT / "scaffold/.github/workflows/release-please.yml.template")["jobs"]["propose"]
        self.assertEqual(propose["permissions"], {"contents": "write", "pull-requests": "write"})
        self.assertNotIn("component-path", propose["with"])

    def test_release_please_contract_job_is_locked_and_non_publishing(self) -> None:
        data = load(WORKFLOWS / "library-ci.yml")
        job = data["jobs"]["release-please-contract"]
        self.assertNotIn("permissions", job)
        self.assertIn("release-please-contract", data["jobs"]["result"]["needs"])
        self.assertNotIn("secrets", job)
        text = yaml.safe_dump(job)
        for forbidden in ("pull_request_target", "create-github-app-token", "release-please-action", "packages: write", "id-token: write"):
            self.assertNotIn(forbidden, text)
        commands = [step.get("run", "") for step in job["steps"]]
        self.assertTrue(any("npm ci" in command and "--ignore-scripts" in command for command in commands))
        package = json.loads((ROOT / "tests/release-please-contract/package.json").read_text())
        self.assertEqual(package["dependencies"]["release-please"], "17.6.0")
        lock = json.loads((ROOT / "tests/release-please-contract/package-lock.json").read_text())
        locked = lock["packages"]["node_modules/release-please"]
        self.assertEqual(locked["version"], "17.6.0")
        for locked_package in lock["packages"].values():
            self.assertNotIn("git+", str(locked_package.get("resolved", "")))


if __name__ == "__main__":
    unittest.main()
