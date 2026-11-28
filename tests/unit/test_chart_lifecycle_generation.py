from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
PYTHON = ROOT / ".venv/bin/python"
SCRIPT = ROOT / "scripts/generate-chart-lifecycle.py"
REAL_HELM = shutil.which("helm") or "/opt/bin/helm"
OLD_R = "1" * 40
NEW_R = "2" * 40


class ChartLifecycleGenerationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.root = self.base / "consumer"
        self.chart = self.root / "charts/example"
        self.fixture = self.root / "tests/chart-lifecycle/example"
        self.previous = self.fixture / "previous-chart"
        self.make_source(self.chart, "0.1.0", "current")
        self.make_source(self.previous, "0.0.9", "previous")
        self.fixture.mkdir(parents=True, exist_ok=True)
        (self.fixture / "previous.tgz").write_bytes(b"stale-previous")
        (self.fixture / "current.tgz").write_bytes(b"stale-current")
        assertion = self.fixture / "assert.sh"
        assertion.write_text("#!/usr/bin/env bash\nexit 0\n")
        assertion.chmod(0o755)
        declaration = {
            "schema": "inari.chart-test.v1",
            "install": {"timeout": "5m", "values": ["charts/example/ci/kind-values.yaml"]},
            "upgrade": {
                "previousPackage": "tests/chart-lifecycle/example/previous.tgz",
                "currentPackage": "tests/chart-lifecycle/example/current.tgz",
                "timeout": "5m",
                "assertions": "tests/chart-lifecycle/example/assert.sh",
                "generation": {
                    "previousSource": "tests/chart-lifecycle/example/previous-chart",
                    "provenance": "tests/chart-lifecycle/example/provenance.json",
                },
            },
        }
        (self.chart / "ci/test.yaml").write_text(yaml.safe_dump(declaration, sort_keys=False))
        self.fake_helm = self.base / "bin/helm"
        self.fake_helm.parent.mkdir()
        self.fake_helm.write_text("""#!/usr/bin/env bash
set -euo pipefail
if [[ "$1" == version ]]; then printf '%s\\n' "${FAKE_HELM_VERSION:-v3.17.3}"; exit 0; fi
exec "$REAL_HELM" "$@"
""")
        self.fake_helm.chmod(0o755)
        self.archive = self.base / "helm.archive"
        self.archive.write_bytes(b"test pinned archive")
        self.pins = self.base / "pins.json"
        self.pins.write_text(json.dumps({
            "tools": {"helm": {"version": "3.17.3", "sha256": hashlib.sha256(self.archive.read_bytes()).hexdigest()}},
        }))

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def make_source(self, root: Path, version: str, phase: str) -> None:
        (root / "ci").mkdir(parents=True)
        (root / "templates").mkdir()
        (root / "Chart.yaml").write_text(
            f"apiVersion: v2\nname: example\ndescription: lifecycle fixture\nversion: {version}\n"
        )
        (root / "values.yaml").write_text("{}\n")
        (root / "ci/kind-values.yaml").write_text("{}\n")
        (root / "templates/configmap.yaml").write_text(
            "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: {{ .Release.Name }}-lifecycle\ndata:\n"
            f"  phase: {phase}\n"
        )

    def run_generator(self, *args: str, version: str = "3.17.3") -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.update({
            "REAL_HELM": REAL_HELM,
            "FAKE_HELM_VERSION": f"v{version}",
            "HELM_PLUGINS": str(self.base / "helm-plugins"),
            "HELM_REPOSITORY_CONFIG": str(self.base / "repositories.yaml"),
            "HELM_REPOSITORY_CACHE": str(self.base / "repository-cache"),
        })
        return subprocess.run([
            str(PYTHON), str(SCRIPT), "--root", str(self.root), "--chart", "charts/example",
            "--helm", str(self.fake_helm), "--helm-archive", str(self.archive), "--pins", str(self.pins), *args,
        ], text=True, capture_output=True, check=False, env=env, timeout=45)

    def generate(self, workflow_sha: str = NEW_R, version: str = "3.17.3") -> subprocess.CompletedProcess[str]:
        return self.run_generator("--workflow-sha", workflow_sha, version=version)

    def tree_bytes(self) -> dict[str, bytes]:
        return {
            str(path.relative_to(self.root)): path.read_bytes()
            for path in self.root.rglob("*") if path.is_file()
        }

    def chart_metadata(self, package: str) -> dict:
        with tarfile.open(self.fixture / package, "r:gz") as archive:
            member = next(item for item in archive.getmembers() if item.name.endswith("/Chart.yaml"))
            return yaml.safe_load(archive.extractfile(member).read())

    def test_selected_generation_is_deterministic_and_idempotent(self) -> None:
        result = self.generate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        provenance = json.loads((self.fixture / "provenance.json").read_text())
        self.assertEqual(provenance["generator"]["workflowSha"], NEW_R)
        self.assertEqual(provenance["generator"]["helmVersion"], "3.17.3")
        self.assertEqual([item["chartVersion"] for item in provenance["packages"]], ["0.0.9", "0.1.0"])
        self.assertEqual(self.chart_metadata("current.tgz")["version"], "0.1.0")
        self.assertEqual(self.chart_metadata("previous.tgz")["version"], "0.0.9")
        for package in provenance["packages"]:
            digest = hashlib.sha256((self.fixture / package["file"]).read_bytes()).hexdigest()
            self.assertEqual(package["sha256"], "sha256:" + digest)

        first = self.tree_bytes()
        repeated = self.generate()
        self.assertEqual(repeated.returncode, 0, repeated.stdout + repeated.stderr)
        self.assertEqual(self.tree_bytes(), first)
        checked = self.run_generator("--workflow-sha", NEW_R, "--check")
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertEqual(self.tree_bytes(), first)

        previous_before_update = (self.fixture / "previous.tgz").read_bytes()
        (self.chart / "Chart.yaml").write_text((self.chart / "Chart.yaml").read_text().replace("0.1.0", "0.1.1"))
        before_stale_check = self.tree_bytes()
        stale = self.run_generator("--workflow-sha", NEW_R, "--check")
        self.assertNotEqual(stale.returncode, 0)
        self.assertEqual(self.tree_bytes(), before_stale_check)
        updated = self.generate()
        self.assertEqual(updated.returncode, 0, updated.stdout + updated.stderr)
        self.assertEqual(self.chart_metadata("current.tgz")["version"], "0.1.1")
        self.assertEqual((self.fixture / "previous.tgz").read_bytes(), previous_before_update)

    def test_unchanged_version_migration_changes_only_producer_identity_and_generated_bytes(self) -> None:
        self.assertEqual(self.generate(OLD_R).returncode, 0)
        native_before = {
            path: (self.root / path).read_bytes()
            for path in ("charts/example/Chart.yaml", "charts/example/ci/test.yaml")
        }
        previous_before = (self.fixture / "previous.tgz").read_bytes()
        current_before = (self.fixture / "current.tgz").read_bytes()
        migrated = self.generate(NEW_R)
        self.assertEqual(migrated.returncode, 0, migrated.stdout + migrated.stderr)
        for path, content in native_before.items():
            self.assertEqual((self.root / path).read_bytes(), content)
        self.assertEqual((self.fixture / "previous.tgz").read_bytes(), previous_before)
        self.assertEqual((self.fixture / "current.tgz").read_bytes(), current_before)
        self.assertEqual(json.loads((self.fixture / "provenance.json").read_text())["generator"]["workflowSha"], NEW_R)

    def test_missing_tampered_and_wrong_identity_fail_without_writes(self) -> None:
        self.assertEqual(self.generate().returncode, 0)
        before = self.tree_bytes()
        for args in ((), ("--workflow-sha", "main"), ("--workflow-sha", OLD_R, "--check")):
            with self.subTest(args=args):
                result = self.run_generator(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.tree_bytes(), before)

        (self.fixture / "provenance.json").write_text("{}\n")
        before = self.tree_bytes()
        result = self.run_generator("--workflow-sha", NEW_R, "--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.tree_bytes(), before)

    def test_wrong_helm_and_fixture_scope_are_rejected_without_writes(self) -> None:
        before = self.tree_bytes()
        wrong_version = self.generate(version="4.0.0")
        self.assertNotEqual(wrong_version.returncode, 0)
        self.assertEqual(self.tree_bytes(), before)
        self.archive.write_bytes(b"wrong archive")
        wrong_archive = self.generate()
        self.assertNotEqual(wrong_archive.returncode, 0)
        self.assertEqual(self.tree_bytes(), before)
        self.archive.write_bytes(b"test pinned archive")
        fixture = self.run_generator("--workflow-sha", NEW_R, "--producer-fixture")
        self.assertNotEqual(fixture.returncode, 0)
        self.assertEqual(self.tree_bytes(), before)


if __name__ == "__main__":
    unittest.main()
