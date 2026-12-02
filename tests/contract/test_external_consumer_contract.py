from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from lib.external_consumer_contract import (  # noqa: E402
    ContractBinding,
    conditional_lanes,
    render_consumer_workflow,
    render_contract,
    validate_external_references,
)

C = "5402252160db6fa514fb3e49f99ac26ea87d9ce9"
OTHER = "a" * 40
SOURCE = "b" * 40
ALL = ("chart", "package", "template", "extension", "ui", "observability", "smoke", "stack")


def binding() -> ContractBinding:
    return ContractBinding(candidate_sha=C, consumer_source_sha=SOURCE, run_id="47123456789", run_attempt="1")


class ExternalConsumerContractTests(unittest.TestCase):
    def test_one_external_contract_has_exact_candidate_calls_and_isolation(self) -> None:
        contract = render_contract(binding(), capabilities=ALL)
        self.assertEqual(contract["schema"], "inari.external-consumer-contract.v1")
        self.assertEqual(contract["run"]["registryPrefix"], "ghcr.io/7k-hiroba/workflows/ci/contract/47123456789/1")
        self.assertEqual(contract["run"]["channel"], "ci-47123456789-1")
        self.assertEqual([call["id"] for call in contract["calls"]], ["select", "release"])
        for call, workflow in zip(contract["calls"], ("release-please.yml", "release.yml")):
            self.assertEqual(call["uses"], f"7K-Hiroba/workflows/.github/workflows/{workflow}@{C}")
        release = contract["calls"][1]["with"]
        self.assertIs(release["rehearsal"], True)
        self.assertEqual(release["environment"], "ci-publish")
        self.assertEqual(release["registry-prefix"], contract["run"]["registryPrefix"])
        self.assertNotIn("latest", json.dumps(contract["run"]))
        self.assertNotIn("stable", json.dumps(contract["run"]))
        self.assertEqual(contract["lifecycle"]["stack"], {
            "required": True, "freshCluster": True, "orderedOperations": ["install", "upgrade"], "sameCluster": True,
        })
        self.assertIn("signed-test-predicates", contract["evidenceLedger"])
        self.assertIn("slsa-v1-provenance", contract["evidenceLedger"])
        self.assertIn("canonical-noop", contract["evidenceLedger"])
        self.assertIn("budget-terminal", contract["evidenceLedger"])

    def test_rendered_workflow_uses_literal_external_sha_not_dollar_or_mutable_refs(self) -> None:
        workflow = render_consumer_workflow(binding())
        parsed = yaml.safe_load(workflow)
        self.assertIn("preflight", parsed["jobs"])
        self.assertIn("watchdog", parsed["jobs"])
        self.assertIn("canonical-noop-artifact", workflow)
        self.assertIn("observationsComplete", workflow)
        self.assertIn(f"uses: 7K-Hiroba/workflows/.github/workflows/release-please.yml@{C}", workflow)
        self.assertIn(f"uses: 7K-Hiroba/workflows/.github/workflows/release.yml@{C}", workflow)
        self.assertNotIn("uses: $/", workflow)
        self.assertNotIn("secrets: inherit", workflow)
        self.assertNotIn("pull_request_target", workflow)
        self.assertNotIn("actions: write", workflow)
        self.assertEqual(validate_external_references(workflow, candidate_sha=C), [C, C])
        for invalid in (
            workflow.replace(f"release.yml@{C}", "release.yml@main"),
            workflow.replace(f"release.yml@{C}", f"release.yml@{OTHER}"),
            workflow.replace(f"release.yml@{C}", "$/.github/workflows/release.yml"),
            workflow.replace(C, C[:12]),
        ):
            with self.subTest(invalid=invalid[-100:]):
                with self.assertRaises(ValueError):
                    validate_external_references(invalid, candidate_sha=C)

    def test_preflight_shell_syntax_and_execution_gate_reusable_calls(self) -> None:
        rendered = render_consumer_workflow(binding())
        workflow = yaml.safe_load(rendered)
        script = next(
            step["run"] for step in workflow["jobs"]["preflight"]["steps"]
            if "check-caller" in step.get("run", "")
        )
        syntax = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True, check=False)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        self.assertEqual(workflow["jobs"]["select"]["needs"], ["preflight"])
        self.assertEqual(workflow["jobs"]["release"]["needs"], ["preflight", "select"])
        for name, attempt, observed_source in (("valid", "1", SOURCE), ("wrong-attempt", "2", SOURCE), ("wrong-source", "1", OTHER)):
            with self.subTest(name=name):
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    caller = root / ".github/workflows/contract.yml"
                    caller.parent.mkdir(parents=True)
                    caller.write_text(rendered)
                    (root / "producer").symlink_to(ROOT, target_is_directory=True)
                    replacements = {
                        "${{ github.run_attempt }}": attempt,
                        "${{ github.sha }}": observed_source,
                        "${{ inputs.consumer-source-sha }}": SOURCE,
                        "${{ github.run_id }}": "123",
                        "${{ steps.budget.outputs.started-at }}": str(int(time.time())),
                    }
                    executable = script
                    for expression, value in replacements.items():
                        executable = executable.replace(expression, value)
                    result = subprocess.run(
                        ["bash", "-eo", "pipefail", "-c", executable], cwd=root,
                        text=True, capture_output=True, check=False,
                    )
                    if name == "valid":
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertTrue((root / "budget.json").is_file())
                        self.assertIn('"status": "passed"', result.stdout)
                    else:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertFalse((root / "budget.json").exists(), "no budget/caller work may follow a rejected guard")

    def test_external_caller_has_minimal_explicit_permissions(self) -> None:
        workflow = yaml.safe_load(render_consumer_workflow(binding()))
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(
            workflow["jobs"]["select"]["permissions"],
            {"contents": "write", "pull-requests": "write", "actions": "read"},
        )
        self.assertEqual(workflow["jobs"]["watchdog"]["permissions"], {"contents": "read", "actions": "read"})
        self.assertNotIn("packages", workflow["jobs"]["select"]["permissions"])
        self.assertNotIn("id-token", workflow["jobs"]["select"]["permissions"])
        self.assertNotIn("attestations", workflow["jobs"]["select"]["permissions"])

    def test_conditional_lanes_are_parallel_isolated_and_not_duplicate(self) -> None:
        changed = (
            ".github/workflows/release-chart.yml",
            "scripts/test-packages.sh",
            "scripts/run-runtime-smoke.sh",
        )
        lanes = conditional_lanes(binding(), changed_paths=changed, base_capabilities=("chart", "smoke"))
        names = [lane["name"] for lane in lanes]
        self.assertEqual(names, ["chart-lifecycle", "manifests-package", "manifests-smoke", "standalone-chart-repair"])
        self.assertEqual(len({lane["evidenceName"] for lane in lanes}), 4)
        self.assertEqual(len({lane["registryPrefix"] for lane in lanes}), 4)
        self.assertEqual(len({lane["clusterName"] for lane in lanes}), 4)
        for lane in lanes:
            self.assertIn("/47123456789/1/", lane["registryPrefix"])
            self.assertIn("47123456789-1", lane["evidenceName"])
            self.assertIn("47123456789-1", lane["clusterName"])
            self.assertTrue(lane["parallel"])
        unchanged = conditional_lanes(binding(), changed_paths=("docs/generalized-30-minute-release.md",), base_capabilities=ALL)
        self.assertEqual(unchanged, [])

    def test_cli_renders_and_checks_the_literal_caller(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workflow = root / "contract.yml"
            script = ROOT / "scripts/render-external-consumer-contract.py"
            rendered = subprocess.run([
                sys.executable, str(script), "render-caller", "--candidate-sha", C, "--workflow-output", str(workflow),
            ], text=True, capture_output=True, check=False)
            self.assertEqual(rendered.returncode, 0, rendered.stdout + rendered.stderr)
            checked = subprocess.run([
                sys.executable, str(script), "check-caller", "--candidate-sha", C, "--caller", str(workflow),
            ], text=True, capture_output=True, check=False)
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
            contract_path = root / "contract.json"
            result = subprocess.run([
                sys.executable, str(script), "render", "--candidate-sha", C, "--consumer-source-sha", SOURCE,
                "--run-id", "123", "--changed-file", "scripts/test-packages.sh",
                "--contract-output", str(contract_path), "--workflow-output", str(workflow),
            ], text=True, capture_output=True, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            contract = json.loads(contract_path.read_text())
            self.assertEqual(contract["run"]["channel"], "ci-123-1")
            self.assertIn("manifests-package", [lane["name"] for lane in contract["conditionalLanes"]])

    def test_invalid_binding_product_scope_and_capability_duplicates_fail(self) -> None:
        for kwargs in (
            {"candidate_sha": "main"},
            {"run_attempt": "2"},
            {"run_id": "latest"},
            {"consumer_source_sha": "b" * 12},
        ):
            with self.subTest(kwargs=kwargs):
                values = {"candidate_sha": C, "consumer_source_sha": SOURCE, "run_id": "123", "run_attempt": "1"}
                values.update(kwargs)
                with self.assertRaises(ValueError):
                    ContractBinding(**values)
        with self.assertRaises(ValueError):
            render_contract(binding(), capabilities=("chart", "chart"))
        rendered = json.dumps(render_contract(binding(), capabilities=ALL)).lower()
        for product in ("mimir", "grafana", "keycloak", "monitoring"):
            self.assertNotIn(product, rendered)


if __name__ == "__main__":
    unittest.main()
