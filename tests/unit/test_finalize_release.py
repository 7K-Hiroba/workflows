from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/finalize-release.sh"
DIGEST = "sha256:" + "c" * 64


class FinalizeReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "consumer"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.name", "CI"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.email", "ci@example.invalid"], check=True)
        (self.root / "README.md").write_text("test\n")
        subprocess.run(["git", "-C", str(self.root), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(self.root), "commit", "-m", "test"], check=True, capture_output=True)
        self.source = subprocess.check_output(["git", "-C", str(self.root), "rev-parse", "HEAD"], text=True).strip()
        remote = Path(self.temp.name) / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        subprocess.run(["git", "-C", str(self.root), "remote", "add", "origin", str(remote)], check=True)
        subprocess.run(["git", "-C", str(self.root), "push", "-q", "origin", "main"], check=True)
        self.plan = self.root / "plan.json"
        self.plan.write_text(json.dumps({"components": [{
            "kind": "package", "name": "app", "path": "packages/app", "version": "0.1.0",
            "key": "catalog-app", "releaseTag": "app-v0.1.0",
            "repository": "ghcr.io/7k-hiroba/workflows-scaffold/catalog/app",
        }]}))
        self.evidence = self.root / "evidence"
        self.evidence.mkdir()
        self.write_artifact(self.source)
        self.bin = Path(self.temp.name) / "bin"
        self.bin.mkdir()
        self.log = Path(self.temp.name) / "calls.log"
        gh = self.bin / "gh"
        gh.write_text("#!/usr/bin/env bash\necho gh \"$@\" >> \"$CALL_LOG\"\nif [[ \"$1 $2\" == \"release view\" && \"${RELEASE_EXISTS:-}\" != 1 ]]; then exit 1; fi\n")
        gh.chmod(0o755)
        self.env = {**os.environ, "PATH": str(self.bin) + ":" + os.environ["PATH"], "CALL_LOG": str(self.log)}

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write_artifact(self, source: str) -> None:
        (self.evidence / "artifact-catalog-app.json").write_text(json.dumps({
            "repository": "ghcr.io/7k-hiroba/workflows-scaffold/catalog/app",
            "digest": DIGEST, "tag": "0.1.0", "sourceSha": source,
        }))

    def run_finalize(self, source: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run([
            "bash", str(SCRIPT), "--root", str(self.root), "--plan", str(self.plan),
            "--source-sha", source or self.source, "--evidence", str(self.evidence),
        ], env=self.env, text=True, capture_output=True, check=False)

    def test_creates_one_ordinary_release_at_immutable_source(self) -> None:
        result = self.run_finalize()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.log.read_text()
        self.assertIn("gh release create app-v0.1.0", calls)
        self.assertIn(f"--target {self.source}", calls)
        self.assertIn(DIGEST, calls)
        self.assertNotIn("release upload", calls)
        self.assertNotIn("force", calls)
        self.assertNotIn("gitsign", calls)

    def test_existing_release_is_not_rewritten(self) -> None:
        self.env["RELEASE_EXISTS"] = "1"
        result = self.run_finalize()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("gh release view app-v0.1.0", self.log.read_text())
        self.assertNotIn("gh release create", self.log.read_text())

    def test_missing_or_mismatched_digest_stops_before_release(self) -> None:
        self.write_artifact("b" * 40)
        result = self.run_finalize()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.log.exists())

    def test_existing_tag_at_another_source_fails_without_mutation(self) -> None:
        subprocess.run(["git", "-C", str(self.root), "tag", "app-v0.1.0", self.source], check=True)
        subprocess.run(["git", "-C", str(self.root), "push", "-q", "origin", "app-v0.1.0"], check=True)
        subprocess.run(["git", "-C", str(self.root), "commit", "--allow-empty", "-m", "next"], check=True, capture_output=True)
        self.source = subprocess.check_output(["git", "-C", str(self.root), "rev-parse", "HEAD"], text=True).strip()
        self.write_artifact(self.source)
        result = self.run_finalize()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("points at", result.stdout + result.stderr)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
