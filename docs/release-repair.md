# Release failure recovery

Do not hand-repair a stale Release PR, force-update its branch, or push reconciliation commits. Close it as superseded when necessary and let native release-please create a fresh aggregate PR from actual history. Preserve existing commits and checks for audit.

A failed publication matrix can leave signed OCI artifacts without corresponding GitHub Releases. Under a new ordinary release approval, run the same exact source again. Canonical builders must reproduce and byte-compare the same digest; different content is a stop condition. Never delete or replace an immutable manifest, signature, attestation, tag, or Release to make a run green.

There is no chart-only repair, edge, rehearsal, channel recovery, or index-recovery workflow. Restore service through independent admission/deployment procedures using verified exact digests. Disable the release caller and revoke its existing App repository access to contain a suspected compromise; preserve audit history.
