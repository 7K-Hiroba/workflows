# Runtime smoke testing

Runtime smoke in this repository is local, ephemeral CI only. It does not publish, deploy to stage/prod, verify admission, or prove deployed readiness. Independent environment verification must use its own reviewed procedure and exact signed OCI digests.

A suite declares `tests/smoke/suite.yaml`, its target adapter, workflow template, assertions, timeout, and executable profiles. The workflow driver accepts only `--mode local --profile ci` and rejects any real-environment profile before creating infrastructure.

Target adapters remain explicit:

- `helm`: `target.component` and `.hiroba.yaml smoke.targetComponent` identify a real chart. Local CI reuses the chart's generic image-build declaration when present; no extension component is assumed.
- `manifests`: fixture-only suites use a confined suite-local `adapter.path`. Artifact-bound suites identify a package component and confined `adapter.artifactPath`; local CI applies that actual package file or directory.

A chartless fixture suite uses `fixtureOnly: true`, no `target.component`, a collision-free `<app>-smoke` target ID, and exactly `executableProfiles: [ci]`. It proves only its synthetic fixture. A standalone suite may have independent release-please metadata; an artifact-bound suite inherits its target component identity and is not an independent release package.

PR CI uses local packaging, pinned kind and Argo Workflows, `argo lint`, the selected entrypoint, assertions, diagnostics, and guaranteed cluster deletion. Runtime evidence records the source SHA and fixture eligibility, but it is not a signed release predicate or an admission receipt.
