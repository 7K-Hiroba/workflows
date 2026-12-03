# External reusable-consumer contract

This is the **CI-only** qualification contract for an immutable producer candidate `C`. It is not a production consumer, a stable release, or evidence that an external run has occurred. Creating/configuring `7K-Hiroba/workflows-contract-consumer`, installing the existing App, and running the contract require their existing explicit owner gates.

## One immutable binding

The synthetic branch records:

| Input | Required value |
| --- | --- |
| `candidateSha` | Literal lowercase 40-hex draft `C` or final `R` |
| `consumerSourceSha` | Full synthetic-branch commit returned by the preflight checkout |
| `runId` / `runAttempt` | Current Actions run; qualification accepts attempt `1` only |
| Registry prefix | `ghcr.io/7k-hiroba/workflows/ci/contract/<run-id>/<attempt>` |
| Channel | `ci-<run-id>-<attempt>` |
| App | Existing App `5765894`, with its existing repository-scoped contents/PR write and read grants |
| Environment | One explicit `ci-publish` approval; no `release` finalization environment |
| Budget | 1,800 active wall-clock seconds from contract preflight through terminal evidence |

The only producer release calls are literal external references at the same SHA:

```yaml
uses: 7K-Hiroba/workflows/.github/workflows/release-please.yml@<full-C-or-R>
# ...
uses: 7K-Hiroba/workflows/.github/workflows/release.yml@<full-C-or-R>
```

`$` calls, `@main`, branch/tag refs, short SHAs, mixed candidate SHAs, and `secrets: inherit` fail the caller check. No stable tag/Release, stable/edge/latest channel, admission, deployment, Pages, or real consumer publication is permitted.

Render the separately gated caller without inventing a run ID:

```sh
python3 scripts/render-external-consumer-contract.py render-caller \
  --candidate-sha "$C" --workflow-output contract.yml
```

The workflow checks the literal calls again at preflight. Its registry prefix, artifacts, channel, Release-PR branch, clusters, and evidence names derive from the actual run ID/attempt.

## Inputs, calls, and outputs

1. **Preflight + budget start:** bind candidate/consumer source, run attempt, stage reservations, and the single protected-job inventory before a PR, push, registry, tag, or Release mutation.
2. **`release-please.yml@C`:** use `root: .`, the existing App, and the requested generic component path. Exercise selection, exact-base/head reconciliation, one optional exact-ref lease push, bounded 10-second readback, and canonical no-op verification. Outputs are the reusable `status` plus run-scoped selection, reconciliation, canonical-noop, required-check, and budget artifacts.
3. **`release.yml@C`:** use `root: .`, `rehearsal: true`, `environment: ci-publish`, the run-scoped registry prefix, and the preflight `budget-started-at`. Outputs are reusable `status`, verified artifact/receipt records, signed indexes, channel reconciliation/no-op reports, and budget checkpoints/terminal evidence.
4. **Terminal result:** require both reusable statuses, the read-only watchdog, exact-source evidence, canonical readback/no-op, cleanup, and terminal budget evidence. Finalization and edge release must be skipped.

## Evidence ledger

One candidate run records the following logical entries; Actions artifact names include run ID, attempt, and lane where applicable:

- candidate/consumer/run/attempt binding and the complete reservation schedule;
- Release-PR selection proof, exact App/install identity, base/head/tree, bounded readback, and byte-identical canonical no-op receipt;
- every declared capability's fresh exact-source lane result and evidence digest;
- declared stack and opted-chart install→upgrade on one fresh cluster, with distinct content identities and cleanup;
- registry-returned and re-resolved OCI digest, canonical bytes pulled by digest, release identity, and media type;
- exact issuer and reusable signer SAN `https://github.com/7K-Hiroba/workflows/.github/workflows/<actual-file>@<C>`;
- Cosign signature, SLSA v1 provenance, and fresh signed test predicate bound to source, producer SHA, run, attempt, artifact, and required lanes;
- signed catalog/template indexes, run-scoped channel snapshot/move/readback, and a second reconciliation with zero retags;
- stage checkpoints and actions-read-only terminal watchdog evidence, including active seconds, remaining seconds, and `protectedWaitOrQueueSeconds`;
- terminal proof that finalization/edge/stable effects were skipped and all clusters were cleaned.

A failed or ambiguous observation, missing artifact, wrong identity, over-budget stage, or timeout fails the candidate. There is no automatic rerun, failed-job retry, mutation retry loop, rollback claim, or retroactive admission of partial output.

## Conditional parallel capability lanes

The base synthetic consumer declares the generic all-capability graph. Add a lane only when its generic path changed or the base does not cover it; never repeat a covered test:

| Lane | Typical scoped trigger | Isolation |
| --- | --- | --- |
| `chart-lifecycle` | Chart lifecycle/binding change or no covered chart | Independent artifact, registry child namespace, kind cluster, and 600-second reservation |
| `manifests-package` | Manifests package adapter change or no covered package | Independent artifact/registry namespace and 300-second reservation |
| `manifests-smoke` | Manifests runtime adapter change or no covered smoke suite | Independent artifact/registry/cluster and 600-second reservation |
| `standalone-chart-repair` | Standalone selection/reuse path change | Independent artifact/registry/cluster and 600-second reservation |

Use `render` with `--changed-file` to derive this lane inventory and the run-specific evidence contract. Parallel lanes share no writable channel, index, cluster, kubeconfig, or artifact. Product-specific startup, readiness, and edge-case tests belong to the owning consumer, not this generic library.
