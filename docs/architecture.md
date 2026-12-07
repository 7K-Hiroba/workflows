# Architecture

Reusable workflows check out caller source into `consumer/` and the workflow repository into `.hiroba/workflows/` using `job.workflow_repository` and `job.workflow_sha`. Scripts execute only from that resolved commit. Nested CI calls use `$/.github/workflows/...`. External callers pin a full 40-character commit SHA with a version comment.

`.hiroba.yaml` is declarative. App config v2 continues to require an explicit `stack|non-stack` archetype. Stack declarations, complete component coverage, and lifecycle execution remain ordinary CI concerns implemented by `scripts/lib/stack_testing.py`; release publication does not derive readiness or required-check policy from them. Independently versioned components keep globally unique release identities. Backend and UI versions remain independent.

Component discovery, release-please metadata, source indexes, and publication coordinates share `scripts/lib/metadata.py` and the small coordinate helpers in `scripts/lib/release_contract.py`. Optional `releaseComponents` entries provide kind-qualified identities without silently renaming legacy components. Native release-please configuration remains the only next-version selector.

Generated release-please metadata, marked version sources, source indexes, observability, and opted chart lifecycle outputs are checked with fail-on-diff in normal CI. The release library never pushes generated follow-up commits to a Release PR.

Publication is one plan, one parallel matrix, and one finalization job. The release environment gates the matrix. Builders create or byte-compare immutable OCI content, cosign signs exact digests, native SLSA provenance is attached, and ordinary GitHub Releases point at the same immutable source SHA. See `docs/trusted-publishing.md`.

CI jobs have contents-read only. Publish jobs alone receive packages, OIDC, and attestation permissions. Admission, deployment, environment readiness, registry catalog activation, and channel/index promotion are outside this library.
