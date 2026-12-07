# Security

Report suspected workflow, signing, or supply-chain vulnerabilities privately to the repository maintainers. Do not open a public issue containing credentials, private keys, or unreleased exploit details.

Consumers pin full commit SHAs. Normal PR checks, CODEOWNERS, protected branches/tags, and the release environment provide the repository gates. OCI publishers use immutable digests, keyless cosign, and native SLSA provenance. They do not expose or inspect private keys and do not use custom OIDC-token matcher infrastructure.

Independent admission must verify the exact digest, cosign signature, SLSA provenance, and environment policy before deployment. Publication does not assert admission, readiness, or environment verification. GitHub tags/Releases are ordinary immutable objects, not gitsign-signed tags; workflow consumers still pin the reviewed source commit.

Release jobs use native finite timeouts and never rewrite tags or history. CI jobs have contents-read only and no package, OIDC, or attestation write permissions.
