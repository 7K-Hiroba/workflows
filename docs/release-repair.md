# Release and chart repair

Normal releases are PR-only and never triggered by tag push. Publish jobs are idempotent: existing OCI content is pulled and byte-compared where supported, and a different digest/content fails rather than overwriting.

Chart repair runs `release-chart.yml` from an existing `<chart>-vX.Y.Z` tag at the matching source commit. It requires the release environment, reruns chart CI, verifies the existing package/digest, and can restore missing signature/provenance/test evidence. For a chart with an `upgrade` declaration, the required-lane policy and actual per-chart lifecycle artifact are derived from that tagged source; missing or non-matching lifecycle evidence fails repair. It never creates a new version, moves a channel, or changes the tag.

Rehearsal chart mode proves idempotent existing-digest reuse without a git tag. Actual signed-tag repair remains separately authorized. To repair after approval, use the consumer's chart-repair dispatch at the existing tag, record before/after digest, and verify they match. Any source/tag/content mismatch is a stop condition.

Disable release workflows and remove App installation/repository access to contain a suspected compromise; preserve artifacts and evidence for investigation rather than deleting audit history.

## Stale Release PRs and exact-base races

A red or stale Release PR is evidence, not a hand-repair target. Do not merge it, rerun it unchanged, force-update its branch, or edit selected/generated files manually. After the corrected producer is signed and adopted, close the exact reviewed stale PR as superseded through the separately approved consumer maintenance process, preserve its commits and check artifacts, and let release-please create a fresh selection from actual history. Never force the old selected versions into the new PR.

The reconciler accepts only the exact App-authored canonical branch and a verified selection/reconciliation ancestry. Human or unexplained head movement requires reviewed supersession; a clean generated diff cannot normalize it. If the base or head moves before push, the run aborts without a commit or overwrites nothing. If main moves immediately after push, retain the forward-only commit for audit, mark the receipt `base-moved-after-push`, and do not roll back or rewrite it. Strict required-check freshness makes that result ineligible for merge; a new base requires new selection/reconciliation and fresh exact-merge checks.

Reconciliation receipts are non-deployable run artifacts. Green PR generation is not stable publication, admission, deployment, or deployed-readiness evidence. Chart-tag repair remains the separate existing-tag procedure above.

## Channel recovery evidence

Only the post-index coordinator moves package, template, extension, UI, chart, smoke, and index channels. It validates every planned artifact and snapshots every destination before the first move. The `channel-reconciliation` artifact records `completed`, `blocked`, `rolled-back`, or `reconciliation-required`; finalization and edge Git tagging remain blocked unless coordination completes.

After a mid-move failure, the coordinator restores previous digests and verifies them. A channel that did not exist previously cannot be safely untagged through portable OCI tooling without risking immutable manifest deletion, so it is explicitly reported as `reconciliation-required`. Restore only the reported channel tag using the recorded previous/target digests under separate registry-admin approval; never delete the immutable artifact manifest or its signatures/attestations.
