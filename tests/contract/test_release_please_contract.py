from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

import yaml

from tests.unit import test_derive_required_checks as required_checks
from tests.unit import test_release_pr_reconciliation as release_pr
from tests.unit.test_release_metadata import tree_bytes, write_marked_versions
from tests.unit.test_validate_repository import make_valid_repo

ROOT = Path(__file__).resolve().parents[2]
PYTHON = ROOT / ".venv" / "bin" / "python"
if not PYTHON.exists():
    PYTHON = Path("python3")
SCRIPT = ROOT / "tests/release-please-contract/contract.js"
NEWER = "1" * 40
BOUNDARY = "2" * 40
OLDER = "3" * 40
CONTRACT_WORKFLOW_SHA = "98fa4598a4292e076c33a5d13996a3e99f7ffdb5"
CURRENT_WORKFLOW_SHA = "5ec8420c81f9102b6e42e1d9d61aff5eee158c4f"
ARGOCD_TAGS = {
    "chart-argocd-v0.1.0",
    "package-argocd-v1.3.0",
    "template-argocd-application-v0.1.0",
    "extension-v0.1.1",
    "package-observability-pack-v0.1.0",
    "ui-v0.3.0",
}

sys.path.insert(0, str(ROOT / "scripts"))
from lib.release_contract import release_tag  # noqa: E402


def load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def save_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def run_sync(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(PYTHON), str(ROOT / "scripts/sync-release-please-config.py"), "--root", str(root)],
        text=True,
        capture_output=True,
        check=False,
    )


def sync(root: Path) -> None:
    result = run_sync(root)
    if result.returncode:
        raise AssertionError(result.stdout + result.stderr)


def update_smoke(root: Path, chart_path: str) -> None:
    config_path = root / ".hiroba.yaml"
    config = load_yaml(config_path)
    config["smoke"]["targetComponent"] = chart_path
    config["observability"]["chart"] = chart_path
    save_yaml(config_path, config)
    suite_path = root / "tests/smoke/suite.yaml"
    suite = load_yaml(suite_path)
    suite["target"]["component"] = chart_path
    save_yaml(suite_path, suite)


def make_argocd(root: Path) -> None:
    make_valid_repo(root)
    (root / "packages/app").rename(root / "packages/argocd")
    shutil.rmtree(root / "packages/admission-example")
    (root / "templates/service").rename(root / "templates/argocd-application")
    (root / "charts/workflows-scaffold").rename(root / "charts/argocd")
    config_path = root / ".hiroba.yaml"
    config = load_yaml(config_path)
    config["app"] = "argocd"
    config["components"]["extension"]["version"] = "0.1.1"
    config["components"]["ui"]["version"] = "0.3.0"
    config["releaseComponents"] = {
        "charts/argocd": "chart-argocd",
        "packages/argocd": "package-argocd",
        "templates/argocd-application": "template-argocd-application",
        "packages/observability-pack": "package-observability-pack",
    }
    save_yaml(config_path, config)
    observability_path = root / "observability/observability.yaml"
    observability = load_yaml(observability_path)
    observability["app"] = "argocd"
    observability["folder"] = "argocd"
    observability["dashboards"][0]["uid"] = "argocd-overview"
    save_yaml(observability_path, observability)
    dashboard_path = root / "observability/dashboards/overview.json"
    dashboard = json.loads(dashboard_path.read_text())
    dashboard["uid"] = "argocd-overview"
    dashboard_path.write_text(json.dumps(dashboard))
    update_smoke(root, "charts/argocd")
    chart = load_yaml(root / "charts/argocd/Chart.yaml")
    chart["name"] = "argocd"
    save_yaml(root / "charts/argocd/Chart.yaml", chart)
    package_path = root / "packages/argocd/package.yaml"
    package_path.write_text(package_path.read_text().replace("version: 0.1.0", "version: 1.3.0"))
    template = load_yaml(root / "templates/argocd-application/template.yaml")
    template["name"] = "argocd-application"
    save_yaml(root / "templates/argocd-application/template.yaml", template)
    extension = root / "extension.yaml"
    extension.write_text(extension.read_text().replace("version: 0.1.0", "version: 0.1.1", 1))
    ui_package = root / "ui/package.json"
    ui_package.write_text(json.dumps({"name": "argocd-ui", "version": "0.3.0"}))
    write_marked_versions(root, backend="0.1.1", ui="0.3.0")
    sync(root)


def make_monitoring(root: Path) -> None:
    """Synthetic producer contract data; these are not real Monitoring versions."""
    make_valid_repo(root)
    (root / "packages/app").rename(root / "packages/monitoring-stack")
    shutil.rmtree(root / "packages/admission-example")
    shutil.rmtree(root / "templates")
    (root / "charts/workflows-scaffold").rename(root / "charts/monitoring")
    config_path = root / ".hiroba.yaml"
    config = load_yaml(config_path)
    config["app"] = "monitoring"
    config["components"].pop("extension")
    config["components"].pop("ui")
    config["releaseComponents"] = {
        "charts/monitoring": "chart-monitoring",
        "packages/monitoring-stack": "package-monitoring-stack",
        "packages/observability-pack": "package-observability-pack",
    }
    save_yaml(config_path, config)
    observability_path = root / "observability/observability.yaml"
    observability = load_yaml(observability_path)
    observability["app"] = "monitoring"
    observability["folder"] = "monitoring"
    observability["dashboards"][0]["uid"] = "monitoring-overview"
    save_yaml(observability_path, observability)
    dashboard_path = root / "observability/dashboards/overview.json"
    dashboard = json.loads(dashboard_path.read_text())
    dashboard["uid"] = "monitoring-overview"
    dashboard_path.write_text(json.dumps(dashboard))
    update_smoke(root, "charts/monitoring")
    chart = load_yaml(root / "charts/monitoring/Chart.yaml")
    chart["name"] = "monitoring"
    save_yaml(root / "charts/monitoring/Chart.yaml", chart)
    for relative, version in (("packages/monitoring-stack/package.yaml", "0.2.0"), ("packages/observability-pack/package.yaml", "0.3.0")):
        path = root / relative
        path.write_text(path.read_text().replace("version: 0.1.0", f"version: {version}"))
    sync(root)


