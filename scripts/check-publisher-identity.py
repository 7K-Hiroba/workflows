#!/usr/bin/env python3
"""Fail before registry/tag mutation or Cosign when reusable OIDC identity differs."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.publisher_identity import (  # noqa: E402
    decode_unverified_oidc,
    publisher_identity_regexp,
    validate_oidc_claims,
)


def request_oidc_token(environ: dict[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    request_url = env.get("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    request_token = env.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    parsed = urllib.parse.urlsplit(request_url)
    if parsed.scheme != "https" or not parsed.hostname or not request_token:
        raise ValueError("GitHub OIDC request variables are missing or invalid")
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    query = [(key, value) for key, value in query if key != "audience"]
    query.append(("audience", "sigstore"))
    url = urllib.parse.urlunsplit(parsed._replace(query=urllib.parse.urlencode(query)))
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {request_token}"}, method="GET")
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - validated GitHub HTTPS endpoint supplied by Actions
        raw = response.read(65537)
    if len(raw) > 65536:
        raise ValueError("OIDC response is too large")
    document = json.loads(raw.decode("utf-8"))
    token = document.get("value")
    if not isinstance(token, str) or not token:
        raise ValueError("OIDC response did not contain a token")
    return token


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--producer-repository", required=True)
    parser.add_argument("--workflow-path", required=True)
    parser.add_argument("--workflow-sha", required=True)
    parser.add_argument("--source-repository", required=True)
    parser.add_argument("--expected-publisher", required=True)
    args = parser.parse_args(argv)
    try:
        expected = publisher_identity_regexp(args.producer_repository, args.workflow_path, args.workflow_sha)
        if args.expected_publisher != expected:
            raise ValueError("EXPECTED_PUBLISHER does not match canonical exact-SHA identity")
        token = request_oidc_token()
        claims = decode_unverified_oidc(token)
        san = validate_oidc_claims(
            claims,
            producer_repository=args.producer_repository,
            workflow_path=args.workflow_path,
            workflow_sha=args.workflow_sha,
            source_repository=args.source_repository,
        )
    except (ValueError, KeyError, TypeError, UnicodeError, json.JSONDecodeError, urllib.error.URLError) as exc:
        # Never print the OIDC token, request credential, response body, or headers.
        print(f"publisher identity preflight failed: {exc}", file=sys.stderr)
        return 1
    print(f"publisher identity preflight passed for {san}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
