"""Render and validate the CI-only external reusable-consumer contract."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Sequence

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DECIMAL_RE = re.compile(r"^[1-9][0-9]*$")
CAPABILITIES = ("chart", "package", "template", "extension", "ui", "observability", "smoke", "stack")
LIBRARY_WORKFLOW_RE = re.compile(
    r"^\s*uses:\s*(?:7K-Hiroba/workflows/\.github/workflows/|\$/\.github/workflows/)([A-Za-z0-9._-]+\.yml)(?:@([^\s#]+))?",
    re.MULTILINE,
)


@dataclass(frozen=True)
class ContractBinding:
    candidate_sha: str
    consumer_source_sha: str
    run_id: str
    run_attempt: str = "1"
    consumer_repository: str = "7K-Hiroba/workflows-contract-consumer"
    producer_repository: str = "7K-Hiroba/workflows"

    def __post_init__(self) -> None:
        if not SHA_RE.fullmatch(self.candidate_sha) or not SHA_RE.fullmatch(self.consumer_source_sha):
            raise ValueError("candidate and consumer source require lowercase 40-character SHAs")
        if not DECIMAL_RE.fullmatch(self.run_id):
            raise ValueError("contract run ID must be a positive decimal integer")
        if self.run_attempt != "1":
            raise ValueError("external contract qualification requires attempt 1")
        if self.consumer_repository != "7K-Hiroba/workflows-contract-consumer":
            raise ValueError("only the isolated synthetic consumer is allowed")
        if self.producer_repository != "7K-Hiroba/workflows":
            raise ValueError("unexpected producer repository")

    @property
    def registry_prefix(self) -> str:
        return f"ghcr.io/7k-hiroba/workflows/ci/contract/{self.run_id}/{self.run_attempt}"

    @property
    def channel(self) -> str:
        return f"ci-{self.run_id}-{self.run_attempt}"


def render_contract(binding: ContractBinding, *, capabilities: Sequence[str] = CAPABILITIES) -> dict:
    """Return exact inputs, outputs, lifecycle requirements, and evidence ledger."""
    declared = tuple(capabilities)
    if not declared or len(set(declared)) != len(declared) or any(item not in CAPABILITIES for item in declared):
        raise ValueError("capabilities must be unique declared generic capabilities")
    return {
        "schema": "inari.external-consumer-contract.v1",
        "purpose": "ci-only-synthetic-reusable-consumer",
        "candidateSha": binding.candidate_sha,
        "consumerSourceSha": binding.consumer_source_sha,
        "consumerRepository": binding.consumer_repository,
        "producerRepository": binding.producer_repository,
        "run": {
            "runId": binding.run_id,
            "runAttempt": binding.run_attempt,
            "registryPrefix": binding.registry_prefix,
            "channel": binding.channel,
            "concurrency": f"contract-{binding.run_id}-{binding.run_attempt}",
        },
        "inputs": {
            "appConfig": "inari.hiroba.app.v2",
            "archetype": "stack" if "stack" in declared else "non-stack",
            "capabilities": list(declared),
            "budgetSeconds": 1800,
            "protectedApproval": "one-explicit-ci-publish-gate",
        },
        "calls": [
            {
                "id": "select",
                "uses": f"{binding.producer_repository}/.github/workflows/release-please.yml@{binding.candidate_sha}",
                "with": {"root": ".", "app-id": "5765894", "component-path": ""},
                "outputs": ["status", "reconciliation-artifact", "canonical-noop-artifact", "budget-artifact"],
            },
            {
                "id": "release",
                "uses": f"{binding.producer_repository}/.github/workflows/release.yml@{binding.candidate_sha}",
                "with": {
                    "root": ".", "rehearsal": True, "environment": "ci-publish",
                    "registry-prefix": binding.registry_prefix,
                },
                "outputs": ["status", "budget-artifact", "channel-reconciliation-artifact"],
            },
        ],
        "lifecycle": {
            "stack": {
                "required": "stack" in declared,
                "freshCluster": True,
                "orderedOperations": ["install", "upgrade"],
                "sameCluster": True,
            },
            "chart": {
                "required": "chart" in declared,
                "freshCluster": True,
                "orderedOperations": ["install", "upgrade"],
                "sameCluster": True,
            },
            "consumerOwnsProductReadiness": True,
        },
        "verification": {
            "oidcIssuer": "https://token.actions.githubusercontent.com",
            "publisherSan": f"https://github.com/{binding.producer_repository}/.github/workflows/<actual-release-file>@{binding.candidate_sha}",
            "signature": "cosign-keyless",
            "provenance": "https://slsa.dev/provenance/v1",
            "predicate": "https://inari.dev/attestations/test-evidence/v1",
            "pullByDigestAndCompareCanonicalBytes": True,
        },
        "evidenceLedger": [
            "release-selection", "bounded-readback", "canonical-noop", "fresh-source-lanes",
            "install-same-cluster-upgrade", "artifact-digests", "verification-receipts",
            "signed-test-predicates", "slsa-v1-provenance", "signed-indexes",
            "run-scoped-channel-readback", "budget-checkpoints", "budget-terminal", "cleanup",
        ],
        "terminalBoundaries": {
            "finalize": "skipped", "edgeRelease": "skipped", "stablePublication": False,
            "deploymentOrAdmission": False, "automaticRetry": False,
        },
    }


def conditional_lanes(
    binding: ContractBinding,
    *,
    changed_paths: Iterable[str],
    base_capabilities: Sequence[str],
) -> list[dict]:
    """Return only change-scoped or uncovered lanes, each with isolated state."""
    changed = tuple(changed_paths)
    covered = set(base_capabilities)
    selected: set[str] = set()
    for path in changed:
        if path in {".github/workflows/release-chart.yml", ".github/workflows/ci-chart.yml", "scripts/run-chart-tests.sh", "scripts/lib/chart_testing.py"}:
            selected.add("chart-lifecycle")
        if path in {".github/workflows/test-packages.yml", "scripts/test-packages.sh"} or "manifests" in path:
            selected.add("manifests-package")
        if path in {".github/workflows/test-runtime-smoke.yml", "scripts/run-runtime-smoke.sh"} or "manifests" in path:
            selected.add("manifests-smoke")
        if path == ".github/workflows/release-chart.yml":
            selected.add("standalone-chart-repair")
    if "chart" not in covered:
        selected.add("chart-lifecycle")
    if "package" not in covered:
        selected.add("manifests-package")
    if "smoke" not in covered:
        selected.add("manifests-smoke")
    reservations = {"chart-lifecycle": 600, "manifests-package": 300, "manifests-smoke": 600, "standalone-chart-repair": 600}
    lanes = []
    for name in ("chart-lifecycle", "manifests-package", "manifests-smoke", "standalone-chart-repair"):
        if name not in selected:
            continue
        lanes.append({
            "name": name,
            "parallel": True,
            "reservationSeconds": reservations[name],
            "evidenceName": f"contract-{binding.run_id}-{binding.run_attempt}-{name}",
            "registryPrefix": f"{binding.registry_prefix}/{name}",
            "clusterName": f"hiroba-{binding.run_id}-{binding.run_attempt}-{name}",
            "channel": binding.channel,
        })
    return lanes


def validate_external_references(workflow: str, *, candidate_sha: str) -> list[str]:
    """Require exactly one external selection and release call at candidate C."""
    if not SHA_RE.fullmatch(candidate_sha):
        raise ValueError("candidate must be a full lowercase SHA")
    matches = list(LIBRARY_WORKFLOW_RE.finditer(workflow))
    if [match.group(1) for match in matches] != ["release-please.yml", "release.yml"]:
        raise ValueError("contract requires exactly one release-please and one release reusable call")
    references = []
    for match in matches:
        reference = match.group(0)
        resolved = match.group(2)
        if reference.lstrip().startswith("uses: $/") or resolved != candidate_sha:
            raise ValueError("external reusable calls must use one literal full candidate SHA")
        references.append(resolved)
    return references


def render_consumer_workflow(binding: ContractBinding) -> str:
    """Render the authoritative caller for the separately gated synthetic repository."""
    c = binding.candidate_sha
    return f"""name: isolated external reusable-consumer contract
