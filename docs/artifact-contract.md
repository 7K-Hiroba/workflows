# OCI artifact contract

| Artifact | Repository | Type/layout |
| --- | --- | --- |
| Package | `ghcr.io/7k-hiroba/<app>/catalog/<pkg>` | `application/vnd.inari.catalog.package.v1+yaml`, root-relative ORAS directory |
| Template | `ghcr.io/7k-hiroba/<app>/templates/<tpl>` | `application/vnd.inari.template.v1`, template/schema/uiSchema/skeleton directory |
| Backend | `ghcr.io/7k-hiroba/<app>/extension` | OCI container manifest |
| UI remote | `ghcr.io/7k-hiroba/<app>/extension-ui` | `application/vnd.inari.extension.ui.v1`, complete built UI directory |
| Chart | `ghcr.io/7k-hiroba/<app>/charts/<chart>` | OCI Helm chart; no classic index |
| Standalone smoke | `ghcr.io/7k-hiroba/<app>/smoke/<target>` | `application/vnd.inari.smoke.suite.v1+yaml`, `tests/smoke` directory |

Every artifact uses its component SemVer as the immutable OCI tag. The release workflow never publishes or moves `latest`, stable, incubating, or edge aliases and does not publish catalog/template OCI indexes. Source `catalog.yaml` and `templates.yaml` remain generated, fail-on-diff projections; registry/catalog activation is independent.

Backend images build reproducibly with `SOURCE_DATE_EPOCH` derived from the exact source commit and rewritten layer timestamps. All builders compare an existing artifact with the newly built bytes. Matching content is reused by digest; different content fails instead of replacing the tag.

Release identities default to `NAME-vVERSION`, `extension-vVERSION`, or `ui-vVERSION`. Optional `releaseComponents` entries provide kind-qualified identities. Release-please metadata, OCI descriptors, and GitHub Releases use the same identity. Artifact-bound smoke is not an independent release-please package; standalone fixture-only smoke may be one.

Cosign signs the exact `repository@sha256:digest`, and native SLSA provenance is attached as a registry referrer. Independent admission must verify those artifacts and its own policy; the publisher does not claim deployed readiness.
