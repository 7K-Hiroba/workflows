# Hiroba workflows

Immutable reusable CI and minimal signed OCI publishing for 7K-Hiroba community applications.

## Consumer rule

External consumers call workflows only by a full 40-character commit SHA with a human-readable version comment. Mutable branches, version tags, and short SHAs are forbidden.

```yaml
jobs:
  validate:
    uses: 7K-Hiroba/workflows/.github/workflows/validate-packages.yml@<full-40-character-commit-sha> # v1.0.0
    with: {root: .}
```

Every third-party action is also full-SHA pinned and covered by Renovate review.

## Lanes

- Typed package validation and kind/kro, CEL admission, and platform-app tests.
- Public-SDK Go and UI extension CI; UI remotes are OCI directory artifacts, never GitHub Release assets.
- Independent chart lint/kind install and opt-in previous→current package upgrades. See `docs/chart-testing.md`.
- Required app-config-v2 `stack|non-stack` archetypes and ordinary stack lifecycle CI. See `docs/stack-testing.md`.
- Canonical observability generation and fail-on-diff checks.
- Stable/previous backend compatibility and browser slot tests.
- Local, ephemeral kind-based Argo runtime smoke only.
- Aggregate native release-please PRs, parallel canonical OCI builds, digest-based keyless cosign signatures, native SLSA provenance, and one release-environment gate.

See `docs/architecture.md`, `docs/consumer-guide.md`, `docs/artifact-contract.md`, and `docs/trusted-publishing.md` for the short release sequence and security boundary. The `scaffold/` tree is CI-only and is never a trusted source or production application.

## Release status

Repository setup creates no tag, GitHub Release, OCI artifact, deployment, or admission state. Every actual publication requires its ordinary release-environment approval and separate owner authorization.
