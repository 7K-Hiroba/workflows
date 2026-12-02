#!/usr/bin/env python3
"""Resolve, validate, and forward-only update an exact release-please PR head."""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

import yaml

SCRIPT_ROOT = Path(__file__).resolve().parent
PRODUCER_ROOT = SCRIPT_ROOT.parent
sys.path.insert(0, str(SCRIPT_ROOT))
from lib.paths import confined_path  # noqa: E402
from lib.release_selection import (  # noqa: E402
    RELEASE_PLEASE_INTEGRITY,
    RELEASE_PLEASE_VERSION,
    SELECTOR_SCHEMA,
    sha256_digest,
    unique_json,
    validate_component_path,
)
from lib.required_checks import (  # noqa: E402
    derive_required_checks,
    matched_ruleset_receipt,
    require_exact_strict_rulesets,
    validate_receipt,
)


def load_script(filename: str) -> Any:
    name = "_hiroba_pr_" + filename.removesuffix(".py").replace("-", "_")
    spec = importlib.util.spec_from_file_location(name, SCRIPT_ROOT / filename)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load {filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


OUTPUTS = load_script("reconcile-release-outputs.py")
SYNC = OUTPUTS.SYNC
from lib.metadata import discover  # noqa: E402

APP_ID = "5765894"
APP_SLUG = "7k-hiroba-release-automation"
INSTALLATION_ID = "182107532"
APP_NAME = APP_SLUG + "[bot]"
APP_EMAIL = APP_ID + "+" + APP_NAME + "@users.noreply.github.com"
SELECTION_APP_EMAIL = "356827774+" + APP_NAME + "@users.noreply.github.com"
GITHUB_NAME = "GitHub"
GITHUB_EMAIL = "noreply@github.com"
GITHUB_LOGIN = "web-flow"
BINDING_SCHEMA = "inari.release-pr-binding.v2"
SELECTION_PROOF_SCHEMA = "inari.release-pr-selection-proof.v1"
CANONICAL_BRANCH = "release-please--branches--main"
SHA = re.compile(r"^[0-9a-f]{40}$")
DECIMAL = re.compile(r"^[0-9]+$")
SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
TOKEN_VARIABLES = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "HIROBA_APP_TOKEN")
TOKEN_PERMISSIONS = {"contents": "write", "pull-requests": "write"}
POST_PUSH_READBACK_DEADLINE_SECONDS = 10.0
POST_PUSH_READBACK_BACKOFF_SECONDS = (0.5, 1.0, 2.0)
SELECTOR_KEYS = {
    "schema", "repository", "baseSha", "workflowSha", "runId", "runAttempt", "componentPath",
    "cliVersion", "packageIntegrity", "cliSha256", "configSha256", "manifestSha256",
    "actionPrNumber", "selectionSha", "selectionProof", "changedPaths", "selectedVersions",
}
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


def git(repo: Path, *args: str, env: dict[str, str] | None = None, cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], text=True, capture_output=True, check=False,
        env=env, cwd=cwd,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise ValueError(f"git {args[0]} failed: {detail}")
    return result.stdout.strip()


def full_sha(value: Any, label: str) -> str:
    value = str(value or "")
    if not SHA.fullmatch(value):
        raise ValueError(f"{label} must be a full 40-character commit SHA")
    return value


def validate_run_identity(run_id: Any, run_attempt: Any) -> tuple[str, str]:
    run_id = str(run_id or "")
    run_attempt = str(run_attempt or "")
    if not DECIMAL.fullmatch(run_id) or not DECIMAL.fullmatch(run_attempt):
        raise ValueError("run/attempt must be nonempty decimal strings")
    return run_id, run_attempt


def validate_app_identity(app: dict[str, Any]) -> None:
    expected = {"appId": APP_ID, "appSlug": APP_SLUG, "installationId": INSTALLATION_ID}
    for key, value in expected.items():
        if str(app.get(key, "")) != value:
            raise ValueError(f"unexpected release App {key}: expected {value}")


def expected_selection_proof(selection: str) -> dict[str, Any]:
    return {
        "schema": SELECTION_PROOF_SCHEMA,
        "sha": selection,
        "author": {"name": APP_NAME, "email": SELECTION_APP_EMAIL, "login": APP_NAME},
        "committer": {"name": GITHUB_NAME, "email": GITHUB_EMAIL, "login": GITHUB_LOGIN},
        "verification": {"verified": True, "reason": "valid"},
    }


