from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/move-release-channels.py"
DIGEST = "sha256:" + "a" * 64
SOURCE = "b" * 40


class ChannelCoordinatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.evidence = self.root / "evidence"
        self.evidence.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "calls.log"
        state = self.root / "channel-state"
        state.mkdir()
        oras = self.bin / "oras"
        oras.write_text("#!/usr/bin/env bash\necho oras \"$@\" >> \"$CALL_LOG\"\nrepository=${2%@*}\ndigest=${2#*@}\nkey=$(printf '%s' \"$repository:$3\" | sha256sum | awk '{print $1}')\nprintf '%s' \"$digest\" > \"$STATE/$key\"\n")
        crane = self.bin / "crane"
        crane.write_text("#!/usr/bin/env bash\necho crane \"$@\" >> \"$CALL_LOG\"\nkey=$(printf '%s' \"$2\" | sha256sum | awk '{print $1}')\nif [[ -f \"$STATE/$key\" ]]; then cat \"$STATE/$key\"; else echo \"$OLD_DIGEST\"; fi\n")
        oras.chmod(0o755)
        crane.chmod(0o755)
        self.env = {**os.environ, "PATH": str(self.bin) + ":" + os.environ["PATH"], "CALL_LOG": str(self.log), "DIGEST": DIGEST, "OLD_DIGEST": "sha256:" + "e" * 64, "STATE": str(state)}
        self.plan = self.root / "plan.json"
        self.plan.write_text(json.dumps({
            "app": "app",
            "publishComponents": [
                {"kind": "package", "name": "app", "channel": "incubating", "version": "0.1.0"},
                {"kind": "template", "name": "service", "channel": "stable", "version": "0.1.0"},
            ],
        }))
        for key, repository, media, channel in (
            ("catalog-app", "ghcr.io/7k-hiroba/app/catalog/app", "application/vnd.inari.catalog.package.v1+yaml", "incubating"),
            ("templates-service", "ghcr.io/7k-hiroba/app/templates/service", "application/vnd.inari.template.v1", "stable"),
            ("index-catalog", "ghcr.io/7k-hiroba/app/catalog/index", "application/vnd.inari.catalog.index.v1+yaml", "latest"),
            ("index-template", "ghcr.io/7k-hiroba/app/templates/index", "application/vnd.inari.template.index.v1+yaml", "latest"),
        ):
            self.artifact(key, repository, media, channel)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def artifact(self, key: str, repository: str, media: str, channel: str) -> Path:
        path = self.evidence / f"artifact-{key}.json"
        component = key.split("-", 1)[1]
        is_index = key.startswith("index-")
        tag = SOURCE if is_index else "0.1.0"
        release_tag = f"release-set-{SOURCE[:12]}" if is_index else f"{component}-v0.1.0"
        path.write_text(json.dumps({
            "repository": repository,
            "digest": DIGEST,
            "mediaType": media,
            "tag": tag,
            "sourceSha": SOURCE,
            "channel": channel,
            "signature": {"verified": True},
            "provenance": {"verified": True},
            "testEvidence": {"status": "passed", "releaseTag": release_tag},
        }))
        return path

    def run_coordinator(self, mode: str = "normal", run_id: str = "123", run_attempt: str = "1") -> subprocess.CompletedProcess[str]:
        command = [
            str(ROOT / ".venv/bin/python"), str(SCRIPT), "--plan", str(self.plan), "--evidence", str(self.evidence),
            "--source-sha", SOURCE, "--registry-prefix", "ghcr.io/7k-hiroba", "--mode", mode,
            "--report", str(self.root / "channel-reconciliation.json"),
        ]
        if mode == "rehearsal":
            command.extend(["--run-id", run_id, "--run-attempt", run_attempt])
        return subprocess.run(command, env=self.env, text=True, capture_output=True, check=False)

    def test_moves_all_channels_only_after_every_receipt_validates(self) -> None:
        result = self.run_coordinator()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.log.read_text()
        for channel in ("incubating", "stable", "latest"):
            self.assertIn(channel, calls)
        self.assertIn(f"oras tag ghcr.io/7k-hiroba/app/catalog/app@{DIGEST} incubating", calls)

    def test_unverified_later_index_prevents_every_channel_move(self) -> None:
        path = self.evidence / "artifact-index-template.json"
        data = json.loads(path.read_text())
        data["testEvidence"]["status"] = "pending"
        path.write_text(json.dumps(data))
        result = self.run_coordinator()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.log.exists(), self.log.read_text() if self.log.exists() else "")
        report = json.loads((self.root / "channel-reconciliation.json").read_text())
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["moves"], [])

    def test_second_move_failure_rolls_back_and_reports_reconciliation(self) -> None:
        old_digest = "sha256:" + "d" * 64
        state = self.root / "channel-state"
        count = self.root / "move-count"
        oras = self.bin / "oras"
        oras.write_text("""#!/usr/bin/env bash
set -e
echo oras \"$@\" >> \"$CALL_LOG\"
repository=${2%@*}
digest=${2#*@}
key=$(printf '%s' \"$repository:$3\" | sha256sum | awk '{print $1}')
number=0
[[ ! -f \"$COUNT_FILE\" ]] || number=$(cat \"$COUNT_FILE\")
number=$((number + 1))
echo \"$number\" > \"$COUNT_FILE\"
if [[ \"$number\" -eq 2 ]]; then exit 1; fi
printf '%s' \"$digest\" > \"$STATE/$key\"
""")
        crane = self.bin / "crane"
        crane.write_text("""#!/usr/bin/env bash
set -e
echo crane \"$@\" >> \"$CALL_LOG\"
key=$(printf '%s' \"$2\" | sha256sum | awk '{print $1}')
if [[ -f \"$STATE/$key\" ]]; then cat \"$STATE/$key\"; else echo \"$OLD_DIGEST\"; fi
""")
        oras.chmod(0o755)
        crane.chmod(0o755)
        self.env.update({"STATE": str(state), "COUNT_FILE": str(count), "OLD_DIGEST": old_digest})
        result = self.run_coordinator()
        self.assertNotEqual(result.returncode, 0)
        report = json.loads((self.root / "channel-reconciliation.json").read_text())
        self.assertEqual(report["status"], "rolled-back")
        self.assertEqual(report["reconciliationRequired"], [])
        import hashlib
        key = hashlib.sha256(b"ghcr.io/7k-hiroba/app/catalog/app:incubating").hexdigest()
        self.assertEqual((state / key).read_text(), old_digest)

    def test_mismatched_version_or_signed_release_tag_prevents_all_moves(self) -> None:
        path = self.evidence / "artifact-catalog-app.json"
        baseline = json.loads(path.read_text())
        for mutate in (
            lambda data: data.update(repository="ghcr.io/7k-hiroba/other/catalog/app"),
            lambda data: data.update(tag="9.9.9"),
            lambda data: data["testEvidence"].update(releaseTag="app-v9.9.9"),
        ):
            data = json.loads(json.dumps(baseline))
            mutate(data)
            path.write_text(json.dumps(data))
            result = self.run_coordinator()
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(self.log.exists())

    def prepare_rehearsal(self) -> None:
        for path in self.evidence.glob("artifact-*.json"):
            data = json.loads(path.read_text())
            data["channel"] = ""
            data["tag"] = SOURCE
            data["testEvidence"]["releaseTag"] = f"ci-{SOURCE[:12]}"
            path.write_text(json.dumps(data))

    def test_rehearsal_moves_only_run_scoped_channels_then_canonical_noop(self) -> None:
        self.prepare_rehearsal()
        state = self.root / "channel-state"
        crane = self.bin / "crane"
        crane.write_text("""#!/usr/bin/env bash
set -e
echo crane \"$@\" >> \"$CALL_LOG\"
key=$(printf '%s' \"$2\" | sha256sum | awk '{print $1}')
if [[ -f \"$STATE/$key\" ]]; then cat \"$STATE/$key\"; else echo \"$OLD_DIGEST\"; fi
""")
        oras = self.bin / "oras"
        oras.write_text("""#!/usr/bin/env bash
set -e
echo oras \"$@\" >> \"$CALL_LOG\"
repository=${2%@*}
digest=${2#*@}
key=$(printf '%s' \"$repository:$3\" | sha256sum | awk '{print $1}')
printf '%s' \"$digest\" > \"$STATE/$key\"
""")
        crane.chmod(0o755)
        oras.chmod(0o755)
        self.env.update({"STATE": str(state), "OLD_DIGEST": "sha256:" + "e" * 64})
        result = self.run_coordinator("rehearsal", run_id="456", run_attempt="1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.log.read_text()
        self.assertEqual(calls.count("oras tag"), 4)
        self.assertEqual(calls.count("ci-456-1"), 12)  # snapshot/readback plus one move per destination
        for forbidden in (":latest", ":stable", ":edge", " latest\n", " stable\n", " edge\n"):
            self.assertNotIn(forbidden, calls)
        first_report = json.loads((self.root / "channel-reconciliation.json").read_text())
        self.assertFalse(first_report["noOp"])
        self.assertEqual(first_report["channel"], "ci-456-1")
        before = calls.count("oras tag")
        second = self.run_coordinator("rehearsal", run_id="456", run_attempt="1")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(self.log.read_text().count("oras tag"), before)
        second_report = json.loads((self.root / "channel-reconciliation.json").read_text())
        self.assertTrue(second_report["noOp"])
        self.assertTrue(all(move["currentDigest"] == DIGEST for move in second_report["moves"]))

    def test_rehearsal_rejects_stable_aliases_nonfirst_attempt_and_artifact_channels(self) -> None:
        self.prepare_rehearsal()
        result = self.run_coordinator("rehearsal", run_attempt="2")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("attempt 1", result.stderr)
        self.assertFalse(self.log.exists())
        result = self.run_coordinator("rehearsal", run_id="latest")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("decimal", result.stderr)
        self.assertFalse(self.log.exists())
        path = self.evidence / "artifact-index-catalog.json"
        data = json.loads(path.read_text())
        data["channel"] = "stable"
        path.write_text(json.dumps(data))
        result = self.run_coordinator("rehearsal")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.log.exists())

    def test_singular_template_evidence_is_rejected_without_fallback(self) -> None:
        (self.evidence / "artifact-templates-service.json").rename(self.evidence / "artifact-template-service.json")
        result = self.run_coordinator()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("artifact-templates-service.json", result.stdout + result.stderr)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
