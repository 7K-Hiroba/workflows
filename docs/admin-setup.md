# Admin setup and effective-setting verification

Only repository administration is described here. GHCR publication, tags/Releases, Pages, stage/prod, and external merges require their own explicit authorization.

Required controls:

- Maintainer/security teams with repository-scoped access and CODEOWNERS.
- Ordinary active main branch protection or ruleset: reviewed PRs, required normal PR checks, resolved threads, no deletion or force-push. The release library does not derive or modify these settings.
- Protected version tags: restricted creation/update/deletion and no non-fast-forward updates. GitHub Releases in the minimal flow are ordinary objects, not gitsign-signed tags.
- A `release` environment with platform-security review, main-only deployment policy, prevent-self-review, and no admin bypass. No synthetic consumer environment is required.
- Read-only default workflow tokens. Only the publish matrix receives packages/OIDC/attestation writes; only finalization receives contents write.
- The existing release App, installed only on intended repositories with contents/pull-requests write for native release-please PRs. Store its private key only as `HIROBA_RELEASE_PRIVATE_KEY` and its public ID as `HIROBA_RELEASE_APP_ID`; never inherit secrets.

An owner must review App selected-repository access directly in GitHub when a repository is retired. Removing a repository from an App installation is a manual owner step if the current credential cannot administer the installation; do not create another App, PAT, or broader permission to avoid it.

Verification commands:

```sh
gh api repos/7K-Hiroba/workflows
gh api repos/7K-Hiroba/workflows/rulesets?includes_parents=true
gh api repos/7K-Hiroba/workflows/rules/branches/main
gh api repos/7K-Hiroba/workflows/actions/permissions
gh api repos/7K-Hiroba/workflows/actions/permissions/workflow
gh api repos/7K-Hiroba/workflows/environments
gh api repos/7K-Hiroba/workflows/installation
```

Record actual non-secret output in `docs/evidence/admin-bootstrap.md`. HTTP 403/404 is unresolved, not success. No Pages setting is needed.
