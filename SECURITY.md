# Security policy

Report suspected workflow supply-chain, signing, admission, or runtime-smoke vulnerabilities privately to `7K-Hiroba/platform-security`. Do not open a public issue containing secrets or exploitable production details.

The library uses full-SHA consumers, CODEOWNERS, protected branch/tag rulesets, protected environments, keyless cosign, SLSA provenance, and signed test evidence. Reusable publishers compare exact OIDC `job_workflow_ref`/`job_workflow_sha` claims against the canonical signer SAN before mutation and signing, then still require independent Sigstore verification. Tokens are never logged. Every release run fails closed at its 30-minute active-execution deadline, without permission expansion or automatic retries. GitHub's native tag UI is not proof of gitsign identity; use the documented verification command.
