from __future__ import annotations

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"


def workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


class ReleaseWorkflowGuardTests(unittest.TestCase):
    def test_release_is_one_small_parallel_graph_with_one_gate(self) -> None:
        data = workflow("release.yml")
        self.assertEqual(set(data["jobs"]), {"plan", "publish", "finalize"})
        self.assertEqual(data["jobs"]["publish"]["needs"], ["plan"])
        self.assertEqual(data["jobs"]["finalize"]["needs"], ["plan", "publish"])
        self.assertEqual(data["jobs"]["publish"]["environment"], "${{ inputs.environment }}")
        self.assertFalse(data["jobs"]["publish"]["strategy"]["fail-fast"])
        self.assertIn("fromJSON(needs.plan.outputs.components)", data["jobs"]["publish"]["strategy"]["matrix"]["component"])
        gated = [name for name, job in data["jobs"].items() if "environment" in job]
        self.assertEqual(gated, ["publish"])

    def test_native_thirty_minute_timeouts_replace_budget_machinery(self) -> None:
        for name in ("release.yml", "release-please.yml", "library-release.yml"):
            data = workflow(name)
            text = (WORKFLOWS / name).read_text()
            with self.subTest(workflow=name):
                for job_name, job in data["jobs"].items():
                    if "uses" not in job:
                        self.assertEqual(job["timeout-minutes"], 30, job_name)
                for forbidden in ("release-budget", "watchdog", "ledger", "deadline", "retry-action"):
                    self.assertNotIn(forbidden, text)

    def test_basic_signing_follows_digest_and_precedes_native_slsa(self) -> None:
        publish = workflow("release.yml")["jobs"]["publish"]
        steps = publish["steps"]
        build = next(index for index, step in enumerate(steps) if step.get("id") == "publish")
        sign = next(index for index, step in enumerate(steps) if step.get("name") == "Sign the immutable digest")
        slsa = next(index for index, step in enumerate(steps) if step.get("name") == "Attach native SLSA provenance")
        upload = next(index for index, step in enumerate(steps) if str(step.get("uses", "")).startswith("actions/upload-artifact@"))
        self.assertLess(build, sign)
        self.assertLess(sign, slsa)
        self.assertLess(slsa, upload)
        self.assertIn('cosign sign --yes "$ARTIFACT_REF"', steps[sign]["run"])
        self.assertIn("steps.publish.outputs.ref", steps[sign]["env"]["ARTIFACT_REF"])
        self.assertIn("subject-digest", steps[slsa]["with"])
        self.assertEqual(publish["permissions"], {
            "contents": "read", "packages": "write", "id-token": "write",
            "attestations": "write", "artifact-metadata": "write",
        })

    def test_custom_release_policies_are_not_hidden_in_the_minimal_path(self) -> None:
        text = "\n".join((WORKFLOWS / name).read_text() for name in ("release.yml", "release-please.yml", "library-release.yml"))
        for forbidden in (
            "check-publisher-identity", "EXPECTED_PUBLISHER", "verify-release", "sign-and-attest",
            "required-checks", "ruleset", "reconcile-release", "component-path", "rehearsal",
            "move-release-channels", "prepare-oci-artifacts", "gitsign", "push -f", "tag -f",
        ):
            self.assertNotIn(forbidden, text)

    def test_library_release_has_one_gate_and_no_custom_check_derivation(self) -> None:
        data = workflow("library-release.yml")
        self.assertEqual(set(data["jobs"]), {"release"})
        self.assertEqual(data["jobs"]["release"]["environment"], "release")
        self.assertEqual(data["jobs"]["release"]["permissions"], {"contents": "write"})
        text = (WORKFLOWS / "library-release.yml").read_text()
        self.assertIn("gh release create", text)
        self.assertNotIn("check-runs", text)
        self.assertNotIn("create-github-app-token", text)

    def test_normal_ci_has_no_publication_permissions(self) -> None:
        for name in (
            "validate-packages.yml", "test-packages.yml", "test-stack.yml", "test-runtime-smoke.yml",
            "ci-go-extension.yml", "ci-ui-extension.yml", "ci-chart.yml", "test-observability.yml", "compat-check.yml",
        ):
            text = (WORKFLOWS / name).read_text()
            with self.subTest(workflow=name):
                for forbidden in (
                    "id-token: write", "packages: write", "attestations: write", "contents: write",
                    "pull_request_target", "secrets: inherit", "release-budget", "budget-deadline",
                ):
                    self.assertNotIn(forbidden, text)


if __name__ == "__main__":
    unittest.main()
