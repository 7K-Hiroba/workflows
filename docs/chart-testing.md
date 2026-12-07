# Chart install and upgrade testing

Hiroba chart CI always runs locked dependency preparation, chart-testing lint, and the declared install checks. A chart may additionally opt into a same-release previous-package install and distinct-current-package upgrade. This is a targeted wiring/compatibility gate, not upstream functional E2E and not deployed readiness verification.

## Backward-compatible declaration

`charts/<name>/ci/test.yaml` remains `inari.chart-test.v1`. With no `upgrade` property, behavior is unchanged: chart-testing installs and uninstalls the current chart in a fresh kind cluster. `ct install` alone does not prove an upgrade.

```yaml
schema: inari.chart-test.v1
install:
  timeout: 5m
  values:
    - charts/example/ci/kind-values.yaml
upgrade:
  previousPackage: tests/chart-lifecycle/example/previous.tgz
  currentPackage: tests/chart-lifecycle/example/current.tgz
  timeout: 5m
  assertions: tests/chart-lifecycle/example/assert.sh
  generation:
    previousSource: tests/chart-lifecycle/example/previous-chart
    provenance: tests/chart-lifecycle/example/provenance.json
```

The strict object permits no other fields. Packages, the executable assertion script, `previousSource`, and `provenance` must be consumer-root-relative and confined outside the packaged chart directory. URLs, OCI references, parent traversal, escaping symlinks, missing files, and in-chart archives fail validation. Existing `install.values` apply to both phases. The new producer requires `upgrade.generation` to regenerate an opted chart; an opted chart without it fails with a migration error rather than retaining stale archives.

Both archives must have the current chart's name, different versions and SHA-256 package digests, and the current version must equal the reviewed `Chart.yaml`. The current archive must also byte-match the deterministic package of prepared current source. Package hashes are checked again after execution. No mutable chart ref, Git dependency, third-party archive, or install hook is accepted.

A stack-covered chart cannot declare this separate lane: the runner fails rather than silently skipping it. Non-stack charts do not need and must not acquire `stackTest` to use this feature. Runtime smoke remains independent.

## Reproducible packages and provenance

Package prepared, reviewed local chart source with the checksum-verified Helm version in `pins/stack-testing.json` and the shared canonical CLI:

```sh
python3 <workflow-root>/scripts/package-chart.py \
  --chart <prepared-chart-directory> \
  --output <deterministic-package.tgz> \
  --helm <checksum-verified-pinned-helm>
```

The adapter runs Helm in an isolated raw-output directory and emits only the canonical archive. Algorithm `inari.chart-archive.v1` reconstructs fresh regular-file `TarInfo` entries in sorted POSIX-path order, with directories implicit, `mtime=0`, `uid/gid=0`, empty `uname/gname`, no caller-controlled PAX metadata, and modes normalized to `0644` or `0755` according to executable intent. Gzip uses deflate level 9, zero mtime, no source filename or optional metadata, and a verified fixed header. Absolute/traversal/ambiguous paths, duplicate members, multiple chart roots, non-regular members, invalid root metadata, and output metadata drift fail closed. Logical chart paths and file bytes are preserved; an explicit existing `--version` override remains Helm-owned and never mutates repository source.

The compatibility `python3 -m lib.chart_lifecycle canonicalize-package` command delegates to the same implementation for an existing raw archive. Canonical output is written atomically only when bytes differ. A second identical generation leaves its inode and mtime untouched; `package-chart.py --check` validates current bytes without writing and fails on stale or missing output.

Source mtime normalization alone is not reproducibility evidence. Independent runs must vary creation order and temporary roots, exercise the required filesystem matrix, and compare both logical per-file content and exact archive SHA-256. Keep previous source available for review and never download a prebuilt previous/current fixture. An existing OCI digest verifies downstream identity but never substitutes for repeated-build byte equality.

The canonical `scripts/generate-chart-lifecycle.py` copies reviewed previous and final current source to independent temporary directories, verifies locked `Chart.yaml`/`Chart.lock` stability, uses the shared package adapter with checksum-verified pinned Helm, reopens archive metadata, and repeats the complete generation. It writes only the declared previous/current packages and provenance. Consumer `generate.sh` is only an unprivileged wrapper and is never executed by the credentialed producer workflow.

Regenerate the non-plugin producer fixture from the workflows root after installing the pinned tools:

```sh
PYTHON=.venv/bin/python HELM=<checksum-verified-pinned-helm> \
  HELM_ARCHIVE=<checksum-verified-pinned-helm-archive> \
  tests/fixtures/non-plugin-runtime/tests/chart-lifecycle/hiroba-nonplugin-smoke/generate.sh
```

Canonical generation requires `--workflow-sha <full-producer-SHA>` so the provenance identifies the reviewed generator. Real `7K-Hiroba/workflows/tests/fixtures` checkouts may use the confined `--producer-fixture` mode to avoid a self-referential containing SHA. The manifest records the pinned Helm/archive identity, deterministic algorithm, confined source paths, actual versions, filenames, and exact SHA-256 digests. CI checks those identities and bytes without committing generated changes. The lane's `sourceSha` binds files to the actual reviewed checkout or PR merge tree; provenance never substitutes a generated identity for source or PR-head identity.

