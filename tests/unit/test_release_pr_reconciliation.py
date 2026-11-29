from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.unit.test_validate_repository import make_valid_repo

ROOT = Path(__file__).resolve().parents[2]
PYTHON = Path(sys.executable)
SCRIPT = ROOT / "scripts/reconcile-release-pr.py"
APP_NAME = "7k-hiroba-release-automation[bot]"
APP_EMAIL = "5765894+7k-hiroba-release-automation[bot]@users.noreply.github.com"
APP = {"appId": "5765894", "appSlug": "7k-hiroba-release-automation", "installationId": "182107532"}
REPOSITORY = "7K-Hiroba/argocd"
REQUIRED = {"validate / result", "chart / result"}
NEW_R = "2" * 40


def git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(["git", "-C", str(repo), *args], text=True, capture_output=True, check=False, env=env)
    if result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    return result.stdout.strip()


def commit(repo: Path, message: str, *, app: bool = False) -> str:
    git(repo, "add", "-A")
    environment = os.environ.copy()
    if app:
        environment.update({
            "GIT_AUTHOR_NAME": APP_NAME, "GIT_AUTHOR_EMAIL": APP_EMAIL,
            "GIT_COMMITTER_NAME": APP_NAME, "GIT_COMMITTER_EMAIL": APP_EMAIL,
        })
    return git(repo, "commit", "-m", message, env=environment) and git(repo, "rev-parse", "HEAD")


def load_module():
    spec = importlib.util.spec_from_file_location("test_release_pr_reconciliation_module", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeTransport:
    def __init__(self, remote: Path, pr: dict, *, strict: bool = True) -> None:
        self.remote = remote
        self.pr = pr
        self.strict = strict
        self.before_push = None
        self.after_push = None
        self.push_count = 0

    def list_release_prs(self, repository: str) -> list[dict]:
        assert repository == REPOSITORY
        return [self.pr] if self.pr.get("state", "open") == "open" else []

    def rulesets(self, repository: str) -> list[dict]:
        return [{
            "id": 28104680, "name": "main-protected", "enforcement": "active" if self.strict else "disabled",
            "conditions": {"ref_name": {"include": ["refs/heads/main"]}},
            "rules": [{
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": self.strict,
                    "required_status_checks": [{"context": context} for context in sorted(REQUIRED)],
                },
            }],
        }]

    def fetch(self, repo: Path, *shas: str) -> None:
        # Test commits already exist in the local repository.
        for sha in shas:
            git(repo, "cat-file", "-e", sha + "^{commit}")

    def remote_sha(self, repo: Path, ref: str) -> str:
        return git(self.remote, "rev-parse", "refs/heads/" + ref)

    def push_exact(self, repo: Path, branch: str, head: str, expected: str) -> None:
        if self.before_push:
            self.before_push()
        current = git(self.remote, "rev-parse", "refs/heads/" + branch)
        if current != expected:
            raise ValueError("exact head lease was rejected")
        result = subprocess.run([
            "git", "-C", str(repo), "push", "--force-with-lease=refs/heads/" + branch + ":" + expected,
            str(self.remote), head + ":refs/heads/" + branch,
        ], text=True, capture_output=True, check=False)
        if result.returncode:
            raise ValueError(result.stdout + result.stderr)
        self.push_count += 1
        self.pr["headSha"] = head
        if self.after_push:
            self.after_push()


class ReleasePRReconciliationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.repo = self.base / "repo"
        self.remote = self.base / "remote.git"
        make_valid_repo(self.repo)
        for script in ("sync-release-please-config.py", "build-indexes.py", "render-observability.py"):
            result = subprocess.run([str(PYTHON), str(ROOT / "scripts" / script), "--root", str(self.repo)], capture_output=True)
            self.assertEqual(result.returncode, 0)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.name", "Reviewer")
        git(self.repo, "config", "user.email", "reviewer@example.com")
        self.B = commit(self.repo, "chore: reviewed base")
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        git(self.repo, "remote", "add", "origin", str(self.remote))
        git(self.repo, "push", "origin", "main")
        git(self.repo, "checkout", "-q", "-b", "release-please--branches--main")
        self.S = self.make_selection()
        git(self.repo, "push", "origin", "release-please--branches--main")
        self.pr = {
            "number": 7, "state": "open", "draft": False, "baseRef": "main", "baseSha": self.B,
            "headRef": "release-please--branches--main", "headSha": self.S,
            "headRepository": REPOSITORY, "author": APP_NAME, "repository": REPOSITORY,
        }
        self.transport = FakeTransport(self.remote, self.pr)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def make_selection(self) -> str:
        package = self.repo / "packages/app/package.yaml"
        package.write_text(package.read_text().replace("version: 0.1.0", "version: 0.1.1"))
        manifest_path = self.repo / ".release-please-manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["packages/app"] = "0.1.1"
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        changelog = self.repo / "packages/app/CHANGELOG.md"
        changelog.write_text("# Changelog\n\n## 0.1.1\n\n* fix\n")
        return commit(self.repo, "chore: release main", app=True)

    def binding(self, **overrides):
        value = {
            "repository": REPOSITORY, "prNumber": 7, "baseRef": "main", "baseSha": self.B,
            "headRef": "release-please--branches--main", "headSha": self.S,
            "workflowSha": NEW_R, "runId": "123", "runAttempt": "1",
            "app": APP, "selectionSha": self.S,
            "tokenScope": {"repository": REPOSITORY, "permissions": {"contents": "write", "pull-requests": "write"}},
        }
        value.update(overrides)
        return value

    def resolve(self, module, **kwargs):
        options = {"selection_sha": self.S, "app": APP, "required_contexts": REQUIRED}
        options.update(kwargs)
        return module.resolve_release_pr(
            self.transport, self.repo, repository=REPOSITORY, expected_base=self.B,
            action_pr_number=7, workflow_sha=NEW_R, run_id="123", run_attempt="1", **options,
        )

    def generate(self, module, binding=None):
        return module.generate_candidate(self.repo, binding or self.binding())

    def commit_app_reconciliation(self, module, parent: str, paths: list[str]) -> str:
        records = []
        for path in sorted(paths):
            content = (self.repo / path).read_bytes()
            records.append({
                "path": path, "mode": "100644", "action": "write",
                "sha256": "sha256:" + hashlib.sha256(content).hexdigest(),
            })
        final_tree = git(self.repo, "write-tree")
        message = "\n".join([
            "chore: reconcile release-selected generated outputs", "",
            "Hiroba-Reconciliation: v1",
            f"Hiroba-Base-Sha: {self.B}",
            f"Hiroba-Selected-Head-Sha: {parent}",
            f"Hiroba-Final-Merge-Tree-Sha: {final_tree}",
            f"Hiroba-Workflow-Sha: {NEW_R}",
            "Hiroba-Run-Id: 999",
            "Hiroba-Run-Attempt: 1",
            f"Hiroba-Outputs: {module.output_records_payload(records)}", "",
        ])
        return commit(self.repo, message, app=True)

    def test_exact_head_generation_push_readback_and_noop_chain(self) -> None:
        module = load_module()
        binding = self.resolve(module)
        candidate = self.generate(module, binding)
        self.assertEqual(candidate["status"], "commit-created")
        self.assertEqual(candidate["baseSha"], self.B)
        self.assertEqual(candidate["selectedHeadSha"], self.S)
        self.assertNotEqual(candidate["headSha"], self.S)
        self.assertEqual(candidate["changedPaths"], ["catalog.yaml"])
        self.assertEqual(self.transport.push_count, 0)
        self.assertEqual(git(self.remote, "rev-parse", "refs/heads/release-please--branches--main"), self.S)

        pushed = module.push_candidate(self.transport, self.repo, candidate)
        self.assertTrue(pushed["current"])
        self.assertEqual(pushed["status"], "reconciled")
        self.assertEqual(self.transport.push_count, 1)
        verified = module.verify_candidate(self.repo, pushed)
        self.assertEqual(verified["check"], "passed")
        self.assertEqual(verified["finalMergeTreeSha"], candidate["finalMergeTreeSha"])

        noop_binding = self.binding(headSha=candidate["headSha"], selectionSha="")
        noop = self.generate(module, noop_binding)
        self.assertEqual(noop["status"], "no-op")
        self.assertEqual(noop["headSha"], candidate["headSha"])
        self.assertEqual(noop["changedPaths"], [])

    def test_unexpected_selected_source_and_generated_output_fail_before_push(self) -> None:
        for path in (".github/workflows/validate.yml", "catalog.yaml"):
            with self.subTest(path=path):
                self.temporary.cleanup()
                self.setUp()
                target = self.repo / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("tampered\n")
                git(self.repo, "reset", "--soft", self.B)
                self.S = commit(self.repo, "chore: release main", app=True)
                self.pr["headSha"] = self.S
                module = load_module()
                with self.assertRaisesRegex(ValueError, "B→H|selected head"):
                    self.generate(module)
                self.assertEqual(self.transport.push_count, 0)

    def test_selected_native_file_cannot_hide_a_dependency_or_unrelated_version_change(self) -> None:
        module = load_module()
        chart = self.repo / "charts/workflows-scaffold/Chart.yaml"
        chart.write_text(chart.read_text() + "dependencies:\n  - {name: child, version: 0.0.1}\n")
        git(self.repo, "reset", "--soft", self.B)
        self.S = commit(self.repo, "chore: release main", app=True)
        self.pr["headSha"] = self.S
        with self.assertRaisesRegex(ValueError, "unauthorized|non-version|B→H"):
            self.generate(module)
        self.assertEqual(self.transport.push_count, 0)

    def test_human_appended_head_fails_even_when_generated_tree_is_clean(self) -> None:
        module = load_module()
        first = self.generate(module)
        module.push_candidate(self.transport, self.repo, first)
        (self.repo / "catalog.yaml").write_text((self.repo / "catalog.yaml").read_text())
        git(self.repo, "reset", "--hard", first["headSha"])
        (self.repo / "catalog.yaml").write_text("reviewed-looking clean output\n")
        human = commit(self.repo, "fix: human moved head")
        self.pr["headSha"] = human
        with self.assertRaisesRegex(ValueError, "App|chain|selection"):
            self.generate(module, self.binding(headSha=human, selectionSha=""))
        self.assertEqual(self.transport.push_count, 1)

    def test_forged_app_followup_with_self_consistent_receipt_fails_before_noop(self) -> None:
        module = load_module()
        first = self.generate(module)
        git(self.repo, "checkout", "-q", "-B", "release-please--branches--main", first["headSha"])
        (self.repo / "forged.txt").write_text("non-generated follow-up\n")
        git(self.repo, "add", "forged.txt")
        forged = self.commit_app_reconciliation(module, first["headSha"], ["forged.txt"])
        with self.assertRaisesRegex(ValueError, "canonical|generated output|reconciliation"):
            self.generate(module, self.binding(headSha=forged, selectionSha=""))
        self.assertEqual(self.transport.push_count, 0)

    def test_app_chain_cannot_mix_canonical_output_with_an_unexpected_file(self) -> None:
        module = load_module()
        canonical = self.generate(module)
        git(self.repo, "checkout", "-q", "-B", "release-please--branches--main", self.S)
        git(self.repo, "checkout", "-q", canonical["headSha"], "--", "catalog.yaml")
        (self.repo / "forged.txt").write_text("unexpected file beside canonical output\n")
        git(self.repo, "add", "catalog.yaml", "forged.txt")
        mixed = self.commit_app_reconciliation(module, self.S, ["catalog.yaml", "forged.txt"])
        with self.assertRaisesRegex(ValueError, "canonical|generated output|reconciliation"):
            self.generate(module, self.binding(headSha=mixed, selectionSha=""))
        self.assertEqual(self.transport.push_count, 0)

    def test_missing_action_proof_and_wrong_app_identity_fail_closed(self) -> None:
        module = load_module()
        with self.assertRaisesRegex(ValueError, "selection"):
            self.generate(module, self.binding(selectionSha=""))
        with self.assertRaisesRegex(ValueError, "installation"):
            self.resolve(module, app={**APP, "installationId": "wrong"})
        with self.assertRaisesRegex(ValueError, "token scope"):
            self.generate(module, self.binding(tokenScope={
                "repository": REPOSITORY,
                "permissions": {"contents": "write", "pull-requests": "write", "issues": "write"},
            }))

    def test_run_identity_is_validated_before_resolve_transport(self) -> None:
        module = load_module()
        malformed = ("", "qa-run", " 1", "+1", "1.0", "١")
        cases = [("run_id", value) for value in malformed] + [("run_attempt", value) for value in malformed]

        def forbidden_transport(*args, **kwargs):
            raise AssertionError("transport was reached before run identity validation")

        for field, value in cases:
            with self.subTest(field=field, value=value):
                transport = FakeTransport(self.remote, self.pr)
                transport.rulesets = forbidden_transport
                transport.list_release_prs = forbidden_transport
                transport.remote_sha = forbidden_transport
                transport.fetch = forbidden_transport
                identity = {"run_id": "123", "run_attempt": "1", field: value}
                with self.assertRaisesRegex(ValueError, "run/attempt"):
                    module.resolve_release_pr(
                        transport, self.repo, repository=REPOSITORY, expected_base=self.B,
                        action_pr_number=7, selection_sha=self.S, app=APP,
                        required_contexts=REQUIRED, workflow_sha=NEW_R, **identity,
                    )
                self.assertEqual(transport.push_count, 0)

    def test_invalid_run_identity_cannot_generate_self_rejected_history(self) -> None:
        module = load_module()
        cases = (("runId", ""), ("runId", "qa-run"), ("runAttempt", ""), ("runAttempt", "1.0"))

        def forbidden_generation(*args, **kwargs):
            raise AssertionError("canonical generation was reached before run identity validation")

        module.OUTPUTS.reconcile = forbidden_generation
        for field, value in cases:
            with self.subTest(field=field, value=value):
                before_commits = git(self.repo, "rev-list", "--all", "--count")
                with self.assertRaisesRegex(ValueError, "run/attempt"):
                    self.generate(module, self.binding(**{field: value}))
                self.assertEqual(git(self.repo, "rev-list", "--all", "--count"), before_commits)
                self.assertEqual(self.transport.push_count, 0)
                self.assertEqual(
                    git(self.remote, "rev-parse", "refs/heads/release-please--branches--main"), self.S,
                )

    def test_push_rejects_malformed_candidate_run_identity_before_transport(self) -> None:
        module = load_module()
        candidate = self.generate(module)

        def forbidden_transport(*args, **kwargs):
            raise AssertionError("transport was reached before candidate run identity validation")

        for field, value in (("runId", ""), ("runId", "qa-run"), ("runAttempt", ""), ("runAttempt", "1.0")):
            with self.subTest(field=field, value=value):
                transport = FakeTransport(self.remote, self.pr)
                transport.list_release_prs = forbidden_transport
                transport.remote_sha = forbidden_transport
                transport.push_exact = forbidden_transport
                with self.assertRaisesRegex(ValueError, "run/attempt"):
                    module.push_candidate(transport, self.repo, {**candidate, field: value})
                self.assertEqual(transport.push_count, 0)
                self.assertEqual(
                    git(self.remote, "rev-parse", "refs/heads/release-please--branches--main"), self.S,
                )

    def test_strict_freshness_and_relevant_checks_are_required(self) -> None:
        module = load_module()
        self.transport.strict = False
        with self.assertRaisesRegex(ValueError, "strict|active"):
            self.resolve(module)
        self.transport.strict = True
        with self.assertRaisesRegex(ValueError, "required"):
            self.resolve(module, required_contexts=REQUIRED | {"smoke / result"})

    def test_head_lease_race_never_overwrites_moved_head(self) -> None:
        module = load_module()
        candidate = self.generate(module)

        def move_head():
            git(self.repo, "checkout", "-q", "release-please--branches--main")
            (self.repo / "packages/app/CHANGELOG.md").write_text("# moved\n")
            moved = commit(self.repo, "chore: release main", app=True)
            git(self.repo, "push", "--force", "origin", moved + ":refs/heads/release-please--branches--main")
            self.pr["headSha"] = moved

        self.transport.before_push = move_head
        with self.assertRaisesRegex(ValueError, "moved|lease|head"):
            module.push_candidate(self.transport, self.repo, candidate)
        self.assertEqual(self.transport.push_count, 0)
        self.assertNotEqual(git(self.remote, "rev-parse", "refs/heads/release-please--branches--main"), candidate["headSha"])

    def test_ephemeral_askpass_authenticates_without_persisting_checkout_credentials(self) -> None:
        module = load_module()
        before_remote = git(self.repo, "remote", "get-url", "origin")
        before_config = git(self.repo, "config", "--local", "--list")
        previous = {name: os.environ.get(name) for name in ("HIROBA_APP_TOKEN", "GH_TOKEN")}
        os.environ["HIROBA_APP_TOKEN"] = "local-test-token"
        os.environ["GH_TOKEN"] = "local-test-token"
        try:
            with module.ephemeral_askpass() as env:
                helper = Path(env["GIT_ASKPASS"])
                env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "HOME": str(self.base)})
                credential = subprocess.run(
                    ["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
                    text=True, capture_output=True, check=False, env=env,
                )
                self.assertEqual(credential.returncode, 0, credential.stderr)
                self.assertIn("username=x-access-token", credential.stdout)
                self.assertIn("password=local-test-token", credential.stdout)
                self.assertTrue(helper.is_file())
            self.assertFalse(helper.exists())
            transport = module.GitHubTransport()
            transport.push_exact(self.repo, "release-please--branches--main", self.S, self.S)
            self.assertEqual(git(self.repo, "remote", "get-url", "origin"), before_remote)
            self.assertEqual(git(self.repo, "config", "--local", "--list"), before_config)
            os.environ["GH_TOKEN"] = "different-token"
            with self.assertRaisesRegex(ValueError, "same"):
                module.GitHubTransport()
        finally:
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    def test_base_move_after_push_is_not_current_and_never_rolls_back(self) -> None:
        module = load_module()
        candidate = self.generate(module)

        def move_base():
            git(self.repo, "checkout", "-q", "main")
            (self.repo / "README.md").write_text("new main\n")
            new_base = commit(self.repo, "fix: newer main")
            git(self.repo, "push", "origin", new_base + ":refs/heads/main")
            self.B2 = new_base
            self.pr["baseSha"] = new_base

        self.transport.after_push = move_base
        receipt = module.push_candidate(self.transport, self.repo, candidate)
        self.assertFalse(receipt["current"])
        self.assertEqual(receipt["status"], "base-moved-after-push")
        self.assertEqual(git(self.remote, "rev-parse", "refs/heads/release-please--branches--main"), candidate["headSha"])
        self.assertEqual(self.transport.push_count, 1)


if __name__ == "__main__":
    unittest.main()
