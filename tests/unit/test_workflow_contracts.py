from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
PUBLIC = [
    "validate-packages.yml",
    "test-packages.yml",
    "test-stack.yml",
    "test-runtime-smoke.yml",
    "release-smoke-suite.yml",
    "ci-go-extension.yml",
    "ci-ui-extension.yml",
    "ci-chart.yml",
    "test-observability.yml",
    "compat-check.yml",
    "release-please.yml",
    "release.yml",
    "release-oci.yml",
    "release-chart.yml",
    "release-extension.yml",
    "edge.yml",
]
INTERNAL = ["library-ci.yml", "scaffold-ci.yml", "nightly.yml", "library-release.yml"]


class WorkflowContractTests(unittest.TestCase):
    def test_all_required_workflows_exist_and_parse(self) -> None:
        for name in PUBLIC + INTERNAL:
            with self.subTest(name=name):
                path = WORKFLOWS / name
                self.assertTrue(path.is_file(), path)
                data = yaml.safe_load(path.read_text())
                self.assertIsInstance(data.get("jobs"), dict)
                self.assertTrue(data["jobs"])

    def test_public_workflows_are_reusable_with_outputs_and_stable_result(self) -> None:
        for name in PUBLIC:
            with self.subTest(name=name):
                data = yaml.safe_load((WORKFLOWS / name).read_text())
                self.assertIn("workflow_call", data.get("on", data.get(True, {})))
                outputs = data.get("on", data.get(True, {}))["workflow_call"].get("outputs")
                self.assertIn("status", outputs)
                self.assertIn("result", data["jobs"])

    def test_reusable_test_lanes_check_out_the_requested_exact_source(self) -> None:
        names = ("validate-packages.yml", "test-packages.yml", "test-stack.yml", "ci-go-extension.yml", "ci-ui-extension.yml", "ci-chart.yml", "test-observability.yml", "compat-check.yml", "test-runtime-smoke.yml")
        for name in names:
            with self.subTest(name=name):
                data = yaml.safe_load((WORKFLOWS / name).read_text())
                inputs = data.get("on", data.get(True, {}))["workflow_call"]["inputs"]
                self.assertIn("source-sha", inputs)
                checkouts = []
                for job in data["jobs"].values():
                    for step in job.get("steps", []):
                        if str(step.get("uses", "")).startswith("actions/checkout@") and step.get("with", {}).get("path") == "consumer":
                            checkouts.append(step)
                self.assertTrue(checkouts)
                for checkout in checkouts:
                    self.assertEqual(checkout["with"].get("ref"), "${{ inputs.source-sha }}")
        release = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
        for name in ("validate", "packages", "go", "ui", "chart", "observability", "compat", "runtime", "stack"):
            self.assertEqual(release["jobs"][name]["with"]["source-sha"], "${{ needs.plan.outputs.source-sha }}")
        data = yaml.safe_load((WORKFLOWS / "release-chart.yml").read_text())
        self.assertEqual(data["jobs"]["test"]["with"]["source-sha"], "${{ inputs.source-sha }}")
        self.assertEqual(data["jobs"]["test"]["if"], "inputs.standalone")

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

    def test_ci_lanes_have_no_publish_permissions(self) -> None:
        for name in ("validate-packages.yml", "test-packages.yml", "test-stack.yml", "test-runtime-smoke.yml", "ci-go-extension.yml", "ci-ui-extension.yml", "ci-chart.yml", "test-observability.yml", "compat-check.yml"):
            with self.subTest(name=name):
                text = (WORKFLOWS / name).read_text()
                self.assertNotIn("id-token: write", text)
                self.assertNotIn("packages: write", text)
                self.assertNotIn("attestations: write", text)
                self.assertNotIn("pull_request_target:", text)
                self.assertNotIn("secrets: inherit", text)

    def test_publisher_verification_uses_exact_workflow_ref_san(self) -> None:
        expected_jobs = {
            "release-oci.yml": ("publish",),
            "release-extension.yml": ("backend", "ui"),
            "release-chart.yml": ("publish",),
            "release-smoke-suite.yml": ("publish",),
        }
        for workflow_name, job_names in expected_jobs.items():
            workflow = yaml.safe_load((WORKFLOWS / workflow_name).read_text())
            for job_name in job_names:
                with self.subTest(workflow=workflow_name, job=job_name):
                    steps = [step for step in workflow["jobs"][job_name]["steps"] if "EXPECTED_PUBLISHER" in step.get("env", {}) and ".hiroba/workflows/scripts/verify-release.sh" in step.get("run", "")]
                    self.assertEqual(len(steps), 1)
                    env = steps[0]["env"]
                    escaped_name = workflow_name.replace(".", "\\.")
                    expected = f"^https://github\\.com/7K-Hiroba/workflows/\\.github/workflows/{escaped_name}@${{{{ job.workflow_sha }}}}$"
                    self.assertEqual(env["EXPECTED_PUBLISHER"], expected)
                    self.assertEqual(env["WORKFLOW_SHA"], "${{ job.workflow_sha }}")
                    self.assertTrue(env["SOURCE_SHA"])
                    sha = "5402252160db6fa514fb3e49f99ac26ea87d9ce9"
                    pattern = env["EXPECTED_PUBLISHER"].replace("${{ job.workflow_sha }}", sha)
                    identity = f"https://github.com/7K-Hiroba/workflows/.github/workflows/{workflow_name}@{sha}"
                    self.assertIsNotNone(re.fullmatch(pattern, identity))
                    self.assertNotIn(".*", pattern)
                    for different_ref in ("refs/heads/main", "main", sha[:12], "a" * 40):
                        self.assertIsNone(re.fullmatch(pattern, identity.replace(sha, different_ref)))

    def test_publisher_oidc_preflight_precedes_every_registry_mutation_and_signing(self) -> None:
        expected_jobs = {
            "release-oci.yml": ("publish",),
            "release-extension.yml": ("backend", "ui"),
            "release-chart.yml": ("publish",),
            "release-smoke-suite.yml": ("publish",),
        }
        for workflow_name, job_names in expected_jobs.items():
            workflow = yaml.safe_load((WORKFLOWS / workflow_name).read_text())
            for job_name in job_names:
                with self.subTest(workflow=workflow_name, job=job_name):
                    steps = workflow["jobs"][job_name]["steps"]
                    guards = [index for index, step in enumerate(steps) if "check-publisher-identity.py" in step.get("run", "")]
                    self.assertEqual(len(guards), 1)
                    guard = steps[guards[0]]
                    self.assertEqual(guard["env"]["WORKFLOW_SHA"], "${{ job.workflow_sha }}")
                    self.assertEqual(guard["env"]["WORKFLOW_PATH"], "${{ job.workflow_file_path }}")
                    self.assertEqual(guard["env"]["SOURCE_REPOSITORY"], "${{ github.repository }}")
                    self.assertIn("${{ job.workflow_sha }}", guard["env"]["EXPECTED_PUBLISHER"])
                    for index, step in enumerate(steps):
                        command = step.get("run", "")
                        if any(mutation in command for mutation in ("package-and-publish.sh", "release-chart.sh", "release-backend.sh", "sign-and-attest.sh", "verify-release.sh")):
                            self.assertLess(guards[0], index, command)
                            self.assertIn("release-budget.py exec", command)
                            self.assertIn("needs.approval.outputs.deadline", command)

    def test_every_release_verification_step_receives_github_token(self) -> None:
        expected = {
            ("release-oci.yml", "publish"),
            ("release-extension.yml", "backend"),
            ("release-extension.yml", "ui"),
            ("release-chart.yml", "publish"),
            ("release-smoke-suite.yml", "publish"),
        }
        verify_steps = {}
        for path in WORKFLOWS.glob("release-*.yml"):
            workflow = yaml.safe_load(path.read_text())
            for job_name, job in workflow["jobs"].items():
                for step in job.get("steps", []):
                    if ".hiroba/workflows/scripts/verify-release.sh" in step.get("run", ""):
                        verify_steps[(path.name, job_name)] = step
        self.assertEqual(set(verify_steps), expected)
        for identity, step in verify_steps.items():
            with self.subTest(workflow=identity[0], job=identity[1]):
                env = step["env"]
                self.assertEqual(env.get("GH_TOKEN"), "${{ github.token }}")
                for field in ("SOURCE_SHA", "WORKFLOW_SHA", "ARTIFACT_DIGEST", "REQUIRED_LANES", "VERIFICATION_RECEIPT"):
                    self.assertTrue(env.get(field), field)
                self.assertIn("${{ job.workflow_sha }}", env["EXPECTED_PUBLISHER"])
                self.assertNotIn("${{ github.ref }}", env["EXPECTED_PUBLISHER"])

    def test_release_graph_has_thirty_minute_backstops_budget_guards_and_readonly_watchdog(self) -> None:
        names = [name for name in PUBLIC if name != "edge.yml"] + ["library-release.yml"]
        for name in names:
            with self.subTest(workflow=name):
                text = (WORKFLOWS / name).read_text()
                workflow = yaml.safe_load(text)
                for job_name, job in workflow["jobs"].items():
                    if "uses" in job:
                        continue
                    self.assertIn("timeout-minutes", job, job_name)
                    self.assertLessEqual(job["timeout-minutes"], 30, job_name)
                self.assertNotIn("actions: write", text)
                self.assertNotIn("pull_request_target", text)
                self.assertNotRegex(text, r"(?:rerun|retry-action|nick-fields/retry)")
        release_text = (WORKFLOWS / "release.yml").read_text()
        release = yaml.safe_load(release_text)
        for job in ("budget", "watchdog", "protected-approval", "publish-start", "publish-result", "indexes-start", "indexes-result"):
            self.assertIn(job, release["jobs"])
        self.assertEqual(release["jobs"]["watchdog"]["permissions"]["actions"], "read")
        self.assertNotIn("packages", release["jobs"]["watchdog"]["permissions"])
        self.assertIn("release-budget.py watch", release_text)
        self.assertIn("release-budget.py validate", release_text)
        self.assertIn("inari.release-budget.v1", (ROOT / "schemas/release-budget-v1.schema.json").read_text())

    def test_forbidden_dependencies_and_distribution_are_absent(self) -> None:
        for path in WORKFLOWS.glob("*.yml"):
            text = path.read_text()
            with self.subTest(name=path.name):
                self.assertNotIn("inari-operator", text)
                self.assertNotIn("gh release upload", text)
                self.assertNotIn("releases/download", text)
                self.assertNotIn("helm repo add", text)
                self.assertNotIn("index.yaml", text)

    def test_browser_compat_uses_playwright_supported_runner(self) -> None:
        data = yaml.safe_load((WORKFLOWS / "compat-check.yml").read_text())
        self.assertEqual(data["jobs"]["test"]["runs-on"], "ubuntu-24.04")

    def test_compatibility_supports_backend_only_and_ui_only_repositories(self) -> None:
        workflow = yaml.safe_load((WORKFLOWS / "compat-check.yml").read_text())
        plan = next(step for step in workflow["jobs"]["plan"]["steps"] if step.get("id") == "plan")
        self.assertIn('[[ -n "$extension_path" || -n "$ui_path" ]]', plan["run"])
        conditions = {
            "Run backend stable/previous or nightly matrix": "needs.plan.outputs.extension-path != ''",
            "Build canonical UI remote": "needs.plan.outputs.ui-path != ''",
            "Mount every declared slot in a real stable/edge UI host": "needs.plan.outputs.ui-path != ''",
            "Validate source-bound fresh compatibility evidence": "needs.plan.outputs.extension-path != ''",
        }
        for step in workflow["jobs"]["test"]["steps"]:
            name = step.get("name")
            if name in conditions:
                self.assertEqual(step.get("if"), conditions[name], name)
            uses = str(step.get("uses", ""))
            if uses.startswith("actions/setup-go@"):
                self.assertEqual(step.get("if"), "needs.plan.outputs.extension-path != ''")
            if uses.startswith("actions/setup-node@"):
                self.assertEqual(step.get("if"), "needs.plan.outputs.ui-path != ''")

    def test_setup_node_cache_uses_normalized_consumer_root(self) -> None:
        expected = "${{ needs.plan.outputs.consumer-root }}/${{ needs.plan.outputs.ui-path }}/package-lock.json"
        for name in ("ci-ui-extension.yml", "compat-check.yml"):
            workflow = yaml.safe_load((WORKFLOWS / name).read_text())
            steps = [step for step in workflow["jobs"]["test"]["steps"] if str(step.get("uses", "")).startswith("actions/setup-node@")]
            self.assertEqual(len(steps), 1, name)
            self.assertEqual(steps[0]["with"]["cache-dependency-path"], expected, name)
            plan = next(step for step in workflow["jobs"]["plan"]["steps"] if step.get("id") == "plan")
            self.assertIn("os.path.normpath", plan["run"], name)
        for root, consumer_root in ((".", "consumer"), ("apps/argocd", "consumer/apps/argocd")):
            with self.subTest(root=root):
                normalized = os.path.normpath(os.path.join("consumer", root))
                self.assertEqual(normalized, consumer_root)
                cache_path = os.path.join(normalized, "ui/package-lock.json")
                self.assertNotIn("/./", cache_path)
                self.assertTrue(cache_path.endswith("/ui/package-lock.json"))

    def test_extension_ui_setup_node_uses_default_no_cache_behavior(self) -> None:
        workflow = yaml.safe_load((WORKFLOWS / "release-extension.yml").read_text())
        steps = [step for step in workflow["jobs"]["ui"]["steps"] if str(step.get("uses", "")).startswith("actions/setup-node@")]
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["with"]["node-version"], 24)
        self.assertNotIn("cache", steps[0]["with"])

    def test_extension_publication_supports_independent_backend_and_ui(self) -> None:
        extension = yaml.safe_load((WORKFLOWS / "release-extension.yml").read_text())
        inputs = extension.get("on", extension.get(True))["workflow_call"]["inputs"]
        self.assertIn("backend-enabled", inputs)
        self.assertIn("ui-enabled", inputs)
        self.assertTrue(inputs["backend-enabled"]["default"])
        self.assertTrue(inputs["ui-enabled"]["default"])
        self.assertEqual(extension["jobs"]["backend"]["if"], "inputs.backend-enabled")
        self.assertIn("inputs.ui-enabled", extension["jobs"]["ui"]["if"])
        self.assertIn("needs.backend.result == 'success'", extension["jobs"]["ui"]["if"])
        backend_render = next(step for step in extension["jobs"]["backend"]["steps"] if "render-extension-release.py" in step.get("run", ""))
        self.assertIn("--backend evidence/artifact-extension.json", backend_render["run"])
        self.assertNotIn("--ui ", backend_render["run"])
        ui_download = next(step for step in extension["jobs"]["ui"]["steps"] if step.get("with", {}).get("name") == "artifact-extension")
        self.assertEqual(ui_download["if"], "inputs.backend-enabled")
        ui_render = next(step for step in extension["jobs"]["ui"]["steps"] if "render-extension-release.py" in step.get("run", ""))
        self.assertIn('if [[ "${{ inputs.backend-enabled }}" == true ]]', ui_render["run"])

        release = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
        publish = release["jobs"]["publish-extension"]
        self.assertIn("(needs.plan.outputs.has-extension == 'true' || needs.plan.outputs.has-ui == 'true')", publish["if"])
        self.assertEqual(publish["with"]["backend-enabled"], "${{ needs.plan.outputs.has-extension == 'true' }}")
        self.assertEqual(publish["with"]["ui-enabled"], "${{ needs.plan.outputs.has-ui == 'true' }}")
        self.assertIn("((needs.plan.outputs.has-extension != 'true' && needs.plan.outputs.has-ui != 'true') || needs.publish-extension.result == 'success')", release["jobs"]["indexes"]["if"])
        result = next(step for step in release["jobs"]["result"]["steps"] if step.get("id") == "budget-finish")
        self.assertIn('[[ "$HAS_EXTENSION" != true && "$HAS_UI" != true || "$EXTENSION" == success ]]', result["run"])

    def test_artifact_uploads_use_normalized_consumer_root(self) -> None:
        for path in WORKFLOWS.glob("*.yml"):
            document = yaml.safe_load(path.read_text())
            for job in document.get("jobs", {}).values():
                for step in job.get("steps", []):
                    if not str(step.get("uses", "")).startswith("actions/upload-artifact@"):
                        continue
                    artifact_path = str(step.get("with", {}).get("path", ""))
                    with self.subTest(workflow=path.name, step=step.get("name", step.get("id"))):
                        self.assertNotIn("inputs.root", artifact_path)

    def test_chart_lanes_fetch_only_exact_locked_dependencies(self) -> None:
        for path in (ROOT / "scripts/run-chart-tests.sh", ROOT / "scripts/run-runtime-smoke.sh", ROOT / "scripts/release-chart.sh"):
            with self.subTest(path=path.name):
                self.assertIn("prepare-chart.py", path.read_text())
        self.assertIn("run-chart-tests.sh", (WORKFLOWS / "ci-chart.yml").read_text())

    def test_chart_lint_reuses_prepared_locked_dependencies(self) -> None:
        script = (ROOT / "scripts/run-chart-tests.sh").read_text()
        self.assertLess(script.index("prepare-chart.py"), script.index("ct lint"))
        self.assertIn("--skip-helm-dependencies", script)

    def test_existing_kind_lanes_use_shared_pins_and_skip_covered_stack_components(self) -> None:
        packages_path = WORKFLOWS / "test-packages.yml"
        packages = packages_path.read_text()
        chart_path = WORKFLOWS / "ci-chart.yml"
        chart = chart_path.read_text()
        for text in (packages, chart):
            self.assertNotIn("helm/kind-action", text)
            self.assertNotIn("kindest/node:", text)
            self.assertIn("install-ci-tools.sh", text)
            self.assertIn("actions/cache@", text)
            self.assertNotIn("restore-keys", text)
        self.assertIn('select(.kind == "package" and .packageType == "kro-rgd" and .stackCovered != true)', packages)
        script = (ROOT / "scripts/test-packages.sh").read_text()
        self.assertIn("scripts/lib/stack-cluster.sh", script)
        self.assertIn("setup_kro", script)
        self.assertIn("kind delete cluster", script)
        chart_script = ROOT / "scripts/run-chart-tests.sh"
        self.assertTrue(chart_script.is_file())
        chart_text = chart_script.read_text()
        self.assertIn("scripts/lib/stack-cluster.sh", chart_text)
        self.assertIn("STACK_COVERED", chart_text)

    def test_tool_based_ci_lanes_cache_only_exact_content(self) -> None:
        for name in ("test-runtime-smoke.yml", "test-observability.yml", "library-ci.yml"):
            text = (WORKFLOWS / name).read_text()
            with self.subTest(name=name):
                self.assertIn("install-ci-tools.sh", text)
                self.assertIn("actions/cache@", text)
                self.assertIn("--cache-key", text)
                self.assertNotIn("restore-keys", text)
                self.assertNotIn("helm/kind-action", text)

    def test_chart_release_uses_pinned_helm_and_canonical_package_cli(self) -> None:
        script = (ROOT / "scripts/release-chart.sh").read_text()
        self.assertIn("scripts/package-chart.py", script)
        self.assertNotIn("helm package ", script)
        workflow = (WORKFLOWS / "release-chart.yml").read_text()
        self.assertNotIn("azure/setup-helm", workflow)
        self.assertIn("install-ci-tools.sh helm crane", workflow)
        library = (WORKFLOWS / "library-ci.yml").read_text()
        self.assertIn("install-ci-tools.sh shellcheck helm", library)
        self.assertIn("HIROBA_REQUIRE_CROSS_FILESYSTEM", library)

    def test_chart_install_uses_validated_consumer_declarations(self) -> None:
        chart = (WORKFLOWS / "ci-chart.yml").read_text() + (ROOT / "scripts/run-chart-tests.sh").read_text()
        self.assertIn("scripts/chart-test-config.py", chart)
        self.assertNotIn("workflows-scaffold", chart)
        self.assertNotIn("prometheusrule-crd.yaml", chart)
        self.assertNotIn("--helm-extra-set-args", chart)
        self.assertNotIn('args+=(--helm-extra-args "--values', chart)

        packages = (WORKFLOWS / "test-packages.yml").read_text()
        self.assertIn('path: "${{ needs.plan.outputs.consumer-root }}/diagnostics"', packages)
        self.assertNotIn("path: consumer/diagnostics", packages)

    def test_stable_release_and_chart_repair_callers_forward_exact_inputs(self) -> None:
        release = (ROOT / "scaffold/.github/workflows/release.yml.template").read_text()
        self.assertIn('app-id: "${{ vars.HIROBA_RELEASE_APP_ID }}"', release)
        self.assertIn('release-private-key: "${{ secrets.HIROBA_RELEASE_PRIVATE_KEY }}"', release)
        self.assertNotIn("secrets: inherit", release)
        repair_text = (ROOT / "scaffold/.github/workflows/chart-repair.yml.template").read_text()
        repair = yaml.safe_load(repair_text)
        self.assertIn("resolve", repair["jobs"])
        self.assertEqual(repair["jobs"]["repair"]["needs"], "resolve")
        self.assertEqual(repair["jobs"]["repair"]["with"]["source-sha"], "${{ needs.resolve.outputs.source-sha }}")
        self.assertIn('refs/tags/$TAG^{}', repair_text)
        self.assertIn("discover-components.py", repair_text)
        self.assertIn("(.releaseComponent // .name)", repair_text)
        self.assertIn('TAG="$release_component-v$VERSION"', repair_text)
        self.assertNotIn('TAG="chart-$CHART', repair_text)
        self.assertNotIn('TAG="$CHART', repair_text)
        chart_release = (WORKFLOWS / "release-chart.yml").read_text()
        self.assertIn("releaseComponents", chart_release)
        self.assertIn('release_tag="$release_component-v$version"', chart_release)

    def test_coordinated_chart_publish_runs_when_standalone_stack_is_skipped(self) -> None:
        workflow = yaml.safe_load((WORKFLOWS / "release-chart.yml").read_text())
        condition = workflow["jobs"]["publish"]["if"]
        self.assertTrue(condition.startswith("always() &&"), condition)
        self.assertEqual(workflow["jobs"]["test"]["if"], "inputs.standalone")

    def test_coordinated_publishers_consume_existing_tests_without_duplicate_clusters(self) -> None:
        chart = yaml.safe_load((WORKFLOWS / "release-chart.yml").read_text())
        self.assertEqual(chart["jobs"]["test"]["if"], "inputs.standalone")
        self.assertIn("inputs.standalone == false", chart["jobs"]["publish"]["if"])
        chart_text = (WORKFLOWS / "release-chart.yml").read_text()
        self.assertIn("missing coordinated chart evidence", chart_text)
        smoke = yaml.safe_load((WORKFLOWS / "release-smoke-suite.yml").read_text())
        self.assertNotIn("test", smoke["jobs"])
        self.assertEqual(smoke["jobs"]["result"]["needs"], ["budget", "publish"])
        smoke_text = (WORKFLOWS / "release-smoke-suite.yml").read_text()
        self.assertIn("runtime-smoke-evidence/evidence/runtime-smoke.json", smoke_text)
        self.assertNotIn("uses: $/.github/workflows/test-runtime-smoke.yml", smoke_text)

    def test_standalone_chart_release_derives_stack_evidence_from_exact_source(self) -> None:
        text = (WORKFLOWS / "release-chart.yml").read_text()
        self.assertIn("scripts/chart-release-evidence.py", text)
        self.assertIn('has-stack=$(jq -r .hasStackTest evidence-plan.json)', text)
        self.assertIn('required-lanes=$(jq -r .requiredLanes evidence-plan.json)', text)
        self.assertIn("steps.evidence-plan.outputs.has-stack == 'true'", text)
        self.assertNotIn("contains(inputs.required-lanes, 'stack-lifecycle')", text)
        self.assertGreaterEqual(text.count("steps.evidence-plan.outputs.required-lanes"), 3)

    def test_chart_repair_derives_lifecycle_from_tagged_source(self) -> None:
        text = (ROOT / "scaffold/.github/workflows/chart-repair.yml.template").read_text()
        first_plan = text.index("discover-components.py")
        detach = text.index('git -C consumer checkout --detach "$sha"')
        tagged_plan = text.index("discover-components.py", detach)
        required = text.index("chart-release-evidence.py --root consumer --chart", tagged_plan)
        self.assertLess(first_plan, detach)
        self.assertLess(detach, tagged_plan)
        self.assertLess(tagged_plan, required)
        self.assertIn("--standalone true --required-lanes chart", text[required:])
        self.assertIn("tagged_release_component", text)
        self.assertIn("tagged_version", text)
        self.assertIn('[[ "$tagged_release_component" == "$release_component" ]]', text)
        self.assertIn('[[ "$tagged_version" == "$VERSION" ]]', text)

    def test_chart_lifecycle_evidence_is_wired_through_ci_release_and_repair(self) -> None:
        chart_ci = (WORKFLOWS / "ci-chart.yml").read_text()
        self.assertIn('WORKFLOW_SHA: "${{ job.workflow_sha }}"', chart_ci)
        self.assertIn("chart-lifecycle-evidence-${{ matrix.chart.name }}", chart_ci)
        self.assertIn("if: always()", chart_ci)
        self.assertIn("steps.paths.outputs.consumer-root", chart_ci)

        release = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
        self.assertIn("has-chart-lifecycle", release["jobs"]["plan"]["outputs"])
        release_text = (WORKFLOWS / "release.yml").read_text()
        self.assertIn("pattern: chart-lifecycle-evidence-*", release_text)
        self.assertIn("merge-multiple: true", release_text)
        self.assertNotIn('--lane "chart-lifecycle-', release_text)

        chart_release = (WORKFLOWS / "release-chart.yml").read_text()
        self.assertIn("chart-release-evidence.py --root", chart_release)
        self.assertIn('--chart "${{ inputs.chart }}"', chart_release)
        self.assertIn("chart-lifecycle-lane", chart_release)
        self.assertIn("chart-lifecycle-artifact", chart_release)
        self.assertIn("chart-lifecycle-evidence/${CHART_LIFECYCLE_LANE}.json", chart_release)
        repair = (ROOT / "scaffold/.github/workflows/chart-repair.yml.template").read_text()
        tagged_plan = repair.index("discover-components.py", repair.index('git -C consumer checkout --detach "$sha"'))
        self.assertIn("chart-release-evidence.py", repair[tagged_plan:])

    def test_only_standalone_chart_retest_uploads_immutable_lifecycle_artifacts(self) -> None:
        chart_ci = yaml.safe_load((WORKFLOWS / "ci-chart.yml").read_text())
        inputs = chart_ci.get("on", chart_ci.get(True))["workflow_call"]["inputs"]
        self.assertEqual(inputs["upload-lifecycle-evidence"], {"type": "boolean", "default": True})
        uploads = [
            step for step in chart_ci["jobs"]["test"]["steps"]
            if str(step.get("uses", "")).startswith("actions/upload-artifact@")
            and step.get("with", {}).get("name") == "chart-lifecycle-evidence-${{ matrix.chart.name }}"
        ]
        self.assertEqual(len(uploads), 1)
        self.assertEqual(uploads[0]["if"], "always() && inputs.upload-lifecycle-evidence")

        chart_release = yaml.safe_load((WORKFLOWS / "release-chart.yml").read_text())
        self.assertEqual(chart_release["jobs"]["test"]["if"], "inputs.standalone")
        self.assertIs(chart_release["jobs"]["test"]["with"]["upload-lifecycle-evidence"], True)

    def test_stack_lifecycle_evidence_is_wired_through_release_and_repair(self) -> None:
        release_path = WORKFLOWS / "release.yml"
        release = yaml.safe_load(release_path.read_text())
        self.assertIn("has-stack-test", release["jobs"]["plan"]["outputs"])
        stack = release["jobs"]["stack"]
        self.assertEqual(stack["uses"], "$/.github/workflows/test-stack.yml")
        self.assertEqual(stack["with"]["source-sha"], "${{ needs.plan.outputs.source-sha }}")
        self.assertIn("stack", release["jobs"]["evidence"]["needs"])
        release_text = release_path.read_text()
        self.assertIn('name: stack-lifecycle-evidence', release_text)
        self.assertIn('cp stack-lifecycle-evidence/evidence/stack-lifecycle.json evidence/stack-lifecycle.json', release_text)
        self.assertNotIn('--lane "stack-lifecycle=', release_text)

        repair_path = WORKFLOWS / "release-chart.yml"
        repair = yaml.safe_load(repair_path.read_text())
        self.assertEqual(repair["jobs"]["stack"]["uses"], "$/.github/workflows/test-stack.yml")
        self.assertEqual(repair["jobs"]["stack"]["if"], "inputs.standalone")
        self.assertEqual(repair["jobs"]["publish"]["needs"], ["budget", "test", "stack", "ready", "approval"])
        self.assertIn("stack", repair["jobs"]["result"]["needs"])

        caller = (ROOT / "scaffold/.github/workflows/chart-repair.yml.template").read_text()
        self.assertIn('required-lanes: "${{ needs.resolve.outputs.required-lanes }}"', caller)
        self.assertIn("required-lanes", yaml.safe_load(caller)["jobs"]["resolve"]["outputs"])

    def test_smoke_release_and_runtime_verification_share_opt_in_target_identity(self) -> None:
        smoke_release = (WORKFLOWS / "release-smoke-suite.yml").read_text()
        self.assertIn("releaseComponents", smoke_release)
        self.assertIn('release_tag="$release_component-v${version}"', smoke_release)
        runtime = (ROOT / "scripts/run-runtime-smoke.sh").read_text()
        self.assertIn(".releaseComponent // .name", runtime)
        self.assertIn('first(.components[] | select(.kind == "smoke")) | (.releaseComponent // .name) + "-v" + $version', runtime)
        self.assertNotIn('if $target == "" then $smoke', runtime)
        self.assertNotIn('app_release_tag="$APP_NAME-v$APP_VERSION"', runtime)
        self.assertNotIn('release_tag="$TARGET_ID-v$TARGET_VERSION"', runtime)

    def test_manifests_packages_have_a_real_test_lane(self) -> None:
        workflow = yaml.safe_load((WORKFLOWS / "test-packages.yml").read_text())
        self.assertIn("manifests", workflow["jobs"])
        plan_runs = "\n".join(step.get("run", "") for step in workflow["jobs"]["plan"]["steps"])
        self.assertIn('select(.kind == "package" and .packageType == "manifests")', plan_runs)
        manifest_runs = "\n".join(step.get("run", "") for step in workflow["jobs"]["manifests"]["steps"])
        self.assertIn('test-packages.sh', manifest_runs)

    def test_same_repository_fixture_dispatcher_is_replaced_by_external_contract(self) -> None:
        self.assertFalse((WORKFLOWS / "publish-rehearsal.yml").exists())
        self.assertFalse((WORKFLOWS / "contract-rehearsal.yml").exists())
        for path in WORKFLOWS.glob("*.yml"):
            self.assertNotIn("publish-rehearsal.yml", path.read_text())
        self.assertTrue((ROOT / "scripts/render-external-consumer-contract.py").is_file())
        self.assertTrue((ROOT / "tests/contract/test_external_consumer_contract.py").is_file())

    def test_chartless_rehearsal_publishes_required_packages_through_aggregate_chain(self) -> None:
        result = subprocess.run([
            str(ROOT / ".venv/bin/python"), str(ROOT / "scripts/prepare-release-plan.py"),
            "--root", str(ROOT / "tests/fixtures/chartless-observability"),
            "--source-sha", "7ecf629dd02c9acca82878c6487a3560025e0411", "--rehearsal",
        ], text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        plan = json.loads(result.stdout)
        self.assertTrue(plan["rehearsal"])
        self.assertEqual(plan["components"], [])
        self.assertEqual(
            [(item["kind"], item["path"]) for item in plan["publishComponents"]],
            [("package", "packages/hiroba-chartless-obs"), ("package", "packages/observability-pack")],
        )
        self.assertTrue(plan["hasPackages"])
        self.assertTrue(plan["hasObservability"])
        for flag in ("hasTemplates", "hasChart", "hasExtension", "hasUI", "hasSmoke"):
            self.assertFalse(plan[flag], flag)

        release = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
        jobs = release["jobs"]
        publishers = {
            "publish-packages": ("has-packages", "package-components"),
            "publish-templates": ("has-templates", "template-components"),
            "publish-charts": ("has-chart", "chart-components"),
            "publish-smoke": ("has-smoke", None),
        }
        for name, (flag, components) in publishers.items():
            with self.subTest(publisher=name):
                condition = jobs[name]["if"]
                self.assertTrue(condition.startswith("always() && "), condition)
                self.assertIn(f"needs.plan.outputs.{flag} == 'true'", condition)
                if components is not None:
                    matrix = jobs[name]["strategy"]["matrix"]["component"]
                    self.assertEqual(matrix, "${{ fromJSON(needs.plan.outputs." + components + ") }}")
                self.assertIn(
                    f"(needs.plan.outputs.{flag} != 'true' || needs.{name}.result == 'success')",
                    jobs["indexes"]["if"],
                )
        for name, flag in (("publish-extension", "has-extension"),):
            condition = jobs[name]["if"]
            self.assertTrue(condition.startswith("always() && "), condition)
            self.assertIn(f"needs.plan.outputs.{flag} == 'true'", condition)
            self.assertIn("needs.plan.outputs.has-ui == 'true'", condition)
            self.assertIn(
                "((needs.plan.outputs.has-extension != 'true' && needs.plan.outputs.has-ui != 'true') || needs.publish-extension.result == 'success')",
                jobs["indexes"]["if"],
            )
        for name in ("indexes", "channels"):
            self.assertTrue(jobs[name]["if"].startswith("always() && "), jobs[name]["if"])
        self.assertIn("needs.indexes.outputs.status == 'success'", jobs["channels"]["if"])

        result_step = next(step for step in jobs["result"]["steps"] if step.get("id") == "budget-finish")
        for flag in ("HAS_PACKAGES", "HAS_TEMPLATES", "HAS_CHART", "HAS_EXTENSION", "HAS_UI", "HAS_SMOKE"):
            self.assertIn(flag, result_step["env"])
        for flag, result_name in (
            ("HAS_PACKAGES", "PACKAGES"), ("HAS_TEMPLATES", "TEMPLATES"),
            ("HAS_CHART", "CHARTS"), ("HAS_SMOKE", "SMOKE"),
        ):
            self.assertIn(f'[[ "${flag}" != true || "${result_name}" == success ]] || status=failure', result_step["run"])
        self.assertIn('[[ "$HAS_EXTENSION" != true && "$HAS_UI" != true || "$EXTENSION" == success ]] || status=failure', result_step["run"])

    def test_runtime_evidence_preserves_fixture_eligibility_metadata(self) -> None:
        release = (WORKFLOWS / "release.yml").read_text()
        smoke = (WORKFLOWS / "release-smoke-suite.yml").read_text()
        for text in (release, smoke):
            self.assertIn('name: runtime-smoke-evidence', text)
            self.assertIn('cp runtime-smoke-evidence/evidence/runtime-smoke.json evidence/runtime-smoke.json', text)
        self.assertNotIn('jq -n --arg lane runtime-smoke', smoke)

    def test_release_creates_evidence_directory_before_runtime_copy(self) -> None:
        release = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
        collect = next(step for step in release["jobs"]["evidence"]["steps"] if step.get("id") == "collect")
        run = collect["run"]
        self.assertLess(run.index("mkdir -p evidence"), run.index("cp runtime-smoke-evidence/evidence/runtime-smoke.json"))

    def test_edge_resolves_standalone_fixture_smoke_version(self) -> None:
        release = (WORKFLOWS / "release.yml").read_text()
        self.assertIn('fixture_only=$(jq -r', release)
        self.assertIn('if [[ "$fixture_only" == true ]]; then', release)
        self.assertIn('resolve-edge-version.sh" "$path"', release)

    def test_edge_threads_versions_and_channels_through_every_publisher(self) -> None:
        release = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
        for job_name in ("publish-packages", "publish-templates"):
            self.assertEqual(release["jobs"][job_name]["with"]["version"], "${{ matrix.component.version }}")
        extension = release["jobs"]["publish-extension"]["with"]
        self.assertEqual(extension["edge"], "${{ inputs.edge }}")
        self.assertEqual(extension["backend-version"], "${{ needs.plan.outputs.extension-version }}")
        self.assertEqual(extension["ui-version"], "${{ needs.plan.outputs.ui-version }}")
        smoke = release["jobs"]["publish-smoke"]["with"]
        self.assertEqual(smoke["edge"], "${{ inputs.edge }}")
        self.assertEqual(smoke["target-version"], "${{ needs.plan.outputs.smoke-version }}")
        self.assertEqual(release["jobs"]["publish-charts"]["with"]["edge"], "${{ inputs.edge }}")
        for name in ("release-extension.yml", "release-smoke-suite.yml", "release-chart.yml"):
            data = yaml.safe_load((WORKFLOWS / name).read_text())
            self.assertIn("edge", data.get("on", data.get(True, {}))["workflow_call"]["inputs"])
            text = (WORKFLOWS / name).read_text()
            self.assertNotIn('oras tag', text)
        extension_text = (WORKFLOWS / "release-extension.yml").read_text()
        self.assertIn('version="${{ inputs.backend-version }}"', extension_text)
        self.assertIn('version="${{ inputs.ui-version }}"', extension_text)
        smoke_text = (WORKFLOWS / "release-smoke-suite.yml").read_text()
        self.assertIn('version="${{ inputs.target-version }}"', smoke_text)

    def test_non_default_component_paths_flow_through_execution_and_release(self) -> None:
        for name, output in (("ci-go-extension.yml", "extension-path"), ("ci-ui-extension.yml", "ui-path"), ("compat-check.yml", "extension-path")):
            workflow = yaml.safe_load((WORKFLOWS / name).read_text())
            self.assertIn(output, workflow["jobs"]["plan"]["outputs"])
            self.assertIn("plan", workflow["jobs"]["test"]["needs"])
        compat = yaml.safe_load((WORKFLOWS / "compat-check.yml").read_text())
        self.assertIn("ui-path", compat["jobs"]["plan"]["outputs"])
        self.assertIn('"$ROOT/$EXTENSION_PATH"', (ROOT / "scripts/run-compat-backend.sh").read_text())
        self.assertIn('UI_DIR="$ROOT/$UI_PATH"', (ROOT / "scripts/run-compat-browser.sh").read_text())
        extension = yaml.safe_load((WORKFLOWS / "release-extension.yml").read_text())
        inputs = extension.get("on", extension.get(True, {}))["workflow_call"]["inputs"]
        self.assertIn("backend-path", inputs)
        self.assertIn("ui-path", inputs)
        release = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
        self.assertEqual(release["jobs"]["publish-extension"]["with"]["backend-path"], "${{ needs.plan.outputs.extension-path }}")
        self.assertEqual(release["jobs"]["publish-extension"]["with"]["ui-path"], "${{ needs.plan.outputs.ui-path }}")
        packages = (WORKFLOWS / "test-packages.yml").read_text()
        for name in ("kro", "policy", "app"):
            self.assertIn(name, packages)
            self.assertIn('--package-path "${{ matrix.package.path }}"', packages)
        runtime = (ROOT / "scripts/run-runtime-smoke.sh").read_text()
        self.assertIn('select(.kind == "smoke") | .path', runtime)
        smoke = (WORKFLOWS / "release-smoke-suite.yml").read_text()
        self.assertIn("steps.config.outputs.suite-path", smoke)

    def test_channel_coordinator_gates_all_artifacts_and_indexes(self) -> None:
        publisher = (WORKFLOWS / "release-oci.yml").read_text()
        self.assertNotIn("oras tag", publisher)
        release = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
        channels = release["jobs"]["channels"]
        for needed in ("publish-packages", "publish-templates", "publish-charts", "publish-extension", "publish-smoke", "indexes"):
            self.assertIn(needed, channels["needs"])
        self.assertIn("needs.indexes.outputs.status == 'success'", channels["if"])
        self.assertIn("channels", release["jobs"]["finalize"]["needs"])
        self.assertIn("needs.channels.outputs.status == 'success'", release["jobs"]["finalize"]["if"])
        self.assertIn("channels", release["jobs"]["edge-release"]["needs"])
        self.assertIn("needs.channels.outputs.status == 'success'", release["jobs"]["edge-release"]["if"])

    def test_release_permission_chain_is_complete_and_scoped(self) -> None:
        approved = {"contents": "write", "actions": "read", "packages": "write", "id-token": "write", "attestations": "write", "artifact-metadata": "write"}
        access_level = {"none": 0, "read": 1, "write": 2}
        workflows = {path.name: yaml.safe_load(path.read_text()) for path in WORKFLOWS.glob("*.yml")}
        required_cache = {}
        failures = []

        def merge_required(required, candidate):
            for scope, access in candidate.items():
                if access_level[access] > access_level[required.get(scope, "none")]:
                    required[scope] = access

        def required_permissions(workflow_name):
            if workflow_name in required_cache:
                return required_cache[workflow_name]
            workflow = workflows[workflow_name]
            required = dict(workflow.get("permissions", {}))
            for job in workflow["jobs"].values():
                merge_required(required, job.get("permissions", {}))
                uses = str(job.get("uses", ""))
                if uses.startswith("$/"):
                    merge_required(required, required_permissions(uses.rsplit("/", 1)[-1]))
            required_cache[workflow_name] = required
            return required

        def check_supported(owner, permissions):
            for scope, access in permissions.items():
                if scope not in approved or access_level[access] > access_level[approved[scope]]:
                    failures.append(f"{owner} grants unsupported {scope}: {access}")

        checked_edges = set()
        visited = set()

        def audit(workflow_name):
            if workflow_name in visited:
                return
            visited.add(workflow_name)
            workflow = workflows[workflow_name]
            check_supported(workflow_name, workflow.get("permissions", {}))
            for job_name, job in workflow["jobs"].items():
                owner = f"{workflow_name}:{job_name}"
                allowed = job.get("permissions", workflow.get("permissions", {}))
                check_supported(owner, allowed)
                uses = str(job.get("uses", ""))
                if not uses.startswith("$/"):
                    continue
                called = uses.rsplit("/", 1)[-1]
                checked_edges.add((workflow_name, job_name, called))
                for scope, access in required_permissions(called).items():
                    granted = allowed.get(scope, "none")
                    if access_level[granted] < access_level[access]:
                        failures.append(f"{owner} grants {scope}: {granted}; {called} requires {access}")
                audit(called)

        audit("release.yml")
        expected_edges = {
            ("release.yml", "validate", "validate-packages.yml"),
            ("release.yml", "packages", "test-packages.yml"),
            ("release.yml", "go", "ci-go-extension.yml"),
            ("release.yml", "ui", "ci-ui-extension.yml"),
            ("release.yml", "chart", "ci-chart.yml"),
            ("release.yml", "observability", "test-observability.yml"),
            ("release.yml", "compat", "compat-check.yml"),
            ("release.yml", "runtime", "test-runtime-smoke.yml"),
            ("release.yml", "stack", "test-stack.yml"),
            ("release.yml", "publish-packages", "release-oci.yml"),
            ("release.yml", "publish-templates", "release-oci.yml"),
            ("release.yml", "publish-charts", "release-chart.yml"),
            ("release.yml", "publish-extension", "release-extension.yml"),
            ("release.yml", "publish-smoke", "release-smoke-suite.yml"),
            ("release.yml", "indexes", "release-oci.yml"),
            ("release-chart.yml", "test", "ci-chart.yml"),
            ("release-chart.yml", "stack", "test-stack.yml"),
        }
        self.assertEqual(checked_edges, expected_edges)
        self.assertEqual(failures, [])
        self.assertEqual(workflows["release.yml"]["permissions"], approved)

    def test_attestation_writers_have_artifact_metadata_permission(self) -> None:
        expected = {
            "release.yml": [("permissions", None)],
            "release-oci.yml": [("jobs", "publish")],
            "release-chart.yml": [("jobs", "publish")],
            "release-extension.yml": [("jobs", "backend"), ("jobs", "ui")],
            "release-smoke-suite.yml": [("jobs", "publish")],
            "edge.yml": [("jobs", "release")],
            "scaffold/.github/workflows/release.yml.template": [("jobs", "release")],
            "scaffold/.github/workflows/edge.yml.template": [("jobs", "edge")],
            "scaffold/.github/workflows/chart-repair.yml.template": [("jobs", "repair")],
        }
        for workflow_name, selectors in expected.items():
            path = ROOT / workflow_name if workflow_name.startswith("scaffold/") else WORKFLOWS / workflow_name
            workflow = yaml.safe_load(path.read_text())
            for kind, name in selectors:
                permissions = workflow if kind == "permissions" else workflow["jobs"][name]
                with self.subTest(workflow=workflow_name, job=name):
                    self.assertEqual(permissions.get("permissions", {}).get("artifact-metadata"), "write")

    def test_rendered_consumer_callers_have_artifact_metadata_permission(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run([
                "bash", str(ROOT / "scripts/render-scaffold.sh", ),
                "--source", str(ROOT / "scaffold"), "--out", tmp,
                "--sha", "0123456789abcdef0123456789abcdef01234567",
            ], text=True, capture_output=True, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for name, job in (("release.yml", "release"), ("edge.yml", "edge"), ("chart-repair.yml", "repair")):
                workflow = yaml.safe_load((Path(tmp) / ".github/workflows" / (name + ".template")).read_text())
                with self.subTest(workflow=name, job=job):
                    self.assertEqual(workflow["jobs"][job].get("permissions", {}).get("artifact-metadata"), "write")

    def test_release_mutations_are_serialized_per_consumer_without_cancellation(self) -> None:
        paths = [
            ROOT / "scaffold/.github/workflows/release.yml.template",
            ROOT / "scaffold/.github/workflows/edge.yml.template",
            ROOT / "scaffold/.github/workflows/chart-repair.yml.template",
            WORKFLOWS / "library-release.yml",
        ]
        for path in paths:
            with self.subTest(path=path.name):
                data = yaml.safe_load(path.read_text())
                concurrency = data.get("concurrency")
                self.assertIsInstance(concurrency, dict)
                self.assertIn("github.repository", concurrency["group"])
                self.assertIs(concurrency["cancel-in-progress"], False)
        consumer_groups = [yaml.safe_load(path.read_text())["concurrency"]["group"] for path in paths[:3]]
        self.assertEqual(len(set(consumer_groups)), 1)

    def test_release_sync_stages_every_tracked_generated_output(self) -> None:
        path = WORKFLOWS / "release-please.yml"
        reusable = yaml.safe_load(path.read_text())
        sync = next(step for step in reusable["jobs"]["propose"]["steps"] if step.get("id") == "sync")
        script = sync["run"]
        self.assertIn("if git -C consumer diff --quiet; then", script)
        self.assertIn("git -C consumer add -u", script)
        self.assertNotIn("diff --quiet -- release-please-config.json", script)
        self.assertNotIn("git -C consumer add release-please-config.json", script)
        self.assertNotIn("git -C consumer add -A", script)
        self.assertNotIn("git -C consumer add .", script)
        self.assertEqual(reusable["jobs"]["propose"]["permissions"], {"contents": "write", "pull-requests": "write"})
        text = path.read_text()
        self.assertNotIn("pull_request_target", text)
        self.assertNotIn("secrets: inherit", text)

    def test_library_release_please_uses_static_manifest_mode(self) -> None:
        library = yaml.safe_load((WORKFLOWS / "library-release-please.yml").read_text())
        self.assertIs(library["jobs"]["propose"]["with"]["library-mode"], True)
        reusable = yaml.safe_load((WORKFLOWS / "release-please.yml").read_text())
        inputs = reusable.get("on", reusable.get(True, {}))["workflow_call"]["inputs"]
        self.assertEqual(inputs["library-mode"], {"type": "boolean", "default": False})
        sync = next(step for step in reusable["jobs"]["propose"]["steps"] if step.get("id") == "sync")
        self.assertIn("inputs.library-mode == false", sync["if"])
        self.assertFalse((ROOT / ".hiroba.yaml").exists())

    def test_library_release_gitsign_uses_exact_ref_san(self) -> None:
        text = (WORKFLOWS / "library-release.yml").read_text()
        workflow = yaml.safe_load(text)
        release = workflow["jobs"]["release"]
        dispatch = workflow.get("on", workflow.get(True, {}))["workflow_dispatch"]["inputs"]
        self.assertIs(dispatch.get("expected_source_sha", {}).get("required"), True)
        self.assertEqual(workflow["jobs"]["budget"]["environment"], "release")
        self.assertNotIn("environment", release)
        self.assertEqual(release["permissions"], {"contents": "write", "id-token": "write", "actions": "read"})
        app = next(step for step in release["steps"] if str(step.get("uses", "")).startswith("actions/create-github-app-token@"))
        self.assertEqual(app["with"]["app-id"], "${{ vars.HIROBA_RELEASE_APP_ID }}")
        self.assertEqual(app["with"]["private-key"], "${{ secrets.HIROBA_RELEASE_PRIVATE_KEY }}")
        checkout = next(step for step in release["steps"] if step.get("with", {}).get("path") == "consumer")
        self.assertEqual(checkout["with"]["token"], "${{ steps.app.outputs.token }}")
        checks = next(step for step in release["steps"] if step.get("name") == "Verify approved main and required checks")
        self.assertEqual(checks["env"]["GH_TOKEN"], "${{ steps.app.outputs.token }}")
        self.assertEqual(checks["env"].get("EXPECTED_SOURCE_SHA"), "${{ inputs.expected_source_sha }}")
        for fragment in (
            '[[ "$EXPECTED_SOURCE_SHA" =~ ^[0-9a-f]{40}$ ]]',
            '[[ "$GITHUB_SHA" == "$EXPECTED_SOURCE_SHA" ]]',
            '[[ "$sha" == "$EXPECTED_SOURCE_SHA" ]]',
            "git -C consumer ls-remote origin refs/heads/main",
            '[[ "$remote" == "$EXPECTED_SOURCE_SHA" ]]',
        ):
            self.assertIn(fragment, checks["run"])
        for fragment in ("check-required-checks.py", "library-ci-result", "scaffold-ci-result", ".release-please-manifest.json", "CHANGELOG.md", "SOURCE_SHA"):
            self.assertIn(fragment, checks["run"])
        self.assertIn('echo "SOURCE_SHA=$sha" >> "$GITHUB_ENV"', checks["run"])
        self.assertNotIn('echo "source-sha=$sha"', checks["run"])
        signed = next(step for step in release["steps"] if step.get("name") == "Create and verify signed version tag")
        self.assertEqual(signed["env"]["GH_TOKEN"], "${{ steps.app.outputs.token }}")
        self.assertEqual(signed["env"].get("EXPECTED_SOURCE_SHA"), "${{ inputs.expected_source_sha }}")
        for fragment in (
            '[[ "$SOURCE_SHA" == "$EXPECTED_SOURCE_SHA" ]]',
            '[[ "$(git -C consumer rev-parse HEAD)" == "$EXPECTED_SOURCE_SHA" ]]',
            "git -C consumer ls-remote origin refs/heads/main",
            '[[ "$remote" == "$EXPECTED_SOURCE_SHA" ]]',
        ):
            self.assertIn(fragment, signed["run"])
        self.assertLess(signed["run"].rindex('[[ "$remote" == "$EXPECTED_SOURCE_SHA" ]]'), signed["run"].index('git -C consumer tag -s -a "$tag"'))
        self.assertIn("gh release create", signed["run"])
        self.assertIn("cd consumer && gh release create", signed["run"])
        self.assertIn('git -C consumer config user.name "hiroba-release[bot]"', signed["run"])
        self.assertIn('git -C consumer config user.email "hiroba-release[bot]@users.noreply.github.com"', signed["run"])
        self.assertIn('"$SOURCE_SHA"', signed["run"])
        self.assertNotIn('"$source_sha"', signed["run"])
        major = next(step for step in release["steps"] if step.get("name") == "Optionally move signed documentation-only major alias")
        self.assertEqual(major["if"], "inputs.update_major")
        self.assertIn('"$SOURCE_SHA"', major["run"])
        self.assertNotIn('"$source_sha"', major["run"])
        setup_go = next(step for step in release["steps"] if str(step.get("uses", "")).startswith("actions/setup-go@"))
        self.assertEqual(setup_go["with"]["go-version"], "1.27.0")
        self.assertIn("go install github.com/sigstore/gitsign@v0.18.0", text)

        self.assertEqual(text.count("cd consumer && gitsign verify-tag"), 2)
        self.assertEqual(text.count("gitsign verify-tag --certificate-oidc-issuer"), 2)
        self.assertNotIn("gitsign verify --certificate-oidc-issuer", text)
        patterns = re.findall(r'EXPECTED_TAG_SIGNER: "([^"]+)"', text)
        self.assertEqual(len(patterns), 2)
        sha = "5402252160db6fa514fb3e49f99ac26ea87d9ce9"
        identity = f"https://github.com/7K-Hiroba/workflows/.github/workflows/library-release.yml@{sha}"
        for pattern in patterns:
            self.assertNotIn("github.ref", pattern)
            self.assertIn("${{ job.workflow_sha }}", pattern)
            actual = pattern.replace("\\\\", "\\").replace("${{ job.workflow_sha }}", sha)
            self.assertIsNotNone(re.fullmatch(actual, identity))
            self.assertNotIn(".*", actual)
            for different_ref in ("88f60a279b6676689e75388a080130d1902674f9", "refs/heads/main", "main", sha[:12]):
                self.assertIsNone(re.fullmatch(actual, identity.replace(sha, different_ref)))

    def test_library_release_exact_r_guards_fail_before_tag(self) -> None:
        workflow = yaml.safe_load((WORKFLOWS / "library-release.yml").read_text())
        signed = next(step for step in workflow["jobs"]["release"]["steps"] if step.get("name") == "Create and verify signed version tag")
        guard = signed["run"].split('tag="v$VERSION"', 1)[0]
        self.assertNotIn("git -C consumer tag", guard)
        expected = "a" * 40
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "consumer").mkdir()
            binary = root / "bin"
            binary.mkdir()
            git = binary / "git"
            git.write_text("""#!/usr/bin/env bash
if [[ "$*" == *"rev-parse HEAD"* ]]; then printf '%s\\n' "$HEAD_SHA"; exit 0; fi
if [[ "$*" == *"ls-remote origin refs/heads/main"* ]]; then printf '%s\\trefs/heads/main\\n' "$REMOTE_SHA"; exit 0; fi
exit 2
""")
            git.chmod(0o755)
            for case, head, remote in (
                ("match", expected, expected),
                ("head-mismatch", "b" * 40, expected),
                ("remote-mismatch", expected, "c" * 40),
            ):
                with self.subTest(case=case):
                    result = subprocess.run(
                        ["bash", "-c", guard],
                        cwd=root,
                        env={
                            **os.environ,
                            "PATH": f"{binary}:{os.environ['PATH']}",
                            "SOURCE_SHA": expected,
                            "EXPECTED_SOURCE_SHA": expected,
                            "HEAD_SHA": head,
                            "REMOTE_SHA": remote,
                        },
                        text=True,
                        capture_output=True,
                        check=False,
                    )
                    if case == "match":
                        self.assertEqual(result.returncode, 0, result.stderr)
                    else:
                        self.assertNotEqual(result.returncode, 0)

    def test_trusted_publishing_documents_exact_r_guarded_signing_dispatch(self) -> None:
        documentation = (ROOT / "docs/trusted-publishing.md").read_text()
        heading = "## Guarded protected library signing dispatch"
        self.assertIn(heading, documentation)
        section = documentation.split(heading, 1)[1]
        match = re.search(r"```sh\n(.*?)```", section, re.DOTALL)
        self.assertIsNotNone(match)
        script = match.group(1)
        self.assertIn('R="$(gh api "repos/$REPO/git/ref/heads/main" --jq \'.object.sha\')"', script)
        self.assertIn('[[ "$R" =~ ^[0-9a-f]{40}$ ]]', script)
        self.assertIn("contents/.release-please-manifest.json?ref=$R", script)
        dispatch = "gh workflow run library-release.yml"
        self.assertEqual(script.count(dispatch), 1)
        before_dispatch = script.split(dispatch, 1)[0]
        guard = '[[ "$remote_main" == "$R" ]]'
        self.assertIn(guard, before_dispatch)
        immediately_before_dispatch = before_dispatch.rsplit(guard, 1)[1]
        self.assertNotIn("gh api", immediately_before_dispatch)
        dispatch_command = script.split(dispatch, 1)[1]
        self.assertIn('-f expected_source_sha="$R"', dispatch_command)
        self.assertIn("-f update_major=false", dispatch_command)
        with tempfile.TemporaryDirectory() as tmp:
            procedure = Path(tmp) / "signing-dispatch.sh"
            procedure.write_text(script)
            checked = subprocess.run(["bash", "-n", str(procedure)], text=True, capture_output=True, check=False)
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def test_extension_ui_evidence_uses_the_finalizer_artifact_contract(self) -> None:
        extension = yaml.safe_load((WORKFLOWS / "release-extension.yml").read_text())
        uploads = [step for step in extension["jobs"]["ui"]["steps"] if str(step.get("uses", "")).startswith("actions/upload-artifact@")]
        names = [step["with"]["name"] for step in uploads]
        self.assertIn("artifact-extension-ui", names)
        release = yaml.safe_load((WORKFLOWS / "release.yml").read_text())
        downloads = [step for step in release["jobs"]["finalize"]["steps"] if str(step.get("uses", "")).startswith("actions/download-artifact@")]
        patterns = [step["with"]["pattern"] for step in downloads if "pattern" in step["with"]]
        self.assertTrue(any(fnmatch.fnmatch("artifact-extension-ui", pattern) for pattern in patterns))

    def test_release_please_contract_job_is_locked_and_non_publishing(self) -> None:
        data = yaml.safe_load((WORKFLOWS / "library-ci.yml").read_text())
        job = data["jobs"].get("release-please-contract")
        self.assertIsInstance(job, dict)
        self.assertNotIn("permissions", job)
        self.assertIn("release-please-contract", data["jobs"]["result"]["needs"])
        self.assertNotIn("secrets", job)
        text = yaml.safe_dump(job)
        for forbidden in ("pull_request_target", "create-github-app-token", "release-please-action", "upload-artifact", "packages: write", "id-token: write"):
            self.assertNotIn(forbidden, text)
        steps = job["steps"]
        checkout = next(step for step in steps if str(step.get("uses", "")).startswith("actions/checkout@"))
        self.assertEqual(checkout["uses"], "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1")
        self.assertEqual(checkout["with"]["ref"], "${{ job.workflow_sha }}")
        node = next(step for step in steps if str(step.get("uses", "")).startswith("actions/setup-node@"))
        self.assertEqual(node["uses"], "actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1")
        self.assertEqual(node["with"]["node-version"], "24.11.1")
        commands = [step.get("run", "") for step in steps]
        self.assertTrue(any("npm ci" in command and "--ignore-scripts" in command and "--no-audit" in command and "--no-fund" in command for command in commands))
        contract_command = next(command for command in commands if "make -C .hiroba/workflows test-release-please" in command)
        self.assertIn("PYTHON=python3", contract_command)
        package = json.loads((ROOT / "tests/release-please-contract/package.json").read_text())
        self.assertEqual(package["dependencies"]["release-please"], "17.6.0")
        lock = json.loads((ROOT / "tests/release-please-contract/package-lock.json").read_text())
        locked = lock["packages"]["node_modules/release-please"]
        self.assertEqual(locked["version"], "17.6.0")
        self.assertEqual(locked["resolved"], "https://registry.npmjs.org/release-please/-/release-please-17.6.0.tgz")
        self.assertEqual(locked["integrity"], "sha512-ItzkkEBeEbKsCrx7N1QlADrCahoONA4WPlsOinSnXTkqUBIWlHC6+S28VJ9PaHy7ZPSJwSQsRuDjI0/HL5G6hw==")
        for locked_package in lock["packages"].values():
            self.assertNotIn("git+", str(locked_package.get("resolved", "")))
        self.assertIn("test-release-please", (ROOT / "Makefile").read_text())

    def test_render_job_installs_actionlint_for_rendered_callers(self) -> None:
        data = yaml.safe_load((WORKFLOWS / "library-ci.yml").read_text())
        steps = data["jobs"]["render"]["steps"]
        self.assertTrue(any(str(step.get("uses", "")).startswith("actions/setup-go@") for step in steps))
        self.assertTrue(any("go install github.com/rhysd/actionlint/cmd/actionlint@v1.7.12" in str(step.get("run", "")) for step in steps))
        self.assertTrue(any("lint-rendered-workflows.sh" in str(step.get("run", "")) for step in steps))

    def test_shell_entrypoints_used_directly_by_workflows_are_executable(self) -> None:
        for name in ("lint-rendered-workflows.sh", "release-backend.sh"):
            with self.subTest(name=name):
                self.assertTrue(os.access(ROOT / "scripts" / name, os.X_OK), name)

    def test_filtered_release_selection_is_opt_in_and_push_and_library_stay_unfiltered(self) -> None:
        path = WORKFLOWS / "release-please.yml"
        workflow = yaml.safe_load(path.read_text())
        inputs = workflow.get("on", workflow.get(True, {}))["workflow_call"]["inputs"]
        self.assertEqual(inputs["component-path"], {"type": "string", "default": ""})
        steps = workflow["jobs"]["propose"]["steps"]
        by_id = {step.get("id"): step for step in steps if step.get("id")}
        self.assertIn("inputs.component-path == ''", by_id["select"]["if"])
        self.assertEqual(by_id["select"]["uses"], "googleapis/release-please-action@45996ed1f6d02564a971a2fa1b5860e934307cf7")
        self.assertNotIn("path", by_id["select"]["with"])
        filtered = by_id["select-filtered"]
        self.assertIn("inputs.component-path != ''", filtered["if"])
        self.assertIn("inputs.library-mode == false", filtered["if"])
        self.assertIn("reconcile-release-pr.py select", filtered["run"])
        self.assertIn("--component-path", filtered["run"])
        self.assertIn("release-selection.json", filtered["run"])
        for forbidden in ("--release-as", "--release-type", "--component ", "--dry-run"):
            self.assertNotIn(forbidden, filtered["run"])
        self.assertIn("component-path", by_id["gate"]["run"])
        self.assertIn("LIBRARY_MODE", by_id["gate"]["run"])

        commands = [step.get("run", "") for step in steps]
        install = next(command for command in commands if "npm ci" in command and "release-please-contract" in command)
        for option in ("--ignore-scripts", "--no-audit", "--no-fund"):
            self.assertIn(option, install)
        setup_node = next(step for step in steps if str(step.get("uses", "")).startswith("actions/setup-node@"))
        self.assertEqual(setup_node["uses"], "actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1")
        self.assertIn("inputs.component-path != ''", setup_node["if"])
        self.assertIn("--selector-evidence", by_id["resolve"]["run"])
        evidence = next(step for step in steps if "release-selection-evidence-" in str(step.get("with", {}).get("name", "")))
        self.assertEqual(evidence["with"]["path"], "${{ runner.temp }}/release-selection.json")
        self.assertEqual(evidence["with"]["if-no-files-found"], "error")

        caller_path = ROOT / "scaffold/.github/workflows/release-please.yml.template"
        caller = yaml.safe_load(caller_path.read_text())
        dispatch = caller.get("on", caller.get(True, {}))["workflow_dispatch"]["inputs"]["component-path"]
        self.assertEqual(dispatch["type"], "string")
        self.assertIs(dispatch["required"], True)
        self.assertNotIn("default", dispatch)
        self.assertEqual(caller["jobs"]["propose"]["with"]["component-path"], "${{ inputs.component-path }}")
        library = yaml.safe_load((WORKFLOWS / "library-release-please.yml").read_text())
        self.assertNotIn("component-path", library["jobs"]["propose"]["with"])

    def test_release_reconciliation_serializes_and_scopes_the_exact_app(self) -> None:
        path = WORKFLOWS / "release-please.yml"
        workflow = yaml.safe_load(path.read_text())
        self.assertIn("github.repository", workflow["concurrency"]["group"])
        self.assertIs(workflow["concurrency"]["cancel-in-progress"], False)
        steps = workflow["jobs"]["propose"]["steps"]
        app = next(step for step in steps if str(step.get("uses", "")).startswith("actions/create-github-app-token@"))
        self.assertEqual(app["with"]["app-id"], "${{ inputs.app-id }}")
        self.assertEqual(app["with"]["repositories"], "${{ github.event.repository.name }}")
        self.assertEqual(app["with"]["permission-contents"], "write")
        self.assertEqual(app["with"]["permission-pull-requests"], "write")
        verify = next(step for step in steps if step.get("id") == "app-contract")
        for fragment in ("5765894", "7k-hiroba-release-automation", "182107532", "steps.app.outputs.app-slug", "steps.app.outputs.installation-id"):
            self.assertIn(fragment, str(verify))
        for step in steps:
            if str(step.get("uses", "")).startswith("actions/checkout@"):
                self.assertIs(step["with"].get("persist-credentials"), False)
        self.assertNotIn("release-as", path.read_text())
        self.assertNotIn("next-version", path.read_text())

    def test_release_reconciliation_separates_tokenless_generation_from_transport(self) -> None:
        workflow = yaml.safe_load((WORKFLOWS / "release-please.yml").read_text())
        steps = workflow["jobs"]["propose"]["steps"]
        by_id = {step.get("id"): step for step in steps if step.get("id")}
        for step_id in ("resolve", "generate", "push", "verify"):
            self.assertIn(step_id, by_id)
            self.assertIn("inputs.library-mode == false", by_id[step_id]["if"])
            self.assertIn("reconcile-release-pr.py " + step_id, by_id[step_id]["run"])
        for step_id in ("generate", "verify"):
            env = yaml.safe_dump(by_id[step_id].get("env", {}))
            self.assertNotIn("TOKEN", env)
            self.assertNotIn("private-key", env)
        for step_id in ("resolve", "push"):
            self.assertEqual(by_id[step_id]["env"]["GH_TOKEN"], "${{ steps.app.outputs.token }}")
            self.assertEqual(by_id[step_id]["env"]["HIROBA_APP_TOKEN"], "${{ steps.app.outputs.token }}")
        sync = by_id["sync"]
        self.assertNotIn("GH_TOKEN", yaml.safe_dump(sync.get("env", {})))
        sync_push = by_id["sync-push"]
        for fragment in ("GIT_ASKPASS", "GIT_TERMINAL_PROMPT=0", "runner.temp", "trap", "git -C consumer push origin"):
            self.assertIn(fragment, sync_push["run"])
        self.assertIn("persist-credentials: false", (WORKFLOWS / "release-please.yml").read_text())
        order = [step.get("id") for step in steps]
        for earlier, later in (("sync", "preflight"), ("preflight", "select"), ("select", "resolve"), ("resolve", "generate"), ("generate", "push"), ("push", "verify")):
            self.assertLess(order.index(earlier), order.index(later))

    def test_release_please_derives_exact_checks_without_caller_overrides(self) -> None:
        path = WORKFLOWS / "release-please.yml"
        text = path.read_text()
        self.assertNotIn("--required-check", text)
        workflow = yaml.safe_load(text)
        steps = workflow["jobs"]["propose"]["steps"]
        by_id = {step.get("id"): step for step in steps if step.get("id")}
        derive = by_id["derive-checks"]
        self.assertIn("inputs.library-mode == false", derive["if"])
        for fragment in (
            "scripts/derive-required-checks.py", "--root consumer",
            "--producer-root .hiroba/workflows", "--expected-workflow-sha",
            "${{ job.workflow_sha }}", "required-checks.json",
        ):
            self.assertIn(fragment, derive["run"])
        environment = yaml.safe_dump(derive.get("env", {}))
        self.assertNotIn("TOKEN", environment)
        self.assertNotIn("private-key", environment)
        order = [step.get("id") for step in steps]
        self.assertLess(order.index("preflight"), order.index("derive-checks"))
        self.assertLess(order.index("derive-checks"), order.index("select"))
        evidence = by_id["derive-evidence"]
        self.assertTrue(str(evidence["uses"]).startswith("actions/upload-artifact@"))
        self.assertEqual(evidence["with"]["path"], "${{ runner.temp }}/required-checks.json")
        self.assertEqual(evidence["with"]["if-no-files-found"], "warn")
        self.assertIn("required-checks-", evidence["with"]["name"])

    def test_required_validate_lane_uses_the_complete_inventory_with_pinned_helm(self) -> None:
        path = WORKFLOWS / "validate-packages.yml"
        text = path.read_text()
        workflow = yaml.safe_load(text)
        steps = workflow["jobs"]["validate"]["steps"]
        commands = [step.get("run", "") for step in steps]
        self.assertTrue(any("reconcile-release-outputs.py" in command and "--check" in command for command in commands))
        self.assertTrue(any("install-ci-tools.sh helm" in command for command in commands))
        self.assertTrue(any(str(step.get("uses", "")).startswith("actions/cache@") for step in steps))
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        for forbidden in ("packages: write", "id-token: write", "attestations: write", "pull_request_target", "secrets: inherit"):
            self.assertNotIn(forbidden, text)

    def test_library_ci_runs_focused_reconciliation_with_checksum_verified_helm(self) -> None:
        workflow = yaml.safe_load((WORKFLOWS / "library-ci.yml").read_text())
        contract = workflow["jobs"]["release-please-contract"]
        text = yaml.safe_dump(contract)
        self.assertIn("install-ci-tools.sh helm", text)
        self.assertIn("actions/cache@", text)
        self.assertIn("test-reconciliation", text)
        self.assertNotIn("permissions", contract)
        makefile = (ROOT / "Makefile").read_text()
        self.assertIn("test_release_output_reconciliation", makefile)
        self.assertIn("test_release_pr_reconciliation", makefile)
        self.assertIn("test_chart_lifecycle_generation", makefile)

    def test_repository_workflows_pass_pin_policy(self) -> None:
        result = subprocess.run(["python3", str(ROOT / "scripts/check-workflow-pins.py"), "--root", str(ROOT)], text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
