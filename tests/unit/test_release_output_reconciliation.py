from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from tests.unit.test_release_metadata import write_marked_versions
from tests.unit.test_validate_repository import make_valid_repo

ROOT = Path(__file__).resolve().parents[2]
PYTHON = Path(sys.executable)
SCRIPT = ROOT / "scripts/reconcile-release-outputs.py"
NEW_R = "2" * 40
OLD_R = "1" * 40
REAL_HELM = shutil.which("helm") or "/opt/bin/helm"


def tree_state(root: Path) -> dict[str, tuple[int, bytes]]:
    return {
        path.relative_to(root).as_posix(): (path.stat().st_mode & 0o777, path.read_bytes())
        for path in root.rglob("*") if path.is_file()
    }


class ReleaseOutputReconciliationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.root = self.base / "consumer"
        make_valid_repo(self.root)
        write_marked_versions(self.root)
        for script in ("sync-release-please-config.py", "build-indexes.py", "render-observability.py"):
            result = subprocess.run(
                [str(PYTHON), str(ROOT / "scripts" / script), "--root", str(self.root)],
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def run_inventory(self, *args: str, root: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["GH_TOKEN"] = "must-not-be-used"
        env["GITHUB_TOKEN"] = "must-not-be-used"
        return subprocess.run(
            [str(PYTHON), str(SCRIPT), "--root", str(root or self.root), "--workflow-sha", NEW_R, *args],
            text=True, capture_output=True, check=False, env=env, timeout=60,
        )

    def select_versions(self) -> dict[str, str]:
        selected = {
            "charts/workflows-scaffold": "0.1.1",
            "packages/app": "0.2.0",
            "packages/observability-pack": "0.1.1",
            "templates/service": "0.1.1",
            "extension": "0.1.1",
            "ui": "0.2.0",
        }
        for relative, version in (
            ("charts/workflows-scaffold/Chart.yaml", selected["charts/workflows-scaffold"]),
            ("packages/app/package.yaml", selected["packages/app"]),
            ("packages/observability-pack/package.yaml", selected["packages/observability-pack"]),
            ("templates/service/template.yaml", selected["templates/service"]),
        ):
            path = self.root / relative
            path.write_text(path.read_text().replace("version: 0.1.0", f"version: {version}", 1))
        config_path = self.root / ".hiroba.yaml"
        config = yaml.safe_load(config_path.read_text())
        config["components"]["extension"]["version"] = selected["extension"]
        config["components"]["ui"]["version"] = selected["ui"]
        config_path.write_text(yaml.safe_dump(config, sort_keys=False))
        extension = self.root / "extension.yaml"
        extension.write_text(extension.read_text().replace("version: 0.1.0 # x-release-please-version", "version: 0.1.1 # x-release-please-version"))
        package = self.root / "ui/package.json"
        package.write_text(json.dumps({"name": "workflows-scaffold-ui", "version": selected["ui"]}))
        # Deliberately leave marked Go/TS declarations stale: reconciliation owns these managed outputs.
        manifest_path = self.root / ".release-please-manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest.update(selected)
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        return selected

    def test_current_tree_is_a_noop_and_check_never_writes(self) -> None:
        before = tree_state(self.root)
        checked = self.run_inventory("--check")
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertEqual(tree_state(self.root), before)
        generated = self.run_inventory()
        self.assertEqual(generated.returncode, 0, generated.stdout + generated.stderr)
        self.assertEqual(tree_state(self.root), before)
        receipt = json.loads(generated.stdout)
        self.assertEqual(receipt["schema"], "inari.release-output-reconciliation.v1")
        self.assertEqual(receipt["workflowSha"], NEW_R)
        self.assertEqual(receipt["changedPaths"], [])
        self.assertNotIn("GH_TOKEN", json.dumps(receipt))

    def test_selected_versions_regenerate_indexes_and_marked_sources_atomically(self) -> None:
        selected = self.select_versions()
        before = tree_state(self.root)
        stale = self.run_inventory("--check")
        self.assertNotEqual(stale.returncode, 0)
        self.assertIn("catalog.yaml", stale.stdout + stale.stderr)
        self.assertEqual(tree_state(self.root), before)

        generated = self.run_inventory()
        self.assertEqual(generated.returncode, 0, generated.stdout + generated.stderr)
        receipt = json.loads(generated.stdout)
        self.assertEqual({path: receipt["selectedVersions"][path] for path in selected}, selected)
        self.assertEqual(set(receipt["changedPaths"]), {
            "catalog.yaml", "templates.yaml", "extension/internal/extplugin/version.go", "ui/src/index.tsx",
        })
        catalog = yaml.safe_load((self.root / "catalog.yaml").read_text())
        packages = {entry["name"]: entry for entry in catalog["packages"]}
        self.assertEqual(packages["app"]["version"], "0.2.0")
        self.assertEqual(packages["observability-pack"]["version"], "0.1.1")
        templates = yaml.safe_load((self.root / "templates.yaml").read_text())
        self.assertEqual(templates["templates"][0]["version"], "0.1.1")
        self.assertIn('Version = "0.1.1"', (self.root / "extension/internal/extplugin/version.go").read_text())
        self.assertIn("version: '0.2.0'", (self.root / "ui/src/index.tsx").read_text())

        after = tree_state(self.root)
        repeated = self.run_inventory()
        self.assertEqual(repeated.returncode, 0, repeated.stdout + repeated.stderr)
        self.assertEqual(json.loads(repeated.stdout)["changedPaths"], [])
        self.assertEqual(tree_state(self.root), after)
        checked = self.run_inventory("--check")
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertEqual(tree_state(self.root), after)

    def test_config_manifest_and_unmarked_source_are_never_normalized(self) -> None:
        self.select_versions()
        config_path = self.root / "release-please-config.json"
        config = json.loads(config_path.read_text())
        config["packages"]["packages/app"]["release-as"] = "9.9.9"
        config_path.write_text(json.dumps(config, indent=2) + "\n")
        unmarked = self.root / "extension/internal/extplugin/unmarked.go"
        unmarked.parent.mkdir(parents=True, exist_ok=True)
        unmarked.write_text('package extplugin\nconst Version = "0.0.1"\n')
        before = tree_state(self.root)
        result = self.run_inventory()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("release-please-config.json", result.stdout + result.stderr)
        self.assertEqual(tree_state(self.root), before)

    def test_failure_after_index_render_leaves_original_tree_unchanged(self) -> None:
        self.select_versions()
        chart = self.root / "charts/workflows-scaffold"
        (chart / "ci").mkdir()
        assertion = self.root / "tests/chart-lifecycle/example/assert.sh"
        assertion.parent.mkdir(parents=True)
        assertion.write_text("#!/usr/bin/env bash\nexit 0\n")
        assertion.chmod(0o755)
        (chart / "ci/test.yaml").write_text(yaml.safe_dump({
            "schema": "inari.chart-test.v1",
            "upgrade": {
                "previousPackage": "tests/chart-lifecycle/example/previous.tgz",
                "currentPackage": "tests/chart-lifecycle/example/current.tgz",
                "timeout": "5m",
                "assertions": "tests/chart-lifecycle/example/assert.sh",
            },
        }))
        before = tree_state(self.root)
        result = self.run_inventory()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("upgrade.generation", result.stdout + result.stderr)
        self.assertEqual(tree_state(self.root), before)

    def test_stale_observability_deletion_requires_generated_header(self) -> None:
        config_path = self.root / ".hiroba.yaml"
        config = yaml.safe_load(config_path.read_text())
        config["observability"].pop("chart")
        config_path.write_text(yaml.safe_dump(config, sort_keys=False))
        generated = self.root / "charts/workflows-scaffold/templates/observability/dashboards.yaml"
        self.assertTrue(generated.is_file())
        generated.write_text("reviewed manual content\n")
        before = tree_state(self.root)
        refused = self.run_inventory()
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("generated header", refused.stdout + refused.stderr)
        self.assertEqual(tree_state(self.root), before)

        generated.write_text("# GENERATED by scripts/render-observability.py; DO NOT EDIT.\nold\n")
        result = self.run_inventory()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(generated.exists())
        self.assertIn("charts/workflows-scaffold/templates/observability/dashboards.yaml", json.loads(result.stdout)["changedPaths"])

    def test_opted_chart_archive_and_provenance_use_exact_external_producer_sha(self) -> None:
        root = self.base / "nonplugin"
        shutil.copytree(ROOT / "tests/fixtures/non-plugin-runtime", root)
        fake_helm = self.base / "bin/helm"
        fake_helm.parent.mkdir()
        fake_helm.write_text("""#!/usr/bin/env bash
set -euo pipefail
if [[ "$1" == version ]]; then printf '%s\\n' v3.17.3; exit 0; fi
exec "$REAL_HELM" "$@"
""")
        fake_helm.chmod(0o755)
        archive = self.base / "helm.archive"
        archive.write_bytes(b"local pinned helm")
        pins = self.base / "pins.json"
        pins.write_text(json.dumps({"tools": {"helm": {
            "version": "3.17.3", "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        }}}))
        env = os.environ.copy()
        env["REAL_HELM"] = REAL_HELM
        command = [
            str(PYTHON), str(SCRIPT), "--root", str(root), "--workflow-sha", NEW_R,
            "--helm", str(fake_helm), "--helm-archive", str(archive), "--pins", str(pins),
        ]
        result = subprocess.run(command, text=True, capture_output=True, check=False, env=env, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        provenance_path = root / "tests/chart-lifecycle/hiroba-nonplugin-smoke/provenance.json"
        provenance = json.loads(provenance_path.read_text())
        self.assertEqual(provenance["generator"]["scope"], "external-consumer")
        self.assertEqual(provenance["generator"]["workflowSha"], NEW_R)
        before = tree_state(root)
        checked = subprocess.run([*command, "--check"], text=True, capture_output=True, check=False, env=env, timeout=60)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertEqual(tree_state(root), before)


if __name__ == "__main__":
    unittest.main()
