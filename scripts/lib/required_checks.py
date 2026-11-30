"""Derive exact required check contexts from declared capabilities and real jobs."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import jsonschema
import yaml

from lib.metadata import discover, load_config

LIBRARY_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = LIBRARY_ROOT / "schemas" / "required-checks-v1.schema.json"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
PRODUCER_PREFIX = "7K-Hiroba/workflows/.github/workflows/"
MAIN_REFS = {"refs/heads/main", "~DEFAULT_BRANCH"}

# Work jobs prove that the recognized reusable workflow still contains its real
# evidence path. Context jobs are the stable, producer-managed branch checks.
WORKFLOWS: dict[str, dict[str, Any]] = {
    "validate-packages.yml": {
        "capability": "validate", "work": ("validate",), "contexts": ("result",),
    },
    "test-packages.yml": {
        "capability": "packages", "work": ("plan",), "contexts": ("plan", "result"),
    },
    "ci-go-extension.yml": {
        "capability": "extension", "work": ("plan", "test", "image"), "contexts": ("result",),
    },
    "ci-ui-extension.yml": {
        "capability": "ui", "work": ("plan", "test"), "contexts": ("result",),
    },
    "ci-chart.yml": {
        "capability": "chart", "work": ("plan", "test"), "contexts": ("result",),
    },
    "compat-check.yml": {
        "capability": "compat", "work": ("plan", "test"), "contexts": ("result",),
    },
    "test-runtime-smoke.yml": {
        "capability": "smoke", "work": ("smoke",), "contexts": ("result",),
    },
    "test-observability.yml": {
        "capability": "observability", "work": ("test",), "contexts": ("test", "result"),
    },
    "test-stack.yml": {
        "capability": "stack", "work": ("plan", "test"), "contexts": ("result",),
    },
}


def load_yaml(path: Path) -> dict[str, Any]:
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: invalid workflow YAML: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{path}: workflow must be a mapping")
    return value


def triggers(document: dict[str, Any]) -> Any:
    # PyYAML implements YAML 1.1 and parses the unquoted key "on" as True.
    return document.get("on", document.get(True, {}))


def pull_request_applies(document: dict[str, Any]) -> bool:
    trigger = triggers(document)
    if isinstance(trigger, list):
        return "pull_request" in trigger
    if not isinstance(trigger, dict) or "pull_request" not in trigger:
        return False
    pull_request = trigger["pull_request"]
    if pull_request is None:
        return True
    if not isinstance(pull_request, dict):
        raise ValueError("pull_request trigger must be a mapping or null")
    branches = pull_request.get("branches")
    if branches is not None and (not isinstance(branches, list) or "main" not in branches):
        return False
    ignored = pull_request.get("branches-ignore", [])
    return not isinstance(ignored, list) or "main" not in ignored


def require_read_only(document: dict[str, Any], label: str) -> None:
    permissions = document.get("permissions")
    if not isinstance(permissions, dict) or permissions.get("contents") != "read":
        raise ValueError(f"{label} must declare contents: read test permissions")
    scopes = [permissions]
    scopes.extend(
        job.get("permissions", {}) for job in document.get("jobs", {}).values()
        if isinstance(job, dict) and isinstance(job.get("permissions", {}), dict)
    )
    for scope in scopes:
        for permission, access in scope.items():
            if access not in {"read", "none"}:
                raise ValueError(f"{label} has non-read-only test permission {permission}: {access}")


def workflow_files(root: Path) -> list[Path]:
    directory = root / ".github" / "workflows"
    if not directory.is_dir():
        return []
    return sorted(
        path for path in directory.iterdir()
        if path.is_file() and path.suffix in {".yml", ".yaml"}
    )


def job_needs(job: dict[str, Any]) -> list[str]:
    needs = job.get("needs", [])
    if isinstance(needs, str):
        return [needs]
    if isinstance(needs, list) and all(isinstance(item, str) for item in needs):
        return needs
    raise ValueError("job needs must be a string or a list of job names")


def substantive_run(job: dict[str, Any]) -> bool:
    steps = job.get("steps")
    if not isinstance(steps, list) or not steps:
        return False
    for step in steps:
        if not isinstance(step, dict) or not isinstance(step.get("run"), str):
            continue
        for raw in step["run"].splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if re.fullmatch(r"(?i)(?::|true|exit\s+0|echo(?:\s+.*)?|printf(?:\s+.*)?|set\s+[-a-z0-9 ]+)", line):
                continue
            return True
    return False


def substantive_producer_work(job: dict[str, Any]) -> bool:
    if substantive_run(job):
        return True
    helper_prefixes = (
        "actions/checkout@",
        "actions/cache@",
        "actions/setup-",
        "actions/upload-artifact@",
        "azure/setup-helm@",
        "sigstore/cosign-installer@",
        "oras-project/setup-oras@",
        "docker/setup-buildx-action@",
    )
    for step in job.get("steps", []):
        if not isinstance(step, dict):
            continue
        uses = step.get("uses")
        if isinstance(uses, str) and not uses.startswith(helper_prefixes):
            return True
    return False


def parse_reusable(uses: Any, expected_sha: str, label: str) -> str:
    if not isinstance(uses, str) or "@" not in uses:
        raise ValueError(f"{label}: reusable workflow must use an immutable producer reference")
    target, ref = uses.rsplit("@", 1)
    if not target.startswith(PRODUCER_PREFIX):
        raise ValueError(f"{label}: unknown or unrecognized reusable workflow {target!r}")
    if not SHA_RE.fullmatch(ref):
        raise ValueError(f"{label}: reusable workflow ref must be a full 40-character immutable SHA")
    if ref != expected_sha:
        raise ValueError(f"{label}: reusable workflow SHA {ref} does not match expected producer SHA {expected_sha}")
    filename = target.removeprefix(PRODUCER_PREFIX)
    if filename not in WORKFLOWS:
        raise ValueError(f"{label}: unknown or unrecognized producer reusable workflow {filename!r}")
    return filename


def producer_workflow(producer_root: Path, filename: str) -> dict[str, Any]:
    path = producer_root / ".github" / "workflows" / filename
    if not path.is_file():
        raise ValueError(f"resolved producer is missing reusable workflow {filename}")
    document = load_yaml(path)
    trigger = triggers(document)
    if not isinstance(trigger, dict) or "workflow_call" not in trigger:
        raise ValueError(f"producer workflow {filename} is not reusable")
    require_read_only(document, f"producer workflow {filename}")
    return document


def context_prefix(job_id: str, job: dict[str, Any], label: str) -> str:
    if "strategy" in job:
        raise ValueError(f"{label}: matrix callers do not have one statically derivable check context")
    name = job.get("name", job_id)
    if not isinstance(name, str) or not name.strip() or "${{" in name:
        raise ValueError(f"{label}: caller job name is not a static check context")
    return name.strip()


def add_context(
    sources: dict[str, list[dict[str, str]]],
    context: str,
    *,
    caller_path: str,
    caller_job: str,
    reusable_workflow: str = "",
) -> None:
    sources.setdefault(context, []).append({
        "callerPath": caller_path,
        "callerJob": caller_job,
        "reusableWorkflow": reusable_workflow,
    })


def validate_context_sources(sources: dict[str, list[dict[str, str]]]) -> None:
    for context, entries in sources.items():
        if len(entries) == 1:
            continue
        reusable = {entry["reusableWorkflow"] for entry in entries}
        # Existing package and observability callers intentionally share this
        # aggregate name. Both actual check runs remain real evidence sources.
        compatible = (
            context == "test / result"
            and len(entries) == 2
            and reusable == {"test-packages.yml", "test-observability.yml"}
            and all(entry["reusableWorkflow"] for entry in entries)
        )
        if not compatible:
            raise ValueError(f"duplicate or ambiguous derived check context {context!r}")


def validate_receipt(receipt: dict[str, Any]) -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    try:
        jsonschema.validate(receipt, schema)
    except jsonschema.ValidationError as exc:
        field = ".".join(str(part) for part in exc.absolute_path)
        raise ValueError(f"required-check derivation receipt {field}: {exc.message}") from exc
    for field in ("capabilities", "requiredContexts"):
        values = receipt[field]
        if values != sorted(set(values)):
            raise ValueError(f"required-check derivation receipt {field} must be sorted and unique")
    if receipt["callers"] != sorted(receipt["callers"], key=lambda item: (item["callerPath"], item["callerJob"])):
        raise ValueError("required-check derivation receipt callers must be deterministically sorted")
    if receipt["directJobs"] != sorted(receipt["directJobs"], key=lambda item: (item["callerPath"], item["job"])):
        raise ValueError("required-check derivation receipt direct jobs must be deterministically sorted")
    if receipt["components"] != sorted(receipt["components"], key=lambda item: (item["kind"], item["path"], item["name"])):
        raise ValueError("required-check derivation receipt components must be deterministically sorted")
    for caller in receipt["callers"]:
        if caller["producerWorkflowSha"] != receipt["producerWorkflowSha"]:
            raise ValueError("required-check derivation receipt contains a mixed producer SHA")
        if caller["jobs"] != sorted(set(caller["jobs"])) or caller["contexts"] != sorted(set(caller["contexts"])):
            raise ValueError("required-check derivation caller jobs/contexts must be sorted and unique")


def derive_required_checks(root: Path, producer_root: Path, expected_workflow_sha: str) -> dict[str, Any]:
    root = root.resolve()
    producer_root = producer_root.resolve()
    if not SHA_RE.fullmatch(expected_workflow_sha):
        raise ValueError("expected workflow SHA must be a full lowercase 40-character commit SHA")

    plan = discover(root)
    config = load_config(root)
    components = plan["components"]
    kinds = {component["kind"] for component in components}
    has_extension = "extension" in kinds
    has_ui = "ui" in kinds
    has_compatibility = isinstance(config.get("compatibility"), dict)
    if (has_extension or has_ui) and not has_compatibility:
        raise ValueError("backend/UI release evidence requires a compatibility declaration and compat caller")

    declared = {"validate"}
    if "package" in kinds:
        declared.add("packages")
    if has_extension:
        declared.add("extension")
    if has_ui:
        declared.add("ui")
    if "chart" in kinds:
        declared.add("chart")
    if has_extension or has_ui:
        declared.add("compat")
    if "smoke" in kinds:
        declared.add("smoke")
    if isinstance(config.get("observability"), dict):
        declared.add("observability")
    if plan["archetype"] == "stack" and plan.get("hasStackTest") is True:
        declared.add("stack")

    recognized: dict[str, dict[str, Any]] = {}
    callers: list[dict[str, Any]] = []
    direct_jobs: list[dict[str, str]] = []
    sources: dict[str, list[dict[str, str]]] = {}

    for path in workflow_files(root):
        caller_path = path.relative_to(root).as_posix()
        document = load_yaml(path)
        if not pull_request_applies(document):
            continue
        require_read_only(document, caller_path)
        jobs = document.get("jobs")
        if not isinstance(jobs, dict) or not jobs:
            raise ValueError(f"{caller_path}: pull_request workflow has no jobs")

        direct: dict[str, dict[str, Any]] = {}
        needed: set[str] = set()
        for job_id, job in jobs.items():
            if not isinstance(job_id, str) or not isinstance(job, dict):
                raise ValueError(f"{caller_path}: invalid job definition")
            needed.update(job_needs(job))
            if "uses" not in job:
                direct[job_id] = job
                continue

            label = f"{caller_path} job {job_id}"
            filename = parse_reusable(job["uses"], expected_workflow_sha, label)
            policy = WORKFLOWS[filename]
            capability = policy["capability"]
            if capability not in declared:
                raise ValueError(f"{label}: no-op or undeclared capability caller for {capability}")
            previous = recognized.get(capability)
            if previous is not None:
                raise ValueError(
                    f"duplicate or ambiguous {capability} callers: "
                    f"{previous['callerPath']}:{previous['callerJob']} and {caller_path}:{job_id}"
                )

            reusable = producer_workflow(producer_root, filename)
            reusable_jobs = reusable.get("jobs", {})
            required_jobs = tuple(dict.fromkeys(policy["work"] + policy["contexts"]))
            missing_jobs = [name for name in required_jobs if name not in reusable_jobs]
            if missing_jobs:
                raise ValueError(f"producer workflow {filename} is missing required jobs: {', '.join(missing_jobs)}")
            result = reusable_jobs.get("result", {})
            if result.get("if") != "always()" or not substantive_run(result):
                raise ValueError(f"producer workflow {filename} result job is missing or is a no-op")
            for work in policy["work"]:
                work_job = reusable_jobs[work]
                if not isinstance(work_job, dict) or ("uses" not in work_job and not substantive_producer_work(work_job)):
                    raise ValueError(f"producer workflow {filename} work job {work} is missing or is a no-op")

            prefix = context_prefix(job_id, job, label)
            contexts = [f"{prefix} / {name}" for name in policy["contexts"]]
            evidence = {
                "callerPath": caller_path,
                "callerJob": job_id,
                "reusableWorkflow": filename,
                "producerWorkflowSha": expected_workflow_sha,
                "jobs": sorted(required_jobs),
                "contexts": sorted(contexts),
            }
            recognized[capability] = evidence
            callers.append(evidence)
            for context in contexts:
                add_context(
                    sources, context, caller_path=caller_path,
                    caller_job=job_id, reusable_workflow=filename,
                )

        for job_id, job in direct.items():
            label = f"{caller_path} direct job {job_id}"
            if not substantive_run(job):
                raise ValueError(f"{label}: no-op direct jobs cannot satisfy required checks; substantive work is required")
            prefix = context_prefix(job_id, job, label)
            if job_id not in needed:
                evidence = {"callerPath": caller_path, "job": job_id, "context": prefix}
                direct_jobs.append(evidence)
                add_context(sources, prefix, caller_path=caller_path, caller_job=job_id)

    missing = sorted(declared - set(recognized))
    if missing:
        raise ValueError("missing recognized callers for declared capabilities: " + ", ".join(missing))
    validate_context_sources(sources)

    inventory = sorted(
        ({"kind": item["kind"], "name": item["name"], "path": item["path"]} for item in components),
        key=lambda item: (item["kind"], item["path"], item["name"]),
    )
    receipt = {
        "schema": "inari.required-checks.v1",
        "producerWorkflowSha": expected_workflow_sha,
        "app": plan["app"],
        "archetype": plan["archetype"],
        "capabilities": sorted(declared),
        "components": inventory,
        "callers": sorted(callers, key=lambda item: (item["callerPath"], item["callerJob"])),
        "directJobs": sorted(direct_jobs, key=lambda item: (item["callerPath"], item["job"])),
        "requiredContexts": sorted(sources),
    }
    validate_receipt(receipt)
    return receipt


def applicable_main_ruleset(ruleset: dict[str, Any]) -> bool:
    if ruleset.get("enforcement") != "active" or ruleset.get("target", "branch") != "branch":
        return False
    conditions = ruleset.get("conditions", {}).get("ref_name", {})
    includes = conditions.get("include", [])
    excludes = conditions.get("exclude", [])
    return bool(MAIN_REFS.intersection(includes)) and not MAIN_REFS.intersection(excludes)


def matched_ruleset_receipt(ruleset: dict[str, Any]) -> dict[str, Any]:
    identifier = ruleset.get("id")
    name = ruleset.get("name")
    if not isinstance(identifier, int) or isinstance(identifier, bool) or identifier < 1 or not isinstance(name, str) or not name:
        raise ValueError("matched main ruleset is missing its API identity")
    return {"id": identifier, "name": name, "enforcement": "active", "strict": True}


def require_exact_strict_rulesets(
    rulesets: list[dict[str, Any]], required_contexts: set[str],
) -> dict[str, Any]:
    if not required_contexts:
        raise ValueError("relevant required checks must be derived and verified")
    applicable = [ruleset for ruleset in rulesets if applicable_main_ruleset(ruleset)]
    policies: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for ruleset in applicable:
        selected = [rule for rule in ruleset.get("rules", []) if rule.get("type") == "required_status_checks"]
        if len(selected) > 1:
            raise ValueError(f"ambiguous multiple required-status policies in main ruleset {ruleset.get('id')}")
        if selected:
            policies.append((ruleset, selected[0]))
    if not policies:
        raise ValueError("no active strict main ruleset with the relevant required checks was verified")

    matches: list[dict[str, Any]] = []
    for ruleset, rule in policies:
        parameters = rule.get("parameters", {})
        if parameters.get("strict_required_status_checks_policy") is not True:
            raise ValueError("main required checks do not enforce strict up-to-date freshness")
        raw = parameters.get("required_status_checks", [])
        if not isinstance(raw, list):
            raise ValueError("main ruleset required checks must be a list")
        contexts = [item.get("context") for item in raw if isinstance(item, dict)]
        if len(contexts) != len(raw) or any(not isinstance(context, str) or not context for context in contexts):
            raise ValueError("main ruleset contains an invalid required check context")
        if len(contexts) != len(set(contexts)):
            raise ValueError(f"main ruleset {ruleset.get('id')} contains duplicate required check contexts")
        actual = set(contexts)
        if actual != required_contexts:
            missing = sorted(required_contexts - actual)
            extra = sorted(actual - required_contexts)
            details = []
            if missing:
                details.append("missing=" + ", ".join(missing))
            if extra:
                details.append("extra=" + ", ".join(extra))
            raise ValueError(
                f"main ruleset {ruleset.get('id')} required checks must exactly match the derived contract: "
                + "; ".join(details)
            )
        matches.append(ruleset)
    if len(matches) != 1:
        raise ValueError("ambiguous multiple active strict main rulesets match the derived required checks")
    return matches[0]
