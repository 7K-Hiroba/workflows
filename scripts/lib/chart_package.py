"""Canonical Helm chart archive construction with stable tar/gzip metadata."""

from __future__ import annotations

import gzip
import io
import os
import subprocess
import tarfile
import tempfile
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import yaml


CANONICALIZATION_ALGORITHM = "inari.chart-archive.v1"
GZIP_HEADER = bytes.fromhex("1f8b08000000000002ff")


def _member_name(member: tarfile.TarInfo) -> str:
    name = member.name.rstrip("/") if member.isdir() else member.name
    if not name or name.startswith("/") or "\\" in name or "\x00" in name:
        raise ValueError(f"chart package contains an unsafe member path: {member.name!r}")
    if any(part in {"", ".", ".."} for part in name.split("/")):
        raise ValueError(f"chart package contains an unsafe member path: {member.name!r}")
    return name


@contextmanager
def _open_archive(source: Path) -> Iterator[tarfile.TarFile]:
    try:
        decompressor = zlib.decompressobj(wbits=31)
        uncompressed = decompressor.decompress(source.read_bytes()) + decompressor.flush()
        if not decompressor.eof:
            raise ValueError(f"chart package has an incomplete gzip stream: {source}")
        if decompressor.unused_data:
            raise ValueError(f"chart package has trailing or additional gzip data: {source}")
        with tarfile.open(fileobj=io.BytesIO(uncompressed), mode="r:") as archive:
            yield archive
    except (tarfile.TarError, EOFError, zlib.error) as error:
        raise ValueError(f"chart package is not valid tar/gzip: {source}") from error


def _canonical_bytes(source: Path) -> bytes:
    files: dict[str, bytes] = {}
    modes: dict[str, int] = {}
    names: set[str] = set()
    roots: set[str] = set()
    with _open_archive(source) as archive:
        members = archive.getmembers()
        if any(not (member.isfile() or member.isdir()) for member in members):
            raise ValueError("chart package contains an unsupported non-regular member")
        for member in members:
            name = _member_name(member)
            if name in names:
                raise ValueError(f"chart package contains a duplicate member path: {name}")
            names.add(name)
            roots.add(name.split("/", 1)[0])
            if member.isdir():
                continue
            extracted = archive.extractfile(member)
            if extracted is None:
                raise ValueError(f"chart package member cannot be read: {name}")
            data = extracted.read()
            if len(data) != member.size:
                raise ValueError(f"chart package member size is invalid: {name}")
            files[name] = data
            modes[name] = member.mode
    if len(roots) != 1:
        raise ValueError("chart package must contain exactly one chart root")
    root = next(iter(roots))
    metadata_name = f"{root}/Chart.yaml"
    if metadata_name not in files:
        raise ValueError("chart package must contain exactly one root Chart.yaml")
    document = yaml.safe_load(files[metadata_name])
    if not isinstance(document, dict) or document.get("name") != root or not document.get("version"):
        raise ValueError("chart package root Chart.yaml does not match its chart name/version")

    output = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=output, compresslevel=9, mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
            for name in sorted(files):
                data = files[name]
                member = tarfile.TarInfo(name)
                member.size = len(data)
                member.mtime = 0
                member.mode = 0o755 if modes[name] & 0o111 else 0o644
                member.uid = 0
                member.gid = 0
                member.uname = ""
                member.gname = ""
                member.type = tarfile.REGTYPE
                member.pax_headers = {}
                archive.addfile(member, io.BytesIO(data))
    result = output.getvalue()
    if not result.startswith(GZIP_HEADER):
        raise ValueError("canonical chart gzip header is not deterministic on this runtime")
    return result


def _write_if_changed(destination: Path, content: bytes, *, check: bool = False) -> bool:
    if destination.is_symlink() or (destination.exists() and not destination.is_file()):
        raise ValueError(f"canonical chart output must be a regular non-symlink file: {destination}")
    if destination.is_file() and destination.read_bytes() == content:
        return False
    if check:
        raise ValueError(f"canonical chart package is out of date: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_name = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=f".{destination.name}.", dir=destination.parent, delete=False,
        ) as temporary:
            temporary_name = temporary.name
            temporary.write(content)
        Path(temporary_name).chmod(0o644)
        os.replace(temporary_name, destination)
    finally:
        if temporary_name:
            Path(temporary_name).unlink(missing_ok=True)
    return True


