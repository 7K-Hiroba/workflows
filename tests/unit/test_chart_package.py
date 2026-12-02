from __future__ import annotations

import gzip
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "scripts/package-chart.py"
REAL_HELM = shutil.which("helm") or "/opt/bin/helm"
sys.path.insert(0, str(ROOT / "scripts"))
from lib.chart_lifecycle import canonicalize_package  # noqa: E402


CHART_YAML = b"apiVersion: v2\nname: example\nversion: 0.1.0\n"
ENTRIES = {
    "example/Chart.yaml": CHART_YAML,
    "example/values.yaml": b"replicas: 1\n",
    "example/templates/configmap.yaml": b"apiVersion: v1\nkind: ConfigMap\n",
    "example/templates/executable.sh": b"#!/bin/sh\nexit 0\n",
}


class ChartPackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def raw_package(
        self,
        path: Path,
        *,
        reverse: bool = False,
        mode_offset: int = 0,
        entries: dict[str, bytes] | None = None,
        member_type: str = "file",
        duplicate_metadata: bool = False,
    ) -> None:
        selected = entries or ENTRIES
        with path.open("wb") as output:
            with gzip.GzipFile(filename="ambient.tgz", mode="wb", fileobj=output, compresslevel=6, mtime=123456) as compressed:
                with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
                    for index, name in enumerate(sorted(selected, reverse=reverse)):
                        member = tarfile.TarInfo(name)
                        member.mtime = 1000 + index
                        member.uid = 1000 + index
                        member.gid = 2000 + index
                        member.uname = "ambient-user"
                        member.gname = "ambient-group"
                        member.mode = (0o755 if name.endswith(".sh") else 0o600 + mode_offset)
                        member.pax_headers = {"comment": "ambient metadata"}
                        if member_type == "symlink":
                            member.type = tarfile.SYMTYPE
                            member.linkname = "target"
                            archive.addfile(member)
                            continue
                        data = selected[name]
                        member.size = len(data)
                        archive.addfile(member, io.BytesIO(data))
                        if duplicate_metadata and name == "example/Chart.yaml":
                            archive.addfile(member, io.BytesIO(data))

    def payload(self, package: Path) -> dict[str, str]:
        with tarfile.open(package, "r:gz") as archive:
            return {
                member.name: hashlib.sha256(archive.extractfile(member).read()).hexdigest()
                for member in archive.getmembers()
                if member.isfile()
            }

    def test_canonicalization_is_order_metadata_and_gzip_independent(self) -> None:
        first_raw = self.root / "first-raw.tgz"
        second_raw = self.root / "second-raw.tgz"
        self.raw_package(first_raw)
        self.raw_package(second_raw, reverse=True, mode_offset=0o040)
        self.assertNotEqual(first_raw.read_bytes(), second_raw.read_bytes())

        first = self.root / "first.tgz"
        second = self.root / "second.tgz"
        canonicalize_package(first_raw, first)
        canonicalize_package(second_raw, second)

        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(self.payload(first_raw), self.payload(first))
        self.assertEqual(first.read_bytes()[:10], bytes.fromhex("1f8b08000000000002ff"))
        with tarfile.open(first, "r:gz") as archive:
            members = archive.getmembers()
            self.assertEqual([member.name for member in members], sorted(ENTRIES))
            for member in members:
                self.assertTrue(member.isfile())
                self.assertEqual(member.mtime, 0)
                self.assertEqual((member.uid, member.gid, member.uname, member.gname), (0, 0, "", ""))
                self.assertEqual(member.pax_headers, {})
                expected_mode = 0o755 if member.name.endswith(".sh") else 0o644
                self.assertEqual(member.mode, expected_mode)

    def test_second_canonicalization_does_not_rewrite_identical_output(self) -> None:
        raw = self.root / "raw.tgz"
        output = self.root / "canonical.tgz"
        self.raw_package(raw)
        canonicalize_package(raw, output)
        os.utime(output, (1_000_000, 1_000_000))
        before = (output.read_bytes(), output.stat().st_ino, output.stat().st_mtime_ns)

        canonicalize_package(raw, output)

        self.assertEqual((output.read_bytes(), output.stat().st_ino, output.stat().st_mtime_ns), before)

    def test_invalid_chart_members_fail_without_replacing_existing_output(self) -> None:
        cases: dict[str, dict[str, bytes]] = {
            "duplicate root metadata": {"example/Chart.yaml": CHART_YAML, "other/values.yaml": b"{}\n"},
            "parent traversal": {"example/Chart.yaml": CHART_YAML, "example/../escape": b"bad"},
            "ambiguous current directory": {"example/Chart.yaml": CHART_YAML, "./example/values.yaml": b"{}\n"},
            "backslash path": {"example/Chart.yaml": CHART_YAML, "example\\values.yaml": b"{}\n"},
            "absolute path": {"example/Chart.yaml": CHART_YAML, "/example/values.yaml": b"{}\n"},
            "missing metadata": {"example/values.yaml": b"{}\n"},
            "wrong chart root": {"wrong/Chart.yaml": CHART_YAML},
        }
        for label, entries in cases.items():
            with self.subTest(label=label):
                raw = self.root / (label.replace(" ", "-") + ".tgz")
                output = self.root / "protected.tgz"
                self.raw_package(raw, entries=entries)
                output.write_bytes(b"known-good")
                with self.assertRaises(ValueError):
                    canonicalize_package(raw, output)
                self.assertEqual(output.read_bytes(), b"known-good")

    def test_duplicate_metadata_is_rejected(self) -> None:
        raw = self.root / "duplicate.tgz"
        self.raw_package(raw, duplicate_metadata=True)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            canonicalize_package(raw, self.root / "output.tgz")

    def test_non_regular_members_are_rejected(self) -> None:
        raw = self.root / "symlink.tgz"
        self.raw_package(raw, member_type="symlink")
        with self.assertRaisesRegex(ValueError, "non-regular"):
            canonicalize_package(raw, self.root / "output.tgz")

    def test_malformed_archive_is_a_value_error_without_output_writes(self) -> None:
        raw = self.root / "malformed.tgz"
        raw.write_bytes(b"not a gzip archive")
        output = self.root / "protected.tgz"
        output.write_bytes(b"known-good")
        with self.assertRaises(ValueError):
            canonicalize_package(raw, output)
        self.assertEqual(output.read_bytes(), b"known-good")

    def test_invalid_gzip_streams_preserve_output_and_leave_no_residue(self) -> None:
        valid = self.root / "valid.tgz"
        self.raw_package(valid)
        content = valid.read_bytes()
        cases = {
            "truncated-trailer": content[:-8],
            "bad-crc": content[:-8] + bytes([content[-8] ^ 1]) + content[-7:],
            "bad-isize": content[:-4] + bytes([content[-4] ^ 1]) + content[-3:],
            "trailing-data": content + b"not-a-gzip-member",
            "additional-member": content + content,
        }
        for label, data in cases.items():
            with self.subTest(label=label):
                raw = self.root / f"{label}.tgz"
                output = self.root / f"{label}-protected.tgz"
                raw.write_bytes(data)
                output.write_bytes(b"known-good")
                before = (output.read_bytes(), output.stat().st_ino, output.stat().st_mtime_ns, output.stat().st_size)
                entries = {path.name for path in self.root.iterdir()}
                with self.assertRaises(ValueError):
                    canonicalize_package(raw, output)
                self.assertEqual(
                    (output.read_bytes(), output.stat().st_ino, output.stat().st_mtime_ns, output.stat().st_size),
                    before,
                )
                self.assertEqual({path.name for path in self.root.iterdir()}, entries)

    def copy_chart(self, source: Path, destination: Path, *, reverse: bool, mode_offset: int = 0) -> None:
        destination.mkdir(parents=True)
        with os.scandir(source) as scanner:
            entries = sorted(list(scanner), key=lambda entry: entry.name, reverse=reverse)
        for entry in entries:
            target = destination / entry.name
            if entry.is_dir(follow_symlinks=False):
                self.copy_chart(Path(entry.path), target, reverse=reverse, mode_offset=mode_offset)
            elif entry.is_file(follow_symlinks=False):
                shutil.copyfile(entry.path, target)
                executable = bool(entry.stat(follow_symlinks=False).st_mode & 0o111)
                target.chmod(0o755 if executable else 0o600 + mode_offset)
                os.utime(target, (1000 + mode_offset, 1000 + mode_offset))
            else:
                self.fail(f"unexpected fixture member: {entry.path}")

    def run_cli(self, chart: Path, output: Path, *, check: bool = False) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["HELM_PLUGINS"] = str(self.root / "helm-plugins")
        command = [
            sys.executable, str(CLI), "--chart", str(chart), "--output", str(output), "--helm", REAL_HELM,
        ]
        if check:
            command.append("--check")
        return subprocess.run(command, text=True, capture_output=True, check=False, env=env, timeout=30)

    def assert_independent_packages(self, source: Path, label: str) -> bytes:
        first_chart = self.root / f"{label}/first root with spaces/chart-copy"
        second_chart = self.root / f"{label}/second-independent-long-temp-root/chart-copy"
        self.copy_chart(source, first_chart, reverse=False)
        self.copy_chart(source, second_chart, reverse=True, mode_offset=0o040)
        first = self.root / f"{label}/first/canonical.tgz"
        second = self.root / f"{label}/second/canonical.tgz"
        first_result = self.run_cli(first_chart, first)
        second_result = self.run_cli(second_chart, second)
        self.assertEqual(first_result.returncode, 0, first_result.stdout + first_result.stderr)
        self.assertEqual(second_result.returncode, 0, second_result.stdout + second_result.stderr)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(self.payload(first), self.payload(second))

        source_metadata = yaml.safe_load((source / "Chart.yaml").read_text())
        with tarfile.open(first, "r:gz") as archive:
            packaged = yaml.safe_load(archive.extractfile(f"{source_metadata['name']}/Chart.yaml").read())
        self.assertEqual(packaged["name"], source_metadata["name"])
        self.assertEqual(str(packaged["version"]), str(source_metadata["version"]))

        os.utime(first, (1_000_000, 1_000_000))
        before = (first.read_bytes(), first.stat().st_ino, first.stat().st_mtime_ns)
        repeated = self.run_cli(first_chart, first)
        self.assertEqual(repeated.returncode, 0, repeated.stdout + repeated.stderr)
        self.assertEqual((first.read_bytes(), first.stat().st_ino, first.stat().st_mtime_ns), before)
        checked = self.run_cli(first_chart, first, check=True)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertEqual((first.read_bytes(), first.stat().st_ino, first.stat().st_mtime_ns), before)

        first.write_bytes(b"stale")
        stale_before = first.read_bytes()
        stale = self.run_cli(first_chart, first, check=True)
        self.assertNotEqual(stale.returncode, 0)
        self.assertEqual(first.read_bytes(), stale_before)
        regenerated = self.run_cli(first_chart, first)
        self.assertEqual(regenerated.returncode, 0, regenerated.stdout + regenerated.stderr)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        return first.read_bytes()

    def test_cli_packages_every_existing_chart_fixture_independently(self) -> None:
        sources = [
            ROOT / "scaffold/charts/workflows-scaffold",
            ROOT / "tests/fixtures/non-plugin-runtime/charts/hiroba-nonplugin-smoke",
            ROOT / "tests/fixtures/non-plugin-runtime/tests/chart-lifecycle/hiroba-nonplugin-smoke/previous-chart",
        ]
        for index, source in enumerate(sources):
            with self.subTest(source=source):
                self.assert_independent_packages(source, f"fixture-{index}")

    def make_contract_app_shape(self, root: Path) -> Path:
        chart = root / "contract-app"
        dependencies = []
        lock_dependencies = []
        for index, name in enumerate(("mimir", "grafana", "loki", "alloy", "kube-state-metrics", "node-exporter")):
            child = root / f"child-source/{name}"
            (child / "templates").mkdir(parents=True)
            (child / "Chart.yaml").write_text(f"apiVersion: v2\nname: {name}\nversion: 1.{index}.0\n")
            (child / "values.yaml").write_text("{}\n")
            (child / "templates/configmap.yaml").write_text(
                f"apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: {name}\ndata:\n  child: {name}\n"
            )
            package_dir = root / "child-packages"
            package_dir.mkdir(exist_ok=True)
            env = os.environ.copy()
            env["HELM_PLUGINS"] = str(self.root / "helm-plugins")
            subprocess.run(
                [REAL_HELM, "package", str(child), "--destination", str(package_dir)],
                check=True, capture_output=True, env=env, timeout=30,
            )
            repository = "https://example.invalid/locked"
            dependencies.append({"name": name, "version": f"1.{index}.0", "repository": repository})
            lock_dependencies.append({"name": name, "version": f"1.{index}.0", "repository": repository})
        (chart / "charts").mkdir(parents=True)
        for package in sorted((root / "child-packages").glob("*.tgz")):
            shutil.copyfile(package, chart / "charts" / package.name)
        (chart / "Chart.yaml").write_text(yaml.safe_dump({
            "apiVersion": "v2", "name": "contract-app", "version": "0.1.0", "dependencies": dependencies,
        }, sort_keys=False))
        (chart / "Chart.lock").write_text(yaml.safe_dump({
            "dependencies": lock_dependencies, "digest": "sha256:locked",
        }, sort_keys=False))
        (chart / "values.yaml").write_text("components:\n  mimir: true\n")
        (chart / "values.schema.json").write_text('{"type":"object"}\n')
        (chart / "README.md").write_text("Monitoring-shaped locked dependency fixture\n")
        for relative, content in {
            "ci/kind-values.yaml": "{}\n",
            "inari/observability.yaml": "schema: inari.observability.v1\n",
            "templates/observability/dashboards.yaml": "apiVersion: v1\nkind: ConfigMap\n",
            "templates/observability/rules.yaml": "apiVersion: monitoring.coreos.com/v1\nkind: PrometheusRule\n",
            "templates/validation.yaml": "apiVersion: v1\nkind: ServiceAccount\n",
        }.items():
            path = chart / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        return chart

    def test_cli_rejects_symlink_output_without_touching_target(self) -> None:
        chart = self.root / "symlink-output/chart"
        self.copy_chart(ROOT / "scaffold/charts/workflows-scaffold", chart, reverse=False)
        target = self.root / "symlink-output/target.tgz"
        target.write_bytes(b"known-good")
        output = self.root / "symlink-output/canonical.tgz"
        output.symlink_to(target)
        result = self.run_cli(chart, output)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target.read_bytes(), b"known-good")

    def test_cli_rejects_symlinked_output_parent_inside_chart(self) -> None:
        chart = self.root / "symlink-parent/chart"
        self.copy_chart(ROOT / "scaffold/charts/workflows-scaffold", chart, reverse=False)
        output_parent = self.root / "symlink-parent/output"
        output_parent.symlink_to(chart, target_is_directory=True)
        result = self.run_cli(chart, output_parent / "canonical.tgz")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((chart / "canonical.tgz").exists())

    def test_cli_packages_contract_app_shape_with_identical_sha256(self) -> None:
        source = self.make_contract_app_shape(self.root / "contract-app-source")
        packaged = self.assert_independent_packages(source, "contract-app-shaped")
        self.assertGreater(len(self.payload(self.root / "contract-app-shaped/first/canonical.tgz")), 20)
        self.assertEqual(hashlib.sha256(packaged).hexdigest(), hashlib.sha256(
            (self.root / "contract-app-shaped/second/canonical.tgz").read_bytes()
        ).hexdigest())


if __name__ == "__main__":
    unittest.main()
