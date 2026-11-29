#!/usr/bin/env python3
"""Package prepared Helm chart source into a deterministic canonical archive."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.chart_package import package_chart  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chart", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--helm", type=Path, required=True)
    parser.add_argument("--version")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        output = package_chart(
            args.chart, args.output, args.helm,
            version=args.version, check=args.check,
        )
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError) as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    print("canonical chart package is in sync" if args.check else output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
