# Consumer guide

## v2.0.0 migration

Workflows v2.0.0 requires `inari.hiroba.app.v2` and an explicit `archetype: stack|non-stack`. A stack declares complete install plus same-cluster upgrade lifecycle coverage and runs its ordinary CI caller; a non-stack does not acquire that lane. Consumers not ready to migrate must retain their existing immutable workflow pin until migration is complete.

1. Generate or update the app through the CLI scaffold after the workflow change is reviewed.
2. Keep `.hiroba.yaml`, extension/package/template manifests, values schemas, canonical observability, generated outputs, and optional smoke/stack declarations synchronized.
3. Use thin callers from `scaffold/.github/workflows/*.template`. The renderer replaces `__WORKFLOWS_V1_SHA__` with the approved full commit SHA. Mutable and short refs fail policy.
4. Use the existing explicitly scoped App credentials only for release-please. Never use `secrets: inherit`. Normal PR CI needs contents-read only.
5. Configure ordinary repository branch protection with the actual PR check names. The library neither derives contexts nor introspects or changes rulesets.

Declare `releaseComponents` only when a component needs a non-legacy Release identity. Backend/UI identities remain `extension-vVERSION` and `ui-vVERSION`. Artifact-bound smoke inherits its target identity and is not an independent release-please package. Standalone fixture-only smoke may have its own identity. Every independent identity must be globally unique; resolve collisions deliberately with kind-qualified names.

## Versions and generated files

`components.extension.version` and `components.ui.version` are canonical independent inputs. Never add a shared version, `release-as`, or linked-versions override. Mark Go/TS/TSX version declarations with `x-release-please-version` when release-please should update them.

Run `scripts/sync-release-please-config.py --root <consumer>` after changing canonical metadata. CI runs the same generator with `--check`, alongside source-index, observability, and applicable chart lifecycle checks. Release-please updates native versions and declared extra files; any additional generated updates are ordinary reviewed PR changes, never automated producer commits to a Release PR.

## Release sequence

1. Native release-please opens one aggregate Release PR on `main`.
2. Normal branch protection and PR CI gate that PR.
3. Merging it triggers the thin `release.yml` caller with the exact merge SHA.
4. One release-environment approval gates parallel builds of all untagged configured components.
5. Immutable OCI digests are cosign-signed and receive native SLSA provenance; matching GitHub Releases are created last.

There is no filtered component dispatch, repair/edge/rehearsal workflow, channel/index cascade, release budget, watchdog, or custom publisher-policy preflight. Follow `docs/trusted-publishing.md` for failure recovery and the independent admission boundary. Real deployment and environment verification remain separate tasks.