def nested_value(value: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def validate_selection_proof(repo: Path, selection: str, proof: Any) -> None:
    verified = nested_value(proof, "verification", "verified")
    if verified is not True or proof != expected_selection_proof(selection):
        raise ValueError("selection commit proof does not match the exact verified App/GitHub API identity")
    identity = git(repo, "show", "-s", "--format=%an%n%ae%n%cn%n%ce", selection).splitlines()
    expected = [APP_NAME, SELECTION_APP_EMAIL, GITHUB_NAME, GITHUB_EMAIL]
    if identity != expected:
        raise ValueError("selection commit proof does not match the fetched Git author/committer identity")
    if len(commit_parents(repo, selection)) != 1:
        raise ValueError("selection commit proof requires a single-parent selection commit")


def api_selection_proof(repo: Path, selection: str, raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("selection commit proof is missing from the authenticated GitHub readback")
    proof = {
        "schema": SELECTION_PROOF_SCHEMA,
        "sha": nested_value(raw, "sha"),
        "author": {
            "name": nested_value(raw, "commit", "author", "name"),
            "email": nested_value(raw, "commit", "author", "email"),
            "login": nested_value(raw, "author", "login"),
        },
        "committer": {
            "name": nested_value(raw, "commit", "committer", "name"),
            "email": nested_value(raw, "commit", "committer", "email"),
            "login": nested_value(raw, "committer", "login"),
        },
        "verification": {
            "verified": nested_value(raw, "commit", "verification", "verified"),
            "reason": nested_value(raw, "commit", "verification", "reason"),
        },
    }
    validate_selection_proof(repo, selection, proof)
    return proof


def validate_selector_evidence(
    repo: Path,
    selector: Any,
    *,
    repository: str,
    expected_base: str,
    workflow_sha: str,
    run_id: str,
    run_attempt: str,
    component_path: str,
) -> dict[str, Any]:
    if not isinstance(selector, dict) or set(selector) != SELECTOR_KEYS:
        raise ValueError("filtered selector evidence is missing or has an unexpected schema")
    if not component_path:
        raise ValueError("filtered selector evidence requires an explicit component path")
    expected = {
        "schema": SELECTOR_SCHEMA, "repository": repository, "baseSha": expected_base,
        "workflowSha": workflow_sha, "runId": run_id, "runAttempt": run_attempt,
        "componentPath": component_path, "cliVersion": RELEASE_PLEASE_VERSION,
        "packageIntegrity": RELEASE_PLEASE_INTEGRITY,
    }
    for key, value in expected.items():
        if selector.get(key) != value:
            raise ValueError(f"filtered selector evidence has unexpected {key}")
    if type(selector.get("actionPrNumber")) is not int or selector["actionPrNumber"] <= 0:
        raise ValueError("filtered selector evidence actionPrNumber must be a positive integer")
    full_sha(selector.get("selectionSha"), "filtered selector selection SHA")
    for key in ("cliSha256", "configSha256", "manifestSha256"):
        if not isinstance(selector.get(key), str) or not DIGEST.fullmatch(selector[key]):
            raise ValueError(f"filtered selector evidence {key} must be a SHA-256 digest")
    entries = tree_entries(repo, expected_base)
    for key, path in (("configSha256", "release-please-config.json"), ("manifestSha256", ".release-please-manifest.json")):
        entry = entries.get(path)
        if entry is None or selector[key] != sha256_digest(blob(repo, entry)):
            raise ValueError(f"filtered selector evidence {key} does not match the exact base")
    if not isinstance(selector.get("changedPaths"), list) or any(not isinstance(path, str) for path in selector["changedPaths"]):
        raise ValueError("filtered selector evidence changedPaths must be a string list")
    if selector["changedPaths"] != sorted(set(selector["changedPaths"])):
        raise ValueError("filtered selector evidence changedPaths must be sorted and unique")
    if not isinstance(selector.get("selectedVersions"), dict):
        raise ValueError("filtered selector evidence selectedVersions must be a mapping")
    with tempfile.TemporaryDirectory(prefix="hiroba-filtered-selector-base-") as temporary:
        stage = Path(temporary) / "base"
        archive_tree(repo, expected_base, stage)
        validate_component_path(stage, component_path)
    return selector


def require_strict_rulesets(rulesets: list[dict[str, Any]], required_contexts: set[str]) -> dict[str, Any]:
    return require_exact_strict_rulesets(rulesets, required_contexts)


def derive_at_revision(repo: Path, revision: str, workflow_sha: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="hiroba-required-checks-") as temporary:
        stage = Path(temporary) / "consumer"
        archive_tree(repo, revision, stage)
        return derive_required_checks(stage, PRODUCER_ROOT, workflow_sha)


def resolve_release_pr(
    transport: Any,
    repo: Path,
    *,
    repository: str,
    expected_base: str,
    action_pr_number: int | None,
    selection_sha: str = "",
    component_path: str = "",
    selector: dict[str, Any] | None = None,
    app: dict[str, Any],
    workflow_sha: str,
    run_id: str,
    run_attempt: str,
    generator: dict[str, Any] | None = None,
) -> dict[str, Any]:
    validate_app_identity(app)
    run_id, run_attempt = validate_run_identity(run_id, run_attempt)
    expected_base = full_sha(expected_base, "event main SHA")
    workflow_sha = full_sha(workflow_sha, "producer workflow SHA")
    if component_path or selector is not None:
        selector = validate_selector_evidence(
            repo, selector, repository=repository, expected_base=expected_base,
            workflow_sha=workflow_sha, run_id=run_id, run_attempt=run_attempt,
            component_path=component_path,
        )
    derivation = derive_at_revision(repo, expected_base, workflow_sha)
    required_contexts = set(derivation["requiredContexts"])
    matched = require_strict_rulesets(transport.rulesets(repository), required_contexts)
    derivation["matchedRuleset"] = matched_ruleset_receipt(matched)
    validate_receipt(derivation)
    candidates = transport.list_release_prs(repository)
    if len(candidates) != 1:
        raise ValueError(f"expected exactly one open Release PR, found {len(candidates)}")
    pr = candidates[0]
    if action_pr_number is not None and int(pr.get("number", -1)) != int(action_pr_number):
        raise ValueError("release-please action PR hint disagrees with the independently resolved PR")
    expected = {
        "state": "open", "draft": False, "baseRef": "main", "headRef": CANONICAL_BRANCH,
        "headRepository": repository, "repository": repository, "author": APP_NAME,
    }
    for key, value in expected.items():
        if pr.get(key) != value:
            raise ValueError(f"Release PR has unexpected {key}: {pr.get(key)!r}")
    base = full_sha(pr.get("baseSha"), "PR base SHA")
    head = full_sha(pr.get("headSha"), "PR head SHA")
    if base != expected_base:
        raise ValueError("Release PR base does not equal the main SHA that started this run")
    if transport.remote_sha(repo, "main") != base or transport.remote_sha(repo, CANONICAL_BRANCH) != head:
        raise ValueError("remote main or canonical Release PR head moved during resolution")
    selection_sha = full_sha(selection_sha, "action-produced selection SHA") if selection_sha else ""
    transport.fetch(repo, base, head)
    commits = git(repo, "rev-list", "--reverse", base + ".." + head).splitlines()
    if not commits:
        raise ValueError("Release PR has no action-produced selection ancestry")
    if selection_sha:
        if selection_sha != head or commits != [selection_sha]:
            raise ValueError("fresh action-produced selection must equal the API head and have no unexplained commits")
        selection = selection_sha
    else:
        if len(commits) < 2 and action_pr_number is None:
            raise ValueError("an existing PR without new selection output requires a verified reconciliation chain")
        selection = commits[0]
    proof = api_selection_proof(repo, selection, transport.commit_proof(repository, selection))
    if commit_parents(repo, selection) != [base]:
        raise ValueError("selection commit proof does not have the exact base as its only parent")
    if selector is not None:
        if action_pr_number is None or int(action_pr_number) != selector["actionPrNumber"]:
            raise ValueError("filtered selector evidence action PR number is missing or disagrees with resolution")
        if not selection_sha or selection_sha != selector["selectionSha"]:
            raise ValueError("filtered selector evidence selection SHA is missing or disagrees with resolution")
        selected_versions = validate_selection_commit(repo, base, selection, proof, selector["componentPath"])
        changed_paths = sorted(changed_entries(tree_entries(repo, base), tree_entries(repo, selection)))
        if selector["changedPaths"] != changed_paths or selector["selectedVersions"] != selected_versions:
            raise ValueError("filtered selector evidence differs from the independently validated selected delta")
        if selector["selectionProof"] != proof:
            raise ValueError("filtered selector evidence selection proof differs from authenticated API proof")
    binding = {
        "schema": BINDING_SCHEMA, "repository": repository,
        "prNumber": int(pr["number"]), "actionPrNumber": action_pr_number, "baseRef": "main", "baseSha": base,
        "headRef": CANONICAL_BRANCH, "headSha": head, "selectionSha": selection_sha,
        "selectionProof": proof, "workflowSha": workflow_sha, "runId": run_id, "runAttempt": run_attempt,
        "app": {"appId": APP_ID, "appSlug": APP_SLUG, "installationId": INSTALLATION_ID},
        "tokenScope": {"repository": repository, "permissions": TOKEN_PERMISSIONS},
        "requiredContexts": sorted(required_contexts), "requiredCheckDerivation": derivation,
        "generator": generator or {}, "deployable": False,
    }
    if selector is not None:
        binding["selector"] = selector
    return binding


def tree_entries(repo: Path, revision: str) -> dict[str, dict[str, str]]:
    raw = git(repo, "ls-tree", "-r", "-z", revision)
    entries = {}
    for record in raw.split("\0"):
        if not record:
            continue
        metadata, path = record.split("\t", 1)
        mode, object_type, sha = metadata.split(" ", 2)
        entries[path] = {"mode": mode, "type": object_type, "sha": sha}
    return entries


def changed_entries(old: dict[str, Any], new: dict[str, Any]) -> dict[str, tuple[dict[str, str] | None, dict[str, str] | None]]:
    return {
        path: (old.get(path), new.get(path))
        for path in sorted(set(old) | set(new))
        if old.get(path) != new.get(path)
    }


def blob(repo: Path, entry: dict[str, str] | None) -> bytes | None:
    if entry is None:
        return None
    if entry["type"] != "blob":
        raise ValueError("Release PR contains a non-file tree entry")
    result = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", entry["sha"]], capture_output=True, check=False)
    if result.returncode:
        raise ValueError("cannot read a Release PR blob")
    return result.stdout


def safe_changed_entry(path: str, old: dict[str, str] | None, new: dict[str, str] | None) -> None:
    if not path or path.startswith("/") or ".." in PurePosixPath(path).parts:
        raise ValueError(f"Release PR contains an unsafe path: {path!r}")
    for entry in (old, new):
        if entry is not None and entry["mode"] not in {"100644"}:
            raise ValueError(f"Release PR path/mode is not a regular non-executable file: {path}")


def normalize_extra_path(package_path: str, value: str) -> str:
    if value.startswith("/"):
        combined = PurePosixPath(value[1:])
    else:
        combined = PurePosixPath(package_path) / value
    parts = [part for part in combined.parts if part not in {"", "."}]
    if not parts or ".." in parts:
        raise ValueError(f"unsafe release-please extra-file path: {value}")
    return PurePosixPath(*parts).as_posix()


def native_version_paths(path: str) -> set[tuple[str, ...]]:
    name = PurePosixPath(path).name
    if name == "package-lock.json":
        return {("version",), ("packages", "", "version")}
    if name in {"Chart.yaml", "package.yaml", "template.yaml", "package.json"}:
        return {("version",)}
    if name == "extension.yaml":
        return {("spec", "version")}
    if name == "suite.yaml":
        return {("target", "version")}
    return set()


def selection_allowlist(repo: Path, base: str) -> dict[str, dict[str, Any]]:
    base_entries = tree_entries(repo, base)
    config_path = "release-please-config.json"
    if config_path not in base_entries:
        raise ValueError("base release-please config is missing")
    config = json.loads(blob(repo, base_entries[config_path]).decode("utf-8"))
    allowed: dict[str, dict[str, Any]] = {
        ".release-please-manifest.json": {"manifest": True},
    }
    for package_path, package in config.get("packages", {}).items():
        changelog = normalize_extra_path(package_path, package.get("changelog-path", "CHANGELOG.md"))
        allowed[changelog] = {"changelog": True, "package": package_path}
        if package.get("release-type") == "node":
            for filename in ("package.json", "package-lock.json"):
                path = normalize_extra_path(package_path, filename)
                allowed[path] = {"package": package_path, "structured": True, "versionPaths": native_version_paths(path)}
        for item in package.get("extra-files", []):
            value = item if isinstance(item, str) else item.get("path") if isinstance(item, dict) else None
            if not isinstance(value, str):
                raise ValueError("base release-please config has an invalid extra-file")
            path = normalize_extra_path(package_path, value)
            version_paths = native_version_paths(path)
            if isinstance(item, dict) and isinstance(item.get("jsonpath"), str):
                match = re.fullmatch(r"\$\.components\.(extension|ui)\.version", item["jsonpath"])
                if not match or path != ".hiroba.yaml":
                    raise ValueError(f"unsupported release-please version JSONPath: {item['jsonpath']}")
                version_paths = {("components", match.group(1), "version")}
            if path in allowed and not allowed[path].get("manifest"):
                if path == ".hiroba.yaml" and allowed[path].get("structured") and not allowed[path].get("marked"):
                    allowed[path]["versionPaths"].update(version_paths)
                    continue
                raise ValueError(f"ambiguous release-please ownership for {path}")
            allowed[path] = {
                "package": package_path, "structured": True, "versionPaths": version_paths,
                "marked": Path(path).suffix in SYNC.SOURCE_SUFFIXES and isinstance(item, str),
            }
    return allowed


def version_nodes_only(
    before: Any,
    after: Any,
    allowed_paths: set[tuple[str, ...]],
    prefix: tuple[str, ...] = (),
) -> tuple[bool, int]:
    if isinstance(before, dict) and isinstance(after, dict) and before.keys() == after.keys():
        changes = 0
        for key in before:
            location = prefix + (key,)
            if key == "version" and isinstance(before[key], str) and isinstance(after[key], str):
                if before[key] == after[key]:
                    continue
                if location not in allowed_paths or not SEMVER.fullmatch(before[key]) or not SEMVER.fullmatch(after[key]):
                    return False, changes
                changes += 1
                continue
            valid, nested = version_nodes_only(before[key], after[key], allowed_paths, location)
            if not valid:
                return False, changes + nested
            changes += nested
        return True, changes
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        changes = 0
        for index, (left, right) in enumerate(zip(before, after)):
            valid, nested = version_nodes_only(left, right, allowed_paths, prefix + (str(index),))
            if not valid:
                return False, changes + nested
            changes += nested
        return True, changes
    return before == after, 0


def validate_structured_version_change(path: str, before: bytes, after: bytes, allowed_paths: set[tuple[str, ...]]) -> None:
    if path.endswith(".json"):
        old, new = json.loads(before), json.loads(after)
    elif path.endswith((".yaml", ".yml")):
        old, new = yaml.safe_load(before), yaml.safe_load(after)
    else:
        raise ValueError(f"selected native file is not structured version metadata: {path}")
    valid, changes = version_nodes_only(old, new, allowed_paths)
    if not valid or changes == 0:
        raise ValueError(f"selected head changes an unauthorized or non-version node in {path}")


def validate_manifest_change(before: bytes | None, after: bytes | None) -> dict[str, str]:
    if before is None or after is None:
        raise ValueError("selected manifest must exist at base and head")
    old, new = json.loads(before), json.loads(after)
    if not isinstance(old, dict) or not isinstance(new, dict) or old.keys() != new.keys():
        raise ValueError("selected manifest component set must remain unchanged")
    if any(not isinstance(value, str) or not SEMVER.fullmatch(value) for value in new.values()):
        raise ValueError("selected manifest contains an invalid independent version")
    if old == new:
        raise ValueError("action-produced selection contains no selected version delta")
    return new


def validate_selection_commit(
    repo: Path, base: str, selection: str, proof: Any, component_path: str = "",
) -> dict[str, str]:
    validate_selection_proof(repo, selection, proof)
    if commit_parents(repo, selection) != [base]:
        raise ValueError("action-produced selection must have the exact base as its only parent")
    allowlist = selection_allowlist(repo, base)
    changes = changed_entries(tree_entries(repo, base), tree_entries(repo, selection))
    if ".release-please-manifest.json" not in changes:
        raise ValueError("selection proof does not update the release-please manifest")
    selected: dict[str, str] = {}
    for path, (old, new) in changes.items():
        safe_changed_entry(path, old, new)
        rule = allowlist.get(path)
        if rule is None:
            raise ValueError(f"unexpected B→H selected-head path: {path}")
        if component_path and not rule.get("manifest") and rule.get("package") != component_path:
            raise ValueError(f"filtered selection changed a path outside {component_path}: {path}")
        before, after = blob(repo, old), blob(repo, new)
        if rule.get("manifest"):
            selected = validate_manifest_change(before, after)
        elif rule.get("changelog"):
            continue
        elif old is None or new is None:
            raise ValueError(f"selected native metadata may not be added or deleted: {path}")
        elif rule.get("marked"):
            expected_version = selected.get(rule["package"])
            if expected_version is None:
                # The manifest may sort after this path; validate it again in the second pass below.
                continue
            expected = SYNC.render_marked_source(Path(path), before, expected_version).encode("utf-8")
            if after != expected:
                raise ValueError(f"marked selected source has more than its canonical version update: {path}")
        else:
            validate_structured_version_change(path, before, after, rule["versionPaths"])
    # Manifest ordering must not weaken marked-source validation.
    for path, (old, new) in changes.items():
        rule = allowlist[path]
        if rule.get("marked"):
            expected_version = selected.get(rule["package"])
            if expected_version is None:
                raise ValueError(f"marked source {path} has no selected manifest version")
            expected = SYNC.render_marked_source(Path(path), blob(repo, old), expected_version).encode("utf-8")
            if blob(repo, new) != expected:
                raise ValueError(f"marked selected source has more than its canonical version update: {path}")
    if component_path:
        old, new = changes[".release-please-manifest.json"]
        before = json.loads(blob(repo, old))
        after = json.loads(blob(repo, new))
        changed_packages = [path for path in before if before[path] != after[path]]
        if changed_packages != [component_path]:
            raise ValueError(
                f"filtered selection must change exactly manifest package {component_path}, got {changed_packages}"
            )
    return selected


def resolve_filtered_selection(
    transport: Any,
    repo: Path,
    *,
    repository: str,
    expected_base: str,
    component_path: str,
) -> dict[str, Any]:
    """Independently resolve one fresh canonical App PR; CLI stdout is not selection evidence."""
    candidates = transport.list_release_prs(repository)
    if len(candidates) != 1:
        raise ValueError(f"expected exactly one open filtered Release PR, found {len(candidates)}")
    pr = candidates[0]
    expected = {
        "state": "open", "draft": False, "baseRef": "main", "headRef": CANONICAL_BRANCH,
        "headRepository": repository, "repository": repository, "author": APP_NAME,
    }
    for key, value in expected.items():
        if pr.get(key) != value:
            raise ValueError(f"filtered Release PR has unexpected {key}: {pr.get(key)!r}")
    base = full_sha(pr.get("baseSha"), "filtered PR base SHA")
    head = full_sha(pr.get("headSha"), "filtered PR head SHA")
    if base != expected_base:
        raise ValueError("filtered Release PR base does not equal the exact selection base")
    if transport.remote_sha(repo, "main") != base or transport.remote_sha(repo, CANONICAL_BRANCH) != head:
        raise ValueError("filtered Release PR remote base or head moved during selection")
    transport.fetch(repo, base, head)
    commits = git(repo, "rev-list", "--reverse", base + ".." + head).splitlines()
    if commits != [head] or commit_parents(repo, head) != [base]:
        raise ValueError("filtered Release PR must contain exactly one selection commit at the exact base")
    proof = api_selection_proof(repo, head, transport.commit_proof(repository, head))
    selected_versions = validate_selection_commit(repo, base, head, proof, component_path)
    return {
        "actionPrNumber": int(pr["number"]),
        "selectionSha": head,
        "selectionProof": proof,
        "changedPaths": sorted(changed_entries(tree_entries(repo, base), tree_entries(repo, head))),
        "selectedVersions": selected_versions,
    }


def select_filtered_release_pr(
    transport: Any,
    repo: Path,
    *,
    repository: str,
    expected_base: str,
    workflow_sha: str,
    component_path: str,
    run_id: str,
    run_attempt: str,
    app: dict[str, Any],
    package_path: Path,
    lockfile: Path,
) -> dict[str, Any]:
    """Execute only the official locked manifest-path CLI route and record independent API evidence."""
    validate_app_identity(app)
    run_id, run_attempt = validate_run_identity(run_id, run_attempt)
    base = full_sha(expected_base, "filtered selection base")
    workflow_sha = full_sha(workflow_sha, "producer workflow SHA")
    if git(repo, "rev-parse", "HEAD") != base:
        raise ValueError("filtered selection checkout HEAD differs from the exact event base")
    if transport.remote_sha(repo, "main") != base:
        raise ValueError("remote main moved before filtered selection")
    if git(repo, "status", "--porcelain", "--", "release-please-config.json", ".release-please-manifest.json"):
        raise ValueError("filtered selection config or manifest differs from the reviewed checkout")
    entries = tree_entries(repo, base)
    config_bytes = blob(repo, entries["release-please-config.json"])
    manifest_bytes = blob(repo, entries[".release-please-manifest.json"])
    if (repo / "release-please-config.json").read_bytes() != config_bytes or (repo / ".release-please-manifest.json").read_bytes() != manifest_bytes:
        raise ValueError("filtered selection working config/manifest bytes differ from exact base")
    with tempfile.TemporaryDirectory(prefix="hiroba-filtered-selection-base-") as temporary:
        stage = Path(temporary) / "base"
        archive_tree(repo, base, stage)
        component_path = validate_component_path(stage, component_path)

    package_path = package_path.resolve()
    executable = package_path / "build/src/bin/release-please.js"
    lockfile = lockfile.resolve()
    if not executable.is_file() or not lockfile.is_file():
        raise ValueError("locked release-please CLI or lockfile is missing")
    package = unique_json((package_path / "package.json").read_bytes(), "release-please package")
    lock = unique_json(lockfile.read_bytes(), "release-please lockfile")
    locked = lock.get("packages", {}).get("node_modules/release-please", {})
    expected_lock = {
        "version": RELEASE_PLEASE_VERSION,
        "resolved": "https://registry.npmjs.org/release-please/-/release-please-17.6.0.tgz",
        "integrity": RELEASE_PLEASE_INTEGRITY,
    }
    if package.get("version") != RELEASE_PLEASE_VERSION or any(locked.get(key) != value for key, value in expected_lock.items()):
        raise ValueError("installed release-please CLI does not match the official locked package integrity")
    for item in lock.get("packages", {}).values():
        if "git+" in str(item.get("resolved", "")):
            raise ValueError("Git dependencies are forbidden in the release-please selector lockfile")
    version = subprocess.run(
        ["node", str(executable), "--version"], text=True, capture_output=True, check=False, timeout=30,
    )
    if version.returncode or version.stdout.strip() != RELEASE_PLEASE_VERSION:
        raise ValueError("release-please CLI version readback does not equal 17.6.0")

    token = os.environ.get("HIROBA_APP_TOKEN", "")
    if not token or os.environ.get("GH_TOKEN") != token:
        raise ValueError("filtered selection requires the same scoped App token for API and Git transport")
    command = [
        "node", str(executable), "release-pr",
        f"--repo-url={repository}", f"--token={token}", "--target-branch=main",
        "--config-file=release-please-config.json", "--manifest-file=.release-please-manifest.json",
        f"--path={component_path}", "--local", f"--local-path={repo}",
    ]
    with ephemeral_askpass() as env:
        selected = subprocess.run(command, text=True, capture_output=True, check=False, env=env, timeout=600)
    if selected.returncode:
        detail = (selected.stderr or selected.stdout).strip().replace(token, "***")
        raise ValueError(f"official filtered release-please CLI failed: {detail}")
    if transport.remote_sha(repo, "main") != base:
        raise ValueError("remote main moved during filtered selection")
    resolved = resolve_filtered_selection(
        transport, repo, repository=repository, expected_base=base, component_path=component_path,
    )
    return {
        "schema": SELECTOR_SCHEMA, "repository": repository, "baseSha": base,
        "workflowSha": workflow_sha, "runId": run_id, "runAttempt": run_attempt,
        "componentPath": component_path, "cliVersion": RELEASE_PLEASE_VERSION,
        "packageIntegrity": RELEASE_PLEASE_INTEGRITY, "cliSha256": sha256_digest(executable.read_bytes()),
        "configSha256": sha256_digest(config_bytes), "manifestSha256": sha256_digest(manifest_bytes),
        **resolved,
    }


def commit_parents(repo: Path, commit: str) -> list[str]:
    return git(repo, "show", "-s", "--format=%P", commit).split()


def require_app_commit(repo: Path, commit: str, label: str) -> None:
    identity = git(repo, "show", "-s", "--format=%an%n%ae%n%cn%n%ce", commit).splitlines()
    if identity != [APP_NAME, APP_EMAIL, APP_NAME, APP_EMAIL]:
        raise ValueError(f"{label} commit chain is not authored and committed by the exact App")
    if len(commit_parents(repo, commit)) != 1:
        raise ValueError(f"{label} commit chain may not contain merge commits")


def merge_tree(repo: Path, base: str, head: str) -> str:
    result = subprocess.run(["git", "-C", str(repo), "merge-tree", "--write-tree", base, head], text=True, capture_output=True, check=False)
    if result.returncode:
        raise ValueError("exact base/head merge has conflicts: " + (result.stderr or result.stdout).strip())
    tree = result.stdout.splitlines()[0].strip() if result.stdout else ""
    return full_sha(tree, "merge tree SHA")


def archive_tree(repo: Path, revision: str, destination: Path) -> None:
    result = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", revision], capture_output=True, check=False)
    if result.returncode:
        raise ValueError("cannot materialize the exact Git tree")
    destination.mkdir(parents=True)
    with tarfile.open(fileobj=__import__("io").BytesIO(result.stdout), mode="r:") as archive:
        for member in archive.getmembers():
            if not (member.isdir() or member.isfile()):
                raise ValueError("Release PR tree contains a symlink or non-regular member")
            path = confined_path(destination, member.name, "Git tree member")
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            extracted = archive.extractfile(member)
            path.write_bytes(extracted.read() if extracted else b"")
            path.chmod(stat.S_IMODE(member.mode))


def directory_tree(repo: Path, directory: Path) -> str:
    git_dir = git(repo, "rev-parse", "--absolute-git-dir")
    with tempfile.TemporaryDirectory(prefix="hiroba-index-") as temporary:
        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = str(Path(temporary) / "index")
        subprocess.run(["git", "--git-dir", git_dir, "--work-tree", str(directory), "read-tree", "--empty"], check=True, capture_output=True, env=env)
        subprocess.run(["git", "--git-dir", git_dir, "--work-tree", str(directory), "add", "-A", "-f"], check=True, capture_output=True, env=env, cwd=directory)
        result = subprocess.run(["git", "--git-dir", git_dir, "write-tree"], text=True, capture_output=True, check=False, env=env)
    if result.returncode:
        raise ValueError("cannot compute the independently staged tree")
    return full_sha(result.stdout.strip(), "staged tree SHA")


def trailer(message: str, name: str) -> str:
    values = [line[len(name) + 2:].strip() for line in message.splitlines() if line.startswith(name + ": ")]
    if len(values) != 1 or not values[0]:
        raise ValueError(f"reconciliation commit requires exactly one {name} trailer")
    return values[0]


def output_records_payload(records: list[dict[str, str]]) -> str:
    raw = json.dumps(records, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def parse_output_records(message: str) -> list[dict[str, str]]:
    payload = trailer(message, "Hiroba-Outputs")
    payload += "=" * (-len(payload) % 4)
    records = json.loads(base64.urlsafe_b64decode(payload))
    if not isinstance(records, list) or not records:
        raise ValueError("reconciliation commit output receipt is empty")
    return records


def validate_output_delta(repo: Path, parent: str, commit: str, records: list[dict[str, str]]) -> None:
    changes = changed_entries(tree_entries(repo, parent), tree_entries(repo, commit))
    expected = {record["path"]: record for record in records}
    if set(changes) != set(expected):
        raise ValueError(f"generated commit paths differ from its exact output receipt: actual={sorted(changes)}, receipt={sorted(expected)}")
    for path, (old, new) in changes.items():
        safe_changed_entry(path, old, new)
        record = expected[path]
        action = "delete" if new is None else "write"
        if record.get("action") != action or record.get("mode") != "100644":
            raise ValueError(f"generated commit action/mode differs from its receipt: {path}")
        if action == "write":
            digest = "sha256:" + hashlib.sha256(blob(repo, new)).hexdigest()
            if record.get("sha256") != digest:
                raise ValueError(f"generated commit digest differs from its receipt: {path}")


def validate_reconciliation_commit(repo: Path, base: str, commit: str, parent: str) -> tuple[str, list[dict[str, str]]]:
    require_app_commit(repo, commit, "reconciliation")
    if commit_parents(repo, commit) != [parent]:
        raise ValueError("reconciliation ancestry does not form the expected forward-only chain")
    message = git(repo, "show", "-s", "--format=%B", commit)
    if trailer(message, "Hiroba-Reconciliation") != "v1":
        raise ValueError("unknown reconciliation commit schema")
    if trailer(message, "Hiroba-Base-Sha") != base or trailer(message, "Hiroba-Selected-Head-Sha") != parent:
        raise ValueError("reconciliation ancestry has the wrong base or selected parent")
    workflow_sha = full_sha(trailer(message, "Hiroba-Workflow-Sha"), "prior reconciliation workflow SHA")
    validate_run_identity(
        trailer(message, "Hiroba-Run-Id"), trailer(message, "Hiroba-Run-Attempt"),
    )
    final_tree = merge_tree(repo, base, commit)
    if trailer(message, "Hiroba-Final-Merge-Tree-Sha") != final_tree:
        raise ValueError("reconciliation ancestry final merge tree does not match its receipt")
    records = parse_output_records(message)
    validate_output_delta(repo, parent, commit, records)
    return workflow_sha, records


def validate_head(repo: Path, binding: dict[str, Any]) -> tuple[str, dict[str, str]]:
    base = full_sha(binding.get("baseSha"), "binding base")
    head = full_sha(binding.get("headSha"), "binding head")
    commits = git(repo, "rev-list", "--reverse", base + ".." + head).splitlines()
    if not commits:
        raise ValueError("Release PR has no action-produced selection ancestry")
    selection_sha = str(binding.get("selectionSha") or "")
    if selection_sha:
        selection_sha = full_sha(selection_sha, "action-produced selection SHA")
        if selection_sha != head or commits != [selection_sha]:
            raise ValueError("fresh action-produced selection must equal the API head and have no unexplained commits")
    elif len(commits) < 2 and binding.get("actionPrNumber") is None:
        raise ValueError("an existing PR without new selection output requires a verified reconciliation chain")
    selector = binding.get("selector")
    if selector is not None and not isinstance(selector, dict):
        raise ValueError("filtered selector evidence must be a mapping")
    component_path = selector.get("componentPath", "") if isinstance(selector, dict) else ""
    selected = validate_selection_commit(repo, base, commits[0], binding.get("selectionProof"), component_path)
    if isinstance(selector, dict):
        if (
            commits != [head] or binding.get("selectionSha") != head
            or selector.get("selectionSha") != head
        ):
            raise ValueError("filtered selection requires exactly one fresh selection head and no reconciliation commits")
        if selector.get("selectionProof") != binding.get("selectionProof"):
            raise ValueError("filtered selector evidence does not match the selected commit or proof")
        if selector.get("actionPrNumber") != binding.get("actionPrNumber"):
            raise ValueError("filtered selector evidence action PR number differs from the binding")
        changed_paths = sorted(changed_entries(tree_entries(repo, base), tree_entries(repo, commits[0])))
        if selector.get("changedPaths") != changed_paths or selector.get("selectedVersions") != selected:
            raise ValueError("filtered selector evidence does not match the validated selected delta")
    parent = commits[0]
    for commit in commits[1:]:
        historical_workflow, historical_records = validate_reconciliation_commit(repo, base, commit, parent)
        validate_historical_reconciliation(
            repo, binding, base, parent, commit, selected, historical_workflow, historical_records,
        )
        parent = commit
    if parent != head:
        raise ValueError("selected App commit chain does not terminate at the API head")
    # Independently inspect the entire B→H delta; a clean future H→H' cannot normalize it.
    whole = changed_entries(tree_entries(repo, base), tree_entries(repo, head))
    for path, (old, new) in whole.items():
        safe_changed_entry(path, old, new)
    return commits[0], selected


def validate_selected_derivation(
    selected_tree: Path, binding: dict[str, Any], workflow_sha: str,
) -> None:
    receipt = binding.get("requiredCheckDerivation")
    if not isinstance(receipt, dict):
        raise ValueError("release PR binding is missing its required-check derivation receipt")
    validate_receipt(receipt)
    if "matchedRuleset" not in receipt:
        raise ValueError("required-check derivation receipt is missing its matched strict ruleset")
    if receipt["producerWorkflowSha"] != workflow_sha:
        raise ValueError("required-check derivation receipt has the wrong producer workflow SHA")
    if binding.get("requiredContexts") != receipt["requiredContexts"]:
        raise ValueError("release PR binding and derivation receipt required contexts disagree")
    actual = derive_required_checks(selected_tree, PRODUCER_ROOT, workflow_sha)
    embedded = {key: value for key, value in receipt.items() if key != "matchedRuleset"}
    if embedded != actual:
        raise ValueError("required-check derivation receipt does not match the selected consumer and actual producer jobs")


def validate_selected_tree(
    repo: Path, head: str, work: Path, binding: dict[str, Any], workflow_sha: str,
) -> dict[str, str]:
    selected_tree = work / "selected"
    archive_tree(repo, head, selected_tree)
    validate_selected_derivation(selected_tree, binding, workflow_sha)
    config, manifest, _ = SYNC.generate(selected_tree)
    for name, expected in (("release-please-config.json", config), (".release-please-manifest.json", manifest)):
        if (selected_tree / name).read_bytes() != expected.encode("utf-8"):
            raise ValueError(f"selected canonical metadata and {name} disagree")
    selected_versions = json.loads(manifest)
    discovered = {item["path"]: item["version"] for item in discover(selected_tree)["components"]}
    for path, version in selected_versions.items():
        if discovered.get(path) != version:
            raise ValueError(f"release-please manifest and canonical selected metadata disagree for {path}")
    return selected_versions


@contextlib.contextmanager
def without_tokens() -> Iterator[None]:
    saved = {name: os.environ.pop(name) for name in TOKEN_VARIABLES if name in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)


def generator_options(binding: dict[str, Any]) -> dict[str, Any]:
    options = binding.get("generator", {})
    return {
        "helm": Path(options["helm"]) if options.get("helm") else None,
        "helm_archive": Path(options["helmArchive"]) if options.get("helmArchive") else None,
        "pins": Path(options["pins"]) if options.get("pins") else None,
        "producer_fixture": options.get("producerFixture") is True,
    }


def validate_historical_reconciliation(
    repo: Path,
    binding: dict[str, Any],
    base: str,
    parent: str,
    commit: str,
    selected_versions: dict[str, str],
    workflow_sha: str,
    records: list[dict[str, str]],
) -> None:
    """Recompute a historical delta instead of trusting its embedded receipt."""
    pre_tree = merge_tree(repo, base, parent)
    if pre_tree != git(repo, "rev-parse", parent + "^{tree}"):
        raise ValueError("historical reconciliation parent is not a fast-forward exact-base merge")
    with tempfile.TemporaryDirectory(prefix="hiroba-release-pr-history-") as temporary:
        stage = Path(temporary) / "tree"
        archive_tree(repo, pre_tree, stage)
        if directory_tree(repo, stage) != pre_tree:
            raise ValueError("historical reconciliation materialization differs from its parent merge tree")
        with without_tokens():
            generated = OUTPUTS.reconcile(
                stage, workflow_sha=workflow_sha, **generator_options(binding),
            )
        canonical_tree = directory_tree(repo, stage)
    if generated["selectedVersions"] != selected_versions:
        raise ValueError("historical reconciliation disagrees with action-selected independent versions")
    actual_paths = set(changed_entries(tree_entries(repo, parent), tree_entries(repo, commit)))
    canonical_paths = set(generated["changedPaths"])
    if actual_paths != canonical_paths:
        raise ValueError(
            "historical reconciliation paths are not the independently regenerated canonical outputs: "
            f"actual={sorted(actual_paths)}, canonical={sorted(canonical_paths)}"
        )
    canonical_records = [
        record for record in generated["outputs"] if record["path"] in canonical_paths
    ]
    if records != canonical_records:
        raise ValueError("historical reconciliation receipt differs from independently regenerated output records")
    actual_tree = merge_tree(repo, base, commit)
    if canonical_tree != actual_tree:
        raise ValueError("historical reconciliation final tree differs from independently regenerated bytes")


def generate_candidate(repo: Path, binding: dict[str, Any]) -> dict[str, Any]:
    if binding.get("schema") != BINDING_SCHEMA:
        raise ValueError("release PR binding must use the exact v2 selection-proof schema")
    validate_app_identity(binding.get("app", {}))
    run_id, run_attempt = validate_run_identity(binding.get("runId"), binding.get("runAttempt"))
    expected_token_scope = {"repository": binding.get("repository"), "permissions": TOKEN_PERMISSIONS}
    if binding.get("tokenScope") != expected_token_scope:
        raise ValueError("reconciliation token scope must exactly match the current repository and permissions")
    base, head = binding["baseSha"], binding["headSha"]
    selector = binding.get("selector")
    if selector is not None:
        if not isinstance(selector, dict):
            raise ValueError("filtered selector evidence must be a mapping")
        validate_selector_evidence(
            repo, selector, repository=binding.get("repository", ""), expected_base=base,
            workflow_sha=binding.get("workflowSha", ""), run_id=run_id, run_attempt=run_attempt,
            component_path=selector.get("componentPath", ""),
        )
    _, _ = validate_head(repo, binding)
    workflow_sha = full_sha(binding.get("workflowSha"), "producer workflow SHA")
    with tempfile.TemporaryDirectory(prefix="hiroba-release-pr-generate-") as temporary:
        work = Path(temporary)
        selected_versions = validate_selected_tree(repo, head, work, binding, workflow_sha)
        pre_tree = merge_tree(repo, base, head)
        stage = work / "merge"
        archive_tree(repo, pre_tree, stage)
        if directory_tree(repo, stage) != pre_tree:
            raise ValueError("materialized pre-generation tree differs from the exact Git merge tree")
        with without_tokens():
            generated = OUTPUTS.reconcile(stage, workflow_sha=workflow_sha, **generator_options(binding))
        final_tree = directory_tree(repo, stage)
        if generated["selectedVersions"] != selected_versions:
            raise ValueError("generation changed or disagreed with release-please selected versions")
        changed = generated["changedPaths"]
        records = [record for record in generated["outputs"] if record["path"] in changed]
        candidate: dict[str, Any] = {
            "schema": "inari.release-pr-reconciliation.v1", "repository": binding["repository"],
            "prNumber": binding["prNumber"], "actionPrNumber": binding.get("actionPrNumber"),
            "baseSha": base, "selectedHeadSha": head,
            "preGenerationMergeTreeSha": pre_tree, "finalMergeTreeSha": final_tree,
            "workflowSha": workflow_sha, "runId": run_id, "runAttempt": run_attempt,
            "app": binding["app"], "tokenScope": binding["tokenScope"],
            "selectedVersions": selected_versions, "outputs": generated["outputs"], "changedPaths": changed,
            "generator": binding.get("generator", {}), "selectionSha": binding.get("selectionSha", ""),
            "selectionProof": binding["selectionProof"], "deployable": False,
            "requiredContexts": binding["requiredContexts"],
            "requiredCheckDerivation": binding["requiredCheckDerivation"],
        }
        if selector is not None:
            candidate["selector"] = selector
        if not changed:
            if final_tree != pre_tree:
                raise ValueError("no-op generation unexpectedly changed the exact merge tree")
            candidate.update({"status": "no-op", "headSha": head, "current": True})
            return candidate
        if selector is not None:
            raise ValueError(
                f"filtered selection unexpectedly produced generated output deltas: {changed}; no commit was created"
            )
        if pre_tree != git(repo, "rev-parse", head + "^{tree}"):
            raise ValueError("fast-forward base/head invariant does not match the pre-generation merge")
        message = "\n".join([
            "chore: reconcile release-selected generated outputs", "",
            "Hiroba-Reconciliation: v1",
            f"Hiroba-Base-Sha: {base}",
            f"Hiroba-Selected-Head-Sha: {head}",
            f"Hiroba-Final-Merge-Tree-Sha: {final_tree}",
            f"Hiroba-Workflow-Sha: {workflow_sha}",
            f"Hiroba-Run-Id: {run_id}",
            f"Hiroba-Run-Attempt: {run_attempt}",
            f"Hiroba-Outputs: {output_records_payload(records)}", "",
        ])
        env = os.environ.copy()
        env.update({
            "GIT_AUTHOR_NAME": APP_NAME, "GIT_AUTHOR_EMAIL": APP_EMAIL,
            "GIT_COMMITTER_NAME": APP_NAME, "GIT_COMMITTER_EMAIL": APP_EMAIL,
        })
        result = subprocess.run(["git", "-C", str(repo), "commit-tree", final_tree, "-p", head], input=message, text=True, capture_output=True, check=False, env=env)
        if result.returncode:
            raise ValueError("cannot construct the App-authored generated-output commit")
        new_head = full_sha(result.stdout.strip(), "generated head")
        if merge_tree(repo, base, new_head) != final_tree:
            raise ValueError("final merge tree differs from independently validated staging")
        validate_output_delta(repo, head, new_head, records)
        candidate.update({"status": "commit-created", "headSha": new_head, "current": False})
        return candidate


def current_pr(transport: Any, repository: str, number: int) -> dict[str, Any]:
    candidates = transport.list_release_prs(repository)
    matching = [pr for pr in candidates if int(pr.get("number", -1)) == number]
    if len(matching) != 1:
        raise ValueError("canonical Release PR disappeared or became ambiguous")
    return matching[0]


def await_post_push_readback(
    transport: Any, repo: Path, candidate: dict[str, Any], clock: Any,
) -> tuple[dict[str, Any], str, str]:
    deadline = clock.monotonic() + POST_PUSH_READBACK_DEADLINE_SECONDS
    attempts = 0
    while True:
        attempts += 1
        pr = current_pr(transport, candidate["repository"], candidate["prNumber"])
        remote_base = transport.remote_sha(repo, "main")
        remote_head = transport.remote_sha(repo, CANONICAL_BRANCH)
        pr_base = pr.get("baseSha")
        pr_head = pr.get("headSha")
        heads_match = pr_head == candidate["headSha"] and remote_head == candidate["headSha"]
        bases_agree = pr_base == remote_base
        if heads_match and bases_agree:
            # Exact B/B is reconciled; agreement on B2/B2 is a confirmed base move.
            return pr, remote_base, remote_head
        now = clock.monotonic()
        if now >= deadline:
            raise ValueError(
                f"post-push readback timeout: attempts={attempts} "
                f"deadline={POST_PUSH_READBACK_DEADLINE_SECONDS:.1f}s; "
                f"expected PR base/head={candidate['baseSha']}/{candidate['headSha']}, "
                f"remote main/canonical={candidate['baseSha']}/{candidate['headSha']}; "
                f"last PR base/head={pr_base}/{pr_head}, "
                f"remote main/canonical={remote_base}/{remote_head}"
            )
        backoff = POST_PUSH_READBACK_BACKOFF_SECONDS[
            min(attempts - 1, len(POST_PUSH_READBACK_BACKOFF_SECONDS) - 1)
        ]
        clock.sleep(min(backoff, deadline - now))


def push_candidate(
    transport: Any, repo: Path, candidate: dict[str, Any], *, clock: Any = None,
) -> dict[str, Any]:
    validate_run_identity(candidate.get("runId"), candidate.get("runAttempt"))
    if candidate["status"] == "no-op":
        pr = current_pr(transport, candidate["repository"], candidate["prNumber"])
        if pr.get("baseSha") != candidate["baseSha"] or pr.get("headSha") != candidate["headSha"]:
            raise ValueError("Release PR base or head moved before no-op readback")
        if transport.remote_sha(repo, "main") != candidate["baseSha"] or transport.remote_sha(repo, CANONICAL_BRANCH) != candidate["headSha"]:
            raise ValueError("remote base/head moved before no-op readback")
        return {**candidate, "status": "no-op", "current": True, "remoteHeadSha": candidate["headSha"]}
    if candidate.get("selector") is not None:
        raise ValueError("filtered selection may only push a canonical no-op; generated commits are forbidden")
    if candidate["status"] != "commit-created":
        raise ValueError("only a validated generated-output commit can be pushed")
    repository = candidate["repository"]
    pr = current_pr(transport, repository, candidate["prNumber"])
    if pr.get("baseSha") != candidate["baseSha"] or pr.get("headSha") != candidate["selectedHeadSha"]:
        raise ValueError("Release PR base or head moved before push")
    if transport.remote_sha(repo, "main") != candidate["baseSha"] or transport.remote_sha(repo, CANONICAL_BRANCH) != candidate["selectedHeadSha"]:
        raise ValueError("remote base/head lease changed before push")
    binding = {
        "baseSha": candidate["baseSha"], "headSha": candidate["selectedHeadSha"],
        "selectionSha": candidate.get("selectionSha", ""),
        "actionPrNumber": candidate.get("actionPrNumber"),
        "selectionProof": candidate.get("selectionProof"),
        "generator": candidate.get("generator", {}),
    }
    if candidate.get("selector") is not None:
        binding["selector"] = candidate["selector"]
    validate_head(repo, binding)
    transport.push_exact(repo, CANONICAL_BRANCH, candidate["headSha"], candidate["selectedHeadSha"])
    clock = time if clock is None else clock
    pr, remote_base, remote_head = await_post_push_readback(transport, repo, candidate, clock)
    if remote_base != candidate["baseSha"] or pr.get("baseSha") != candidate["baseSha"]:
        return {**candidate, "status": "base-moved-after-push", "current": False, "observedBaseSha": remote_base}
    return {**candidate, "status": "reconciled", "current": True, "remoteHeadSha": remote_head}


def verify_candidate(repo: Path, candidate: dict[str, Any]) -> dict[str, Any]:
    validate_run_identity(candidate.get("runId"), candidate.get("runAttempt"))
    if not candidate.get("current"):
        raise ValueError("a base-moved reconciliation is not current and cannot be verified for merge")
    final_tree = merge_tree(repo, candidate["baseSha"], candidate["headSha"])
    workflow_sha = full_sha(candidate.get("workflowSha"), "producer workflow SHA")
    if final_tree != candidate["finalMergeTreeSha"]:
        raise ValueError("readback final merge tree differs from the validated tree")
    with tempfile.TemporaryDirectory(prefix="hiroba-release-pr-verify-") as temporary:
        stage = Path(temporary) / "tree"
        archive_tree(repo, final_tree, stage)
        validate_selected_derivation(stage, candidate, workflow_sha)
        with without_tokens():
            checked = OUTPUTS.reconcile(
                stage, workflow_sha=workflow_sha, check=True, **generator_options(candidate),
            )
    if checked["changedPaths"]:
        raise ValueError("final readback inventory was not a no-op")
    return {**candidate, "check": "passed", "readback": "passed", "current": True}


@contextlib.contextmanager
def ephemeral_askpass() -> Iterator[dict[str, str]]:
    token = os.environ.get("HIROBA_APP_TOKEN", "")
    if not token:
        raise ValueError("HIROBA_APP_TOKEN is required only for authenticated transport")
    with tempfile.TemporaryDirectory(prefix="hiroba-askpass-") as temporary:
        helper = Path(temporary) / "askpass.sh"
        helper.write_text("#!/usr/bin/env bash\ncase \"$1\" in *Username*) printf '%s\\n' x-access-token;; *) printf '%s\\n' \"$HIROBA_APP_TOKEN\";; esac\n")
        helper.chmod(0o700)
        env = os.environ.copy()
        env.update({"GIT_ASKPASS": str(helper), "GIT_TERMINAL_PROMPT": "0"})
        yield env
        helper.unlink(missing_ok=True)


class GitHubTransport:
    def __init__(self) -> None:
        if not os.environ.get("GH_TOKEN") or not os.environ.get("HIROBA_APP_TOKEN"):
            raise ValueError("App transport requires scoped GH_TOKEN and HIROBA_APP_TOKEN")
        if os.environ["GH_TOKEN"] != os.environ["HIROBA_APP_TOKEN"]:
            raise ValueError("API and Git transport must use the same exactly scoped App token")

    def api(self, path: str) -> Any:
        result = subprocess.run(["gh", "api", path], text=True, capture_output=True, check=False)
        if result.returncode:
            raise ValueError("GitHub readback failed: " + (result.stderr or result.stdout).strip())
        return json.loads(result.stdout)

    def list_release_prs(self, repository: str) -> list[dict[str, Any]]:
        raw = self.api(f"repos/{repository}/pulls?state=open&base=main&head={repository.split('/')[0]}:{CANONICAL_BRANCH}&per_page=100")
        return [{
            "number": pr["number"], "state": pr["state"], "draft": pr["draft"],
            "baseRef": pr["base"]["ref"], "baseSha": pr["base"]["sha"],
            "headRef": pr["head"]["ref"], "headSha": pr["head"]["sha"],
            "headRepository": pr["head"]["repo"]["full_name"] if pr["head"].get("repo") else None,
            "repository": repository, "author": pr["user"]["login"],
        } for pr in raw]

    def rulesets(self, repository: str) -> list[dict[str, Any]]:
        summaries = self.api(f"repos/{repository}/rulesets?includes_parents=true&per_page=100")
        return [self.api(f"repos/{repository}/rulesets/{item['id']}?includes_parents=true") for item in summaries]

    def commit_proof(self, repository: str, sha: str) -> Any:
        sha = full_sha(sha, "selection proof SHA")
        return self.api(f"repos/{repository}/commits/{sha}")

    def remote_sha(self, repo: Path, ref: str) -> str:
        with ephemeral_askpass() as env:
            output = git(repo, "ls-remote", "origin", "refs/heads/" + ref, env=env)
        if not output:
            raise ValueError(f"remote ref is missing: {ref}")
        return full_sha(output.split()[0], "remote " + ref)

    def fetch(self, repo: Path, *shas: str) -> None:
        with ephemeral_askpass() as env:
            git(repo, "fetch", "--no-tags", "origin", *shas, env=env)

    def push_exact(self, repo: Path, branch: str, head: str, expected: str) -> None:
        with ephemeral_askpass() as env:
            git(
                repo, "push", "--force", f"--force-with-lease=refs/heads/{branch}:{expected}",
                "origin", head + ":refs/heads/" + branch, env=env,
            )


def write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("reconciliation state must be a JSON object")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    resolve = commands.add_parser("resolve")
    resolve.add_argument("--repo", type=Path, required=True)
    resolve.add_argument("--output", type=Path, required=True)
    resolve.add_argument("--repository", required=True)
    resolve.add_argument("--expected-base", required=True)
    resolve.add_argument("--action-pr-number", type=int)
    resolve.add_argument("--selection-sha", default="")
    resolve.add_argument("--component-path", default="")
    resolve.add_argument("--selector-evidence", type=Path)
    resolve.add_argument("--app-id", required=True)
    resolve.add_argument("--app-slug", required=True)
    resolve.add_argument("--installation-id", required=True)
    resolve.add_argument("--workflow-sha", required=True)
    resolve.add_argument("--run-id", required=True)
    resolve.add_argument("--run-attempt", required=True)
    resolve.add_argument("--helm")
    resolve.add_argument("--helm-archive")
    resolve.add_argument("--pins")
    select = commands.add_parser("select")
    select.add_argument("--repo", type=Path, required=True)
    select.add_argument("--output", type=Path, required=True)
    select.add_argument("--repository", required=True)
    select.add_argument("--expected-base", required=True)
    select.add_argument("--component-path", required=True)
    select.add_argument("--app-id", required=True)
    select.add_argument("--app-slug", required=True)
    select.add_argument("--installation-id", required=True)
    select.add_argument("--workflow-sha", required=True)
    select.add_argument("--run-id", required=True)
    select.add_argument("--run-attempt", required=True)
    select.add_argument("--package-path", type=Path, required=True)
    select.add_argument("--lockfile", type=Path, required=True)
    for name in ("generate", "push", "verify"):
        command = commands.add_parser(name)
        command.add_argument("--repo", type=Path, required=True)
        command.add_argument("--input", type=Path, required=True)
        command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "select":
            result = select_filtered_release_pr(
                GitHubTransport(), args.repo.resolve(), repository=args.repository,
                expected_base=args.expected_base, workflow_sha=args.workflow_sha,
                component_path=args.component_path, run_id=args.run_id, run_attempt=args.run_attempt,
                app={"appId": args.app_id, "appSlug": args.app_slug, "installationId": args.installation_id},
                package_path=args.package_path, lockfile=args.lockfile,
            )
        elif args.command == "resolve":
            selector = read_json(args.selector_evidence) if args.selector_evidence else None
            action_pr_number = args.action_pr_number
            selection_sha = args.selection_sha
            if selector is not None:
                if action_pr_number is not None or selection_sha:
                    raise ValueError("filtered action PR and selection SHA must come only from selector evidence")
                action_pr_number = selector.get("actionPrNumber")
                selection_sha = selector.get("selectionSha", "")
            result = resolve_release_pr(
                GitHubTransport(), args.repo.resolve(), repository=args.repository,
                expected_base=args.expected_base, action_pr_number=action_pr_number,
                selection_sha=selection_sha, component_path=args.component_path, selector=selector,
                app={"appId": args.app_id, "appSlug": args.app_slug, "installationId": args.installation_id},
                workflow_sha=args.workflow_sha, run_id=args.run_id, run_attempt=args.run_attempt,
                generator={"helm": args.helm, "helmArchive": args.helm_archive, "pins": args.pins},
            )
        elif args.command == "generate":
            result = generate_candidate(args.repo.resolve(), read_json(args.input))
        elif args.command == "push":
            result = push_candidate(GitHubTransport(), args.repo.resolve(), read_json(args.input))
        else:
            candidate = read_json(args.input)
            result = verify_candidate(args.repo.resolve(), candidate) if candidate.get("current") else candidate
        write_json(args.output, result)
        print(json.dumps(result, separators=(",", ":"), sort_keys=True))
        if args.command == "generate":
            return 0
        return 0 if result.get("current", True) else 2
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
