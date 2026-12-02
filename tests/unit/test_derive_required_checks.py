from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import jsonschema
import yaml

from tests.unit.test_validate_repository import make_valid_repo

ROOT = Path(__file__).resolve().parents[2]
PYTHON = ROOT / ".venv" / "bin" / "python"
if not PYTHON.exists():
    PYTHON = Path("python3")
SCRIPT = ROOT / "scripts" / "derive-required-checks.py"
RECONCILE = ROOT / "scripts" / "reconcile-release-pr.py"
SCHEMA = ROOT / "schemas" / "required-checks-v1.schema.json"
TEMPLATES = ROOT / "scaffold" / ".github" / "workflows"
SHA = "2" * 40
OTHER_SHA = "3" * 40

ARGOCD = {
    "validate / result",
    "go / result",
    "ui / result",
    "chart / result",
    "compat / result",
    "smoke / result",
    "test / plan",
    "test / result",
    "test / test",
}
MONITORING = {
    "validate / result",
    "chart / result",
    "smoke / result",
    "test / plan",
    "test / result",
    "test / test",
    "integration / result",
    "components",
}


def write(root: Path, relative: str, content: str, executable: bool = False) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if executable:
        path.chmod(0o755)


def add_caller(
    root: Path, template: str, *, output: str | None = None, job: str | None = None, workflow_sha: str = SHA,
) -> Path:
    text = (TEMPLATES / template).read_text(encoding="utf-8").replace("__WORKFLOWS_V1_SHA__", workflow_sha)
    if job is not None:
        text = text.replace("  stack:\n", f"  {job}:\n")
    name = output or template.removesuffix(".template")
    path = root / ".github" / "workflows" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def add_full_callers(root: Path) -> None:
    for template in (
        "validate.yml.template",
        "test-packages.yml.template",
        "observability.yml.template",
        "extension-ci.yml.template",
        "chart-ci.yml.template",
        "compat-pr.yml.template",
        "runtime-smoke.yml.template",
    ):
        add_caller(root, template)


def add_stack_suite(root: Path) -> None:
    suite = {
        "schema": "inari.stack-test.v1",
        "setupProfiles": ["kro"],
        "covers": ["charts/workflows-scaffold", "packages/observability-pack"],
        "install": {"script": "install.sh", "timeout": "5m"},
        "upgrade": {"script": "upgrade.sh", "timeout": "5m"},
        "diagnostics": "diagnostics.sh",
    }
    write(root, "tests/stack/suite.yaml", yaml.safe_dump(suite, sort_keys=False))
    for script in ("install.sh", "upgrade.sh", "diagnostics.sh"):
        write(root, "tests/stack/" + script, "#!/usr/bin/env bash\nexit 0\n", executable=True)


def make_full(root: Path, *, stack: bool = False) -> None:
    make_valid_repo(root)
    add_full_callers(root)
    if stack:
        config_path = root / ".hiroba.yaml"
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        config["archetype"] = "stack"
        config["stackTest"] = {"path": "tests/stack"}
        config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
        add_stack_suite(root)
        add_caller(root, "stack-test.yml.template")


def add_contract_app_callers(root: Path, workflow_sha: str = SHA) -> None:
    for template in (
        "validate.yml.template",
        "test-packages.yml.template",
        "observability.yml.template",
        "chart-ci.yml.template",
        "runtime-smoke.yml.template",
    ):
        add_caller(root, template, workflow_sha=workflow_sha)
    stack = (TEMPLATES / "stack-test.yml.template").read_text(encoding="utf-8")
    reusable = stack.split("  stack:\n", 1)[1].replace("__WORKFLOWS_V1_SHA__", workflow_sha)
    write(
        root,
        ".github/workflows/integration.yml",
        """name: full-stack integration
on:
  pull_request: {branches: [main]}
  push: {branches: [main]}
permissions: {contents: read}
jobs:
  components:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7
      - run: python -m unittest discover -s tests/unit -p 'test_*.py'
  integration:
""" + reusable,
    )


def make_contract_app(root: Path) -> None:
    make_valid_repo(root)
    config_path = root / ".hiroba.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["components"].pop("extension")
    config["components"].pop("ui")
    config.pop("compatibility")
    config["archetype"] = "stack"
    config["stackTest"] = {"path": "tests/stack"}
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    add_stack_suite(root)
    add_contract_app_callers(root)


