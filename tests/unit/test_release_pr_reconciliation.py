from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.unit.test_validate_repository import make_valid_repo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from lib.required_checks import derive_required_checks  # noqa: E402
PYTHON = Path(sys.executable)
SCRIPT = ROOT / "scripts/reconcile-release-pr.py"
APP_NAME = "7k-hiroba-release-automation[bot]"
APP_EMAIL = "5765894+7k-hiroba-release-automation[bot]@users.noreply.github.com"
SELECTION_EMAIL = "356827774+7k-hiroba-release-automation[bot]@users.noreply.github.com"
GITHUB_NAME = "GitHub"
GITHUB_EMAIL = "noreply@github.com"
GITHUB_LOGIN = "web-flow"
BINDING_SCHEMA = "inari.release-pr-binding.v2"
SELECTION_PROOF_SCHEMA = "inari.release-pr-selection-proof.v1"
CANONICAL_BRANCH = "release-please--branches--main"
APP = {"appId": "5765894", "appSlug": "7k-hiroba-release-automation", "installationId": "182107532"}
REPOSITORY = "7K-Hiroba/argocd"
REQUIRED = {
    "validate / result", "go / result", "ui / result", "chart / result",
    "compat / result", "smoke / result", "test / plan", "test / result", "test / test",
}
NEW_R = "2" * 40


def add_full_callers(root: Path, workflow_sha: str = NEW_R) -> None:
    source = ROOT / "scaffold" / ".github" / "workflows"
    for template in (
        "validate.yml.template", "test-packages.yml.template", "observability.yml.template",
        "extension-ci.yml.template", "chart-ci.yml.template", "compat-pr.yml.template",
        "runtime-smoke.yml.template",
    ):
        text = (source / template).read_text(encoding="utf-8").replace("__WORKFLOWS_V1_SHA__", workflow_sha)
        path = root / ".github" / "workflows" / template.removesuffix(".template")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(["git", "-C", str(repo), *args], text=True, capture_output=True, check=False, env=env)
    if result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    return result.stdout.strip()


def commit(repo: Path, message: str, *, app: bool = False, api_selection: bool = False) -> str:
    git(repo, "add", "-A")
    environment = os.environ.copy()
    if app or api_selection:
        environment.update({
            "GIT_AUTHOR_NAME": APP_NAME,
            "GIT_AUTHOR_EMAIL": SELECTION_EMAIL if api_selection else APP_EMAIL,
            "GIT_COMMITTER_NAME": GITHUB_NAME if api_selection else APP_NAME,
            "GIT_COMMITTER_EMAIL": GITHUB_EMAIL if api_selection else APP_EMAIL,
        })
    return git(repo, "commit", "-m", message, env=environment) and git(repo, "rev-parse", "HEAD")


def selection_proof(sha: str) -> dict:
    return {
        "schema": SELECTION_PROOF_SCHEMA,
        "sha": sha,
        "author": {"name": APP_NAME, "email": SELECTION_EMAIL, "login": APP_NAME},
        "committer": {"name": GITHUB_NAME, "email": GITHUB_EMAIL, "login": GITHUB_LOGIN},
        "verification": {"verified": True, "reason": "valid"},
    }


def api_commit(sha: str) -> dict:
    """The real GitHub API commit shape for an App-authored web-flow selection."""
    return {
        "sha": sha,
        "commit": {
            "author": {"name": APP_NAME, "email": SELECTION_EMAIL},
            "committer": {"name": GITHUB_NAME, "email": GITHUB_EMAIL},
            "verification": {"verified": True, "reason": "valid"},
        },
        "author": {"login": APP_NAME},
        "committer": {"login": GITHUB_LOGIN},
    }


def load_module():
    spec = importlib.util.spec_from_file_location("test_release_pr_reconciliation_module", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def run_cli(command: str, repo: Path, source: Path, output: Path, *, env=None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(PYTHON), str(SCRIPT), command, "--repo", str(repo), "--input", str(source), "--output", str(output)],
        text=True, capture_output=True, check=False, env=env,
    )