def add_chart_lifecycle(root: Path, chart_path: str) -> None:
    chart = root / chart_path
    fixture = root / "tests/chart-lifecycle/argocd"
    previous = fixture / "previous-chart"
    shutil.copytree(chart, previous)
    previous_chart = load_yaml(previous / "Chart.yaml")
    previous_chart["version"] = "0.0.9"
    save_yaml(previous / "Chart.yaml", previous_chart)
    (chart / "templates").mkdir(exist_ok=True)
    (chart / "templates/configmap.yaml").write_text(
        "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: {{ .Release.Name }}-selected\ndata:\n  phase: current\n"
    )
    (chart / "ci").mkdir(exist_ok=True)
    (chart / "ci/kind-values.yaml").write_text("{}\n")
    assertion = fixture / "assert.sh"
    assertion.write_text("#!/usr/bin/env bash\nexit 0\n")
    assertion.chmod(0o755)
    declaration = {
        "schema": "inari.chart-test.v1",
        "install": {"timeout": "5m", "values": [f"{chart_path}/ci/kind-values.yaml"]},
        "upgrade": {
            "previousPackage": "tests/chart-lifecycle/argocd/previous.tgz",
            "currentPackage": "tests/chart-lifecycle/argocd/current.tgz",
            "timeout": "5m",
            "assertions": "tests/chart-lifecycle/argocd/assert.sh",
            "generation": {
                "previousSource": "tests/chart-lifecycle/argocd/previous-chart",
                "provenance": "tests/chart-lifecycle/argocd/provenance.json",
            },
        },
    }
    save_yaml(chart / "ci/test.yaml", declaration)


def run_inventory(root: Path, workflow_sha: str, *, check: bool = False) -> subprocess.CompletedProcess[str]:
    pins = json.loads((ROOT / "pins/stack-testing.json").read_text())
    workspace = Path(os.environ.get("GITHUB_WORKSPACE", ROOT))
    archive = workspace / ".hiroba-cache" / f"helm-{pins['tools']['helm']['sha256']}.archive"
    helm = Path(os.environ.get("HELM", shutil.which("helm") or "/opt/bin/helm"))
    if not archive.is_file():
        raise AssertionError("run install-ci-tools.sh helm before the hermetic release-please contract")
    command = [
        str(PYTHON), str(ROOT / "scripts/reconcile-release-outputs.py"), "--root", str(root),
        "--workflow-sha", workflow_sha, "--helm", str(helm), "--helm-archive", str(archive),
    ]
    if check:
        command.append("--check")
    env = {key: value for key, value in os.environ.items() if key not in {"GH_TOKEN", "GITHUB_TOKEN"}}
    return subprocess.run(command, text=True, capture_output=True, check=False, env=env, timeout=90)


def materialize_selected_changes(root: Path, changes: dict) -> None:
    for name, change in changes.items():
        path = Path(name)
        if path.is_absolute() or ".." in path.parts:
            raise AssertionError(f"unsafe release-please path: {name}")
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(change["content"])


def commit_all(root: Path, message: str) -> str:
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "commit", "-m", message], check=True, capture_output=True)
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()


def enable_monitoring_stack(root: Path) -> None:
    config_path = root / ".hiroba.yaml"
    config = load_yaml(config_path)
    config["archetype"] = "stack"
    config["stackTest"] = {"path": "tests/stack"}
    save_yaml(config_path, config)
    suite = {
        "schema": "inari.stack-test.v1", "setupProfiles": ["kro"],
        "covers": ["charts/monitoring", "packages/observability-pack"],
        "install": {"script": "install.sh", "timeout": "5m"},
        "upgrade": {"script": "upgrade.sh", "timeout": "5m"}, "diagnostics": "diagnostics.sh",
    }
    save_yaml(root / "tests/stack/suite.yaml", suite)
    for name in ("install.sh", "upgrade.sh", "diagnostics.sh"):
        path = root / "tests/stack" / name
        path.write_text("#!/usr/bin/env bash\nexit 0\n")
        path.chmod(0o755)


class ReleasePleaseContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def commits(self, root: Path) -> list[dict]:
        config = json.loads((root / "release-please-config.json").read_text())
        files = []
        for package in config["packages"]:
            if package == "extension":
                files.append("extension/internal/extplugin/version.go")
            elif package == "ui":
                files.append("ui/src/index.tsx")
            else:
                files.append(f"{package}/CHANGELOG.md")
        return [
            {"sha": NEWER, "message": "fix: newer-release-change", "files": files},
            {"sha": BOUNDARY, "message": "fix: boundary-release-change", "files": files},
            {"sha": OLDER, "message": "fix: older-release-change", "files": files},
        ]

    def run_contract(
        self,
        root: Path,
        *,
        tags: list[dict] | None = None,
        mutate=None,
        branches: list[str] | None = None,
        commits: list[dict] | None = None,
        path: str | None = None,
        component: str | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], dict | None]:
        if mutate:
            mutate(root)
        if branches is not None:
            scenario = {"branches": branches}
        else:
            scenario = {"root": str(root), "tags": tags or [], "commits": commits if commits is not None else self.commits(root)}
            if path is not None:
                scenario["path"] = path
            if component is not None:
                scenario["component"] = component
        scenario_path = self.base / f"scenario-{len(list(self.base.glob('scenario-*.json')))}.json"
        scenario_path.write_text(json.dumps(scenario))
        env = {key: value for key, value in os.environ.items() if key not in {"GH_TOKEN", "GITHUB_TOKEN"}}
        result = subprocess.run(
            ["node", str(SCRIPT), str(scenario_path)],
            text=True,
            capture_output=True,
            check=False,
            env=env,
            timeout=45,
        )
        if result.returncode:
            return result, None
        return result, json.loads(result.stdout.strip().splitlines()[-1])

    def validate_tags(self, payload: dict, expected: set[str]) -> None:
        self.assertEqual(payload["version"], "17.6.0")
        self.assertEqual(set(payload["lookups"]), expected)
        self.assertEqual(len(payload["lookups"]), len(expected))
        self.assertEqual(len(payload["pullRequests"]), 1)
        self.assertNotIn("-vv", " ".join(payload["lookups"]))

    def validate_history(self, payload: dict, expected: set[str]) -> None:
        self.validate_tags(payload, expected)
        self.assertEqual(payload["history"], [NEWER, BOUNDARY])
        self.assertEqual(len(payload["candidateCommits"]), len(expected))
        for path, candidates in payload["candidateCommits"].items():
            self.assertEqual(candidates, [NEWER], path)
        body = payload["pullRequests"][0]["body"]
        self.assertIn("newer-release-change", body)
        self.assertNotIn("boundary-release-change", body)
        self.assertNotIn("older-release-change", body)

    def validate_extension_change(self, payload: dict) -> None:
        change = payload["changes"]["extension.yaml"]
        original = change["originalContent"]
        updated = change["content"]
        self.assertIn("x-release-please-version", original)
        self.assertIn("x-release-please-version", updated)
        before = original.splitlines(keepends=True)
        after = updated.splitlines(keepends=True)
        self.assertEqual(len(before), len(after))
        changed = [index for index, (left, right) in enumerate(zip(before, after)) if left != right]
        self.assertEqual(len(changed), 1)
        self.assertIn("version: 0.1.1", before[changed[0]])
        self.assertNotEqual(before[changed[0]], after[changed[0]])
        self.assertNotIn("\r\n", updated)

    def test_argocd_exact_tags_and_lf_generic_update(self) -> None:
        root = self.base / "argocd"
        make_argocd(root)
        _, payload = self.run_contract(root)
        self.validate_tags(payload, ARGOCD_TAGS)
        self.validate_extension_change(payload)
        config = json.loads((root / "release-please-config.json").read_text())
        self.assertNotIn("plugins", config)
        for package in config["packages"].values():
            self.assertNotIn("release-as", package)
            self.assertIs(package["include-v-in-tag"], False)
        subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
        plan = subprocess.run(
            [str(PYTHON), str(ROOT / "scripts/prepare-release-plan.py"), "--root", str(root), "--source-sha", "a" * 40, "--rehearsal"],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(plan.returncode, 0, plan.stdout + plan.stderr)
        components = json.loads(plan.stdout)["publishComponents"]
        plan_tags = {
            release_tag(component)
            for component in components
            if component["kind"] != "smoke" or component.get("fixtureOnly")
        }
        self.assertEqual(plan_tags, ARGOCD_TAGS)

    def test_existing_single_v_history_stops_at_exact_boundary(self) -> None:
        root = self.base / "history"
        make_argocd(root)
        tags = [{"name": tag, "sha": BOUNDARY} for tag in sorted(ARGOCD_TAGS)]
        _, payload = self.run_contract(root, tags=tags)
        self.validate_history(payload, ARGOCD_TAGS)

    def test_monitoring_and_real_nonplugin_exact_tags(self) -> None:
        monitoring = self.base / "monitoring"
        make_monitoring(monitoring)
        _, payload = self.run_contract(monitoring)
        self.validate_tags(payload, {
            "chart-monitoring-v0.1.0",
            "package-monitoring-stack-v0.2.0",
            "package-observability-pack-v0.3.0",
        })
        nonplugin = ROOT / "tests/fixtures/non-plugin-runtime"
        _, payload = self.run_contract(nonplugin)
        self.validate_tags(payload, {
            "hiroba-nonplugin-smoke-v0.1.0",
            "hiroba-nonplugin-package-v0.1.0",
        })

    def test_monitoring_manifest_path_filters_chart_but_component_does_not(self) -> None:
        expected_paths = {
            "charts/monitoring", "packages/monitoring-stack", "packages/observability-pack",
        }

        def manifest_delta(payload: dict) -> list[str]:
            change = payload["changes"][".release-please-manifest.json"]
            before = json.loads(change["originalContent"])
            after = json.loads(change["content"])
            return [path for path in before if before[path] != after[path]]

        filtered_root = self.base / "monitoring-filtered-path"
        make_monitoring(filtered_root)
        result, filtered = self.run_contract(filtered_root, path="charts/monitoring")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(filtered["version"], "17.6.0")
        self.assertEqual(set(filtered["candidateCommits"]), {"charts/monitoring"})
        self.assertEqual(manifest_delta(filtered), ["charts/monitoring"])
        self.assertEqual(set(filtered["changes"]), {
            ".release-please-manifest.json", "charts/monitoring/CHANGELOG.md", "charts/monitoring/Chart.yaml",
        })
        selected = json.loads(filtered["changes"][".release-please-manifest.json"]["content"])
        self.assertEqual(selected["charts/monitoring"], "0.1.1")
        self.assertEqual(selected["packages/monitoring-stack"], "0.2.0")
        self.assertEqual(selected["packages/observability-pack"], "0.3.0")

        for case, options in (("unfiltered", {}), ("component-only", {"component": "chart-monitoring"})):
            with self.subTest(case=case):
                root = self.base / f"monitoring-{case}"
                make_monitoring(root)
                result, payload = self.run_contract(root, **options)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(set(payload["candidateCommits"]), expected_paths)
                self.assertEqual(set(manifest_delta(payload)), expected_paths)

    def test_componentless_controls_expose_v_and_bare_version(self) -> None:
        root = self.base / "componentless"
        shutil.copytree(ROOT / "tests/fixtures/non-plugin-runtime", root)

        def componentless(target: Path, include_v: bool) -> None:
            path = target / "release-please-config.json"
            config = json.loads(path.read_text())
            for package in config["packages"].values():
                package.pop("component", None)
                package.pop("include-v-in-tag", None)
                if not include_v:
                    package["include-v-in-tag"] = False
            path.write_text(json.dumps(config))

        _, payload = self.run_contract(root, mutate=lambda target: componentless(target, True))
        self.assertEqual(set(payload["lookups"]), {"v0.1.0"})
        self.assertNotIn("0.1.0", payload["lookups"])
        _, payload = self.run_contract(root, mutate=lambda target: componentless(target, False))
        self.assertEqual(set(payload["lookups"]), {"0.1.0"})
        with self.assertRaises(AssertionError):
            self.validate_tags(payload, {"hiroba-nonplugin-smoke-v0.1.0", "hiroba-nonplugin-package-v0.1.0"})

    def test_invalid_path_components_and_double_v_fail_validation(self) -> None:
        cases = ("parent-path", "missing-extension", "wrong-ui", "double-v")
        for case in cases:
            with self.subTest(case=case):
                root = self.base / case
                make_argocd(root)

                def mutate(target: Path, selected: str = case) -> None:
                    path = target / "release-please-config.json"
                    config = json.loads(path.read_text())
                    if selected == "parent-path":
                        config["packages"]["extension"]["extra-files"][0] = "../extension.yaml"
                    elif selected == "missing-extension":
                        config["packages"]["extension"].pop("component")
                    elif selected == "wrong-ui":
                        config["packages"]["ui"]["component"] = "ext-argocd-ui"
                    else:
                        for package in config["packages"].values():
                            package["include-v-in-tag"] = True
                    path.write_text(json.dumps(config))

                result, payload = self.run_contract(root, mutate=mutate)
                if case == "parent-path":
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("illegal pathing characters in path: extension/../extension.yaml", result.stderr)
                    continue
                self.assertEqual(result.returncode, 0, result.stderr)
                with self.assertRaises(AssertionError):
                    self.validate_tags(payload, ARGOCD_TAGS)
                if case == "double-v":
                    self.assertIn("chart-argocd-vv0.1.0", payload["lookups"])

    def test_double_v_only_history_is_not_recognized(self) -> None:
        root = self.base / "wrong-history"
        make_argocd(root)
        wrong = sorted(tag.replace("-v", "-vv") for tag in ARGOCD_TAGS)
        _, payload = self.run_contract(root, tags=[{"name": tag, "sha": BOUNDARY} for tag in wrong])
        self.assertEqual(payload["history"], [NEWER, BOUNDARY, OLDER])
        with self.assertRaises(AssertionError):
            self.validate_history(payload, ARGOCD_TAGS)

    def test_missing_root_marker_fails_production_sync_without_writes(self) -> None:
        root = self.base / "missing-marker"
        make_argocd(root)
        path = root / "extension.yaml"
        path.write_text(path.read_text().replace(" # x-release-please-version", ""))
        before = tree_bytes(root)
        result = run_sync(root)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("x-release-please-version", result.stdout + result.stderr)
        self.assertEqual(tree_bytes(root), before)

    def test_crlf_generic_update_is_explicitly_normalized(self) -> None:
        root = self.base / "crlf"
        make_argocd(root)
        path = root / "extension.yaml"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        result, payload = self.run_contract(root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        change = payload["changes"]["extension.yaml"]
        self.assertIn("x-release-please-version", change["originalContent"])
        self.assertIn("x-release-please-version", change["content"])
        self.assertNotEqual(change["originalContent"], change["content"])
        self.assertNotIn("\r\n", change["content"])

    def test_real_api_selection_shape_resolve_and_tokenless_generate(self) -> None:
        root = self.base / "api-selection-resolve-generate"
        make_valid_repo(root)
        release_pr.add_full_callers(root, CONTRACT_WORKFLOW_SHA)
        for script in ("sync-release-please-config.py", "build-indexes.py", "render-observability.py"):
            result = subprocess.run(
                [str(PYTHON), str(ROOT / "scripts" / script), "--root", str(root)],
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result, payload = self.run_contract(root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(payload["version"], "17.6.0")
        self.assertEqual(len(payload["pullRequests"]), 1)

        release_pr.git(root, "init", "-q", "-b", "main")
        release_pr.git(root, "config", "user.name", "Reviewer")
        release_pr.git(root, "config", "user.email", "reviewer@example.com")
        base = commit_all(root, "chore: reviewed base")
        remote = self.base / "api-selection-remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, capture_output=True)
        release_pr.git(root, "remote", "add", "origin", str(remote))
        release_pr.git(root, "push", "origin", "main")
        release_pr.git(root, "checkout", "-q", "-b", release_pr.CANONICAL_BRANCH)
        materialize_selected_changes(root, payload["changes"])
        selection = release_pr.commit(root, "chore: release main", api_selection=True)
        release_pr.git(root, "push", "origin", release_pr.CANONICAL_BRANCH)

        repository = "7K-Hiroba/workflows"
        pr = {
            "number": 61, "state": "open", "draft": False, "baseRef": "main", "baseSha": base,
            "headRef": release_pr.CANONICAL_BRANCH, "headSha": selection,
            "headRepository": repository, "author": release_pr.APP_NAME, "repository": repository,
        }
        transport = release_pr.FakeTransport(remote, pr, repository=repository)
        module = release_pr.load_module()
        binding = module.resolve_release_pr(
            transport, root, repository=repository, expected_base=base, action_pr_number=61,
            selection_sha=selection, app=release_pr.APP,
            workflow_sha=CONTRACT_WORKFLOW_SHA,
            run_id="46309723467", run_attempt="1",
        )
        self.assertEqual(binding["schema"], release_pr.BINDING_SCHEMA)
        self.assertEqual(binding["requiredContexts"], sorted(release_pr.REQUIRED))
        derivation = binding["requiredCheckDerivation"]
        self.assertEqual(derivation["schema"], "inari.required-checks.v1")
        self.assertEqual(derivation["producerWorkflowSha"], CONTRACT_WORKFLOW_SHA)
        self.assertEqual(derivation["requiredContexts"], sorted(release_pr.REQUIRED))
        self.assertEqual(derivation["matchedRuleset"], {
            "id": 28104680, "name": "main-protected", "enforcement": "active", "strict": True,
        })
        self.assertEqual(derivation["capabilities"], [
            "chart", "compat", "extension", "observability", "packages", "smoke", "ui", "validate",
        ])
        self.assertEqual(
            {(item["reusableWorkflow"], item["callerJob"]) for item in derivation["callers"]},
            {
                ("validate-packages.yml", "validate"), ("test-packages.yml", "test"),
                ("test-observability.yml", "test"), ("ci-go-extension.yml", "go"),
                ("ci-ui-extension.yml", "ui"), ("ci-chart.yml", "chart"),
                ("compat-check.yml", "compat"), ("test-runtime-smoke.yml", "smoke"),
            },
        )
        self.assertEqual(derivation["directJobs"], [])
        self.assertEqual(binding["selectionProof"], release_pr.selection_proof(selection))
        self.assertEqual(binding["baseSha"], base)
        self.assertEqual(binding["headSha"], selection)
        self.assertEqual(transport.commit_proof_calls, [selection])

        original = module.OUTPUTS.reconcile

        def tokenless_generation(*args, **kwargs):
            for name in module.TOKEN_VARIABLES:
                self.assertNotIn(name, os.environ)
            return original(*args, **kwargs)

        previous = {name: os.environ.get(name) for name in module.TOKEN_VARIABLES}
        for name in module.TOKEN_VARIABLES:
            os.environ[name] = "forbidden-contract-generation-token"
        module.OUTPUTS.reconcile = tokenless_generation
        try:
            candidate = module.generate_candidate(root, binding)
            historical = module.generate_candidate(root, {
                **binding, "headSha": candidate["headSha"], "selectionSha": "", "actionPrNumber": None,
            })
        finally:
            module.OUTPUTS.reconcile = original
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

        self.assertEqual(candidate["status"], "commit-created")
        self.assertTrue(candidate["changedPaths"])
        self.assertEqual(candidate["selectionProof"], binding["selectionProof"])
        self.assertEqual(candidate["selectedVersions"], json.loads((root / ".release-please-manifest.json").read_text()))
        self.assertEqual(
            release_pr.git(root, "show", "-s", "--format=%P", candidate["headSha"]).split(), [selection],
        )
        self.assertEqual(
            release_pr.git(root, "show", "-s", "--format=%an%n%ae%n%cn%n%ce", candidate["headSha"]).splitlines(),
            [release_pr.APP_NAME, release_pr.APP_EMAIL, release_pr.APP_NAME, release_pr.APP_EMAIL],
        )
        self.assertEqual(historical["status"], "no-op")
        self.assertEqual(historical["headSha"], candidate["headSha"])
        self.assertEqual(historical["changedPaths"], [])
        self.assertEqual(transport.commit_proof_calls, [selection])
        self.assertEqual(transport.push_count, 0)
        self.assertEqual(
            release_pr.git(remote, "rev-parse", "refs/heads/" + release_pr.CANONICAL_BRANCH), selection,
        )

    def test_filtered_chart_only_selection_canonical_noop_readback_and_history(self) -> None:
        root = self.base / "filtered-chart-noop"
        make_monitoring(root)
        enable_monitoring_stack(root)
        for relative, current, selected in (
            ("packages/monitoring-stack/package.yaml", "0.2.0", "1.3.0"),
            ("packages/observability-pack/package.yaml", "0.3.0", "0.1.0"),
        ):
            path = root / relative
            path.write_text(path.read_text().replace(f"version: {current}", f"version: {selected}"))
        sync(root)
        required_checks.add_monitoring_callers(root, CURRENT_WORKFLOW_SHA)
        for script in ("build-indexes.py", "render-observability.py"):
            generated = subprocess.run(
                [str(PYTHON), str(ROOT / "scripts" / script), "--root", str(root)],
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(generated.returncode, 0, generated.stdout + generated.stderr)

        result, payload = self.run_contract(root, path="charts/monitoring", commits=[
            {"sha": NEWER, "message": "fix: selected monitoring chart", "files": ["charts/monitoring/CHANGELOG.md"]},
            {"sha": BOUNDARY, "message": "feat: unselected monitoring stack", "files": ["packages/monitoring-stack/CHANGELOG.md"]},
            {"sha": OLDER, "message": "fix: unselected observability pack", "files": ["packages/observability-pack/CHANGELOG.md"]},
        ])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(set(payload["changes"]), {
            ".release-please-manifest.json", "charts/monitoring/CHANGELOG.md", "charts/monitoring/Chart.yaml",
        })

        release_pr.git(root, "init", "-q", "-b", "main")
        release_pr.git(root, "config", "user.name", "Reviewer")
        release_pr.git(root, "config", "user.email", "reviewer@example.com")
        base = commit_all(root, "chore: reviewed filtered monitoring base")
        remote = self.base / "filtered-chart-remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, capture_output=True)
        release_pr.git(root, "remote", "add", "origin", str(remote))
        release_pr.git(root, "push", "origin", "main")
        release_pr.git(root, "checkout", "-q", "-b", release_pr.CANONICAL_BRANCH)
        materialize_selected_changes(root, payload["changes"])
        selection = release_pr.commit(root, "chore: release main", api_selection=True)
        release_pr.git(root, "push", "origin", release_pr.CANONICAL_BRANCH)
        selected = json.loads((root / ".release-please-manifest.json").read_text())
        self.assertEqual(selected, {
            "charts/monitoring": "0.1.1",
            "packages/monitoring-stack": "1.3.0",
            "packages/observability-pack": "0.1.0",
        })

        repository = "7K-Hiroba/monitoring"
        pr = {
            "number": 117, "state": "open", "draft": False, "baseRef": "main", "baseSha": base,
            "headRef": release_pr.CANONICAL_BRANCH, "headSha": selection,
            "headRepository": repository, "author": release_pr.APP_NAME, "repository": repository,
        }
        transport = release_pr.FakeTransport(remote, pr, repository=repository)
        transport.contexts = set(required_checks.MONITORING)
        module = release_pr.load_module()

        def revision_bytes(revision: str, path: str) -> bytes:
            return subprocess.check_output(["git", "-C", str(root), "show", f"{revision}:{path}"])

        selector = {
            "schema": "inari.release-pr-selector.v1", "repository": repository,
            "baseSha": base, "workflowSha": CURRENT_WORKFLOW_SHA, "runId": "46500000000", "runAttempt": "1",
            "componentPath": "charts/monitoring", "cliVersion": "17.6.0",
            "packageIntegrity": "sha512-ItzkkEBeEbKsCrx7N1QlADrCahoONA4WPlsOinSnXTkqUBIWlHC6+S28VJ9PaHy7ZPSJwSQsRuDjI0/HL5G6hw==",
            "cliSha256": "sha256:" + "1" * 64,
            "configSha256": "sha256:" + hashlib.sha256(revision_bytes(base, "release-please-config.json")).hexdigest(),
            "manifestSha256": "sha256:" + hashlib.sha256(revision_bytes(base, ".release-please-manifest.json")).hexdigest(),
            "actionPrNumber": 117, "selectionSha": selection,
            "selectionProof": release_pr.selection_proof(selection),
            "changedPaths": sorted(payload["changes"]), "selectedVersions": selected,
        }
        binding = module.resolve_release_pr(
            transport, root, repository=repository, expected_base=base, action_pr_number=117,
            selection_sha=selection, component_path="charts/monitoring", selector=selector,
            app=release_pr.APP, workflow_sha=CURRENT_WORKFLOW_SHA, run_id="46500000000", run_attempt="1",
        )
        source = self.base / "filtered-chart-binding.json"
        candidate_output = self.base / "filtered-chart-candidate.json"
        pushed_output = self.base / "filtered-chart-pushed.json"
        verified_output = self.base / "filtered-chart-verified.json"
        release_pr.write_json(source, binding)
        env = os.environ.copy()
        for name in module.TOKEN_VARIABLES:
            env[name] = "forbidden-filtered-generation-token"
        generated = release_pr.run_cli("generate", root, source, candidate_output, env=env)
        self.assertEqual(generated.returncode, 0, generated.stdout + generated.stderr)
        candidate = json.loads(candidate_output.read_text())
        self.assertEqual(candidate["status"], "no-op")
        self.assertTrue(candidate["current"])
        self.assertEqual(candidate["headSha"], selection)
        self.assertEqual(candidate["changedPaths"], [])
        self.assertEqual(candidate["selector"], selector)
        self.assertEqual(transport.push_count, 0)

        pushed = module.push_candidate(transport, root, candidate)
        self.assertEqual(pushed["status"], "no-op")
        self.assertTrue(pushed["current"])
        self.assertEqual(transport.push_count, 0)
        release_pr.write_json(pushed_output, pushed)
        verified_result = release_pr.run_cli("verify", root, pushed_output, verified_output, env=env)
        self.assertEqual(verified_result.returncode, 0, verified_result.stdout + verified_result.stderr)
        verified = json.loads(verified_output.read_text())
        self.assertEqual(verified["check"], "passed")
        self.assertEqual(verified["readback"], "passed")
        self.assertTrue(verified["current"])
        self.assertEqual(verified["headSha"], selection)

        historical = module.generate_candidate(root, binding)
        self.assertEqual(historical["status"], "no-op")
        self.assertTrue(historical["current"])
        self.assertEqual(historical["headSha"], selection)
        self.assertEqual(historical["changedPaths"], [])
        self.assertEqual(transport.push_count, 0)
        self.assertEqual(transport.commit_proof_calls, [selection])
        self.assertEqual(release_pr.git(remote, "rev-parse", "refs/heads/" + release_pr.CANONICAL_BRANCH), selection)

    def test_monitoring_cli_generate_push_verify_and_historical_noop(self) -> None:
        root = self.base / "monitoring-cli-flow"
        make_monitoring(root)
        enable_monitoring_stack(root)
        for relative, current, selected in (
            ("packages/monitoring-stack/package.yaml", "0.2.0", "1.3.0"),
            ("packages/observability-pack/package.yaml", "0.3.0", "0.1.0"),
        ):
            path = root / relative
            path.write_text(path.read_text().replace(f"version: {current}", f"version: {selected}"))
        sync(root)
        required_checks.add_monitoring_callers(root, CURRENT_WORKFLOW_SHA)
        for script in ("build-indexes.py", "render-observability.py"):
            generated = subprocess.run(
                [str(PYTHON), str(ROOT / "scripts" / script), "--root", str(root)],
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(generated.returncode, 0, generated.stdout + generated.stderr)

        result, payload = self.run_contract(root, commits=[
            {"sha": NEWER, "message": "fix: selected monitoring chart", "files": ["charts/monitoring/CHANGELOG.md"]},
            {
                "sha": BOUNDARY, "message": "feat: selected monitoring stack",
                "files": ["packages/monitoring-stack/CHANGELOG.md"],
            },
            {
                "sha": OLDER, "message": "fix: selected observability pack",
                "files": ["packages/observability-pack/CHANGELOG.md"],
            },
        ])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(payload["version"], "17.6.0")
        self.assertEqual(len(payload["pullRequests"]), 1)

        release_pr.git(root, "init", "-q", "-b", "main")
        release_pr.git(root, "config", "user.name", "Reviewer")
        release_pr.git(root, "config", "user.email", "reviewer@example.com")
        base = commit_all(root, "chore: reviewed monitoring base")
        remote = self.base / "monitoring-cli-remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, capture_output=True)
        release_pr.git(root, "remote", "add", "origin", str(remote))
        release_pr.git(root, "push", "origin", "main")
        release_pr.git(root, "checkout", "-q", "-b", release_pr.CANONICAL_BRANCH)
        materialize_selected_changes(root, payload["changes"])
        selection = release_pr.commit(root, "chore: release main", api_selection=True)
        release_pr.git(root, "push", "origin", release_pr.CANONICAL_BRANCH)
        selected = json.loads((root / ".release-please-manifest.json").read_text())
        self.assertEqual(selected, {
            "charts/monitoring": "0.1.1",
            "packages/monitoring-stack": "1.4.0",
            "packages/observability-pack": "0.1.1",
        })

        repository = "7K-Hiroba/monitoring"
        pr = {
            "number": 17, "state": "open", "draft": False, "baseRef": "main", "baseSha": base,
            "headRef": release_pr.CANONICAL_BRANCH, "headSha": selection,
            "headRepository": repository, "author": release_pr.APP_NAME, "repository": repository,
        }
        transport = release_pr.FakeTransport(remote, pr, repository=repository)
        transport.contexts = set(required_checks.MONITORING)
        module = release_pr.load_module()
        binding = module.resolve_release_pr(
            transport, root, repository=repository, expected_base=base, action_pr_number=17,
            selection_sha="", app=release_pr.APP, workflow_sha=CURRENT_WORKFLOW_SHA,
            run_id="46488215517", run_attempt="3",
        )
        self.assertEqual(binding["selectionProof"], release_pr.selection_proof(selection))
        self.assertEqual(binding["selectionSha"], "")
        self.assertEqual(binding["actionPrNumber"], 17)
        self.assertIs(type(binding["actionPrNumber"]), int)
        self.assertEqual(binding["requiredContexts"], sorted(required_checks.MONITORING))
        self.assertEqual(binding["tokenScope"], {
            "repository": repository, "permissions": {"contents": "write", "pull-requests": "write"},
        })
        derivation = binding["requiredCheckDerivation"]
        self.assertEqual(derivation["schema"], "inari.required-checks.v1")
        self.assertEqual(derivation["producerWorkflowSha"], CURRENT_WORKFLOW_SHA)
        self.assertEqual(derivation["requiredContexts"], sorted(required_checks.MONITORING))
        self.assertEqual(derivation["matchedRuleset"], {
            "id": 28104680, "name": "main-protected", "enforcement": "active", "strict": True,
        })
        self.assertEqual([item["context"] for item in derivation["directJobs"]], ["components"])
        self.assertEqual(
            {(item["reusableWorkflow"], item["callerJob"]) for item in derivation["callers"]},
            {
                ("validate-packages.yml", "validate"), ("test-packages.yml", "test"),
                ("test-observability.yml", "test"), ("ci-chart.yml", "chart"),
                ("test-runtime-smoke.yml", "smoke"), ("test-stack.yml", "integration"),
            },
        )

        source = self.base / "monitoring-binding.json"
        candidate_output = self.base / "monitoring-candidate.json"
        release_pr.write_json(source, binding)
        env = os.environ.copy()
        for name in module.TOKEN_VARIABLES:
            env[name] = "forbidden-monitoring-generation-token"
        generated = release_pr.run_cli("generate", root, source, candidate_output, env=env)
        self.assertTrue(candidate_output.is_file(), generated.stdout + generated.stderr)
        candidate = json.loads(candidate_output.read_text(encoding="utf-8"))
        self.assertEqual(candidate["status"], "commit-created")
        self.assertFalse(candidate["current"])
        self.assertEqual(candidate["changedPaths"], ["catalog.yaml"])
        self.assertEqual(candidate["selectedVersions"], selected)
        self.assertEqual(candidate["selectionProof"], binding["selectionProof"])
        self.assertEqual(candidate["runId"], "46488215517")
        self.assertEqual(candidate["runAttempt"], "3")
        self.assertEqual(
            release_pr.git(root, "show", "-s", "--format=%P", candidate["headSha"]).split(), [selection],
        )
        self.assertEqual(transport.push_count, 0)
        self.assertEqual(
            release_pr.git(remote, "rev-parse", "refs/heads/" + release_pr.CANONICAL_BRANCH), selection,
        )
        # The workflow uses set -e: this CLI status is the gate that must reach the real push.
        self.assertEqual(generated.returncode, 0, generated.stdout + generated.stderr)

        pushed_output = self.base / "monitoring-pushed.json"
        verified_output = self.base / "monitoring-verified.json"
        historical_source = self.base / "monitoring-historical-binding.json"
        historical_output = self.base / "monitoring-historical-noop.json"
        previous = {name: os.environ.get(name) for name in module.TOKEN_VARIABLES}
        os.environ["GH_TOKEN"] = "local-monitoring-app-token"
        os.environ["HIROBA_APP_TOKEN"] = "local-monitoring-app-token"
        transport.pr_readbacks = [{"headSha": selection}]
        transport.remote_readbacks = {release_pr.CANONICAL_BRANCH: [selection]}
        clock = release_pr.FakeClock()
        try:
            push_status, push_stdout, push_stderr = release_pr.invoke_main(
                module,
                "push", "--repo", str(root), "--input", str(candidate_output), "--output", str(pushed_output),
                transport=transport, clock=clock,
            )
            self.assertEqual(push_status, 0, push_stdout + push_stderr)
            pushed = json.loads(pushed_output.read_text(encoding="utf-8"))
            self.assertEqual(pushed["status"], "reconciled")
            self.assertTrue(pushed["current"])
            self.assertEqual(pushed["actionPrNumber"], binding["actionPrNumber"])
            self.assertIs(type(pushed["actionPrNumber"]), int)
            self.assertEqual(pushed["selectionSha"], "")
            self.assertEqual(transport.push_count, 1)
            self.assertEqual(transport.post_push_pr_reads, 2)
            self.assertEqual(
                transport.post_push_remote_reads,
                ["main", release_pr.CANONICAL_BRANCH, "main", release_pr.CANONICAL_BRANCH],
            )
            self.assertEqual(clock.sleeps, [0.5])
            self.assertEqual(clock.now, 0.5)
            self.assertEqual(
                release_pr.git(remote, "rev-parse", "refs/heads/" + release_pr.CANONICAL_BRANCH),
                candidate["headSha"],
            )

            verify_status, verify_stdout, verify_stderr = release_pr.invoke_main(
                module,
                "verify", "--repo", str(root), "--input", str(pushed_output), "--output", str(verified_output),
            )
            self.assertEqual(verify_status, 0, verify_stdout + verify_stderr)
            verified = json.loads(verified_output.read_text(encoding="utf-8"))
            self.assertEqual(verified["check"], "passed")
            self.assertEqual(verified["readback"], "passed")
            self.assertTrue(verified["current"])
            self.assertEqual(verified["finalMergeTreeSha"], candidate["finalMergeTreeSha"])

            release_pr.write_json(historical_source, {
                **binding, "headSha": candidate["headSha"], "selectionSha": "", "actionPrNumber": None,
            })
            historical_result = release_pr.run_cli(
                "generate", root, historical_source, historical_output, env=env,
            )
            self.assertEqual(historical_result.returncode, 0, historical_result.stdout + historical_result.stderr)
            historical = json.loads(historical_output.read_text(encoding="utf-8"))
            self.assertEqual(historical["status"], "no-op")
            self.assertTrue(historical["current"])
            self.assertEqual(historical["headSha"], candidate["headSha"])
            self.assertEqual(historical["changedPaths"], [])
            self.assertEqual(transport.push_count, 1)
            self.assertEqual(transport.commit_proof_calls, [selection])
        finally:
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    def test_real_selection_reconciles_all_outputs_after_unchanged_version_migration(self) -> None:
        root = self.base / "selected-outputs"
        make_argocd(root)
        add_chart_lifecycle(root, "charts/argocd")
        initial = run_inventory(root, OLDER)
        self.assertEqual(initial.returncode, 0, initial.stdout + initial.stderr)
        native_paths = (
            ".hiroba.yaml", "release-please-config.json", "charts/argocd/Chart.yaml",
            "packages/argocd/package.yaml", "templates/argocd-application/template.yaml",
        )
        native_before = {path: (root / path).read_bytes() for path in native_paths}
        previous_before = (root / "tests/chart-lifecycle/argocd/previous.tgz").read_bytes()
        current_before = (root / "tests/chart-lifecycle/argocd/current.tgz").read_bytes()
        migrated = run_inventory(root, NEWER)
        self.assertEqual(migrated.returncode, 0, migrated.stdout + migrated.stderr)
        self.assertEqual(json.loads(migrated.stdout)["changedPaths"], ["tests/chart-lifecycle/argocd/provenance.json"])
        self.assertEqual({path: (root / path).read_bytes() for path in native_paths}, native_before)
        self.assertEqual((root / "tests/chart-lifecycle/argocd/previous.tgz").read_bytes(), previous_before)
        self.assertEqual((root / "tests/chart-lifecycle/argocd/current.tgz").read_bytes(), current_before)
        provenance = json.loads((root / "tests/chart-lifecycle/argocd/provenance.json").read_text())
        self.assertEqual(provenance["generator"]["workflowSha"], NEWER)

        result, payload = self.run_contract(root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.validate_tags(payload, ARGOCD_TAGS)
        config = json.loads((root / "release-please-config.json").read_text())
        self.assertNotIn("plugins", config)
        self.assertTrue(all("release-as" not in package for package in config["packages"].values()))

        subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "Contract"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.email", "contract@example.com"], check=True)
        base = commit_all(root, "chore: reviewed current tree")
        materialize_selected_changes(root, payload["changes"])
        head = commit_all(root, "chore: release selected components")
        merge = subprocess.check_output(["git", "-C", str(root), "merge-tree", "--write-tree", base, head], text=True).strip()
        self.assertEqual(merge, subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD^{tree}"], text=True).strip())
        selected = json.loads((root / ".release-please-manifest.json").read_text())
        self.assertGreater(len(selected), 1)
        self.assertNotEqual(selected["charts/argocd"], "0.1.0")

        def source_state() -> dict[str, bytes]:
            return {
                path.relative_to(root).as_posix(): path.read_bytes()
                for path in root.rglob("*") if path.is_file() and ".git" not in path.relative_to(root).parts
            }

        before_stale = source_state()
        stale = run_inventory(root, NEWER, check=True)
        self.assertNotEqual(stale.returncode, 0)
        self.assertIn("catalog.yaml", stale.stdout + stale.stderr)
        self.assertIn("current.tgz", stale.stdout + stale.stderr)
        self.assertEqual(source_state(), before_stale)
        generated = run_inventory(root, NEWER)
        self.assertEqual(generated.returncode, 0, generated.stdout + generated.stderr)
        receipt = json.loads(generated.stdout)
        self.assertEqual(receipt["workflowSha"], NEWER)
        self.assertEqual(receipt["selectedVersions"], selected)

        catalog = load_yaml(root / "catalog.yaml")
        for entry in catalog["packages"]:
            self.assertEqual(entry["version"], selected[f"packages/{entry['name']}"])
        templates = load_yaml(root / "templates.yaml")
        for entry in templates["templates"]:
            self.assertEqual(entry["version"], selected[f"templates/{entry['name']}"])
        provenance = json.loads((root / "tests/chart-lifecycle/argocd/provenance.json").read_text())
        current = next(item for item in provenance["packages"] if item["phase"] == "upgrade")
        self.assertEqual(current["chartVersion"], selected["charts/argocd"])
        self.assertEqual(provenance["generator"]["workflowSha"], NEWER)
        with tarfile.open(root / "tests/chart-lifecycle/argocd/current.tgz", "r:gz") as archive:
            member = next(item for item in archive.getmembers() if item.name.endswith("/Chart.yaml"))
            packaged = yaml.safe_load(archive.extractfile(member).read())
        self.assertEqual(packaged["version"], selected["charts/argocd"])
        self.assertEqual((root / "tests/chart-lifecycle/argocd/previous.tgz").read_bytes(), previous_before)

        after = source_state()
        repeated = run_inventory(root, NEWER)
        self.assertEqual(repeated.returncode, 0, repeated.stdout + repeated.stderr)
        self.assertEqual(json.loads(repeated.stdout)["changedPaths"], [])
        self.assertEqual(source_state(), after)
        checked = run_inventory(root, NEWER, check=True)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertEqual(source_state(), after)

    def test_monitoring_one_selected_delta_keeps_full_first_stack_publish_set(self) -> None:
        root = self.base / "monitoring-one-selection"
        make_monitoring(root)
        enable_monitoring_stack(root)
        sync(root)
        tags = [
            "chart-monitoring-v0.1.0", "package-monitoring-stack-v0.2.0", "package-observability-pack-v0.3.0",
        ]
        commits = [
            {"sha": NEWER, "message": "fix: chart only", "files": ["charts/monitoring/Chart.yaml"]},
            {"sha": BOUNDARY, "message": "fix: tagged boundary", "files": [
                "charts/monitoring/Chart.yaml", "packages/monitoring-stack/package.yaml", "packages/observability-pack/package.yaml",
            ]},
        ]
        result, payload = self.run_contract(
            root, tags=[{"name": tag, "sha": BOUNDARY} for tag in tags], commits=commits,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        before_manifest = json.loads((root / ".release-please-manifest.json").read_text())
        materialize_selected_changes(root, payload["changes"])
        after_manifest = json.loads((root / ".release-please-manifest.json").read_text())
        changed = [path for path in before_manifest if before_manifest[path] != after_manifest[path]]
        self.assertEqual(changed, ["charts/monitoring"])
        reconciled = run_inventory(root, NEWER)
        self.assertEqual(reconciled.returncode, 0, reconciled.stdout + reconciled.stderr)
        self.assertEqual(json.loads(reconciled.stdout)["selectedVersions"], after_manifest)

        subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
        plan = subprocess.run(
            [str(PYTHON), str(ROOT / "scripts/prepare-release-plan.py"), "--root", str(root), "--source-sha", NEWER],
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(plan.returncode, 0, plan.stdout + plan.stderr)
        release_plan = json.loads(plan.stdout)
        self.assertEqual(
            {item["path"] for item in release_plan["publishComponents"] if item["kind"] != "smoke"},
            set(after_manifest),
        )
        self.assertIn("stack-lifecycle", release_plan["requiredLanes"])
        self.assertNotIn("one-component", json.dumps(release_plan))

    def test_branch_name_round_trip_and_delimiter_characterization(self) -> None:
        valid = ["extension", "ui", "Legacy_Name", "legacy.name", "_legacy", "legacy.locks"]
        invalid = "name--components--variant"
        _, payload = self.run_contract(self.base, branches=[*valid, invalid])
        for item, expected in zip(payload["branches"], [*valid, invalid]):
            self.assertEqual(item["component"], expected)
            if expected == invalid:
                self.assertEqual(item["targetBranch"], "main--components--name")
                self.assertEqual(item["parsedComponent"], "variant")
                checked = subprocess.run(
                    ["git", "check-ref-format", f"refs/heads/{item['branch']}"],
                    check=False,
                    capture_output=True,
                )
                self.assertEqual(checked.returncode, 0)
            else:
                self.assertEqual(item["targetBranch"], "main")
                self.assertEqual(item["parsedComponent"], expected)


if __name__ == "__main__":
    unittest.main()
