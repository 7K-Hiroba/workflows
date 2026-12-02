"""Validation and immutable identity helpers for filtered release-please selection."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any

from lib.metadata import discover
from lib.paths import confined_path

RELEASE_PLEASE_VERSION = "17.6.0"
RELEASE_PLEASE_SOURCE_SHA = "712fcf01effd08d7b0e7b1fd3861f2cb388bc8d1"
RELEASE_PLEASE_INTEGRITY = "sha512-ItzkkEBeEbKsCrx7N1QlADrCahoONA4WPlsOinSnXTkqUBIWlHC6+S28VJ9PaHy7ZPSJwSQsRuDjI0/HL5G6hw=="
RELEASE_PLEASE_TARBALL_SHA256 = "c606f67cb5dac6f6c3a4d5229623712c1e2b6958889a159251840432ec103d8e"
SELECTOR_SCHEMA = "inari.release-pr-selector.v1"


def sha256_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def unique_json(raw: bytes, label: str) -> Any:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f"{label} contains duplicate key {key!r}")
            value[key] = item
        return value

    return json.loads(raw, object_pairs_hook=unique_object)


def validate_component_path(root: Path, value: str) -> str:
    """Require one exact canonical package path shared by discovery, config, and manifest."""
    root = root.resolve()
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("component path must be a nonempty exact discovered package path")
    if value in {".", ".."} or "\\" in value:
        raise ValueError("component path must be a confined relative package path, not a component name")
    pure = PurePosixPath(value)
    if pure.is_absolute() or ".." in pure.parts or pure.as_posix() != value:
        raise ValueError(f"component path is not an exact confined package path: {value!r}")
    resolved = confined_path(root, value, "component path")
    if resolved.relative_to(root).as_posix() != value:
        raise ValueError(f"component path is not canonical: {value!r}")

    config = unique_json((root / "release-please-config.json").read_bytes(), "release-please config")
    manifest = unique_json((root / ".release-please-manifest.json").read_bytes(), "release-please manifest")
    packages = config.get("packages") if isinstance(config, dict) else None
    if not isinstance(packages, dict) or not isinstance(manifest, dict):
        raise ValueError("release-please config packages and manifest must be mappings")
    aliases = []
    for key in packages:
        if not isinstance(key, str):
            continue
        normalized = PurePosixPath(key).as_posix()
        if normalized == value and key != value:
            aliases.append(key)
    if aliases:
        raise ValueError(f"component path has ambiguous normalized release-please aliases: {sorted(aliases)}")

    discovered = [
        item for item in discover(root)["components"]
        if item["path"] == value and (item["kind"] != "smoke" or item.get("fixtureOnly") is True)
    ]
    if len(discovered) != 1:
        raise ValueError(f"component path must match exactly one discovered release package: {value!r}")
    if value not in packages or value not in manifest:
        raise ValueError(f"component path is not an exact release-please config and manifest package: {value!r}")
    return value