## Ordered shared lifecycle

For an opted chart, the shared runner performs, in order:

1. Validate declaration and exact package bytes before creating infrastructure.
2. Create one unique kind cluster with the central node-image pin.
3. Build/load the optional declared image and apply declared dependency manifests.
4. Verify no matching Helm release exists; `helm install` the previous package with bounded `--wait`/`--wait-for-jobs` convergence.
5. Verify deployed Helm revision 1, previous chart version, stable release name/namespace, then run targeted install assertions.
6. Run plain `helm upgrade` to the current package in the same release and `default` namespace. There is no `--install`, `--atomic`, uninstall, or automatic rollback.
7. Verify deployed revision 2, current chart version and convergence, run targeted upgrade assertions, and verify release/resource stability again.
8. Reject changed package bytes, emit ordered evidence, and delete the cluster.

Install failure prevents upgrade and records it as `not-run`. Upgrade, convergence, or assertion failure collects Helm/Kubernetes/kind diagnostics before deletion. Every post-create exit attempts one deletion; deletion failure fails the run and records `cleanedUp: false`. Assertion scripts must not create clusters or write authoritative evidence.

## Assertion environment

The required phase-aware script runs after both Helm phases and must perform targeted Kubernetes checks such as `kubectl wait/get`. It receives:

| Variable | Meaning |
| --- | --- |
| `HIROBA_CHART_PHASE` | `install` or `upgrade` |
| `HIROBA_CHART_ROOT`, `HIROBA_CHART_PATH`, `HIROBA_CHART_WORK` | Consumer root, chart path, and temporary phase state |
| `HIROBA_CHART_PACKAGE`, `HIROBA_CHART_VERSION`, `HIROBA_CHART_DIGEST` | Exact package path, version, and `sha256:` identity |
| `HIROBA_CHART_RELEASE`, `HIROBA_CHART_NAMESPACE`, `HIROBA_CHART_CLUSTER` | Stable release, namespace, and unique cluster identity |

The CI-only non-plugin assertions check previous/current ConfigMap content, current Deployment availability, package digest identity, and stable Service UID. They do not reproduce application functional E2E.

## Evidence and publication boundary

Each opted chart emits `chart-lifecycle-<chart-name>` in `chart-lifecycle-evidence-<chart-name>`. It records exact package versions/digests, ordered phase status/convergence/assertions/revisions/durations, release/namespace/cluster identity, create/delete counts, cleanup, and run timing.

`sourceSha` is the actual tested checkout (the PR merge tree for PR callers); optional `prHeadSha` is read from the trusted GitHub event and remains separate. `workflowSha`, run ID, and run attempt bind the result to the resolved workflows implementation and producer run.

Passing evidence requires exactly one fresh cleaned cluster, install then upgrade at revisions 1 and 2, distinct versions/package digests, passing targeted assertions, and stable identities. It always declares:

```yaml
fixtureOnly: false
evidenceScope: application
appEvidenceEligible: true
functionalE2E: false
deployedReadiness: not-tested
```

These artifacts are ordinary chart PR-CI outputs reviewed through the reusable result job and repository branch protection. Missing, failed, reordered, incomplete, duplicate, wrong-source, same-content, or tampered evidence fails that CI lane, which has only its native job timeout. Install-only charts retain their existing chart CI lane.

Release publication does not reconstruct a conditional lifecycle lane or sign a bespoke test predicate. When a selected chart is published, the minimal release workflow signs its immutable OCI digest with cosign and attaches native SLSA provenance. Independent admission must verify that exact digest, signature, provenance, and its own environment policy; chart CI evidence alone is not admission or deployed-readiness proof.

## Verification and limits

Run `make test-chart-package` for independent-build, canonical metadata, no-write, and cross-filesystem checks, then `make test-chart-contract` for focused control-flow, schema, provenance, and evidence tests. Built-in QA runs the complete local/hosted matrix. Stubbed tests are not real kind evidence; inspect the hosted non-plugin run for actual lifecycle execution and cleanup. See `docs/evidence/local-kind-limitation.md`.

This lane never claims upstream functional E2E, deployed/stage/prod readiness, or production approval. Stable consumer publication and ArgoCD adoption remain separate gated tasks.

## Fixture provenance snapshot

The reviewed non-plugin fixture generated twice with byte-identical results:

- Previous `0.0.9`: `sha256:c3612f04ac1d62e1edbc4409ed61603c3b2a540e82d97fce8da7ee853d0a2afe`
- Current `0.1.0`: `sha256:cefc809b9a5866686bf1438974534aa4410f54e51aa9f3fe8a3291b8c8243134`

Regeneration after any reviewed source change must update both packages and provenance, repeat the byte-identity check, and use the new exact digests in PR/QA evidence.
