#!/usr/bin/env python3
"""Select every untagged release-please component for one parallel build set."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.metadata import SHA_RE, discover  # noqa: E402
from lib.release_contract import contract, release_tag  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--registry-prefix", default="ghcr.io/7k-hiroba")
    args = parser.parse_args()
    if not SHA_RE.fullmatch(args.source_sha):
        parser.error("source SHA must be full 40 characters")
    root = args.root.resolve()
    plan = discover(root)
    config = json.loads((root / "release-please-config.json").read_text(encoding="utf-8"))
    package_paths = set(config.get("packages", {}))
    configured = [component for component in plan["components"] if component["path"] in package_paths]

    tags_by_identity: dict[str, list[str]] = {}
    for component in configured:
        tags_by_identity.setdefault(release_tag(component), []).append(component["path"])
    duplicates = sorted(tag for tag, paths in tags_by_identity.items() if len(paths) > 1)
    if duplicates:
        print(f"::error::duplicate release identities: {', '.join(duplicates)}", file=sys.stderr)
        return 1

    existing_tags = set(subprocess.check_output(["git", "-C", str(root), "tag", "--list"], text=True).splitlines())
    selected = []
    for component in configured:
        if release_tag(component) in existing_tags:
            continue
        selected.append({
            **component,
            **contract(component, plan["app"], args.registry_prefix),
            "app": plan["app"],
            "sourceSha": args.source_sha.lower(),
        })
    output = {
        "app": plan["app"],
        "registryPrefix": args.registry_prefix,
        "sourceSha": args.source_sha.lower(),
        "components": selected,
        "count": len(selected),
        "shouldPublish": bool(selected),
    }
    print(json.dumps(output, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