on:
  workflow_dispatch:
    inputs:
      consumer-source-sha: {{required: true, type: string}}
permissions: {{contents: read}}
concurrency: {{group: \"contract-${{{{ github.run_id }}}}-${{{{ github.run_attempt }}}}\", cancel-in-progress: false}}
jobs:
  preflight:
    runs-on: ubuntu-latest
    timeout-minutes: 2
    outputs: {{started-at: \"${{{{ steps.budget.outputs.started-at }}}}\"}}
    steps:
      - id: budget
        run: echo \"started-at=$(date +%s)\" >> \"$GITHUB_OUTPUT\"
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7
        with: {{repository: 7K-Hiroba/workflows, ref: {c}, path: producer}}
      - run: |
          [[ \"${{{{ github.run_attempt }}}}\" == 1 ]]
          [[ \"${{{{ github.sha }}}}\" == \"${{{{ inputs.consumer-source-sha }}}}\" ]]
          python3 producer/scripts/release-budget.py init --state budget.json --run-id \"${{{{ github.run_id }}}}\" --run-attempt 1 --source-sha \"${{{{ github.sha }}}}\" --workflow-sha {c} --started-at \"${{{{ steps.budget.outputs.started-at }}}}\" --stages select,plan,evidence,publish,indexes,channels,result
          python3 producer/scripts/release-budget.py schedule --state budget.json --stage-reservation select=180 --stage-reservation plan=60 --stage-reservation evidence=600 --stage-reservation publish=510 --stage-reservation indexes=120 --stage-reservation channels=120 --stage-reservation result=60
          python3 producer/scripts/render-external-consumer-contract.py check-caller --candidate-sha {c} --caller .github/workflows/contract.yml
      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7
        with: {{name: \"contract-budget-state-${{{{ github.run_id }}}}-${{{{ github.run_attempt }}}}\", path: budget.json, if-no-files-found: error}}
  select:
    needs: [preflight]
    uses: 7K-Hiroba/workflows/.github/workflows/release-please.yml@{c}
    with:
      root: .
      app-id: \"5765894\"
      budget-started-at: \"${{{{ needs.preflight.outputs.started-at }}}}\"
    secrets:
      release-private-key: \"${{{{ secrets.HIROBA_RELEASE_PRIVATE_KEY }}}}\"
    permissions: {{contents: write, pull-requests: write, actions: read}}
  release:
    needs: [preflight, select]
    uses: 7K-Hiroba/workflows/.github/workflows/release.yml@{c}
    with:
      root: .
      rehearsal: true
      environment: ci-publish
      registry-prefix: ghcr.io/7k-hiroba/workflows/ci/contract/${{{{ github.run_id }}}}/${{{{ github.run_attempt }}}}
      budget-started-at: \"${{{{ needs.preflight.outputs.started-at }}}}\"
    permissions: {{contents: write, packages: write, id-token: write, attestations: write, actions: read, artifact-metadata: write}}
    secrets:
      release-private-key: \"${{{{ secrets.HIROBA_RELEASE_PRIVATE_KEY }}}}\"
  watchdog:
    needs: [preflight]
    runs-on: ubuntu-latest
    timeout-minutes: 30
    permissions: {{contents: read, actions: read}}
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7
        with: {{repository: 7K-Hiroba/workflows, ref: {c}, path: producer}}
      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8
        with: {{name: \"contract-budget-state-${{{{ github.run_id }}}}-${{{{ github.run_attempt }}}}\", path: .}}
      - id: watch
        continue-on-error: true
        env: {{GH_TOKEN: \"${{{{ github.token }}}}\"}}
        run: python3 producer/scripts/release-budget.py watch --state budget.json --repository \"${{{{ github.repository }}}}\" --run-id \"${{{{ github.run_id }}}}\" --run-attempt 1 --required-job preflight --required-job \"select / result\" --required-job \"release / result\" --protected-job protected-approval --ignored-job watchdog --ignored-job result --output terminal.json
      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7
        if: always()
        with: {{name: \"contract-budget-terminal-${{{{ github.run_id }}}}-${{{{ github.run_attempt }}}}\", path: terminal.json, if-no-files-found: error}}
      - run: \"[[ '${{{{ steps.watch.outcome }}}}' == success ]]\"
  result:
    if: always()
    needs: [preflight, select, release, watchdog]
    runs-on: ubuntu-latest
    timeout-minutes: 2
    steps:
      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8
        with: {{name: \"${{{{ needs.select.outputs.canonical-noop-artifact }}}}\", path: evidence}}
      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8
        with: {{name: \"contract-budget-terminal-${{{{ github.run_id }}}}-${{{{ github.run_attempt }}}}\", path: terminal}}
      - run: |
          [[ \"${{{{ needs.preflight.result }}}}\" == success ]]
          [[ \"${{{{ needs.select.outputs.status }}}}\" == success ]]
          [[ \"${{{{ needs.release.outputs.status }}}}\" == success ]]
          [[ \"${{{{ needs.watchdog.result }}}}\" == success ]]
          set -- evidence/release-canonical-noop-*.json
          [[ \"$#\" == 1 && -f \"$1\" ]]
          jq -e '.current == true and .check == \"passed\" and .readback == \"passed\"' \"$1\"
          jq -e '.status == \"passed\" and .observationsComplete == true' terminal/terminal.json
"""
