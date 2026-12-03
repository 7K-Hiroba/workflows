"""Canonical reusable-workflow signer identity and unverified OIDC preflight checks.

The decoded OIDC token is used only to fail before a mutation. Cosign/Sigstore
still verifies the issued certificate and signature after publication.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Any

ISSUER = "https://token.actions.githubusercontent.com"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
WORKFLOW_PATH_RE = re.compile(r"^\.github/workflows/[A-Za-z0-9._-]+\.yml$")


def canonical_publisher(producer_repository: str, workflow_path: str, workflow_sha: str) -> str:
    """Return the only accepted reusable signer SAN for an immutable library SHA."""
    if not REPOSITORY_RE.fullmatch(producer_repository):
        raise ValueError("invalid producer repository")
    if not WORKFLOW_PATH_RE.fullmatch(workflow_path):
        raise ValueError("invalid reusable workflow path")
    if not SHA_RE.fullmatch(workflow_sha):
        raise ValueError("reusable workflow identity requires a lowercase 40-character SHA")
    return f"https://github.com/{producer_repository}/{workflow_path}@{workflow_sha}"


def publisher_identity_regexp(producer_repository: str, workflow_path: str, workflow_sha: str) -> str:
    """Return an exact, anchored Cosign certificate-identity expression."""
    return f"^{re.escape(canonical_publisher(producer_repository, workflow_path, workflow_sha))}$"


def decode_unverified_oidc(token: str) -> dict[str, Any]:
    """Decode claims without authenticating them; never include the token in errors."""
    try:
        parts = token.split(".")
        if len(parts) != 3 or not all(parts):
            raise ValueError("OIDC token is not a JWT")
        payload = parts[1]
        payload += "=" * (-len(payload) % 4)
        raw = base64.b64decode(payload.encode("ascii"), altchars=b"-_", validate=True)
        claims = json.loads(raw.decode("utf-8"))
    except (UnicodeError, binascii.Error, json.JSONDecodeError) as exc:
        raise ValueError("OIDC token claims cannot be decoded") from None
    if not isinstance(claims, dict):
        raise ValueError("OIDC token claims must be an object")
    return claims


def validate_oidc_claims(
    claims: dict[str, Any],
    *,
    producer_repository: str,
    workflow_path: str,
    workflow_sha: str,
    source_repository: str,
) -> str:
    """Compare the actual reusable job identity and caller repository exactly."""
    expected_san = canonical_publisher(producer_repository, workflow_path, workflow_sha)
    expected_ref = f"{producer_repository}/{workflow_path}@{workflow_sha}"
    expected = {
        "iss": ISSUER,
        "repository": source_repository,
        "job_workflow_ref": expected_ref,
        "job_workflow_sha": workflow_sha,
    }
    for claim, expected_value in expected.items():
        actual = claims.get(claim)
        if not isinstance(actual, str) or actual != expected_value:
            # Claim names identify the mismatch without reflecting token contents.
            raise ValueError(f"OIDC claim mismatch: {claim}")
    return expected_san
