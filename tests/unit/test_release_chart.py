from __future__ import annotations

import gzip
import hashlib
import io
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

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/release-chart.sh"
def chart_archive(*, canonical: bool, other: bool = False, version: str = "0.1.0") -> bytes:
    entries = {
        "example/Chart.yaml": f"apiVersion: v2\nname: example\nversion: {version}\n".encode(),
        "example/values.yaml": b"replicas: 2\n" if other else b"replicas: 1\n",
    }
    output = io.BytesIO()
    with gzip.GzipFile(
        filename="" if canonical else "ambient.tgz", mode="wb", fileobj=output,
        compresslevel=9 if canonical else 6, mtime=0 if canonical else 123456,
    ) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
            for index, name in enumerate(sorted(entries)):
                data = entries[name]
                member = tarfile.TarInfo(name)
                member.size = len(data)
                member.mtime = 0 if canonical else 1000 + index
                member.mode = 0o644 if canonical else 0o600
                member.uid = 0 if canonical else 1000
                member.gid = 0 if canonical else 2000
                member.uname = "" if canonical else "ambient"
                member.gname = "" if canonical else "ambient"
                archive.addfile(member, io.BytesIO(data))
    return output.getvalue()


PACKAGE_CONTENT = chart_archive(canonical=True)
RAW_PACKAGE_CONTENT = chart_archive(canonical=False)
OTHER_CONTENT = chart_archive(canonical=True, other=True)
RAW_OTHER_CONTENT = chart_archive(canonical=False, other=True)
CONFIG_CONTENT = b"{}"
CONTENT_MEDIA = "application/vnd.cncf.helm.chart.content.v1.tar+gzip"
MANIFEST_MEDIA = "application/vnd.oci.image.manifest.v1+json"
INDEX_MEDIA = "application/vnd.oci.image.index.v1+json"
CONTENT_DIGEST = hashlib.sha256(PACKAGE_CONTENT).hexdigest()
CONFIG_DIGEST = hashlib.sha256(CONFIG_CONTENT).hexdigest()
OTHER_DIGEST = hashlib.sha256(OTHER_CONTENT).hexdigest()
CONTENT_LAYER = {"mediaType": CONTENT_MEDIA, "digest": "sha256:" + CONTENT_DIGEST, "size": len(PACKAGE_CONTENT)}


def chart_manifest(layers: list[dict[str, object]], media_type: str | None = None) -> bytes:
    document = {
        "schemaVersion": 2,
        "config": {"mediaType": "application/vnd.cncf.helm.config.v1+json", "digest": "sha256:" + CONFIG_DIGEST, "size": len(CONFIG_CONTENT)},
        "layers": layers,
    }
    if media_type is not None:
        document["mediaType"] = media_type
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode()


MANIFEST = chart_manifest([CONTENT_LAYER])
DIGEST = "sha256:" + hashlib.sha256(MANIFEST).hexdigest()


class ReleaseChartTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.chart = self.root / "charts/example"
        self.chart.mkdir(parents=True)
        (self.chart / "Chart.yaml").write_text("apiVersion: v2\nname: example\nversion: 0.1.0\n")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "calls.log"
        self.state = self.root / "state"
        self.package = self.root / "package.tgz"
        self.oci_source = self.root / "oci-source"
        self.write_layout()
        crane = self.bin / "crane"
        crane.write_text("""#!/usr/bin/env bash
set -e
case "$1" in
  auth)
    [[ "$2" == login ]] || { echo "unsupported crane auth command" >&2; exit 1; }
    echo crane auth login ghcr.io -u "$5" -p '[masked]' >> "$CALL_LOG"
    echo "fake credential output: $7"
    ;;
  login)
    echo "unknown command login for crane" >&2
    exit 1
    ;;
  digest)
    echo crane digest "$2" >> "$CALL_LOG"
    if ! tail -n 2 "$CALL_LOG" | head -n 1 | grep -q '^crane auth login ghcr.io '; then
      echo "unauthenticated crane digest" >&2
      exit 1
    fi
    if [[ -f "$STATE" ]]; then cat "$STATE"; else exit 1; fi
    ;;
esac
""")
        helm = self.bin / "helm"
        helm.write_text("""#!/usr/bin/env bash
set -e
echo helm \"$@\" >> \"$CALL_LOG\"
case \"$1\" in
  package)
    mkdir -p "$4"
    version=$($HIROBA_PYTHON -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["version"])' "$2/Chart.yaml")
    mtime=$(stat -c %Y "$2/Chart.yaml")
    if [[ -n "$CHART_CAPTURE" ]]; then cp "$2/Chart.yaml" "$CHART_CAPTURE"; fi
    printf '%s' "$version" > "$CHART_VERSION_STATE"
    template=$PACKAGE_SOURCE
    if [[ -f "$CHART_MTIME_STATE" ]] && [[ "$(cat "$CHART_MTIME_STATE")" != "$mtime" ]]; then
      template=$OTHER_PACKAGE_SOURCE
    fi
    "$HIROBA_PYTHON" - "$2" "$4/example-$version.tgz" "$template" <<'PY'
import gzip
import io
import os
from pathlib import Path
import sys
import tarfile
import yaml

chart = Path(sys.argv[1])
output = Path(sys.argv[2])
other = Path(sys.argv[3]) == Path(os.environ["OTHER_PACKAGE_SOURCE"])
metadata = yaml.safe_load((chart / "Chart.yaml").read_text())
name = metadata["name"]
entries = {
    f"{name}/Chart.yaml": (chart / "Chart.yaml").read_bytes(),
    f"{name}/values.yaml": b"replicas: 2\\n" if other else b"replicas: 1\\n",
}
with output.open("wb") as stream:
    with gzip.GzipFile(filename="ambient.tgz", mode="wb", fileobj=stream, compresslevel=6, mtime=123456) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
            for index, member_name in enumerate(sorted(entries, reverse=os.environ.get("RAW_REVERSE") == "1")):
                data = entries[member_name]
                member = tarfile.TarInfo(member_name)
                member.size = len(data)
                member.mtime = 1000 + index
                member.mode = 0o600
                member.uid = 1000
                member.gid = 2000
                member.uname = "ambient"
                member.gname = "ambient"
                archive.addfile(member, io.BytesIO(data))
PY
    printf '%s' "$mtime" > "$CHART_MTIME_STATE"
    ;;
  show)
    "$HIROBA_PYTHON" - "$3" <<'PY'
import sys
import tarfile
import yaml

with tarfile.open(sys.argv[1], "r:gz") as archive:
    member = next(item for item in archive.getmembers() if item.name.count("/") == 1 and item.name.endswith("/Chart.yaml"))
    print(yaml.safe_dump(yaml.safe_load(archive.extractfile(member).read()), sort_keys=False), end="")
PY
    ;;
  push)
    printf '%s' \"$FAKE_DIGEST\" > \"$STATE\"
    ;;
  pull)
    dest=""
    while [[ $# -gt 0 ]]; do if [[ \"$1\" == --destination ]]; then dest=$2; shift 2; else shift; fi; done
    mkdir -p \"$dest\"
    if [[ -n \"$TAMPER\" ]]; then echo tampered > \"$dest/example-0.1.0.tgz\"; else cp \"$PACKAGE_SOURCE\" \"$dest/example-0.1.0.tgz\"; fi
    ;;
esac
""")
        oras = self.bin / "oras"
        oras.write_text("""#!/usr/bin/env bash
set -e
echo oras \"$@\" >> \"$CALL_LOG\"
if [[ \"$1\" == copy ]]; then
  dest=\"\"
  while [[ $# -gt 0 ]]; do if [[ \"$1\" == --to-oci-layout ]]; then dest=$2; shift 2; else shift; fi; done
  mkdir -p \"$dest\"
  cp -R \"$OCI_SOURCE/.\" \"$dest/\"
  if [[ -n \"$TAMPER\" ]]; then echo tampered > \"$dest/blobs/sha256/$CONTENT_DIGEST\"; fi
elif [[ \"$1\" == pull ]]; then
  dest=\"\"
  while [[ $# -gt 0 ]]; do if [[ \"$1\" == --output ]]; then dest=$2; shift 2; else shift; fi; done
  mkdir -p \"$dest\"
  cp \"$OCI_SOURCE/index.json\" \"$dest/index.json\"
  echo 'Skipped pulling layers without file name in org.opencontainers.image.title'
fi
""")
        crane.chmod(0o755)
        helm.chmod(0o755)
        oras.chmod(0o755)
        self.package.write_bytes(RAW_PACKAGE_CONTENT)
        self.other_package = self.root / "other-package.tgz"
        self.other_package.write_bytes(RAW_OTHER_CONTENT)
        self.env = {
            **os.environ,
            "PATH": str(self.bin) + ":" + os.environ["PATH"],
            "CALL_LOG": str(self.log),
            "STATE": str(self.state),
            "FAKE_DIGEST": self.digest,
            "PACKAGE_SOURCE": str(self.package),
            "OTHER_PACKAGE_SOURCE": str(self.other_package),
            "CHART_MTIME_STATE": str(self.root / "chart-mtime"),
            "OCI_SOURCE": str(self.oci_source),
            "CONTENT_DIGEST": CONTENT_DIGEST,
            "TAMPER": "",
            "CHART_CAPTURE": "",
            "CHART_VERSION_STATE": str(self.root / "chart-version"),
            "HIROBA_PYTHON": sys.executable,
            "GHCR_ACTOR": "octocat",
            "GHCR_TOKEN": "secret-token",
        }

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write_layout(
        self, mode: str = "default", document_media_type: str | None = None,
        package_content: bytes = PACKAGE_CONTENT,
    ) -> None:
        content_digest = hashlib.sha256(package_content).hexdigest()
        content_layer = {"mediaType": CONTENT_MEDIA, "digest": "sha256:" + content_digest, "size": len(package_content)}
        other_layer = {"mediaType": CONTENT_MEDIA, "digest": "sha256:" + OTHER_DIGEST, "size": len(OTHER_CONTENT)}
        layers = {
            "default": [content_layer],
            "missing": [dict(content_layer, mediaType="application/octet-stream")],
            "ambiguous": [content_layer, other_layer],
        }[mode]
        self.manifest = chart_manifest(layers, document_media_type)
        self.digest = "sha256:" + hashlib.sha256(self.manifest).hexdigest()
        if self.oci_source.exists():
            shutil.rmtree(self.oci_source)
        files = {
            "oci-layout": json.dumps({"imageLayoutVersion": "1.0.0"}).encode(),
            "index.json": json.dumps({
                "schemaVersion": 2,
                "mediaType": INDEX_MEDIA,
                "manifests": [{"mediaType": MANIFEST_MEDIA, "digest": self.digest, "size": len(self.manifest)}],
            }).encode(),
            "blobs/sha256/" + self.digest.removeprefix("sha256:"): self.manifest,
            "blobs/sha256/" + CONFIG_DIGEST: CONFIG_CONTENT,
            "blobs/sha256/" + content_digest: package_content,
            "blobs/sha256/" + OTHER_DIGEST: OTHER_CONTENT,
        }
        for name, data in files.items():
            path = self.oci_source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        if hasattr(self, "env"):
            self.env["FAKE_DIGEST"] = self.digest
            self.env["CONTENT_DIGEST"] = content_digest

    def run_chart(self, repair: bool = False, channel: str = "") -> subprocess.CompletedProcess[str]:
        args = ["bash", str(SCRIPT), "--root", str(self.root), "--chart", "example", "--version", "0.1.0", "--repository-base", "ghcr.io/7k-hiroba/app/charts", "--source-sha", "f" * 40, "--output", str(self.root / "artifact.json"), "--channel", channel]
        if repair:
            args += ["--repair", "true"]
        return subprocess.run(args, env=self.env, text=True, capture_output=True, check=False)

    def run_evidence_step(self, standalone: bool, chart_lifecycle: bool = False) -> subprocess.CompletedProcess[str]:
        workflow = yaml.safe_load((ROOT / ".github/workflows/release-chart.yml").read_text())
        step = next(step for step in workflow["jobs"]["publish"]["steps"] if step.get("name") == "Add exact-source chart and stack test results")
        self.evidence_step = step
        script = step["run"].replace("${{ inputs.source-sha }}", "a" * 40)
        env = {
            **os.environ,
            "REQUIRED_LANES": "chart chart-lifecycle-example" if chart_lifecycle else "chart stack-lifecycle",
            "STANDALONE": str(standalone).lower(),
            "CHART_LIFECYCLE_LANE": "chart-lifecycle-example" if chart_lifecycle else "",
        }
        if not standalone:
            evidence = self.root / "evidence"
            evidence.mkdir(exist_ok=True)
            (evidence / "chart.json").write_text(json.dumps({
                "schema": "inari.lane-result.v1", "lane": "chart", "status": "passed", "sourceSha": "a" * 40,
            }))
        return subprocess.run(["bash", "-c", script], cwd=self.root, env=env, text=True, capture_output=True, check=False)

    def test_nonstandalone_chart_publish_uses_aggregated_stack_artifact(self) -> None:
        evidence = self.root / "evidence"
        evidence.mkdir()
        expected = '{"lane":"stack-lifecycle","source":"actual-artifact"}\n'
        (evidence / "stack-lifecycle.json").write_text(expected)
        result = self.run_evidence_step(False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.evidence_step["env"].get("STANDALONE"), "${{ inputs.standalone }}")
        self.assertEqual((evidence / "stack-lifecycle.json").read_text(), expected)

    def test_standalone_chart_publish_copies_stack_artifact(self) -> None:
        artifact = self.root / "stack-lifecycle-evidence/evidence"
        artifact.mkdir(parents=True)
        expected = '{"lane":"stack-lifecycle","source":"standalone-artifact"}\n'
        (artifact / "stack-lifecycle.json").write_text(expected)
        result = self.run_evidence_step(True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / "evidence/stack-lifecycle.json").read_text(), expected)

    def test_chart_publish_rejects_missing_stack_artifact(self) -> None:
        for standalone in (False, True):
            with self.subTest(standalone=standalone):
                result = self.run_evidence_step(standalone)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("stack-lifecycle", result.stdout + result.stderr)
                self.assertFalse((self.root / "evidence/artifact-chart-example.json").exists())

    def test_nonstandalone_chart_publish_uses_aggregated_chart_lifecycle_artifact(self) -> None:
        evidence = self.root / "evidence"
        evidence.mkdir()
        expected = '{"lane":"chart-lifecycle-example","source":"actual-artifact"}\n'
        (evidence / "chart-lifecycle-example.json").write_text(expected)
        result = self.run_evidence_step(False, chart_lifecycle=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((evidence / "chart-lifecycle-example.json").read_text(), expected)

    def test_standalone_chart_publish_copies_chart_lifecycle_artifact(self) -> None:
        artifact = self.root / "chart-lifecycle-evidence"
        artifact.mkdir(parents=True)
        expected = '{"lane":"chart-lifecycle-example","source":"standalone-artifact"}\n'
        (artifact / "chart-lifecycle-example.json").write_text(expected)
        result = self.run_evidence_step(True, chart_lifecycle=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        output = self.root / "evidence/chart-lifecycle-example.json"
        self.assertTrue(output.exists())
        self.assertEqual(output.read_text(), expected)

    def test_chart_publish_rejects_missing_chart_lifecycle_artifact(self) -> None:
        for standalone in (False, True):
            with self.subTest(standalone=standalone):
                result = self.run_evidence_step(standalone, chart_lifecycle=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("chart-lifecycle", result.stdout + result.stderr)

    def test_pushes_chart_and_records_digest(self) -> None:
        result = self.run_chart()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        artifact = json.loads((self.root / "artifact.json").read_text())
        self.assertEqual(artifact["digest"], DIGEST)
        calls = self.log.read_text()
        self.assertIn("helm push", calls)
        self.assertIn(f"ghcr.io/7k-hiroba/app/charts/example@{DIGEST}", calls)

    def test_exact_digest_layout_copy_compares_content_without_title(self) -> None:
        result = self.run_chart()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("org.opencontainers.image.title", self.manifest.decode())
        self.assertNotIn("mediaType", json.loads(self.manifest))
        calls = self.log.read_text()
        self.assertIn(f"oras copy ghcr.io/7k-hiroba/app/charts/example@{DIGEST} --to-oci-layout", calls)
        script = SCRIPT.read_text()
        self.assertNotIn("oras pull", script)
        self.assertIn('cmp "$PACKAGE" "$CHART_BLOB"', script)

    def test_rejects_missing_and_ambiguous_chart_content_layers(self) -> None:
        for mode in ("missing", "ambiguous"):
            with self.subTest(mode=mode):
                self.write_layout(mode)
                self.state.unlink(missing_ok=True)
                self.log.unlink(missing_ok=True)
                result = self.run_chart()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("exactly one Helm chart content layer", result.stdout + result.stderr)

    def test_rejects_wrong_manifest_digest(self) -> None:
        index_path = self.oci_source / "index.json"
        index = json.loads(index_path.read_text())
        index["manifests"][0]["digest"] = "sha256:" + "d" * 64
        index_path.write_text(json.dumps(index))
        result = self.run_chart()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("digest", (result.stdout + result.stderr).lower())
        self.assertFalse((self.root / "artifact.json").exists())

    def test_rejects_present_wrong_manifest_media_type(self) -> None:
        self.write_layout(document_media_type=INDEX_MEDIA)
        result = self.run_chart()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid OCI index/manifest chain", result.stdout + result.stderr)
        self.assertFalse((self.root / "artifact.json").exists())

    def test_crane_login_precedes_every_digest_without_token_output(self) -> None:
        result = self.run_chart()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("secret-token", result.stdout + result.stderr)
        calls = self.log.read_text()
        self.assertNotIn("secret-token", calls)
        crane_calls = [line for line in calls.splitlines() if line.startswith("crane ")]
        login = "crane auth login ghcr.io -u octocat -p [masked]"
        digest = "crane digest ghcr.io/7k-hiroba/app/charts/example:0.1.0"
        self.assertEqual(crane_calls, [login, digest, login, digest, login, digest])
        script = SCRIPT.read_text()
        self.assertIn('crane auth login ghcr.io -u "$GHCR_ACTOR" -p "$GHCR_TOKEN"', script)
        self.assertNotIn("crane login ghcr.io", script)

        workflow = yaml.safe_load((ROOT / ".github/workflows/release-chart.yml").read_text())
        publish = next(step for step in workflow["jobs"]["publish"]["steps"] if step.get("id") == "publish")
        self.assertEqual(publish["env"]["GHCR_ACTOR"], "${{ github.actor }}")
        self.assertEqual(publish["env"]["GHCR_TOKEN"], "${{ secrets.GITHUB_TOKEN }}")

    def test_pinned_crane_cli_rejects_legacy_login_offline(self) -> None:
        configured = os.environ.get("HIROBA_CRANE")
        if configured:
            crane = Path(configured)
        else:
            install_env = {**os.environ, "RUNNER_TEMP": str(self.root), "GITHUB_PATH": ""}
            installed = subprocess.run(["bash", str(ROOT / "scripts/install-ci-tools.sh"), "crane"], env=install_env, text=True, capture_output=True, check=False)
            self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
            crane = self.root / "hiroba-bin/crane"
        version = subprocess.run([str(crane), "version"], text=True, capture_output=True, check=False)
        self.assertEqual(version.returncode, 0, version.stdout + version.stderr)
        self.assertEqual(version.stdout.strip(), "0.20.7")
        supported = subprocess.run([str(crane), "auth", "login", "--help"], text=True, capture_output=True, check=False)
        self.assertEqual(supported.returncode, 0, supported.stdout + supported.stderr)
        self.assertIn("crane auth login [OPTIONS] [SERVER]", supported.stdout)
        legacy = subprocess.run([str(crane), "login", "--help"], text=True, capture_output=True, check=False)
        self.assertNotEqual(legacy.returncode, 0, legacy.stdout + legacy.stderr)
        self.assertIn('unknown command "login"', legacy.stdout + legacy.stderr)

    def test_new_chart_tampered_exact_digest_layout_copy_fails(self) -> None:
        self.env["TAMPER"] = "yes"
        result = self.run_chart()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("helm push", self.log.read_text())
        self.assertIn("oras copy", self.log.read_text())
        self.assertFalse((self.root / "artifact.json").exists())

    def test_repeated_package_is_byte_identical_across_source_mtimes(self) -> None:
        first = self.run_chart()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        expected = json.loads((self.root / "artifact.json").read_text())["digest"]
        os.utime(self.chart / "Chart.yaml", (1, 1))
        self.state.unlink()
        (self.root / "artifact.json").unlink()
        second = self.run_chart()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(json.loads((self.root / "artifact.json").read_text())["digest"], expected)

    def test_repeated_package_is_byte_identical_across_raw_tar_order(self) -> None:
        first = self.run_chart()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        expected = json.loads((self.root / "artifact.json").read_text())["digest"]
        self.state.unlink()
        (self.root / "artifact.json").unlink()
        self.env["RAW_REVERSE"] = "1"
        second = self.run_chart()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(json.loads((self.root / "artifact.json").read_text())["digest"], expected)

    def test_existing_identical_chart_is_reused(self) -> None:
        self.state.write_text(DIGEST)
        result = self.run_chart()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("helm push", self.log.read_text())

    def test_existing_tampered_chart_fails(self) -> None:
        self.state.write_text(DIGEST)
        self.env["TAMPER"] = "yes"
        result = self.run_chart()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("helm push", self.log.read_text())

    def test_edge_channel_is_recorded_without_changing_immutable_version(self) -> None:
        result = self.run_chart(channel="edge")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        artifact = json.loads((self.root / "artifact.json").read_text())
        self.assertEqual(artifact["channel"], "edge")
        self.assertEqual(artifact["tag"], "0.1.0")
        self.assertEqual(artifact["releaseTag"], "example-v0.1.0")

    def test_uses_configured_charts_root(self) -> None:
        configured = self.root / "helm/example"
        configured.parent.mkdir()
        self.chart.rename(configured)
        (self.root / ".hiroba.yaml").write_text("components:\n  chartsRoot: helm\n")
        result = self.run_chart()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("helm package ", self.log.read_text())
        self.assertIn("/helm/example", self.log.read_text())

    def test_uses_opt_in_chart_release_component(self) -> None:
        (self.root / ".hiroba.yaml").write_text("components:\n  chartsRoot: charts\nreleaseComponents:\n  charts/example: chart-example\n")
        result = self.run_chart()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        artifact = json.loads((self.root / "artifact.json").read_text())
        self.assertEqual(artifact["releaseTag"], "chart-example-v0.1.0")

    def test_edge_packages_prerelease_in_temporary_chart_without_source_mutation(self) -> None:
        source_chart = self.chart / "Chart.yaml"
        original = source_chart.read_bytes()
        capture = self.root / "packaged-Chart.yaml"
        self.env["CHART_CAPTURE"] = str(capture)
        version = "0.2.0-0123456"
        self.write_layout(package_content=chart_archive(canonical=True, version=version))
        result = subprocess.run([
            "bash", str(SCRIPT), "--root", str(self.root), "--chart", "example", "--version", "0.2.0-0123456",
            "--repository-base", "ghcr.io/7k-hiroba/app/charts", "--source-sha", "f" * 40,
            "--output", str(self.root / "artifact.json"), "--channel", "edge",
        ], env=self.env, text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(source_chart.read_bytes(), original)
        self.assertIn("version: 0.2.0-0123456", capture.read_text())
        artifact = json.loads((self.root / "artifact.json").read_text())
        self.assertEqual(artifact["tag"], "0.2.0-0123456")
        self.assertEqual(artifact["releaseTag"], "example-v0.2.0-0123456")
        self.assertIn("example-0.2.0-0123456.tgz", self.log.read_text())

    def test_repair_requires_existing_tag_at_current_source(self) -> None:
        result = self.run_chart(repair=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tag", (result.stdout + result.stderr).lower())
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
