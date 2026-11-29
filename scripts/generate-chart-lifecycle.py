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
from lib.chart_lifecycle import canonicalize_package, is_producer_fixture_root  # noqa: E402
from lib.chart_testing import load as load_chart_test  # noqa: E402

LIBRARY_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_ROOT = LIBRARY_ROOT / "scripts"
FIXTURES_ROOT = LIBRARY_ROOT / "tests/fixtures"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
PROVENANCE_SCHEMA = "inari.chart-lifecycle-fixture-provenance.v1"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def chart_metadata(source: Path) -> dict[str, str]:
    document = yaml.safe_load((source / "Chart.yaml").read_text(encoding="utf-8"))
    if not isinstance(document, dict) or not document.get("name") or not document.get("version"):
        raise ValueError(f"chart source has invalid name/version metadata: {source}")
    return {"name": str(document["name"]), "version": str(document["version"])}


def package_metadata(package: Path, helm: Path) -> dict[str, str]:
    result = subprocess.run(
        [str(helm), "show", "chart", str(package)], check=True, text=True, capture_output=True,
    )
    document = yaml.safe_load(result.stdout)
    if not isinstance(document, dict) or not document.get("name") or not document.get("version"):
        raise ValueError(f"chart package has invalid metadata: {package}")
    return {"name": str(document["name"]), "version": str(document["version"])}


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
    destination = work / label / "package"
    destination.mkdir(parents=True)
    subprocess.run(
        [str(helm), "package", str(copied), "--destination", str(destination)],
        check=True, text=True, capture_output=True,
    )
    raw = destination / f"{metadata['name']}-{metadata['version']}.tgz"
    if not raw.is_file():
        raise ValueError(f"pinned Helm did not create expected {label} archive")
    canonical = work / label / "canonical.tgz"
    canonicalize_package(raw, canonical)
    packaged = package_metadata(canonical, helm)
    if packaged != metadata:
        raise ValueError(f"{label} archive metadata differs from its reviewed source")
    return canonical.read_bytes(), packaged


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
        "archiveCanonicalization": "sorted members, normalized tar metadata, zero gzip mtime",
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
        for relative, content in sorted(outputs.items()):
            path = root / relative
            if args.check:
                if not path.is_file() or path.read_bytes() != content:
                    errors.append(f"{relative} is out of date; run the canonical chart lifecycle generator")
                continue
            if path.is_file() and path.read_bytes() == content:
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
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
