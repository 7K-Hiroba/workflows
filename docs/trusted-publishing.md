# Minimal release runbook

The release path is deliberately small:

1. Merge ordinary changes through reviewed PRs. Repository branch protection and normal PR workflow results are the only required-check gate.
2. On a `main` push, `release-please.yml` opens or updates one aggregate Release PR. It does not generate follow-up commits, push to the Release PR branch, inspect rulesets, or filter a single component.
3. Review the Release PR with ordinary PR CI. Generated-output checks must be clean. If they are not, regenerate outputs in a normal reviewed change or close the stale PR and let release-please recreate it after the source fix; do not add a reconciliation bot or force-update the branch.
4. Merge the Release PR. The thin consumer `release.yml` caller passes the exact merge commit SHA to the reusable release workflow.
5. The plan job validates the source and generated outputs, then selects every configured release-please component whose `<component>-v<version>` tag does not exist. There is no chart-only or exactly-one-component restriction.
6. The `release` environment is the single publication approval. Selected components build in parallel with the canonical package, chart, backend, or UI builders. An existing version tag is accepted only when its content and digest match the new build.
7. Each publisher records the immutable OCI digest, runs keyless `cosign sign` on that digest, and attaches native SLSA provenance. The finalize job then creates the corresponding immutable GitHub tags/Releases at the same source SHA. No tag or history is force-updated.

Every local release job has a native `timeout-minutes: 30` backstop. This is not a global active-time budget, watchdog, or ledger.

## Failure recovery

A matrix failure can leave a subset of signed OCI artifacts published. Do not move a tag or replace a digest. Re-run the same reviewed source only under the normal release approval: matching artifacts are byte-compared and reused, while different content fails. GitHub Releases are finalized only after all selected publishers succeed. Existing tags and Releases, including historical failures, remain immutable.

The library's own source Release uses the manual `library-release.yml` dispatch with the release-please-selected SemVer and exact reviewed `main` SHA. Its `release` environment is the final gate. It creates one ordinary GitHub Release and does not move a major alias.

## Security and admission boundary

OCI artifacts retain keyless cosign signatures, immutable digests, and native SLSA provenance. The removed custom publisher-SAN matcher, pre-mutation OIDC token inspection, signed test-evidence predicates, and producer-side verification receipts are not replacements for admission. Independent admission must verify the exact digest, cosign signature, provenance, and its own environment policy before use. Publication no longer performs or claims admission, deployment, readiness, channel promotion, index activation, or environment verification.

GitHub tags/Releases in this minimal flow are ordinary GitHub objects, not gitsign-signed tags. Consumers must pin workflow source to a full commit SHA. No `latest`, stable/edge channel, classic Helm index, UI Release asset, or mutable release caller is produced.
