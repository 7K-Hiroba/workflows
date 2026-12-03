#!/usr/bin/env python3
"""Render or check the isolated external reusable-consumer contract."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.external_consumer_contract import (  # noqa: E402
    CAPABILITIES,
    ContractBinding,
    conditional_lanes,
    render_consumer_workflow,
    render_contract,
    validate_external_references,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    render = commands.add_parser("render")
    render.add_argument("--candidate-sha", required=True)
    render.add_argument("--consumer-source-sha", required=True)
    render.add_argument("--run-id", required=True)
    render.add_argument("--run-attempt", default="1")
    render.add_argument("--capability", action="append", choices=CAPABILITIES, default=[])
    render.add_argument("--changed-file", action="append", default=[])
    render.add_argument("--contract-output", type=Path, required=True)
    render.add_argument("--workflow-output", type=Path, required=True)
    caller = commands.add_parser("render-caller")
    caller.add_argument("--candidate-sha", required=True)
    caller.add_argument("--workflow-output", type=Path, required=True)
    check = commands.add_parser("check-caller")
    check.add_argument("--candidate-sha", required=True)
    check.add_argument("--caller", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "render-caller":
            binding = ContractBinding(args.candidate_sha, "0" * 40, "1", "1")
            args.workflow_output.parent.mkdir(parents=True, exist_ok=True)
            args.workflow_output.write_text(render_consumer_workflow(binding), encoding="utf-8")
            print(json.dumps({"status": "rendered", "candidateSha": binding.candidate_sha}))
            return 0
        if args.command == "check-caller":
            references = validate_external_references(
                args.caller.read_text(encoding="utf-8"), candidate_sha=args.candidate_sha,
            )
            print(json.dumps({"status": "passed", "references": references}, sort_keys=True))
            return 0
        binding = ContractBinding(args.candidate_sha, args.consumer_source_sha, args.run_id, args.run_attempt)
        capabilities = tuple(args.capability or CAPABILITIES)
        contract = render_contract(binding, capabilities=capabilities)
        contract["conditionalLanes"] = conditional_lanes(
            binding, changed_paths=args.changed_file, base_capabilities=capabilities,
        )
        args.contract_output.parent.mkdir(parents=True, exist_ok=True)
        args.workflow_output.parent.mkdir(parents=True, exist_ok=True)
        args.contract_output.write_text(json.dumps(contract, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        args.workflow_output.write_text(render_consumer_workflow(binding), encoding="utf-8")
        print(json.dumps({"status": "rendered", "candidateSha": binding.candidate_sha, "lanes": len(contract["conditionalLanes"])}))
        return 0
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"external consumer contract failed closed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
