#!/usr/bin/env python3
"""Generate deterministic reviewed chart lifecycle archives and provenance."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.chart_lifecycle import is_producer_fixture_root  # noqa: E402
from lib.chart_package import CANONICALIZATION_ALGORITHM, chart_metadata, package_chart  # noqa: E402
from lib.chart_testing import load as load_chart_test  # noqa: E402

LIBRARY_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_ROOT = LIBRARY_ROOT / "scripts"
FIXTURES_ROOT = LIBRARY_ROOT / "tests/fixtures"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
PROVENANCE_SCHEMA = "inari.chart-lifecycle-fixture-provenance.v1"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_no_symlinks(source: Path) -> None:
    if any(path.is_symlink() for path in source.rglob("*")):
        raise ValueError(f"chart source contains a symlink: {source}")


def package_source(source: Path, work: Path, helm: Path, label: str) -> tuple[bytes, dict[str, str]]:
    copied = work / label / "source"
    verify_no_symlinks(source)
    shutil.copytree(source, copied)
    verify_no_symlinks(copied)
    # Dependency archives are reproducibly resolved from reviewed Chart.yaml/Chart.lock.
    shutil.rmtree(copied / "charts", ignore_errors=True)
    prepare_environment = {
        key: value for key, value in os.environ.items()
        if key not in {"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"}
    }
    prepare_environment["PATH"] = str(helm.parent) + os.pathsep + prepare_environment.get("PATH", "")
    subprocess.run(
        [sys.executable, str(SCRIPT_ROOT / "prepare-chart.py"), "--chart", str(copied)],
        check=True, text=True, capture_output=True, env=prepare_environment,
    )
    for path in copied.rglob("*"):
        if path.is_file():
            os.utime(path, (0, 0))
    metadata = chart_metadata(copied)
    canonical = work / label / "canonical.tgz"
    package_chart(copied, canonical, helm)
    return canonical.read_bytes(), metadata


def validate_output_paths(root: Path, declaration: dict[str, Any]) -> None:
    upgrade = declaration["upgrade"]
    generation = upgrade.get("generation")
    if generation is None:
        raise ValueError(f"{declaration['chart']}: upgrade.generation is required for canonical regeneration")
    previous = Path(upgrade["previousPackage"])
    current = Path(upgrade["currentPackage"])
    provenance = Path(generation["provenance"])
    if previous == current or previous.name == current.name:
        raise ValueError("previous and current lifecycle package outputs must be distinct")
    if previous.parent != current.parent or current.parent != provenance.parent:
        raise ValueError("generated lifecycle packages and provenance must share one fixture directory")
    for value in (previous, current, provenance):
        candidate = root / value
        if candidate.is_symlink():
            raise ValueError(f"generated output must not be a symlink: {value}")


def generate_outputs(
    root: Path,
    chart: str,
    *,
    workflow_sha: str,
    helm: Path,
    helm_archive: Path,
    pins_path: Path,
    producer_fixture: bool = False,
    scope_root: Path | None = None,
) -> dict[str, bytes]:
    root = root.resolve()
    scope_root = (scope_root or root).resolve()
    if producer_fixture:
        if not is_producer_fixture_root(scope_root):
            raise ValueError("producer-test-fixture scope is restricted to workflows/tests/fixtures")
        scope = "producer-test-fixture"
    else:
        if not SHA_RE.fullmatch(workflow_sha):
            raise ValueError("external consumer generation requires a full immutable workflow SHA")
        scope = "external-consumer"
    pins = json.loads(pins_path.read_text(encoding="utf-8"))
    expected = pins["tools"]["helm"]
    expected_version = str(expected["version"])
    expected_archive = str(expected["sha256"])
    actual_archive = sha256_bytes(helm_archive.read_bytes())
    if actual_archive != expected_archive:
        raise ValueError("Helm archive SHA-256 does not match the trusted pin")
    version_result = subprocess.run(
        [str(helm), "version", "--template", "{{.Version}}"], check=True, text=True, capture_output=True,
    )
    actual_version = version_result.stdout.strip().removeprefix("v")
    if actual_version != expected_version:
        raise ValueError(f"Helm {expected_version} is required, found {actual_version}")

    declaration = load_chart_test(root, chart, require_packages=False)
    if "upgrade" not in declaration:
        raise ValueError(f"{chart}: chart does not declare an upgrade lifecycle")
    declaration["chart"] = chart
    validate_output_paths(root, declaration)
    upgrade = declaration["upgrade"]
    generation = upgrade["generation"]
    previous_source = root / generation["previousSource"]
    current_source = root / chart
    previous_metadata = chart_metadata(previous_source)
    current_metadata = chart_metadata(current_source)
    if previous_metadata["name"] != current_metadata["name"]:
        raise ValueError("previous and current chart names must match")
    if previous_metadata["version"] == current_metadata["version"]:
        raise ValueError("previous and current chart versions must differ")

    with tempfile.TemporaryDirectory(prefix="hiroba-chart-generate-") as temporary:
        work = Path(temporary)
        previous_bytes, previous_package = package_source(previous_source, work, helm, "previous")
        current_bytes, current_package = package_source(current_source, work, helm, "current")
    if previous_package != previous_metadata or current_package != current_metadata:
        raise ValueError("packaged chart metadata changed during canonical generation")
    previous_digest = "sha256:" + sha256_bytes(previous_bytes)
    current_digest = "sha256:" + sha256_bytes(current_bytes)
    if previous_digest == current_digest:
        raise ValueError("previous and current chart package digests must differ")

    generator = {
        "scope": scope,
        "helmVersion": expected_version,
        "helmArchiveSha256": expected_archive,
        "sourceFileMtimes": "unix-epoch",
        "archiveCanonicalization": CANONICALIZATION_ALGORITHM,
        "command": "scripts/generate-chart-lifecycle.py --root <consumer> --chart <chart> --workflow-sha <immutable-R>",
    }
    if scope == "external-consumer":
        generator["workflowSha"] = workflow_sha
    provenance = {
        "schema": PROVENANCE_SCHEMA,
        "generator": generator,
        "packages": [
            {
                "phase": "install",
                "file": Path(upgrade["previousPackage"]).name,
                "source": generation["previousSource"],
                "chartVersion": previous_metadata["version"],
                "sha256": previous_digest,
            },
            {
                "phase": "upgrade",
                "file": Path(upgrade["currentPackage"]).name,
                "source": chart,
                "chartVersion": current_metadata["version"],
                "sha256": current_digest,
            },
        ],
    }
    return {
        Path(upgrade["previousPackage"]).as_posix(): previous_bytes,
        Path(upgrade["currentPackage"]).as_posix(): current_bytes,
        Path(generation["provenance"]).as_posix(): (json.dumps(provenance, indent=2, sort_keys=True) + "\n").encode(),
    }


def generate_twice(root: Path, chart: str, **kwargs: Any) -> dict[str, bytes]:
    first = generate_outputs(root, chart, **kwargs)
    second = generate_outputs(root, chart, **kwargs)
    if first != second:
        raise ValueError("two independent chart lifecycle generations were not byte-identical")
    return first


def _publish_outputs(root: Path, outputs: dict[str, bytes]) -> None:
    """Stage every output and restore all published files if any replacement fails."""
    if not outputs:
        raise ValueError("canonical lifecycle generation has no declared outputs")
    paths = {relative: root / relative for relative in sorted(outputs)}
    parents = {path.parent for path in paths.values()}
    if len(parents) != 1:
        raise ValueError("canonical lifecycle outputs must share one fixture directory")
    parent = next(iter(parents))
    if not parent.is_dir():
        raise ValueError(f"canonical lifecycle output directory is missing: {parent}")
    for relative, path in paths.items():
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"generated output must be a regular non-symlink file: {relative}")

    changed = [
        relative for relative, content in sorted(outputs.items())
        if not paths[relative].is_file() or paths[relative].read_bytes() != content
    ]
    if not changed:
        return

    with tempfile.TemporaryDirectory(prefix=".hiroba-chart-lifecycle-", dir=parent) as temporary:
        stage = Path(temporary)
        staged = {}
        for index, (relative, content) in enumerate(sorted(outputs.items())):
            candidate = stage / f"new-{index}"
            candidate.write_bytes(content)
            candidate.chmod(0o644)
            staged[relative] = candidate

        backups: dict[str, Path | None] = {}
        for index, relative in enumerate(changed):
            path = paths[relative]
            backup = stage / f"old-{index}"
            if path.is_file():
                shutil.copy2(path, backup)
                backups[relative] = backup
            else:
                backups[relative] = None

        published: list[str] = []
        try:
            for relative in changed:
                os.replace(staged[relative], paths[relative])
                published.append(relative)
        except OSError as error:
            rollback_errors = []
            for relative in reversed(published):
                try:
                    backup = backups[relative]
                    if backup is None:
                        paths[relative].unlink(missing_ok=True)
                    else:
                        os.replace(backup, paths[relative])
                except OSError as rollback_error:
                    rollback_errors.append(f"{relative}: {rollback_error}")
            if rollback_errors:
                raise OSError("canonical lifecycle rollback failed: " + "; ".join(rollback_errors)) from error
            raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--chart", required=True)
    parser.add_argument("--workflow-sha", default="")
    parser.add_argument("--helm", type=Path, required=True)
    parser.add_argument("--helm-archive", type=Path, required=True)
    parser.add_argument("--pins", type=Path, default=LIBRARY_ROOT / "pins/stack-testing.json")
    parser.add_argument("--producer-fixture", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        outputs = generate_twice(
            root,
            args.chart,
            workflow_sha=args.workflow_sha,
            helm=args.helm.resolve(),
            helm_archive=args.helm_archive.resolve(),
            pins_path=args.pins.resolve(),
            producer_fixture=args.producer_fixture,
        )
        errors = []
        if args.check:
            for relative, content in sorted(outputs.items()):
                path = root / relative
                if not path.is_file() or path.read_bytes() != content:
                    errors.append(f"{relative} is out of date; run the canonical chart lifecycle generator")
        else:
            _publish_outputs(root, outputs)
        if errors:
            for error in errors:
                print(f"::error::{error}", file=sys.stderr)
            return 1
        print("chart lifecycle outputs are in sync" if args.check else "generated deterministic chart lifecycle outputs")
        return 0
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, yaml.YAMLError, subprocess.CalledProcessError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