def make_package_only(root: Path) -> None:
    write(
        root,
        ".hiroba.yaml",
        """schema: inari.hiroba.app.v2
app: package-only
archetype: non-stack
trustTier: experimental
components: {chartsRoot: charts, packagesRoot: packages, templatesRoot: templates}
""",
    )
    write(root, "packages/example/package.yaml", "version: 0.1.0\nchannel: incubating\ntype: kro-rgd\n")
    add_caller(root, "validate.yml.template")
    add_caller(root, "test-packages.yml.template")


def make_fixture(root: Path, fixture: str) -> None:
    shutil.copytree(ROOT / "tests" / "fixtures" / fixture, root, dirs_exist_ok=True)
    add_caller(root, "validate.yml.template")
    if fixture in {"chartless-observability", "non-plugin-runtime", "artifact-bound-runtime"}:
        add_caller(root, "test-packages.yml.template")
    if fixture == "chartless-observability":
        add_caller(root, "observability.yml.template")
    if fixture == "non-plugin-runtime":
        add_caller(root, "chart-ci.yml.template")
    if fixture in {"chartless-runtime", "non-plugin-runtime", "artifact-bound-runtime"}:
        add_caller(root, "runtime-smoke.yml.template")


def load_reconcile():
    spec = importlib.util.spec_from_file_location("required_check_derivation_reconcile", RECONCILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def ruleset(contexts, *, strict=True, enforcement="active", include=None, identifier=28104680):
    return {
        "id": identifier,
        "name": f"main-{identifier}",
        "enforcement": enforcement,
        "conditions": {"ref_name": {"include": include or ["refs/heads/main"], "exclude": []}},
        "rules": [{
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": strict,
                "required_status_checks": [{"context": context} for context in contexts],
            },
        }],
    }


class DeriveRequiredChecksTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.root = self.base / "consumer"
        self.output = self.base / "required-checks.json"

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def derive(self, *, producer_root: Path = ROOT, extra: list[str] | None = None) -> subprocess.CompletedProcess[str]:
        command = [
            str(PYTHON), str(SCRIPT), "--root", str(self.root),
            "--producer-root", str(producer_root), "--expected-workflow-sha", SHA,
            "--output", str(self.output), *(extra or []),
        ]
        return subprocess.run(command, text=True, capture_output=True, check=False)

    def assert_derived(self, expected: set[str]) -> dict:
        result = self.derive()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        receipt = json.loads(self.output.read_text(encoding="utf-8"))
        schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        jsonschema.validate(receipt, schema)
        self.assertEqual(receipt["schema"], "inari.required-checks.v1")
        self.assertEqual(receipt["producerWorkflowSha"], SHA)
        self.assertEqual(receipt["requiredContexts"], sorted(expected))
        self.assertEqual(len(receipt["requiredContexts"]), len(set(receipt["requiredContexts"])))
        self.assertEqual(stdout_receipt(result.stdout), receipt)
        return receipt

    def assert_rejected(self, pattern: str, *, producer_root: Path = ROOT) -> None:
        result = self.derive(producer_root=producer_root)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(result.stdout + result.stderr, pattern)

    def test_consumer_matrix_uses_canonical_discovery_and_actual_jobs(self) -> None:
        cases = (
            ("package-only", make_package_only, {"validate / result", "test / plan", "test / result"}),
            ("argocd-full-nine", make_full, ARGOCD),
            ("full-stack", lambda root: make_full(root, stack=True), ARGOCD | {"stack / result"}),
            (
                "chartless-observability",
                lambda root: make_fixture(root, "chartless-observability"),
                {"validate / result", "test / plan", "test / result", "test / test"},
            ),
            (
                "non-plugin-helm",
                lambda root: make_fixture(root, "non-plugin-runtime"),
                {"validate / result", "chart / result", "smoke / result", "test / plan", "test / result"},
            ),
            (
                "chartless-manifests",
                lambda root: make_fixture(root, "chartless-runtime"),
                {"validate / result", "smoke / result"},
            ),
            (
                "artifact-manifests",
                lambda root: make_fixture(root, "artifact-bound-runtime"),
                {"validate / result", "smoke / result", "test / plan", "test / result"},
            ),
        )
        for label, factory, expected in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as temporary:
                self.temporary.cleanup()
                self.base = Path(temporary)
                self.root = self.base / "consumer"
                self.output = self.base / "required-checks.json"
                factory(self.root)
                self.assert_derived(expected)

    def test_contract_app_reconciles_real_aggregates_plan_observability_and_components(self) -> None:
        make_contract_app(self.root)
        receipt = self.assert_derived(MONITORING)
        self.assertNotIn("go / result", receipt["requiredContexts"])
        self.assertNotIn("ui / result", receipt["requiredContexts"])
        self.assertNotIn("compat / result", receipt["requiredContexts"])
        self.assertNotIn("validate / validate", receipt["requiredContexts"])
        self.assertNotIn("smoke / smoke", receipt["requiredContexts"])
        direct = [item for item in receipt["directJobs"] if item["context"] == "components"]
        self.assertEqual(len(direct), 1)
        sources = {
            (item["reusableWorkflow"], item["callerJob"])
            for item in receipt["callers"]
        }
        self.assertIn(("test-packages.yml", "test"), sources)
        self.assertIn(("test-observability.yml", "test"), sources)
        self.assertIn(("test-stack.yml", "integration"), sources)

    def test_contract_app_missing_ruleset_and_provisional_lane_mismatches_fail(self) -> None:
        make_contract_app(self.root)
        receipt = self.assert_derived(MONITORING)
        required = set(receipt["requiredContexts"])
        module = load_reconcile()
        with self.assertRaisesRegex(ValueError, "no active strict main ruleset"):
            module.require_strict_rulesets([], required)
        legacy_nine = {
            "validate / result", "go / result", "ui / result", "chart / result",
            "compat / result", "smoke / result", "test / result", "test / plan", "test / test",
        }
        with self.assertRaisesRegex(ValueError, "extra=.*compat / result.*go / result.*ui / result"):
            module.require_strict_rulesets([ruleset(sorted(legacy_nine))], required)
        with self.assertRaisesRegex(ValueError, "missing=.*components.*integration / result"):
            module.require_strict_rulesets([ruleset(sorted(legacy_nine))], required)
        classic_g1 = {
            "chart / result", "components", "integration / result", "smoke / result",
            "test / result", "validate / result",
        }
        with self.assertRaisesRegex(ValueError, "missing=.*test / plan.*test / test"):
            module.require_strict_rulesets([ruleset(sorted(classic_g1))], required)

    def test_missing_capability_callers_fail_instead_of_reducing_protection(self) -> None:
        cases = (
            (make_full, ".github/workflows/validate.yml", "validate"),
            (make_full, ".github/workflows/test-packages.yml", "test-packages|package"),
            (make_full, ".github/workflows/chart-ci.yml", "chart"),
            (make_full, ".github/workflows/runtime-smoke.yml", "smoke"),
            (make_full, ".github/workflows/observability.yml", "observability"),
            (make_full, ".github/workflows/extension-ci.yml", "go|ui|extension"),
        )
        for factory, relative, pattern in cases:
            with self.subTest(path=relative):
                self.temporary.cleanup()
                self.setUp()
                factory(self.root)
                (self.root / relative).unlink()
                self.assert_rejected(pattern)

    def test_extension_or_ui_requires_compatibility_declaration_and_caller(self) -> None:
        make_full(self.root)
        (self.root / ".github/workflows/compat-pr.yml").unlink()
        self.assert_rejected("compat")
        self.temporary.cleanup()
        self.setUp()
        make_full(self.root)
        config_path = self.root / ".hiroba.yaml"
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        config.pop("compatibility")
        config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
        self.assert_rejected("compat")

    def test_mutable_mixed_sha_and_unknown_callers_fail(self) -> None:
        mutations = (
            ("mutable", SHA, "main", "immutable|40-character"),
            ("mixed-sha", SHA, OTHER_SHA, "expected|SHA"),
            ("unknown", "ci-chart.yml", "caller-authored.yml", "unknown|recognized"),
        )
        for label, old, new, pattern in mutations:
            with self.subTest(case=label):
                self.temporary.cleanup()
                self.setUp()
                make_full(self.root)
                path = self.root / ".github/workflows/chart-ci.yml"
                path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
                self.assert_rejected(pattern)

    def test_removed_reusable_result_or_work_job_fails(self) -> None:
        for removed in ("result", "test"):
            with self.subTest(removed=removed):
                self.temporary.cleanup()
                self.setUp()
                make_full(self.root)
                producer = self.base / "producer"
                shutil.copytree(ROOT / ".github/workflows", producer / ".github/workflows")
                path = producer / ".github/workflows/ci-chart.yml"
                document = yaml.safe_load(path.read_text(encoding="utf-8"))
                document["jobs"].pop(removed)
                path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
                self.assert_rejected("job|result|test", producer_root=producer)

    def test_undeclared_or_noop_callers_and_direct_jobs_fail(self) -> None:
        make_full(self.root)
        add_caller(self.root, "stack-test.yml.template")
        self.assert_rejected("undeclared|non-stack|stack")
        self.temporary.cleanup()
        self.setUp()
        make_fixture(self.root, "chartless-runtime")
        add_caller(self.root, "chart-ci.yml.template")
        self.assert_rejected("undeclared|chart")
        self.temporary.cleanup()
        self.setUp()
        make_contract_app(self.root)
        path = self.root / ".github/workflows/integration.yml"
        text = path.read_text(encoding="utf-8").replace(
            "python -m unittest discover -s tests/unit -p 'test_*.py'", "echo no-op",
        )
        path.write_text(text, encoding="utf-8")
        self.assert_rejected("no-op|substantive|components")

    def test_duplicate_contexts_other_than_package_observability_result_fail(self) -> None:
        make_full(self.root)
        add_caller(self.root, "validate.yml.template", output="validate-copy.yml")
        self.assert_rejected("duplicate|ambiguous|exactly one")
        self.temporary.cleanup()
        self.setUp()
        make_contract_app(self.root)
        original = (self.root / ".github/workflows/integration.yml").read_text(encoding="utf-8")
        direct = original.split("  integration:\n", 1)[0].split("jobs:\n", 1)[1]
        write(
            self.root,
            ".github/workflows/duplicate.yml",
            "name: duplicate\non: {pull_request: {branches: [main]}}\npermissions: {contents: read}\njobs:\n" + direct,
        )
        self.assert_rejected("duplicate|ambiguous")

    def test_cli_has_no_required_check_or_ruleset_override(self) -> None:
        make_package_only(self.root)
        for option in ("--required-check", "--required-context", "--ruleset-id"):
            with self.subTest(option=option):
                result = self.derive(extra=[option, "go / result"])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("unrecognized arguments", result.stdout + result.stderr)
                self.assertFalse(self.output.exists())


class StrictRulesetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = load_reconcile()
        self.required = {"validate / result", "test / result"}

    def test_exact_active_strict_main_ruleset_passes_and_returns_identity(self) -> None:
        matched = self.module.require_strict_rulesets([ruleset(sorted(self.required))], self.required)
        self.assertEqual(matched["id"], 28104680)

    def test_missing_extra_and_duplicate_contexts_fail(self) -> None:
        cases = (
            ["validate / result"],
            sorted(self.required | {"go / result"}),
            ["validate / result", "validate / result", "test / result"],
        )
        for contexts in cases:
            with self.subTest(contexts=contexts):
                with self.assertRaisesRegex(ValueError, "missing|extra|duplicate|exact"):
                    self.module.require_strict_rulesets([ruleset(contexts)], self.required)

    def test_inactive_nonstrict_wrong_ref_and_empty_contract_fail(self) -> None:
        cases = (
            [ruleset(sorted(self.required), enforcement="evaluate")],
            [ruleset(sorted(self.required), enforcement="disabled")],
            [ruleset(sorted(self.required), strict=False)],
            [ruleset(sorted(self.required), include=["refs/heads/release"])],
            [],
        )
        for rulesets in cases:
            with self.subTest(rulesets=rulesets):
                with self.assertRaisesRegex(ValueError, "active|strict|main|relevant|required"):
                    self.module.require_strict_rulesets(rulesets, self.required)
        with self.assertRaisesRegex(ValueError, "declared|derived|required"):
            self.module.require_strict_rulesets([ruleset([])], set())

    def test_multiple_or_conflicting_applicable_policies_are_ambiguous(self) -> None:
        cases = (
            [ruleset(sorted(self.required)), ruleset(sorted(self.required), identifier=2)],
            [ruleset(sorted(self.required)), ruleset(sorted(self.required), strict=False, identifier=2)],
            [ruleset(sorted(self.required)), ruleset(["validate / result"], identifier=2)],
        )
        for rulesets in cases:
            with self.subTest(rulesets=rulesets):
                with self.assertRaisesRegex(ValueError, "ambiguous|multiple|conflicting|strict|exact"):
                    self.module.require_strict_rulesets(rulesets, self.required)


def stdout_receipt(stdout: str) -> dict:
    lines = [line for line in stdout.splitlines() if line.strip()]
    return json.loads(lines[-1])


if __name__ == "__main__":
    unittest.main()