def invoke_main(module, *args: str, transport=None, clock=None) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with (
        mock.patch.object(sys, "argv", [str(SCRIPT), *args]),
        mock.patch.object(module, "GitHubTransport", return_value=transport),
        mock.patch.object(module, "time", clock, create=True) if clock is not None else contextlib.nullcontext(),
        contextlib.redirect_stdout(stdout),
        contextlib.redirect_stderr(stderr),
    ):
        status = module.main()
    return status, stdout.getvalue(), stderr.getvalue()


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class FakeTransport:
    def __init__(self, remote: Path, pr: dict, *, strict: bool = True, repository: str = REPOSITORY) -> None:
        self.remote = remote
        self.pr = pr
        self.strict = strict
        self.repository = repository
        self.contexts = set(REQUIRED)
        self.before_push = None
        self.after_push = None
        self.push_count = 0
        self.commit_proofs = {}
        self.commit_proof_calls = []
        self.pr_readbacks = []
        self.remote_readbacks = {}
        self.steady_pr_readback = {}
        self.steady_remote_readback = {}
        self.post_push_pr_reads = 0
        self.post_push_remote_reads = []

    def list_release_prs(self, repository: str) -> list[dict]:
        assert repository == self.repository
        pr = self.pr
        if self.push_count:
            self.post_push_pr_reads += 1
            override = self.pr_readbacks.pop(0) if self.pr_readbacks else self.steady_pr_readback
            pr = {**pr, **override}
        return [pr] if pr.get("state", "open") == "open" else []

    def rulesets(self, repository: str) -> list[dict]:
        return [{
            "id": 28104680, "name": "main-protected", "enforcement": "active" if self.strict else "disabled",
            "conditions": {"ref_name": {"include": ["refs/heads/main"]}},
            "rules": [{
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": self.strict,
                    "required_status_checks": [{"context": context} for context in sorted(self.contexts)],
                },
            }],
        }]

    def fetch(self, repo: Path, *shas: str) -> None:
        # Test commits already exist in the local repository.
        for sha in shas:
            git(repo, "cat-file", "-e", sha + "^{commit}")

    def commit_proof(self, repository: str, sha: str) -> dict | None:
        assert repository == self.repository
        self.commit_proof_calls.append(sha)
        return self.commit_proofs.get(sha, api_commit(sha))

    def remote_sha(self, repo: Path, ref: str) -> str:
        if self.push_count:
            self.post_push_remote_reads.append(ref)
            queued = self.remote_readbacks.get(ref, [])
            if queued:
                return queued.pop(0)
            if ref in self.steady_remote_readback:
                return self.steady_remote_readback[ref]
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
        add_full_callers(self.repo)
        self.valid_derivation = derive_required_checks(self.repo, ROOT, NEW_R)
        self.valid_derivation["matchedRuleset"] = {
            "id": 28104680, "name": "main-protected", "enforcement": "active", "strict": True,
        }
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
        return commit(self.repo, "chore: release main", api_selection=True)

    def binding(self, **overrides):
        value = {
            "schema": BINDING_SCHEMA,
            "repository": REPOSITORY, "prNumber": 7, "baseRef": "main", "baseSha": self.B,
            "headRef": "release-please--branches--main", "headSha": self.S,
            "workflowSha": NEW_R, "runId": "123", "runAttempt": "1",
            "app": APP, "selectionSha": self.S, "selectionProof": selection_proof(self.S),
            "tokenScope": {"repository": REPOSITORY, "permissions": {"contents": "write", "pull-requests": "write"}},
            "requiredContexts": sorted(REQUIRED),
            "requiredCheckDerivation": json.loads(json.dumps(self.valid_derivation)),
        }
        value.update(overrides)
        return value

    def selector_evidence(self, module, **overrides):
        def revision_bytes(revision: str, path: str) -> bytes:
            return subprocess.check_output(["git", "-C", str(self.repo), "show", f"{revision}:{path}"])

        config = revision_bytes(self.B, "release-please-config.json")
        manifest = revision_bytes(self.B, ".release-please-manifest.json")
        value = {
            "schema": "inari.release-pr-selector.v1",
            "repository": REPOSITORY,
            "baseSha": self.B,
            "workflowSha": NEW_R,
            "runId": "123",
            "runAttempt": "1",
            "componentPath": "packages/app",
            "cliVersion": "17.6.0",
            "packageIntegrity": "sha512-ItzkkEBeEbKsCrx7N1QlADrCahoONA4WPlsOinSnXTkqUBIWlHC6+S28VJ9PaHy7ZPSJwSQsRuDjI0/HL5G6hw==",
            "cliSha256": "sha256:" + "1" * 64,
            "configSha256": "sha256:" + hashlib.sha256(config).hexdigest(),
            "manifestSha256": "sha256:" + hashlib.sha256(manifest).hexdigest(),
            "actionPrNumber": 7,
            "selectionSha": self.S,
            "selectionProof": selection_proof(self.S),
            "changedPaths": git(self.repo, "diff", "--name-only", self.B, self.S).splitlines(),
            "selectedVersions": json.loads(revision_bytes(self.S, ".release-please-manifest.json")),
        }
        value.update(overrides)
        return value

    def resolve(self, module, **kwargs):
        options = {"selection_sha": self.S, "app": APP}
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

    def assert_stale_post_push_readback_recovers(self, *, stale_pr: bool, stale_remote: bool) -> None:
        module = load_module()
        candidate = self.generate(module)
        if stale_pr:
            self.transport.pr_readbacks = [{"headSha": self.S}]
        if stale_remote:
            self.transport.remote_readbacks = {CANONICAL_BRANCH: [self.S]}
        clock = FakeClock()

        with mock.patch.object(module, "time", clock, create=True):
            pushed = module.push_candidate(self.transport, self.repo, candidate)

        self.assertEqual(pushed["status"], "reconciled")
        self.assertTrue(pushed["current"])
        self.assertEqual(pushed["remoteHeadSha"], candidate["headSha"])
        self.assertEqual(self.transport.push_count, 1)
        self.assertEqual(self.transport.post_push_pr_reads, 2)
        self.assertEqual(
            self.transport.post_push_remote_reads,
            ["main", CANONICAL_BRANCH, "main", CANONICAL_BRANCH],
        )
        self.assertEqual(clock.sleeps, [0.5])
        self.assertEqual(clock.now, 0.5)
        verified = module.verify_candidate(self.repo, pushed)
        self.assertEqual(verified["check"], "passed")
        self.assertEqual(verified["readback"], "passed")

    def test_post_push_stale_pr_readback_recovers_without_another_push(self) -> None:
        self.assert_stale_post_push_readback_recovers(stale_pr=True, stale_remote=False)

    def test_post_push_stale_remote_readback_recovers_without_another_push(self) -> None:
        self.assert_stale_post_push_readback_recovers(stale_pr=False, stale_remote=True)

    def assert_post_push_timeout(
        self, *, pr_override=None, remote_override=None, move_head: bool = False,
    ) -> None:
        module = load_module()
        candidate = self.generate(module)
        clock = FakeClock()
        pr_observation = {"baseSha": self.B, "headSha": candidate["headSha"]}
        remote_observation = {"main": self.B, CANONICAL_BRANCH: candidate["headSha"]}
        if move_head:
            result = subprocess.run(
                ["git", "-C", str(self.repo), "commit-tree", candidate["finalMergeTreeSha"], "-p", candidate["headSha"]],
                input="chore: externally moved release head\n", text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            moved = result.stdout.strip()

            def move_after_push():
                git(self.repo, "push", "--force", "origin", moved + ":refs/heads/" + CANONICAL_BRANCH)
                self.pr["headSha"] = moved

            self.transport.after_push = move_after_push
            pr_observation["headSha"] = moved
            remote_observation[CANONICAL_BRANCH] = moved
        else:
            self.transport.steady_pr_readback = pr_override or {}
            self.transport.steady_remote_readback = remote_override or {}
            pr_observation.update(pr_override or {})
            remote_observation.update(remote_override or {})
        source = self.base / "post-push-timeout-candidate.json"
        output = self.base / "post-push-timeout-output.json"
        write_json(source, candidate)

        status, stdout, stderr = invoke_main(
            module,
            "push", "--repo", str(self.repo), "--input", str(source), "--output", str(output),
            transport=self.transport, clock=clock,
        )

        expected = (
            "post-push readback timeout: attempts=8 deadline=10.0s; "
            f"expected PR base/head={self.B}/{candidate['headSha']}, "
            f"remote main/canonical={self.B}/{candidate['headSha']}; "
            f"last PR base/head={pr_observation['baseSha']}/{pr_observation['headSha']}, "
            f"remote main/canonical={remote_observation['main']}/{remote_observation[CANONICAL_BRANCH]}"
        )
        self.assertEqual(status, 1, stdout + stderr)
        self.assertEqual(stdout, "")
        self.assertEqual(stderr, "::error::" + expected + "\n")
        self.assertFalse(output.exists())
        self.assertEqual(self.transport.push_count, 1)
        self.assertEqual(self.transport.post_push_pr_reads, 8)
        self.assertEqual(
            self.transport.post_push_remote_reads,
            ["main", CANONICAL_BRANCH] * 8,
        )
        self.assertEqual(clock.sleeps, [0.5, 1.0, 2.0, 2.0, 2.0, 2.0, 0.5])
        self.assertEqual(clock.now, 10.0)
        expected_remote = remote_observation[CANONICAL_BRANCH] if move_head else candidate["headSha"]
        self.assertEqual(git(self.remote, "rev-parse", "refs/heads/" + CANONICAL_BRANCH), expected_remote)

    def test_post_push_persistent_pr_mismatch_reports_attempts_and_deadline(self) -> None:
        self.assert_post_push_timeout(pr_override={"headSha": self.S})

    def test_post_push_persistent_remote_mismatch_reports_attempts_and_deadline(self) -> None:
        self.assert_post_push_timeout(remote_override={CANONICAL_BRANCH: self.S})

    def test_post_push_wrong_base_reports_attempts_and_deadline(self) -> None:
        self.assert_post_push_timeout(pr_override={"baseSha": "0" * 40})

    def test_post_push_moved_head_reports_attempts_and_deadline_without_rollback(self) -> None:
        self.assert_post_push_timeout(move_head=True)

    def test_fresh_empty_selection_sha_preserves_action_pr_through_push(self) -> None:
        module = load_module()
        binding = self.resolve(module, selection_sha="")
        self.assertEqual(binding["selectionSha"], "")
        self.assertEqual(binding["actionPrNumber"], 7)
        self.assertIs(type(binding["actionPrNumber"]), int)
        with self.assertRaisesRegex(ValueError, "disagrees with the independently resolved PR"):
            module.resolve_release_pr(
                self.transport, self.repo, repository=REPOSITORY, expected_base=self.B,
                action_pr_number=8, selection_sha="", app=APP, workflow_sha=NEW_R,
                run_id="123", run_attempt="1",
            )

        candidate = self.generate(module, binding)
        self.assertEqual(candidate["actionPrNumber"], binding["actionPrNumber"])
        self.assertIs(type(candidate["actionPrNumber"]), int)
        for field in (
            "repository", "prNumber", "baseSha", "workflowSha", "runId", "runAttempt",
            "app", "tokenScope", "selectionSha", "selectionProof", "generator",
            "requiredContexts", "requiredCheckDerivation",
        ):
            self.assertEqual(candidate[field], binding[field], field)
        self.assertEqual(candidate["selectedHeadSha"], binding["headSha"])

        without_hint = {key: value for key, value in candidate.items() if key != "actionPrNumber"}
        with self.assertRaisesRegex(ValueError, "requires a verified reconciliation chain"):
            module.push_candidate(self.transport, self.repo, without_hint)
        self.assertEqual(self.transport.push_count, 0)

        pushed = module.push_candidate(self.transport, self.repo, candidate)
        self.assertEqual(pushed["status"], "reconciled")
        self.assertTrue(pushed["current"])
        self.assertEqual(pushed["actionPrNumber"], 7)
        self.assertEqual(pushed["remoteHeadSha"], candidate["headSha"])
        self.assertEqual(self.transport.push_count, 1)
        self.assertEqual(
            git(self.remote, "rev-parse", "refs/heads/release-please--branches--main"),
            candidate["headSha"],
        )

    def test_filtered_selection_requires_evidence_and_never_commits_generated_output(self) -> None:
        module = load_module()
        with self.assertRaisesRegex(ValueError, "selector evidence"):
            self.resolve(module, component_path="packages/app")
        with self.assertRaisesRegex(ValueError, "selector evidence|component path"):
            self.resolve(module, selector=self.selector_evidence(module))

        selector = self.selector_evidence(module)
        binding = self.resolve(module, component_path="packages/app", selector=selector)
        self.assertEqual(binding["selector"], selector)
        before_commits = git(self.repo, "rev-list", "--all", "--count")
        with self.assertRaisesRegex(ValueError, "filtered.*generated|generated.*filtered"):
            self.generate(module, binding)
        self.assertEqual(git(self.repo, "rev-list", "--all", "--count"), before_commits)
        self.assertEqual(self.transport.push_count, 0)

        unfiltered = self.generate(module)
        self.assertEqual(unfiltered["status"], "commit-created")
        self.assertNotIn("selector", unfiltered)
        forged_history = {
            **binding, "headSha": unfiltered["headSha"], "selectionSha": "",
        }
        with self.assertRaisesRegex(ValueError, "filtered.*exactly one|filtered.*head|filtered.*selection"):
            self.generate(module, forged_history)
        self.assertEqual(self.transport.push_count, 0)

    def test_filtered_selector_evidence_is_bound_to_base_run_digests_and_selection(self) -> None:
        module = load_module()
        mutations = (
            ("baseSha", "0" * 40),
            ("workflowSha", "1" * 40),
            ("runId", "999"),
            ("runAttempt", "2"),
            ("repository", "7K-Hiroba/other"),
            ("componentPath", "packages/admission-example"),
            ("cliVersion", "17.5.0"),
            ("packageIntegrity", "sha512-forged"),
            ("configSha256", "sha256:" + "0" * 64),
            ("manifestSha256", "sha256:" + "0" * 64),
            ("actionPrNumber", 8),
            ("selectionSha", "0" * 40),
            ("changedPaths", []),
        )
        for field, value in mutations:
            with self.subTest(field=field):
                selector = self.selector_evidence(module, **{field: value})
                with self.assertRaisesRegex(ValueError, "selector|selection|PR|filtered"):
                    self.resolve(module, component_path="packages/app", selector=selector)
        selector = self.selector_evidence(module)
        del selector["manifestSha256"]
        with self.assertRaisesRegex(ValueError, "selector evidence"):
            self.resolve(module, component_path="packages/app", selector=selector)

    def test_filtered_pr_resolution_rejects_missing_multiple_wrong_author_and_moved_refs(self) -> None:
        module = load_module()
        for case in ("valid", "missing", "multiple", "wrong-author", "base-moved", "head-moved", "remote-head-moved"):
            with self.subTest(case=case):
                if case != "valid":
                    self.temporary.cleanup()
                    self.setUp()
                    module = load_module()
                if case == "missing":
                    self.pr["state"] = "closed"
                elif case == "multiple":
                    self.transport.list_release_prs = lambda repository: [self.pr, {**self.pr, "number": 8}]
                elif case == "wrong-author":
                    self.pr["author"] = "human"
                elif case == "base-moved":
                    self.pr["baseSha"] = "0" * 40
                elif case in {"head-moved", "remote-head-moved"}:
                    (self.repo / "packages/app/CHANGELOG.md").write_text("# moved\n")
                    moved = commit(self.repo, "chore: moved selection", api_selection=True)
                    git(self.repo, "push", "--force", "origin", moved + ":refs/heads/" + CANONICAL_BRANCH)
                    if case == "head-moved":
                        self.pr["headSha"] = moved
                if case == "valid":
                    selected = module.resolve_filtered_selection(
                        self.transport, self.repo, repository=REPOSITORY,
                        expected_base=self.B, component_path="packages/app",
                    )
                    self.assertEqual(selected["actionPrNumber"], 7)
                    self.assertEqual(selected["selectionSha"], self.S)
                    self.assertEqual(selected["selectionProof"], selection_proof(self.S))
                else:
                    with self.assertRaisesRegex(ValueError, "exactly one|base|head|author|selection|commits"):
                        module.resolve_filtered_selection(
                            self.transport, self.repo, repository=REPOSITORY,
                            expected_base=self.B, component_path="packages/app",
                        )
                self.assertEqual(self.transport.push_count, 0)

    def test_generate_cli_returns_zero_after_creating_valid_commit(self) -> None:
        module = load_module()
        binding = self.resolve(module)
        source = self.base / "generate-binding.json"
        output = self.base / "generate-candidate.json"
        write_json(source, binding)
        env = os.environ.copy()
        for name in module.TOKEN_VARIABLES:
            env[name] = "forbidden-cli-generation-token"

        result = run_cli("generate", self.repo, source, output, env=env)

        self.assertTrue(output.is_file(), result.stdout + result.stderr)
        candidate = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(result.stdout), candidate)
        self.assertEqual(candidate["status"], "commit-created")
        self.assertFalse(candidate["current"])
        self.assertEqual(candidate["changedPaths"], ["catalog.yaml"])
        self.assertEqual(candidate["selectedHeadSha"], self.S)
        self.assertEqual(git(self.repo, "show", "-s", "--format=%P", candidate["headSha"]).split(), [self.S])
        self.assertEqual(candidate["runId"], "123")
        self.assertEqual(candidate["runAttempt"], "1")
        self.assertEqual(candidate["selectionProof"], binding["selectionProof"])
        self.assertEqual(git(self.remote, "rev-parse", "refs/heads/release-please--branches--main"), self.S)
        self.assertEqual(self.transport.push_count, 0)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_generate_cli_returns_zero_for_historical_noop(self) -> None:
        module = load_module()
        candidate = self.generate(module)
        module.push_candidate(self.transport, self.repo, candidate)
        source = self.base / "noop-binding.json"
        output = self.base / "noop-candidate.json"
        write_json(source, self.binding(
            headSha=candidate["headSha"], selectionSha="", actionPrNumber=None,
        ))

        result = run_cli("generate", self.repo, source, output)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        noop = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(result.stdout), noop)
        self.assertEqual(noop["status"], "no-op")
        self.assertTrue(noop["current"])
        self.assertEqual(noop["headSha"], candidate["headSha"])
        self.assertEqual(noop["changedPaths"], [])
        self.assertEqual(self.transport.push_count, 1)

    def test_push_and_verify_cli_return_two_for_noncurrent_base_move(self) -> None:
        module = load_module()
        candidate = self.generate(module)

        def move_base():
            git(self.repo, "checkout", "-q", "main")
            (self.repo / "README.md").write_text("new main\n")
            new_base = commit(self.repo, "fix: newer main")
            git(self.repo, "push", "origin", new_base + ":refs/heads/main")
            self.pr["baseSha"] = new_base

        self.transport.after_push = move_base
        source = self.base / "push-candidate.json"
        pushed_output = self.base / "push-noncurrent.json"
        write_json(source, candidate)
        push_status, push_stdout, push_stderr = invoke_main(
            module,
            "push", "--repo", str(self.repo), "--input", str(source), "--output", str(pushed_output),
            transport=self.transport,
        )

        self.assertEqual(push_status, 2, push_stdout + push_stderr)
        pushed = json.loads(pushed_output.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(push_stdout), pushed)
        self.assertEqual(pushed["status"], "base-moved-after-push")
        self.assertFalse(pushed["current"])
        self.assertEqual(self.transport.push_count, 1)
        self.assertEqual(
            git(self.remote, "rev-parse", "refs/heads/release-please--branches--main"), candidate["headSha"],
        )

        verified_output = self.base / "verify-noncurrent.json"
        verify_status, verify_stdout, verify_stderr = invoke_main(
            module,
            "verify", "--repo", str(self.repo), "--input", str(pushed_output), "--output", str(verified_output),
        )
        self.assertEqual(verify_status, 2, verify_stdout + verify_stderr)
        self.assertEqual(json.loads(verified_output.read_text(encoding="utf-8")), pushed)
        self.assertEqual(json.loads(verify_stdout), pushed)

    def test_cli_exceptions_return_one_without_writing_output(self) -> None:
        source = self.base / "malformed.json"
        source.write_text("{", encoding="utf-8")
        env = os.environ.copy()
        env["GH_TOKEN"] = "local-test-token"
        env["HIROBA_APP_TOKEN"] = "local-test-token"
        for command in ("generate", "push", "verify"):
            with self.subTest(command=command):
                output = self.base / f"{command}-exception.json"
                result = run_cli(command, self.repo, source, output, env=env)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("::error::", result.stderr)
                self.assertFalse(output.exists())
        self.assertEqual(self.transport.push_count, 0)
        self.assertEqual(git(self.remote, "rev-parse", "refs/heads/release-please--branches--main"), self.S)

    def test_final_readback_revalidates_required_check_derivation(self) -> None:
        module = load_module()
        candidate = self.generate(module, self.resolve(module))
        pushed = module.push_candidate(self.transport, self.repo, candidate)
        pushed["requiredCheckDerivation"]["requiredContexts"].remove("chart / result")
        with self.assertRaisesRegex(ValueError, "derivation receipt|required contexts"):
            module.verify_candidate(self.repo, pushed)

    def assert_generation_rejected_without_candidate(self, module, binding, pattern: str) -> None:
        before_commits = git(self.repo, "rev-list", "--all", "--count")
        before_remote = git(self.remote, "rev-parse", "refs/heads/release-please--branches--main")

        def forbidden_generation(*args, **kwargs):
            raise AssertionError("canonical generation was reached before selection proof validation")

        original = module.OUTPUTS.reconcile
        module.OUTPUTS.reconcile = forbidden_generation
        try:
            with self.assertRaisesRegex(ValueError, pattern):
                self.generate(module, binding)
        finally:
            module.OUTPUTS.reconcile = original
        self.assertEqual(git(self.repo, "rev-list", "--all", "--count"), before_commits)
        self.assertEqual(git(self.remote, "rev-parse", "refs/heads/release-please--branches--main"), before_remote)
        self.assertEqual(self.transport.push_count, 0)

    def test_real_api_created_signed_selection_resolves_and_generates_tokenlessly(self) -> None:
        module = load_module()
        original = module.OUTPUTS.reconcile

        def tokenless_generation(*args, **kwargs):
            for name in module.TOKEN_VARIABLES:
                self.assertNotIn(name, os.environ)
            return original(*args, **kwargs)

        previous = {name: os.environ.get(name) for name in module.TOKEN_VARIABLES}
        for name in module.TOKEN_VARIABLES:
            os.environ[name] = "forbidden-generation-token"
        module.OUTPUTS.reconcile = tokenless_generation
        try:
            try:
                binding = self.resolve(module)
                candidate = self.generate(module, binding)
            except ValueError as exc:
                self.fail(f"real API-created signed selection was rejected: {exc}")
        finally:
            module.OUTPUTS.reconcile = original
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        self.assertEqual(binding["schema"], BINDING_SCHEMA)
        self.assertEqual(binding["selectionProof"], selection_proof(self.S))
        self.assertEqual(self.transport.commit_proof_calls, [self.S])
        self.assertEqual(candidate["status"], "commit-created")
        self.assertEqual(candidate["selectionProof"], selection_proof(self.S))
        self.assertEqual(self.transport.push_count, 0)
        self.assertEqual(git(self.remote, "rev-parse", "refs/heads/release-please--branches--main"), self.S)

    def test_invalid_selection_proof_is_rejected_before_candidate_or_push(self) -> None:
        module = load_module()
        cases = [("missing-proof", None)]
        mutations = [
            ("wrong-sha", ("sha",), "0" * 40),
            ("verified-false", ("verification", "verified"), False),
            ("non-boolean-verified", ("verification", "verified"), 1),
            ("non-valid-reason", ("verification", "reason"), "unknown"),
            ("wrong-app-author-name", ("author", "name"), "forged[bot]"),
            ("wrong-app-author-email", ("author", "email"), APP_EMAIL),
            ("wrong-app-author-login", ("author", "login"), "forged[bot]"),
            ("wrong-committer-name", ("committer", "name"), APP_NAME),
            ("wrong-committer-email", ("committer", "email"), APP_EMAIL),
            ("wrong-committer-login", ("committer", "login"), APP_NAME),
            ("unknown-proof-schema", ("schema",), "inari.unknown.v1"),
        ]
        for label, path, value in mutations:
            proof = selection_proof(self.S)
            target = proof
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            cases.append((label, proof))
        forged = selection_proof(self.S)
        forged["verification"] = {"verified": False, "reason": "unsigned"}
        cases.append(("unsigned-local-forged-app-looking-web-flow", forged))

        for label, proof in cases:
            with self.subTest(case=label):
                self.assert_generation_rejected_without_candidate(
                    module, self.binding(selectionProof=proof), "selection commit proof",
                )
        self.assert_generation_rejected_without_candidate(
            module, self.binding(schema="inari.release-pr-binding.v1"), "v2 selection-proof schema",
        )

    def test_resolve_rejects_missing_or_forged_api_proof_before_candidate(self) -> None:
        module = load_module()
        cases = []
        for label, proof in (
            ("missing", None),
            ("wrong-sha", {**api_commit(self.S), "sha": "0" * 40}),
        ):
            cases.append((label, proof))
        for label, verified, reason in (("unsigned", False, "unsigned"), ("non-valid", True, "unknown")):
            proof = api_commit(self.S)
            proof["commit"]["verification"] = {"verified": verified, "reason": reason}
            cases.append((label, proof))
        for label, proof in cases:
            with self.subTest(case=label):
                self.transport.commit_proofs[self.S] = proof
                before_commits = git(self.repo, "rev-list", "--all", "--count")
                before_remote = git(self.remote, "rev-parse", "refs/heads/release-please--branches--main")
                with self.assertRaisesRegex(ValueError, "selection commit proof"):
                    binding = self.resolve(module)
                    self.generate(module, binding)
                self.assertEqual(git(self.repo, "rev-list", "--all", "--count"), before_commits)
                self.assertEqual(git(self.remote, "rev-parse", "refs/heads/release-please--branches--main"), before_remote)
                self.assertEqual(self.transport.push_count, 0)

    def test_human_selection_cannot_use_a_forged_app_api_proof(self) -> None:
        module = load_module()
        tree = git(self.repo, "rev-parse", self.S + "^{tree}")
        result = subprocess.run(
            ["git", "-C", str(self.repo), "commit-tree", tree, "-p", self.B],
            input="chore: human forged selection\n", text=True, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        human = result.stdout.strip()
        binding = self.binding(headSha=human, selectionSha=human, selectionProof=selection_proof(human))
        self.assert_generation_rejected_without_candidate(module, binding, "selection commit proof|fetched Git identity")

    def test_web_flow_reconciliation_commit_remains_forbidden(self) -> None:
        module = load_module()
        canonical = self.generate(module)
        message = git(self.repo, "show", "-s", "--format=%B", canonical["headSha"])
        environment = os.environ.copy()
        environment.update({
            "GIT_AUTHOR_NAME": APP_NAME, "GIT_AUTHOR_EMAIL": APP_EMAIL,
            "GIT_COMMITTER_NAME": GITHUB_NAME, "GIT_COMMITTER_EMAIL": GITHUB_EMAIL,
        })
        result = subprocess.run(
            ["git", "-C", str(self.repo), "commit-tree", canonical["finalMergeTreeSha"], "-p", self.S],
            input=message, text=True, capture_output=True, check=False, env=environment,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        web_flow = result.stdout.strip()
        before_commits = git(self.repo, "rev-list", "--all", "--count")
        self.assert_generation_rejected_without_candidate(
            module, self.binding(headSha=web_flow, selectionSha=""), "reconciliation.*App",
        )
        self.assertEqual(git(self.repo, "rev-list", "--all", "--count"), before_commits)

    def test_unexpected_selected_source_and_generated_output_fail_before_push(self) -> None:
        for path in (".github/workflows/validate.yml", "catalog.yaml"):
            with self.subTest(path=path):
                self.temporary.cleanup()
                self.setUp()
                target = self.repo / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("tampered\n")
                git(self.repo, "reset", "--soft", self.B)
                self.S = commit(self.repo, "chore: release main", api_selection=True)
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
        self.S = commit(self.repo, "chore: release main", api_selection=True)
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
        self.assert_generation_rejected_without_candidate(module, self.binding(selectionSha=""), "selection")
        with self.assertRaisesRegex(ValueError, "installation"):
            self.resolve(module, app={**APP, "installationId": "wrong"})
        self.assertEqual(self.transport.push_count, 0)
        self.assert_generation_rejected_without_candidate(module, self.binding(tokenScope={
            "repository": REPOSITORY,
            "permissions": {"contents": "write", "pull-requests": "write", "issues": "write"},
        }), "token scope")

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
                transport.commit_proof = forbidden_transport
                identity = {"run_id": "123", "run_attempt": "1", field: value}
                with self.assertRaisesRegex(ValueError, "run/attempt"):
                    module.resolve_release_pr(
                        transport, self.repo, repository=REPOSITORY, expected_base=self.B,
                        action_pr_number=7, selection_sha=self.S, app=APP,
                        workflow_sha=NEW_R, **identity,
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

    def test_commit_proof_uses_the_exact_github_commit_endpoint(self) -> None:
        module = load_module()
        transport = object.__new__(module.GitHubTransport)
        calls = []

        def api(path: str):
            calls.append(path)
            return api_commit(self.S)

        transport.api = api
        self.assertEqual(transport.commit_proof(REPOSITORY, self.S), api_commit(self.S))
        self.assertEqual(calls, [f"repos/{REPOSITORY}/commits/{self.S}"])
        with self.assertRaisesRegex(ValueError, "full 40-character"):
            transport.commit_proof(REPOSITORY, self.S[:7])
        self.assertEqual(len(calls), 1)

    def test_strict_freshness_and_derived_checks_are_required(self) -> None:
        module = load_module()
        self.transport.strict = False
        with self.assertRaisesRegex(ValueError, "strict|active"):
            self.resolve(module)
        self.transport.strict = True
        self.transport.contexts = REQUIRED - {"smoke / result"}
        with self.assertRaisesRegex(ValueError, "missing|exact|required"):
            self.resolve(module)
        self.transport.contexts = REQUIRED | {"stale / result"}
        with self.assertRaisesRegex(ValueError, "extra|exact|required"):
            self.resolve(module)

    def test_resolve_embeds_real_derivation_receipt_and_matched_ruleset(self) -> None:
        module = load_module()
        binding = self.resolve(module)
        self.assertEqual(binding["requiredContexts"], sorted(REQUIRED))
        receipt = binding["requiredCheckDerivation"]
        self.assertEqual(receipt["schema"], "inari.required-checks.v1")
        self.assertEqual(receipt["producerWorkflowSha"], NEW_R)
        self.assertEqual(receipt["requiredContexts"], sorted(REQUIRED))
        self.assertEqual(receipt["matchedRuleset"]["id"], 28104680)
        self.assertEqual(
            {(item["reusableWorkflow"], item["callerJob"]) for item in receipt["callers"]},
            {
                ("validate-packages.yml", "validate"), ("test-packages.yml", "test"),
                ("test-observability.yml", "test"), ("ci-go-extension.yml", "go"),
                ("ci-ui-extension.yml", "ui"), ("ci-chart.yml", "chart"),
                ("compat-check.yml", "compat"), ("test-runtime-smoke.yml", "smoke"),
            },
        )

    def test_forged_derivation_receipt_fails_before_canonical_generation(self) -> None:
        module = load_module()
        binding = self.binding()
        binding["requiredCheckDerivation"]["requiredContexts"].append("go / forged")
        binding["requiredContexts"] = binding["requiredCheckDerivation"]["requiredContexts"]
        self.assert_generation_rejected_without_candidate(module, binding, "derivation receipt|sorted|unique")

    def test_resolve_cli_rejects_caller_authored_required_checks(self) -> None:
        result = subprocess.run([
            str(PYTHON), str(SCRIPT), "resolve", "--repo", str(self.repo),
            "--output", str(self.base / "forbidden.json"), "--repository", REPOSITORY,
            "--expected-base", self.B, "--app-id", APP["appId"], "--app-slug", APP["appSlug"],
            "--installation-id", APP["installationId"], "--workflow-sha", NEW_R,
            "--run-id", "123", "--run-attempt", "1", "--required-check", "go / result",
        ], text=True, capture_output=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unrecognized arguments", result.stdout + result.stderr)
        self.assertFalse((self.base / "forbidden.json").exists())

    def test_head_lease_race_never_overwrites_moved_head(self) -> None:
        module = load_module()
        candidate = self.generate(module)

        def move_head():
            git(self.repo, "checkout", "-q", "release-please--branches--main")
            (self.repo / "packages/app/CHANGELOG.md").write_text("# moved\n")
            moved = commit(self.repo, "chore: release main", api_selection=True)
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
