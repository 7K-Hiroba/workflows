from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
PYTHON = Path(sys.executable)
SCRIPT = ROOT / "scripts/generate-chart-lifecycle.py"
REAL_HELM = shutil.which("helm") or "/opt/bin/helm"
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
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

    def generator_module(self):
        specification = importlib.util.spec_from_file_location("chart_lifecycle_generator", SCRIPT)
        assert specification is not None and specification.loader is not None
        module = importlib.util.module_from_spec(specification)
        specification.loader.exec_module(module)
        return module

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
        self.assertEqual(provenance["generator"]["archiveCanonicalization"], "inari.chart-archive.v1")
        self.assertEqual([item["chartVersion"] for item in provenance["packages"]], ["0.0.9", "0.1.0"])
        self.assertEqual(self.chart_metadata("current.tgz")["version"], "0.1.0")
        self.assertEqual(self.chart_metadata("previous.tgz")["version"], "0.0.9")
        for package in provenance["packages"]:
            digest = hashlib.sha256((self.fixture / package["file"]).read_bytes()).hexdigest()
            self.assertEqual(package["sha256"], "sha256:" + digest)

        first = self.tree_bytes()
        outputs = [self.fixture / name for name in ("previous.tgz", "current.tgz", "provenance.json")]
        for output in outputs:
            os.utime(output, (1_000_000, 1_000_000))
        first_stats = [(output.stat().st_ino, output.stat().st_mtime_ns) for output in outputs]
        repeated = self.generate()
        self.assertEqual(repeated.returncode, 0, repeated.stdout + repeated.stderr)
        self.assertEqual(self.tree_bytes(), first)
        self.assertEqual([(output.stat().st_ino, output.stat().st_mtime_ns) for output in outputs], first_stats)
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

    def test_provenance_directory_failure_preserves_existing_packages(self) -> None:
        initial = self.generate()
        self.assertEqual(initial.returncode, 0, initial.stdout + initial.stderr)
        outputs = {name: self.fixture / name for name in ("previous.tgz", "current.tgz")}
        before = {
            name: (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns, path.stat().st_size)
            for name, path in outputs.items()
        }
        current_chart = self.chart / "Chart.yaml"
        previous_chart = self.previous / "Chart.yaml"
        current_chart.write_text(current_chart.read_text().replace("0.1.0", "0.1.1"))
        previous_chart.write_text(previous_chart.read_text().replace("0.0.9", "0.0.10"))
        provenance = self.fixture / "provenance.json"
        provenance.unlink()
        provenance.mkdir()

        result = self.generate()

        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(provenance.is_dir())
        for name, path in outputs.items():
            self.assertEqual(
                (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns, path.stat().st_size),
                before[name],
                name,
            )
        self.assertEqual(list(self.fixture.glob(".hiroba-chart-lifecycle-*")), [])

    def test_replacement_failure_at_each_output_rolls_back_all_outputs(self) -> None:
        generator = self.generator_module()
        replacements = {
            "current.tgz": b"new-current",
            "previous.tgz": b"new-previous",
            "provenance.json": b"new-provenance",
        }
        for target_name in sorted(replacements):
            with self.subTest(target=target_name):
                root = self.base / f"rollback-{target_name}"
                parent = root / "tests/chart-lifecycle/example"
                parent.mkdir(parents=True)
                paths = {name: parent / name for name in replacements}
                originals = {name: f"original-{name}".encode() for name in replacements}
                for name, path in paths.items():
                    path.write_bytes(originals[name])
                declared = {str(paths[name].relative_to(root)): content for name, content in replacements.items()}
                real_replace = os.replace
                failed = False

                def fail_once(source, destination):
                    nonlocal failed
                    if Path(destination) == paths[target_name] and not failed:
                        failed = True
                        raise OSError("injected publication failure")
                    real_replace(source, destination)

                with mock.patch.object(generator.os, "replace", side_effect=fail_once):
                    with self.assertRaisesRegex(OSError, "injected publication failure"):
                        generator._publish_outputs(root, declared)
                self.assertTrue(failed)
                for name, path in paths.items():
                    self.assertEqual(path.read_bytes(), originals[name], name)
                self.assertEqual(list(parent.glob(".hiroba-chart-lifecycle-*")), [])

    def test_replacement_failure_removes_newly_created_outputs(self) -> None:
        generator = self.generator_module()
        root = self.base / "rollback-new-outputs"
        parent = root / "tests/chart-lifecycle/example"
        parent.mkdir(parents=True)
        provenance = parent / "provenance.json"
        provenance.write_bytes(b"original-provenance")
        declared = {
            "tests/chart-lifecycle/example/current.tgz": b"new-current",
            "tests/chart-lifecycle/example/previous.tgz": b"new-previous",
            "tests/chart-lifecycle/example/provenance.json": b"new-provenance",
        }
        real_replace = os.replace
        failed = False

        def fail_provenance(source, destination):
            nonlocal failed
            if Path(destination) == provenance and not failed:
                failed = True
                raise OSError("injected publication failure")
            real_replace(source, destination)

        with mock.patch.object(generator.os, "replace", side_effect=fail_provenance):
            with self.assertRaisesRegex(OSError, "injected publication failure"):
                generator._publish_outputs(root, declared)
        self.assertTrue(failed)
        self.assertFalse((parent / "current.tgz").exists())
        self.assertFalse((parent / "previous.tgz").exists())
        self.assertEqual(provenance.read_bytes(), b"original-provenance")
        self.assertEqual(list(parent.glob(".hiroba-chart-lifecycle-*")), [])

    def test_ci_preflight_shares_declarative_provenance_verification(self) -> None:
        self.assertEqual(self.generate().returncode, 0)
        from lib.chart_lifecycle import preflight
        from lib.chart_testing import load

        declaration = load(self.root, "charts/example")
        work = self.base / "preflight"
        work.mkdir()
        env_path = self.fake_helm.parent
        old_path = os.environ["PATH"]
        old_real_helm = os.environ.get("REAL_HELM")
        os.environ["PATH"] = str(env_path) + os.pathsep + old_path
        os.environ["REAL_HELM"] = REAL_HELM
        try:
            packages = preflight(
                self.root, "charts/example", declaration, work,
                workflow_sha=NEW_R, pins_path=self.pins,
            )
            self.assertEqual(packages["current"]["version"], "0.1.0")
            with self.assertRaisesRegex(ValueError, "workflowSha"):
                preflight(
                    self.root, "charts/example", declaration, work,
                    workflow_sha=OLD_R, pins_path=self.pins,
                )
            provenance = self.fixture / "provenance.json"
            document = json.loads(provenance.read_text())
            document["packages"][1]["sha256"] = "sha256:" + "0" * 64
            provenance.write_text(json.dumps(document))
            with self.assertRaisesRegex(ValueError, "digest"):
                preflight(
                    self.root, "charts/example", declaration, work,
                    workflow_sha=NEW_R, pins_path=self.pins,
                )
        finally:
            os.environ["PATH"] = old_path
            if old_real_helm is None:
                os.environ.pop("REAL_HELM", None)
            else:
                os.environ["REAL_HELM"] = old_real_helm

    def test_producer_fixture_scope_requires_authoritative_repository_checkout(self) -> None:
        from lib.chart_lifecycle import is_producer_fixture_root

        checkout = self.base / "producer-checkout"
        fixture = checkout / "tests/fixtures/example"
        fixture.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(checkout)], check=True, capture_output=True)
        previous = os.environ.get("GITHUB_REPOSITORY")
        try:
            os.environ["GITHUB_REPOSITORY"] = "7K-Hiroba/workflows"
            self.assertTrue(is_producer_fixture_root(fixture))
            self.assertFalse(is_producer_fixture_root(self.root))
            os.environ["GITHUB_REPOSITORY"] = "7K-Hiroba/argocd"
            self.assertFalse(is_producer_fixture_root(fixture))
        finally:
            if previous is None:
                os.environ.pop("GITHUB_REPOSITORY", None)
            else:
                os.environ["GITHUB_REPOSITORY"] = previous

    def test_generator_and_preflight_use_shared_package_adapter(self) -> None:
        generator = SCRIPT.read_text()
        self.assertIn("from lib.chart_package import", generator)
        self.assertIn("package_chart(", generator)
        self.assertNotIn('"package", str(copied)', generator)
        lifecycle = (ROOT / "scripts/lib/chart_lifecycle.py").read_text()
        self.assertIn("package_chart", lifecycle)
        self.assertNotIn('subprocess.run(["helm", "package"', lifecycle)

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