def canonicalize_package(source: Path, destination: Path, *, check: bool = False) -> None:
    """Construct a stable archive envelope without changing logical chart files."""
    if source.resolve() == destination.resolve():
        raise ValueError("canonical package input and output must differ")
    _write_if_changed(destination, _canonical_bytes(source), check=check)


def chart_metadata(source: Path) -> dict[str, str]:
    document = yaml.safe_load((source / "Chart.yaml").read_text(encoding="utf-8"))
    if not isinstance(document, dict) or not document.get("name") or not document.get("version"):
        raise ValueError(f"chart source has invalid name/version metadata: {source}")
    result = {"name": str(document["name"]), "version": str(document["version"])}
    for value in result.values():
        if value in {".", ".."} or any(character in value for character in ("/", "\\", "\x00")):
            raise ValueError(f"chart source has unsafe name/version metadata: {source}")
    return result


def _helm_environment(work: Path) -> dict[str, str]:
    environment = {
        key: value for key, value in os.environ.items()
        if key not in {"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"}
    }
    plugins = work / "helm-plugins"
    plugins.mkdir(exist_ok=True)
    environment["HELM_PLUGINS"] = str(plugins)
    return environment


def _run_helm(arguments: list[str], environment: dict[str, str]) -> str:
    result = subprocess.run(arguments, text=True, capture_output=True, check=False, env=environment)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise ValueError(f"Helm command failed: {detail}")
    return result.stdout


def package_chart(
    chart: Path,
    output: Path,
    helm: Path,
    *,
    version: str | None = None,
    check: bool = False,
) -> Path:
    """Package prepared chart source and atomically emit only canonical bytes."""
    if chart.is_symlink():
        raise ValueError(f"chart source must not be a symlink: {chart}")
    chart = chart.resolve()
    output = Path(os.path.abspath(output))
    if output.is_symlink() or (output.exists() and not output.is_file()):
        raise ValueError(f"canonical chart output must be a regular non-symlink file: {output}")
    output = Path(os.path.realpath(output.parent)) / output.name
    if not chart.is_dir() or any(path.is_symlink() for path in chart.rglob("*")):
        raise ValueError(f"chart source must be a directory without symlinks: {chart}")
    if output.is_relative_to(chart):
        raise ValueError("canonical chart output must be outside the packaged chart source")
    metadata = chart_metadata(chart)
    expected = {"name": metadata["name"], "version": str(version) if version is not None else metadata["version"]}
    if expected["version"] in {".", ".."} or any(character in expected["version"] for character in ("/", "\\", "\x00")):
        raise ValueError("chart package version override is unsafe")
    with tempfile.TemporaryDirectory(prefix="hiroba-chart-package-") as temporary:
        work = Path(temporary)
        environment = _helm_environment(work)
        raw_directory = work / "raw"
        raw_directory.mkdir()
        command = [str(helm), "package", str(chart), "--destination", str(raw_directory)]
        if version is not None:
            command.extend(["--version", expected["version"]])
        _run_helm(command, environment)
        raw = raw_directory / f"{expected['name']}-{expected['version']}.tgz"
        if not raw.is_file():
            raise ValueError(f"Helm did not create the expected chart package: {raw.name}")
        content = _canonical_bytes(raw)
        canonical = work / "canonical.tgz"
        canonical.write_bytes(content)
        packaged_document = yaml.safe_load(_run_helm(
            [str(helm), "show", "chart", str(canonical)], environment,
        ))
        if not isinstance(packaged_document, dict):
            raise ValueError("canonical chart package metadata is invalid")
        packaged = {
            "name": str(packaged_document.get("name", "")),
            "version": str(packaged_document.get("version", "")),
        }
        if packaged != expected:
            raise ValueError(f"canonical chart metadata differs from its reviewed source: {packaged} != {expected}")
        _write_if_changed(output, content, check=check)
    return output
