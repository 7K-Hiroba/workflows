"""Canonical Helm chart archive construction with stable tar/gzip metadata."""

from __future__ import annotations

import gzip
import io
import os
import tarfile
import tempfile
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


def _canonical_bytes(source: Path) -> bytes:
    files: dict[str, bytes] = {}
    modes: dict[str, int] = {}
    names: set[str] = set()
    roots: set[str] = set()
    with tarfile.open(source, "r:gz") as archive:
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
