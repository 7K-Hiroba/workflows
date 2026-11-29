# Trusted publishing

Each publish performs: immutable build/push → registry digest capture and re-resolution → cosign keyless signature → release-linked test predicate → registry SLSA v1 provenance → independent verification → receipt-backed artifact metadata → channel/index/finalization.

- OIDC issuer: `https://token.actions.githubusercontent.com`.
- Expected producer: `7K-Hiroba/workflows` plus the exact release workflow path and resolved workflow SHA. A repository-only regex is insufficient.
- SLSA predicate: `https://slsa.dev/provenance/v1`, attached as a registry referrer.
- Test predicate: `https://inari.dev/attestations/test-evidence/v1`.
- Test predicates bind source repository/SHA, release tag or release-set/CI identity, artifact repository/digest/media type, producer workflow/SHA/run/attempt, required lanes, evidence digest, and completion time.
- Reviewed compat evidence must be passing, source-bound, and at most seven days old. Failed, skipped, missing, stale, or unrelated evidence fails publication.
- Classified stacks additionally require source-bound stack-lifecycle evidence with one fresh cluster, ordered install+upgrade at distinct exact content identities, and cleanup. The release graph consumes the actual stack artifact; fixture-only stack evidence cannot authorize reviewed/official application runtime readiness.
- Every chart declaring `upgrade` adds its derived per-chart lifecycle lane. Coordinated, standalone, and repair publishers consume the actual artifact and verify one fresh cleaned cluster, ordered previous install/current upgrade at revisions 1/2, distinct versions+SHA-256 package digests, stable release/namespace, targeted assertions, exact source/workflow/run identity, `functionalE2E: false`, and `deployedReadiness: not-tested`. Missing or tampered evidence fails closed; install-only chart requirements are unchanged.

Verification uses cosign, `gh attestation verify`, and `verify-test-evidence.py`. Sibling admission work must consume the same OCI referrer and predicate contract. Any producer/admission mismatch stops finalization; never substitute unsigned files or weaken identity checks.

No GHCR operation is performed during repository setup. The protected publish rehearsal and stable release require separate approvals.

Release-selected reconciliation and deterministic canonical chart packaging are batched into one later final producer `R`; no intermediate reconciliation-only qualification or signing is performed. Together they invalidate all prior qualification evidence. After the normal library Release PR selects and merges a version, designate that exact final main commit as new `R`; do not predict or force its version. Repeat post-merge zero-diff checks, fresh independent Review/QA, all six sequential same-SHA fixture rehearsals, and guarded signing at that same `R`. No v2.1.2 digest, signature, provenance, rehearsal, or QA evidence may be reused. Consumer provenance/receipts must name exact new `R`; only physically confined producer test fixtures omit the otherwise self-referential containing SHA while their actual run and evidence still bind `R`.

## Full-matrix rehearsal

Run exactly one release graph per `workflow_dispatch`; artifact uploads and `artifact-*`/`channel-reconciliation` downloads are scoped to that run. Select the fixture through the validated `fixture` choice. Qualification requires **five full fixture graphs plus one standalone chart graph**, all sequential at the same reviewed merged main SHA. Wait for terminal success and inspect its exact source, signatures, provenance, signed test evidence, indexes/channels, and cleanup before preparing the next dispatch:

```sh
SHA=<reviewed-merged-main-sha>
gh workflow run publish-rehearsal.yml --repo 7K-Hiroba/workflows --ref main -f source_sha="$SHA" -f mode=full -f fixture=scaffold
gh workflow run publish-rehearsal.yml --repo 7K-Hiroba/workflows --ref main -f source_sha="$SHA" -f mode=full -f fixture=chartless-observability
gh workflow run publish-rehearsal.yml --repo 7K-Hiroba/workflows --ref main -f source_sha="$SHA" -f mode=full -f fixture=nonplugin-helm
gh workflow run publish-rehearsal.yml --repo 7K-Hiroba/workflows --ref main -f source_sha="$SHA" -f mode=full -f fixture=chartless-manifests
gh workflow run publish-rehearsal.yml --repo 7K-Hiroba/workflows --ref main -f source_sha="$SHA" -f mode=full -f fixture=artifact-manifests
gh workflow run publish-rehearsal.yml --repo 7K-Hiroba/workflows --ref main -f source_sha="$SHA" -f mode=repair-chart -f fixture=scaffold -f chart=workflows-scaffold -f version=0.1.0
```

This list only prepares the required dispatches in order; it does not authorize them or permit running them without waiting. Do not fan out release graphs inside one run or share evidence/channel artifacts across fixture roots.

## Guarded protected library signing dispatch

After the release-please PR merges and the separate protected-release approval, resolve the release-please-selected version and exact final main commit `R` remotely. This is an operator procedure, not authorization to dispatch now. The workflow continues to use the existing release App and `release` environment:

```sh
set -euo pipefail
REPO=7K-Hiroba/workflows
R="$(gh api "repos/$REPO/git/ref/heads/main" --jq '.object.sha')"
[[ "$R" =~ ^[0-9a-f]{40}$ ]] || { echo "remote main did not resolve to an exact SHA" >&2; exit 1; }
VERSION="$(
  gh api "repos/$REPO/contents/.release-please-manifest.json?ref=$R" --jq '.content' |
    base64 --decode | jq -r '.["."]'
)"
[[ "$VERSION" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || { echo "invalid release-please version" >&2; exit 1; }
remote_main="$(gh api "repos/$REPO/git/ref/heads/main" --jq '.object.sha')"
[[ "$remote_main" == "$R" ]] || { echo "remote main moved before signing dispatch" >&2; exit 1; }
gh workflow run library-release.yml --repo "$REPO" --ref main \
  -f version="$VERSION" -f expected_source_sha="$R" -f update_major=false
```

The remote-main comparison is deliberately immediately before dispatch. The workflow still verifies `github.sha`, checkout HEAD, and remote main against `expected_source_sha` before signing and again immediately before tag creation, so a later race also fails closed. `update_major=false` prevents the documentation-only major alias from moving.
