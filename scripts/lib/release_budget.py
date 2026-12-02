"""Fail-closed 30-minute active-wall-clock budget with an injectable UTC clock."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from pathlib import Path
from typing import Iterable, Sequence

BUDGET_SECONDS = 1800
MICROS = 1_000_000
MAX_EPOCH_SECONDS = 253_402_300_799  # 9999-12-31T23:59:59Z
STAGES = ("select", "plan", "evidence", "publish", "indexes", "channels", "finalize", "result")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DECIMAL_RE = re.compile(r"^(0|[1-9][0-9]*)$")


class BudgetError(ValueError):
    """A ledger, clock, reservation, or observation contract is invalid."""


class BudgetExhausted(BudgetError):
    """No sufficient active execution time remains."""


def _micros(value: int | float | Decimal) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise BudgetError("clock value must be numeric")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise BudgetError("clock value is invalid") from None
    if not number.is_finite() or number < 0 or number > MAX_EPOCH_SECONDS:
        raise BudgetError("clock value is negative, non-finite, or overflows the UTC range")
    return int((number * MICROS).to_integral_value(rounding=ROUND_CEILING))


def _seconds(micros: int, *, ceil: bool) -> int:
    if ceil:
        return (micros + MICROS - 1) // MICROS
    return micros // MICROS


def _rfc3339(micros: int) -> str:
    seconds, fraction = divmod(micros, MICROS)
    value = datetime.fromtimestamp(seconds, tz=timezone.utc)
    suffix = f".{fraction:06d}".rstrip("0") if fraction else ""
    return value.strftime("%Y-%m-%dT%H:%M:%S") + suffix + "Z"


def _parse_rfc3339(value: str) -> int:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise BudgetError("timestamps must be RFC3339 UTC")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise BudgetError("invalid RFC3339 timestamp") from None
    return _micros(parsed.timestamp())


def _identity(run_id: str, run_attempt: str, source_sha: str, workflow_sha: str) -> dict[str, str]:
    if not DECIMAL_RE.fullmatch(run_id) or not DECIMAL_RE.fullmatch(run_attempt):
        raise BudgetError("run ID and attempt must be decimal strings")
    if run_attempt == "0" or not SHA_RE.fullmatch(source_sha) or not SHA_RE.fullmatch(workflow_sha):
        raise BudgetError("invalid run attempt or source/workflow SHA")
    return {"runId": run_id, "runAttempt": run_attempt, "sourceSha": source_sha, "workflowSha": workflow_sha}


def new_budget(
    run_id: str,
    run_attempt: str,
    source_sha: str,
    workflow_sha: str,
    *,
    now: int | float | Decimal,
    stages: Sequence[str] = STAGES,
    pre_start_protected_wait_seconds: int = 0,
) -> dict:
    """Start the canonical active clock once, before any release mutation."""
    started = _micros(now)
    if isinstance(pre_start_protected_wait_seconds, bool) or not isinstance(pre_start_protected_wait_seconds, int) or pre_start_protected_wait_seconds < 0:
        raise BudgetError("pre-start protected wait must be a non-negative integer")
    expected = list(stages)
    if not expected or len(set(expected)) != len(expected) or any(stage not in STAGES for stage in expected):
        raise BudgetError("stage schedule is empty, duplicate, or unknown")
    if expected[0] not in {"plan", "select", "finalize"}:
        raise BudgetError("a run budget must start with plan, select, or protected finalize")
    if expected[-1] != "result":
        raise BudgetError("the terminal result stage is required")
    return {
        **_identity(run_id, run_attempt, source_sha, workflow_sha),
        "budgetSeconds": BUDGET_SECONDS,
        "startedAt": _rfc3339(started),
        "startedMicros": started,
        "activeStartedMicros": started,
        "activeMicros": 0,
        "protectedWaitMicros": 0,
        "preStartProtectedWaitMicros": pre_start_protected_wait_seconds * MICROS,
        "pausedAtMicros": None,
        "deadlineEpoch": _seconds(started, ceil=False) + BUDGET_SECONDS,
        "expectedStages": expected,
        "reservationSchedule": {},
        "stages": [],
        "activeStage": None,
        "terminalStatus": "",
    }


def _validate_state(state: dict) -> None:
    required = {
        "runId", "runAttempt", "sourceSha", "workflowSha", "budgetSeconds", "startedAt",
        "startedMicros", "activeStartedMicros", "activeMicros", "protectedWaitMicros", "preStartProtectedWaitMicros",
        "pausedAtMicros", "deadlineEpoch", "expectedStages", "stages", "activeStage", "terminalStatus",
    }
    if not isinstance(state, dict) or not required.issubset(state):
        raise BudgetError("budget state is missing required fields")
    _identity(state["runId"], state["runAttempt"], state["sourceSha"], state["workflowSha"])
    if state["budgetSeconds"] != BUDGET_SECONDS or not isinstance(state["stages"], list):
        raise BudgetError("budget ceiling or stage history is invalid")
    for field in ("startedMicros", "activeMicros", "protectedWaitMicros", "preStartProtectedWaitMicros"):
        if isinstance(state[field], bool) or not isinstance(state[field], int) or state[field] < 0:
            raise BudgetError(f"invalid budget counter: {field}")
    if state["activeStartedMicros"] is not None and (
        isinstance(state["activeStartedMicros"], bool) or not isinstance(state["activeStartedMicros"], int)
    ):
        raise BudgetError("invalid active clock timestamp")


def _active_micros(state: dict, now: int | float | Decimal) -> int:
    _validate_state(state)
    current = _micros(now)
    active_started = state["activeStartedMicros"]
    if active_started is None:
        paused = state["pausedAtMicros"]
        if not isinstance(paused, int) or current < paused:
            raise BudgetError("clock skew while protected wait is paused")
        return state["activeMicros"]
    if current < active_started:
        raise BudgetError("clock skew or duplicate active checkpoint")
    return state["activeMicros"] + current - active_started


def remaining(state: dict, *, now: int | float | Decimal) -> int:
    """Return conservative whole seconds remaining; active intervals round up."""
    return max(0, BUDGET_SECONDS - _seconds(_active_micros(state, now), ceil=True))


def _reservation(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= BUDGET_SECONDS:
        raise BudgetError("reservation must be an integer from 0 through 1800")
    return value


def begin_stage(
    state: dict,
    stage: str,
    reservation_seconds: int,
    *,
    now: int | float | Decimal,
) -> dict:
    _validate_state(state)
    if state["terminalStatus"] or state["activeStage"] is not None or state["pausedAtMicros"] is not None:
        raise BudgetError("cannot begin a stage after termination, duplicate begin, or while paused")
    expected = state["expectedStages"]
    index = len(state["stages"])
    if index >= len(expected) or expected[index] != stage:
        raise BudgetError(f"out-of-order or duplicate stage: {stage}")
    reservation = _reservation(reservation_seconds)
    scheduled = state.get("reservationSchedule", {}).get(stage)
    if scheduled is not None and scheduled != reservation:
        raise BudgetError(f"stage {stage} reservation differs from the preflight schedule")
    left = remaining(state, now=now)
    if left <= 0 or left < reservation:
        raise BudgetExhausted(f"stage {stage} does not fit the remaining release budget")
    current = _micros(now)
    active = _active_micros(state, now)
    state["activeStage"] = {
        "stage": stage,
        "startedMicros": current,
        "reservationSeconds": reservation,
        "startActiveMicros": active,
        "startProtectedWaitMicros": state["protectedWaitMicros"],
    }
    return state


def finish_stage(
    state: dict,
    stage: str,
    *,
    now: int | float | Decimal,
    status: str = "passed",
) -> dict:
    _validate_state(state)
    active_stage = state["activeStage"]
    if not isinstance(active_stage, dict) or active_stage.get("stage") != stage or state["pausedAtMicros"] is not None:
        raise BudgetError("stage finish is missing, duplicate, or out of order")
    if status not in {"passed", "failed", "timed-out"}:
        raise BudgetError("invalid stage status")
    current = _micros(now)
    if current < active_stage["startedMicros"]:
        raise BudgetError("clock skew within an active stage")
    active = _active_micros(state, now)
    # Passing evidence requires active time strictly below the 1,800-second
    # ceiling. Reaching the ceiling is terminal exhaustion, even at exact 1800.
    if active >= BUDGET_SECONDS * MICROS:
        status = "timed-out"
    if status == "timed-out":
        state["terminalStatus"] = "timed-out"
    elif status == "failed":
        state["terminalStatus"] = "failed"
    checkpoint = {
        "schema": "inari.release-budget.v1",
        **_identity(state["runId"], state["runAttempt"], state["sourceSha"], state["workflowSha"]),
        "stage": stage,
        "reservationSeconds": active_stage["reservationSeconds"],
        "startedAt": _rfc3339(active_stage["startedMicros"]),
        "endedAt": _rfc3339(current),
        "activeSeconds": _seconds(active - active_stage["startActiveMicros"], ceil=True),
        "excludedProtectedWaitSeconds": _seconds(
            state["protectedWaitMicros"] - active_stage["startProtectedWaitMicros"], ceil=False,
        ),
        "remainingSeconds": max(0, BUDGET_SECONDS - _seconds(active, ceil=True)),
        "status": status,
    }
    state["stages"].append(checkpoint)
    state["activeStage"] = None
    return checkpoint


def set_schedule(state: dict, schedule: Sequence[tuple[str, int]]) -> dict:
    """Bind the conditional stage schedule and all reservations before mutation."""
    _validate_state(state)
    if state["activeStage"] is not None or state["pausedAtMicros"] is not None:
        raise BudgetError("cannot change schedule during an active stage or protected wait")
    names = [stage for stage, _ in schedule]
    reservations = {stage: _reservation(reservation) for stage, reservation in schedule}
    if len(reservations) != len(schedule) or not names or names[-1] != "result":
        raise BudgetError("schedule has duplicates or lacks terminal result")
    if any(stage not in STAGES for stage in names) or sum(reservations.values()) > BUDGET_SECONDS:
        raise BudgetError("schedule is unknown or exceeds 1800 seconds")
    completed = [checkpoint["stage"] for checkpoint in state["stages"]]
    if names[:len(completed)] != completed:
        raise BudgetError("schedule rewrites completed stage history")
    if names[0] not in {"plan", "select"}:
        raise BudgetError("schedule must start with plan or select")
    prerequisites = {"publish": "evidence", "indexes": "publish", "channels": "indexes", "finalize": "channels"}
    for stage, prerequisite in prerequisites.items():
        if stage in names and prerequisite not in names:
            raise BudgetError(f"schedule hides required prerequisite {prerequisite} for {stage}")
    ranks = {stage: index for index, stage in enumerate(STAGES)}
    if [ranks[stage] for stage in names] != sorted(ranks[stage] for stage in names):
        raise BudgetError("schedule stages are out of order")
    state["expectedStages"] = names
    state["reservationSchedule"] = reservations
    return state


def pause_for_protected_wait(
    state: dict,
    *,
    now: int | float | Decimal,
    waiting_jobs: Sequence[str],
    unfinished_jobs: Sequence[str],
    protected_jobs: Sequence[str],
) -> dict:
    """Pause only when every unfinished release job is a declared protected wait."""
    _validate_state(state)
    if state["pausedAtMicros"] is not None or state["activeStage"] is not None:
        raise BudgetError("protected wait pause is duplicate or overlaps an active stage")
    if len(set(waiting_jobs)) != len(waiting_jobs) or len(set(unfinished_jobs)) != len(unfinished_jobs):
        raise BudgetError("duplicate watchdog job observation")
    waiting = set(waiting_jobs)
    unfinished = set(unfinished_jobs)
    protected = set(protected_jobs)
    if not waiting or waiting != unfinished or not waiting.issubset(protected):
        raise BudgetError("ordinary, unknown, or non-exclusive waiting cannot pause the clock")
    current = _micros(now)
    active = _active_micros(state, now)
    state["activeMicros"] = active
    state["activeStartedMicros"] = None
    state["pausedAtMicros"] = current
    return state


def resume(state: dict, *, now: int | float | Decimal) -> dict:
    """Resume with the same remaining budget; never reset the active clock."""
    _validate_state(state)
    paused = state["pausedAtMicros"]
    if not isinstance(paused, int):
        raise BudgetError("no declared protected wait is active")
    current = _micros(now)
    if current < paused:
        raise BudgetError("clock skew during protected wait")
    state["protectedWaitMicros"] += current - paused
    state["pausedAtMicros"] = None
    state["activeStartedMicros"] = current
    state["deadlineEpoch"] = _seconds(current, ceil=True) + remaining(state, now=now)
    state["excludedProtectedWaitSeconds"] = _seconds(state["protectedWaitMicros"], ceil=False)
    state["protectedWaitOrQueueSeconds"] = state["excludedProtectedWaitSeconds"] + _seconds(state["preStartProtectedWaitMicros"], ceil=False)
    return state


def job_name_matches(actual: str, expected: str) -> bool:
    """Match a local job ID or its external reusable-call display suffix exactly."""
    return actual == expected or actual.endswith(" / " + expected)


def observe_jobs(
    state: dict,
    jobs: Sequence[dict],
    *,
    now: int | float | Decimal,
    protected_jobs: Sequence[str],
    ignored_jobs: Sequence[str],
) -> bool:
    """Fold one read-only Actions API observation into the active/paused ledger.

    Returns True while non-terminal release work remains. Unknown waiting jobs,
    duplicate names, missing timestamps, and future records fail closed.
    """
    ignored = set(ignored_jobs)
    protected = set(protected_jobs)
    names = [job.get("name") for job in jobs]
    if any(not isinstance(name, str) or not name for name in names) or len(set(names)) != len(names):
        raise BudgetError("duplicate or missing Actions job name")
    relevant = [
        job for job in jobs
        if not any(job_name_matches(job["name"], ignored_name) for ignored_name in ignored)
    ]
    active_statuses = {"queued", "waiting", "in_progress", "pending", "requested"}
    unfinished: list[dict] = []
    current = _micros(now)
    for job in relevant:
        status = job.get("status")
        if status not in active_statuses | {"completed"}:
            raise BudgetError("unknown Actions job status")
        if status in active_statuses:
            unfinished.append(job)
        if status in {"in_progress", "completed"}:
            started = job.get("started_at")
            if not isinstance(started, str):
                raise BudgetError("running/completed Actions job is missing started_at")
            if _parse_rfc3339(started) > current:
                raise BudgetError("Actions job started_at is in the future")
        if status == "completed":
            completed = job.get("completed_at")
            if not isinstance(completed, str):
                raise BudgetError("completed Actions job is missing completed_at")
            if _parse_rfc3339(completed) > current:
                raise BudgetError("Actions job completed_at is in the future")
    waiting = [job["name"] for job in unfinished if job["status"] == "waiting"]
    unfinished_names = [job["name"] for job in unfinished]
    if unfinished and len(waiting) == len(unfinished):
        declared_waiting = [
            name for name in waiting
            if any(job_name_matches(name, protected) for protected in protected_jobs)
        ]
        if len(declared_waiting) != len(waiting):
            raise BudgetError("unknown waiting job cannot pause the clock")
        if state["pausedAtMicros"] is None:
            pause_for_protected_wait(
                state, now=now, waiting_jobs=waiting, unfinished_jobs=unfinished_names,
                protected_jobs=declared_waiting,
            )
        elif set(waiting) != set(declared_waiting):
            raise BudgetError("unknown job joined the protected wait")
    elif state["pausedAtMicros"] is not None and unfinished:
        # Any ordinary queued/running work makes the interval active immediately.
        resume(state, now=now)
    if remaining(state, now=now) <= 0 and unfinished:
        raise BudgetExhausted("release active-execution budget is exhausted")
    return bool(unfinished)


def active_union_seconds(intervals: Iterable[tuple[int | float, int | float]]) -> int:
    """Count overlapping parallel active intervals once, rounding the union up."""
    normalized = sorted((_micros(start), _micros(end)) for start, end in intervals)
    total = 0
    current_start: int | None = None
    current_end: int | None = None
    for start, end in normalized:
        if end < start:
            raise BudgetError("negative active interval")
        if current_start is None:
            current_start, current_end = start, end
        elif start <= current_end:
            current_end = max(current_end, end)
        else:
            total += current_end - current_start
            current_start, current_end = start, end
    if current_start is not None:
        total += current_end - current_start
    return _seconds(total, ceil=True)


def terminal_evidence(
    state: dict,
    *,
    now: int | float | Decimal | None = None,
    status: str,
    error: str = "",
    observations_complete: bool = True,
) -> dict:
    """Emit terminal evidence even for timeout, ambiguity, or failed publication."""
    current = time.time() if now is None else now
    active = _active_micros(state, current)
    active_seconds = _seconds(active, ceil=True)
    if status not in {"passed", "failed", "timed-out"}:
        raise BudgetError("invalid terminal status")
    if status == "passed" and state["activeStage"] is not None and remaining(state, now=current) <= 0:
        raise BudgetError("cannot report success while work is active with zero remaining budget")
    if active_seconds >= BUDGET_SECONDS and status == "passed":
        status = "timed-out"
    document = {
        "schema": "inari.release-budget.v1",
        **_identity(state["runId"], state["runAttempt"], state["sourceSha"], state["workflowSha"]),
        "startedAt": state["startedAt"],
        "endedAt": _rfc3339(_micros(current)),
        "activeSeconds": active_seconds,
        "excludedProtectedWaitSeconds": _seconds(state["protectedWaitMicros"], ceil=False),
        "protectedWaitOrQueueSeconds": _seconds(state["protectedWaitMicros"] + state["preStartProtectedWaitMicros"], ceil=False),
        "initialQueueOrProtectedWaitSeconds": _seconds(state["preStartProtectedWaitMicros"], ceil=False),
        "remainingSeconds": max(0, BUDGET_SECONDS - active_seconds),
        "status": status,
        "terminal": True,
        "observationsComplete": observations_complete,
    }
    if error:
        document["error"] = error[:1024]
    return document


def validate_ledger(
    checkpoints: Sequence[dict],
    *,
    terminal: dict,
    expected_stages: Sequence[str],
) -> bool:
    """Validate one canonical, complete, passing run ledger without silent gaps."""
    if list(expected_stages) != [item.get("stage") for item in checkpoints]:
        raise BudgetError("missing, duplicate, or out-of-order stage evidence")
    if not checkpoints or not isinstance(terminal, dict) or terminal.get("terminal") is not True:
        raise BudgetError("terminal budget evidence is missing")
    identity = _identity(
        checkpoints[0].get("runId", ""), checkpoints[0].get("runAttempt", ""),
        checkpoints[0].get("sourceSha", ""), checkpoints[0].get("workflowSha", ""),
    )
    previous_end: int | None = None
    previous_remaining = BUDGET_SECONDS + 1
    for checkpoint in checkpoints:
        if checkpoint.get("schema") != "inari.release-budget.v1" or checkpoint.get("terminal") is not None:
            raise BudgetError("invalid checkpoint schema")
        for key, value in identity.items():
            if checkpoint.get(key) != value or terminal.get(key) != value:
                raise BudgetError(f"checkpoint identity mismatch: {key}")
        start = _parse_rfc3339(checkpoint.get("startedAt", ""))
        end = _parse_rfc3339(checkpoint.get("endedAt", ""))
        if end < start or (previous_end is not None and start < previous_end):
            raise BudgetError("negative, future, skewed, or overlapping serial stage checkpoint")
        previous_end = end
        for field in ("activeSeconds", "excludedProtectedWaitSeconds", "remainingSeconds", "reservationSeconds"):
            value = checkpoint.get(field)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise BudgetError(f"invalid checkpoint counter: {field}")
        if checkpoint["remainingSeconds"] > BUDGET_SECONDS or checkpoint["remainingSeconds"] > previous_remaining:
            raise BudgetError("remaining budget increased or overflowed")
        previous_remaining = checkpoint["remainingSeconds"]
        if checkpoint.get("status") == "passed" and checkpoint["remainingSeconds"] <= 0:
            raise BudgetError("passing checkpoint with zero remaining budget is inconsistent")
        if checkpoint.get("status") != "passed":
            raise BudgetError("a failed or timed-out stage cannot authorize a release")
    if terminal.get("status") != "passed" or terminal.get("observationsComplete") is not True:
        raise BudgetError("watchdog did not produce a passing complete terminal observation")
    for field in ("activeSeconds", "excludedProtectedWaitSeconds", "protectedWaitOrQueueSeconds", "initialQueueOrProtectedWaitSeconds", "remainingSeconds"):
        value = terminal.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise BudgetError(f"invalid terminal counter: {field}")
    if terminal["protectedWaitOrQueueSeconds"] != terminal["excludedProtectedWaitSeconds"] + terminal["initialQueueOrProtectedWaitSeconds"]:
        raise BudgetError("terminal protected-wait counters disagree")
    if terminal["activeSeconds"] >= BUDGET_SECONDS:
        raise BudgetError("passing terminal evidence meets or exceeds the active budget ceiling")
    if terminal["remainingSeconds"] != BUDGET_SECONDS - terminal["activeSeconds"]:
        raise BudgetError("terminal active and remaining seconds are inconsistent")
    terminal_start = _parse_rfc3339(terminal.get("startedAt", ""))
    terminal_end = _parse_rfc3339(terminal.get("endedAt", ""))
    if terminal_end < terminal_start:
        raise BudgetError("terminal clock skew")
    observed_wall = _seconds(terminal_end - terminal_start, ceil=True)
    if terminal["activeSeconds"] + terminal["excludedProtectedWaitSeconds"] > observed_wall:
        raise BudgetError("terminal active/protected durations exceed the observed wall interval")
    terminal_remaining = terminal.get("remainingSeconds")
    if isinstance(terminal_remaining, bool) or not isinstance(terminal_remaining, int) or not previous_remaining <= terminal_remaining <= BUDGET_SECONDS:
        raise BudgetError("terminal watchdog and result remaining budgets are inconsistent")
    return True


def _kill_process_group(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def _execute_with_remaining(command: Sequence[str], left: int) -> subprocess.CompletedProcess:
    if not command:
        raise BudgetError("a guarded command is required")
    process = subprocess.Popen(list(command), start_new_session=True)  # noqa: S603 - explicit argv, no shell
    try:
        process.wait(timeout=left)
    except subprocess.TimeoutExpired:
        _kill_process_group(process)
        return subprocess.CompletedProcess(command, 124)
    return subprocess.CompletedProcess(command, process.returncode)


def execute_guarded(
    state: dict,
    command: Sequence[str],
    *,
    now: int | float | Decimal | None = None,
    reservation_seconds: int = 0,
) -> subprocess.CompletedProcess:
    """Run once in a new process group and kill it at the remaining deadline."""
    reservation = _reservation(reservation_seconds)
    left = remaining(state, now=time.time() if now is None else now)
    if left <= 0 or left < reservation:
        raise BudgetExhausted("command does not fit the remaining release budget")
    return _execute_with_remaining(command, left)


def load_state(path: Path) -> dict:
    state = json.loads(path.read_text(encoding="utf-8"))
    _validate_state(state)
    return state


def write_json(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)
