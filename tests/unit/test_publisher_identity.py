from __future__ import annotations

import base64
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from lib.publisher_identity import (  # noqa: E402
    ISSUER,
    canonical_publisher,
    decode_unverified_oidc,
    publisher_identity_regexp,
    validate_oidc_claims,
)

R = "5402252160db6fa514fb3e49f99ac26ea87d9ce9"
PATH = ".github/workflows/release-chart.yml"
PRODUCER = "7K-Hiroba/workflows"
CONSUMER = "7K-Hiroba/workflows-contract-consumer"
SAN = f"https://github.com/{PRODUCER}/{PATH}@{R}"


def jwt(claims: dict[str, object]) -> str:
    def part(value: dict[str, object]) -> str:
        raw = json.dumps(value, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    return f"{part({'alg': 'RS256'})}.{part(claims)}.not-a-signature"


def claims(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "iss": ISSUER,
        "repository": CONSUMER,
        "job_workflow_ref": f"{PRODUCER}/{PATH}@{R}",
        "job_workflow_sha": R,
    }
    value.update(overrides)
    return value


class PublisherIdentityTests(unittest.TestCase):
    def test_monitoring_failure_proves_sha_san_not_consumer_github_ref(self) -> None:
        # Read-only failed run 46912715581 reported this actual certificate SAN.
        actual = SAN
        old_expectation = r"^https://github\.com/7K-Hiroba/workflows/\.github/workflows/release-chart\.yml@refs/heads/main$"
        self.assertIsNone(__import__("re").fullmatch(old_expectation, actual))
        self.assertEqual(canonical_publisher(PRODUCER, PATH, R), actual)
        self.assertRegex(actual, publisher_identity_regexp(PRODUCER, PATH, R))

    def test_external_reusable_oidc_claims_match_exact_signer(self) -> None:
        token = jwt(claims())
        decoded = decode_unverified_oidc(token)
        self.assertEqual(
            validate_oidc_claims(
                decoded,
                producer_repository=PRODUCER,
                workflow_path=PATH,
                workflow_sha=R,
                source_repository=CONSUMER,
            ),
            SAN,
        )

    def test_wrong_r_path_repository_issuer_and_consumer_fail_closed(self) -> None:
        cases = (
            {"job_workflow_sha": "a" * 40},
            {"job_workflow_ref": f"{PRODUCER}/{PATH}@{'a' * 40}"},
            {"job_workflow_ref": f"{PRODUCER}/.github/workflows/release-oci.yml@{R}"},
            {"job_workflow_ref": f"7K-Hiroba/other/{PATH}@{R}"},
            {"iss": "https://example.invalid"},
            {"repository": "7K-Hiroba/other-consumer"},
        )
        for override in cases:
            with self.subTest(override=override):
                with self.assertRaises(ValueError):
                    validate_oidc_claims(
                        claims(**override),
                        producer_repository=PRODUCER,
                        workflow_path=PATH,
                        workflow_sha=R,
                        source_repository=CONSUMER,
                    )

    def test_mutable_short_uppercase_and_path_traversal_identities_are_rejected(self) -> None:
        for sha in ("main", "refs/heads/main", R[:12], R.upper(), "g" * 40, ""):
            with self.subTest(sha=sha):
                with self.assertRaises(ValueError):
                    canonical_publisher(PRODUCER, PATH, sha)
        for path in (".github/workflows/../release.yml", "release.yml", ".github/workflows//release.yml", ".github/workflows/release.yml\n"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    canonical_publisher(PRODUCER, path, R)

    def test_malformed_tokens_and_non_object_claims_are_rejected_without_token_output(self) -> None:
        for token in ("", "one.two", "one.not-json.three", jwt([])):
            with self.subTest(token=token[:20]):
                with self.assertRaises(ValueError):
                    decode_unverified_oidc(token)

    def test_cli_requests_sigstore_token_without_logging_credentials(self) -> None:
        secret = "request-token-secret"
        token = jwt(claims())
        response = mock.MagicMock()
        response.read.return_value = json.dumps({"value": token}).encode()
        response.__enter__.return_value = response
        stderr = io.StringIO()
        stdout = io.StringIO()
        with mock.patch("urllib.request.urlopen", return_value=response) as request:
            with mock.patch.dict("os.environ", {
                "ACTIONS_ID_TOKEN_REQUEST_URL": "https://pipelines.actions.githubusercontent.com/oidc?api-version=2.0",
                "ACTIONS_ID_TOKEN_REQUEST_TOKEN": secret,
            }), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                from importlib import import_module
                cli = import_module("check-publisher-identity")
                code = cli.main([
                    "--producer-repository", PRODUCER,
                    "--workflow-path", PATH,
                    "--workflow-sha", R,
                    "--source-repository", CONSUMER,
                    "--expected-publisher", publisher_identity_regexp(PRODUCER, PATH, R),
                ])
        self.assertEqual(code, 0)
        self.assertNotIn(secret, stdout.getvalue() + stderr.getvalue())
        self.assertNotIn(token, stdout.getvalue() + stderr.getvalue())
        outgoing = request.call_args.args[0]
        self.assertEqual(outgoing.get_header("Authorization"), f"Bearer {secret}")
        self.assertIn("audience=sigstore", outgoing.full_url)


if __name__ == "__main__":
    unittest.main()
