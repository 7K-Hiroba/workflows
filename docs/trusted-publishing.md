# Trusted publishing

Each publish performs: immutable build/push → registry digest capture and re-resolution → cosign keyless signature → release-linked test predicate → registry SLSA v1 provenance → independent verification → receipt-backed artifact metadata → channel/index/finalization.

- OIDC issuer: `https://token.actions.githubusercontent.com`.
- Expected producer: `7K-Hiroba/workflows` plus the exact release workflow path and resolved `job.workflow_sha`. A repository-only, `github.ref`, branch, tag, or short-SHA regex is insufficient.
- Every already OIDC-enabled publisher requests a Sigstore-audience token and compares `job_workflow_ref`, `job_workflow_sha`, caller repository, and issuer **before registry/tag mutation and before Cosign/gitsign**. The token and request credential are never logged. This unverified-token comparison is only a preflight; Cosign/Sigstore verification remains mandatory.
- SLSA predicate: `https://slsa.dev/provenance/v1`, attached as a registry referrer.
- Test predicate: `https://inari.dev/attestations/test-evidence/v1`, freshly signed and bound to source repository/SHA, release identity, artifact repository/digest/media type, producer workflow/SHA/run/attempt, required lanes, evidence digest, and completion time.
- Reviewed compat evidence must be passing, source-bound, and at most seven days old. Failed, skipped, missing, stale, or unrelated evidence fails publication.
- Classified stacks require source-bound install plus same-cluster upgrade evidence. Every opted chart retains its independent lifecycle and security assertions. Coordinated chart/smoke publishers consume the initial exact-source artifacts and never create duplicate test clusters.

Verification uses cosign, `gh attestation verify`, and `verify-test-evidence.py`. Sibling admission work must consume the same OCI referrer and predicate contract. Any producer/admission mismatch stops finalization; never substitute unsigned files or weaken identity checks.

No GHCR operation is performed during repository setup. Rehearsal publication and stable release require their separate explicit approvals. Existing signed tags/Releases and failed historical objects are immutable; later evidence never relabels a failed object as verified.

## Thirty-minute active-execution budget

Each release-please, coordinated release, and protected library-release run has a **1,800-second active wall-clock ceiling**, not 30 minutes per job. Reaching 1,800 active seconds is terminal exhaustion; passing checkpoint, terminal, and validation evidence all require active time strictly below 1,800 seconds. Parallel jobs in one active stage count once. The canonical clock starts at the initial budget job and includes subsequent queue, setup, polling, readback, signing, and ambiguous states.

Only the single declared protected environment wait is excluded. If any other release job is queued/running, the clock continues. The excluded interval is reported as `protectedWaitOrQueueSeconds`, not as exact reviewer think time. Post-approval work receives the preserved remaining deadline, never a new 30-minute allowance.

Enforcement is fail-closed at three layers:

1. every local job has a finite `timeout-minutes <= 30` backstop;
2. the post-plan schedule binds stage reservations and each stage emits an immutable `inari.release-budget.v1` checkpoint;
3. long or side-effecting commands run once under `release-budget.py exec`, which terminates their process group at the remaining deadline. Action-based registry/attestation steps receive a pre-action reservation plus the job backstop.

An always-running watchdog uses only `actions: read`, writes terminal evidence on timeout or ambiguity, and never cancels jobs through an API grant it does not have. The terminal result requires the watchdog and every expected stage; missing, duplicate, mismatched, failed, cancelled, or expired evidence fails. No automatic job/run retry, mutation retry loop, `actions: write`, or permission expansion is permitted. A timeout after a push can leave unverified output; later stages and adoption remain blocked.

## One external contract per immutable candidate

The six sequential same-repository fixture rehearsals are retired. `$/.github/workflows/release.yml` does not reproduce an external reusable caller and is not qualification evidence. Use the exact inputs, outputs, run-scoped isolation, lifecycle requirements, and evidence ledger in `docs/external-consumer-contract.md`.

The separately gated synthetic `7K-Hiroba/workflows-contract-consumer` contains only generic components. It calls literal `release-please.yml@C` and `release.yml@C`, performs real OIDC signing and independent verification, reconciles run-scoped `ci-<run>-<attempt>` channels, and proves canonical no-op. It has no stable tags/Releases, stable/edge/latest channel, admission, deployment, Pages, or real consumer effect.

There are only two qualification boundaries:

1. **Draft candidate `C`:** after the external repository/App/environment bootstrap is independently approved, render its test branch at the exact draft head, run the one contract and applicable conditional parallel lanes once at attempt 1, and record the full head, run IDs, evidence, active durations, and protected wait. Batch every fix into the same producer draft; a changed head is a new candidate and invalidates candidate-bound evidence.
2. **Final producer `R`:** after the one reviewed implementation merge and normal release-please PR merge, read remote main, verify its exact reviewed tree and required checks, update only the isolated synthetic consumer pin to final `R`, and run the same contract once at attempt 1. Do not predict a version or run a six-fixture cycle.

A failed contract is terminal: do not rerun failed jobs or dispatch a retry. Transient failure blocks that candidate and is reported. No local unit suite is represented as hosted external/OIDC proof.

## Guarded protected library signing dispatch

Only after final-`R` external qualification and the separate protected-release approval, resolve the release-please-selected version and exact final main commit `R` remotely. This is an operator procedure, not authorization to dispatch now. The workflow uses the existing App and one `release` environment approval on its initial budget job:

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

The remote-main comparison is immediately before dispatch. The workflow verifies `github.sha`, checkout HEAD, and remote main against `expected_source_sha` before signing and again before tag creation. Exact-SHA OIDC preflight precedes gitsign. `update_major=false` prevents the documentation-only major alias from moving. Terminal budget evidence is required even though the initial protected wait is excluded from active execution.
