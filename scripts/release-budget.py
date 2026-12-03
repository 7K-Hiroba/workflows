#!/usr/bin/env python3
"""Canonical release-budget CLI; workflows always use the real UTC clock."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.release_budget import (  # noqa: E402
    BUDGET_SECONDS,
    BudgetError,
    BudgetExhausted,
    begin_stage,
    execute_guarded,
    finish_stage,
    load_state,
    new_budget,
    observe_jobs,
    pause_for_protected_wait,
    remaining,
    resume,
    set_schedule,
    terminal_evidence,
    validate_ledger,
    write_json,
)


def _state_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--state", type=Path, required=True)


def _identity_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-attempt", required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--workflow-sha", required=True)


def _deadline_seconds(value: str) -> float:
    if value == "":
        # Direct CI-only test lanes retain their finite job backstop. Coordinated
        # release workflows always provide the parent absolute deadline.
        return float(math.floor(time.time()) + BUDGET_SECONDS)
    try:
        return float(value)
    except ValueError:
        try:
            from datetime import datetime
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            raise BudgetError("deadline must be epoch seconds or RFC3339") from None


def _github_jobs(repository: str, run_id: str, run_attempt: str, token: str) -> list[dict]:
    jobs: list[dict] = []
    encoded_repo = "/".join(urllib.parse.quote(part, safe="") for part in repository.split("/"))
    for page in range(1, 101):
        url = (
            f"https://api.github.com/repos/{encoded_repo}/actions/runs/{run_id}/attempts/{run_attempt}/jobs"
            f"?per_page=100&page={page}"
        )
        request = urllib.request.Request(url, headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "hiroba-release-budget",
        })
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - fixed GitHub API HTTPS origin
            raw = response.read(4_194_305)
        if len(raw) > 4_194_304:
            raise BudgetError("Actions jobs response is too large")
        document = json.loads(raw.decode("utf-8"))
        batch = document.get("jobs")
        if not isinstance(batch, list):
            raise BudgetError("Actions jobs response has no jobs array")
        jobs.extend(batch)
        if len(batch) < 100:
            return jobs
    raise BudgetError("Actions jobs pagination exceeded its bound")


def _job_matches(actual: str, expected: str) -> bool:
    return actual == expected or actual.endswith(" / " + expected)


def watch(
    state: dict,
    *,
    fetch_jobs: Callable[[], list[dict]],
    required_jobs: Sequence[str],
    protected_jobs: Sequence[str],
    ignored_jobs: Sequence[str],
    output: Path,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    interval_seconds: float = 5,
) -> int:
    """Poll read-only job state until all required barriers are terminal."""
    if not 0 < interval_seconds <= 30:
        raise BudgetError("watch interval must be in (0, 30]")
    status = "passed"
    error = ""
    complete = False
    try:
        while True:
            now = clock()
            jobs = fetch_jobs()
            unfinished = observe_jobs(
                state, jobs, now=now, protected_jobs=protected_jobs, ignored_jobs=ignored_jobs,
            )
            required_terminal = all(
                any(_job_matches(job.get("name", ""), required) and job.get("status") == "completed" for job in jobs)
                for required in required_jobs
            )
            if not unfinished and required_terminal:
                complete = True
                break
            if remaining(state, now=clock()) <= 0 and not (
                state["pausedAtMicros"] is not None and not unfinished
            ):
                raise BudgetExhausted("release active-execution budget is exhausted")
            sleep(interval_seconds)
    except (BudgetError, BudgetExhausted, KeyError, TypeError, ValueError, OSError, json.JSONDecodeError) as exc:
        status = "timed-out" if isinstance(exc, BudgetExhausted) else "failed"
        error = str(exc)
    document = terminal_evidence(
        state, now=clock(), status=status, error=error, observations_complete=complete,
    )
    write_json(output, document)
    if status != "passed":
        print(f"release budget watchdog failed closed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(document, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command_name", required=True)

    initialize = subparsers.add_parser("init")
    _state_args(initialize)
    _identity_args(initialize)
    initialize.add_argument("--started-at", help="recorded parent start; otherwise the current real UTC clock")
    initialize.add_argument("--pre-start-protected-wait-seconds", type=int, default=0)
    initialize.add_argument("--stages", default="")

    begin = subparsers.add_parser("begin")
    _state_args(begin)
    _identity_args(begin)
    begin.add_argument("--started-at", help="recorded parent start; only valid when initializing state")
    begin.add_argument("--stage", required=True)
    begin.add_argument("--reservation-seconds", type=int, required=True)
    begin.add_argument("--stages", default="")
    begin.add_argument("--output", type=Path)

    schedule = subparsers.add_parser("schedule")
    _state_args(schedule)
    schedule.add_argument("--stage-reservation", action="append", required=True, help="stage=seconds")

    finish = subparsers.add_parser("finish")
    _state_args(finish)
    finish.add_argument("--stage", required=True)
    finish.add_argument("--status", choices=["passed", "failed", "timed-out"], default="passed")
    finish.add_argument("--output", type=Path, required=True)

    remain = subparsers.add_parser("remaining")
    _state_args(remain)
    remain.add_argument("--reservation-seconds", type=int, default=0)

    pause = subparsers.add_parser("pause")
    _state_args(pause)
    pause.add_argument("--waiting-job", action="append", default=[])
    pause.add_argument("--unfinished-job", action="append", default=[])
    pause.add_argument("--protected-job", action="append", default=[])

    resume_parser = subparsers.add_parser("resume")
    _state_args(resume_parser)
    resume_parser.add_argument("--protected-wait-start")
    resume_parser.add_argument("--protected-job", action="append", default=[])
    resume_parser.add_argument("--waiting-job", action="append", default=[])
    resume_parser.add_argument("--unfinished-job", action="append", default=[])

    execute = subparsers.add_parser("exec")
    execute.add_argument("--state", type=Path)
    execute.add_argument("--deadline", help="optional absolute epoch/RFC3339 deadline for read-only state")
    execute.add_argument("--reservation-seconds", type=int, default=0)
    execute.add_argument("argv", nargs=argparse.REMAINDER)

    validate = subparsers.add_parser("validate")
    validate.add_argument("--ledger-dir", type=Path, required=True)
    validate.add_argument("--terminal", type=Path, required=True)
    validate.add_argument("--expected-stage", action="append", required=True)

    watchdog = subparsers.add_parser("watch")
    _state_args(watchdog)
    watchdog.add_argument("--repository")
    watchdog.add_argument("--run-id")
    watchdog.add_argument("--run-attempt")
    watchdog.add_argument("--required-job", action="append", default=[])
    watchdog.add_argument("--protected-job", action="append", default=[])
    watchdog.add_argument("--ignored-job", action="append", default=[])
    watchdog.add_argument("--interval-seconds", type=float, default=5)
    watchdog.add_argument("--output", type=Path, required=True)

    args = parser.parse_args(argv)
    try:
        if args.command_name == "init":
            if args.state.exists():
                raise BudgetError("refusing to overwrite an existing run budget")
            stages = tuple(args.stages.split(",")) if args.stages else ("plan", "evidence", "publish", "indexes", "channels", "finalize", "result")
            started = time.time() if args.started_at is None else _deadline_seconds(args.started_at)
            state = new_budget(
                args.run_id, args.run_attempt, args.source_sha, args.workflow_sha,
                now=started, stages=stages, pre_start_protected_wait_seconds=args.pre_start_protected_wait_seconds,
            )
            write_json(args.state, state)
            document = {"remainingSeconds": remaining(state, now=time.time()), "deadlineEpoch": state["deadlineEpoch"], "startedAt": state["startedAt"]}
        elif args.command_name == "begin":
            if args.state.exists():
                if args.started_at is not None:
                    raise BudgetError("started-at cannot reset an existing run budget")
                state = load_state(args.state)
                for key, argument in (("runId", args.run_id), ("runAttempt", args.run_attempt), ("sourceSha", args.source_sha), ("workflowSha", args.workflow_sha)):
                    if state[key] != argument:
                        raise BudgetError(f"budget identity mismatch: {key}")
            else:
                stages = tuple(args.stages.split(",")) if args.stages else ("plan", "evidence", "publish", "indexes", "channels", "finalize", "result")
                started = time.time() if args.started_at is None else _deadline_seconds(args.started_at)
                state = new_budget(
                    args.run_id, args.run_attempt, args.source_sha, args.workflow_sha,
                    now=started, stages=stages,
                )
            begin_stage(state, args.stage, args.reservation_seconds, now=time.time())
            write_json(args.state, state)
            document = {"remainingSeconds": remaining(state, now=time.time()), "deadlineEpoch": state["deadlineEpoch"]}
        elif args.command_name == "schedule":
            state = load_state(args.state)
            schedule = []
            for item in args.stage_reservation:
                stage, separator, raw_seconds = item.partition("=")
                if not separator or not raw_seconds.isdigit():
                    raise BudgetError("stage reservation must be stage=integer-seconds")
                schedule.append((stage, int(raw_seconds)))
            set_schedule(state, schedule)
            write_json(args.state, state)
            document = {"status": "scheduled", "stages": [stage for stage, _ in schedule], "reservationSeconds": sum(seconds for _, seconds in schedule)}
        elif args.command_name == "finish":
            state = load_state(args.state)
            document = finish_stage(state, args.stage, now=time.time(), status=args.status)
            write_json(args.state, state)
            write_json(args.output, document)
        elif args.command_name == "remaining":
            state = load_state(args.state)
            left = remaining(state, now=time.time())
            if left <= 0 or left < args.reservation_seconds:
                raise BudgetExhausted("remaining deadline cannot cover the declared reservation")
            document = {"remainingSeconds": left, "deadlineEpoch": state["deadlineEpoch"]}
        elif args.command_name == "pause":
            state = load_state(args.state)
            pause_for_protected_wait(
                state, now=time.time(), waiting_jobs=args.waiting_job,
                unfinished_jobs=args.unfinished_job, protected_jobs=args.protected_job,
            )
            write_json(args.state, state)
            document = {"remainingSeconds": remaining(state, now=time.time()), "deadlineEpoch": state["deadlineEpoch"]}
        elif args.command_name == "resume":
            state = load_state(args.state)
            if args.protected_wait_start is not None:
                pause_for_protected_wait(
                    state, now=_deadline_seconds(args.protected_wait_start), waiting_jobs=args.waiting_job,
                    unfinished_jobs=args.unfinished_job, protected_jobs=args.protected_job,
                )
            resume(state, now=time.time())
            write_json(args.state, state)
            document = {
                "remainingSeconds": remaining(state, now=time.time()), "deadlineEpoch": state["deadlineEpoch"],
                "excludedProtectedWaitSeconds": state["excludedProtectedWaitSeconds"],
                "protectedWaitOrQueueSeconds": state["protectedWaitOrQueueSeconds"],
            }
        elif args.command_name == "exec":
            if args.deadline is None and args.state is None:
                raise BudgetError("exec requires --state or --deadline")
            state = load_state(args.state) if args.state is not None else None
            command = list(args.argv)
            if command and command[0] == "--":
                command.pop(0)
            if args.deadline is not None:
                left = max(0, math.floor(_deadline_seconds(args.deadline)) - math.ceil(time.time()))
                # Use a fresh read-only view of the supplied absolute deadline.
                from lib.release_budget import _execute_with_remaining, _reservation
                reservation = _reservation(args.reservation_seconds)
                if left <= 0 or left < reservation:
                    raise BudgetExhausted("absolute deadline cannot cover the declared reservation")
                result = _execute_with_remaining(command, left)
            else:
                if state is None:
                    raise BudgetError("state is required without --deadline")
                result = execute_guarded(state, command, reservation_seconds=args.reservation_seconds)
            return result.returncode
        elif args.command_name == "validate":
            checkpoints = [
                json.loads(path.read_text(encoding="utf-8"))
                for path in sorted(args.ledger_dir.rglob("*.json")) if path.name != "state.json"
            ]
            order = {stage: index for index, stage in enumerate(args.expected_stage)}
            checkpoints.sort(key=lambda item: order.get(item.get("stage"), len(order)))
            terminal = json.loads(args.terminal.read_text(encoding="utf-8"))
            validate_ledger(checkpoints, terminal=terminal, expected_stages=args.expected_stage)
            document = {"status": "passed", "stages": args.expected_stage}
        elif args.command_name == "watch":
            state = load_state(args.state)
            token = os.environ.get("GH_TOKEN", "")
            if not token or not args.repository or not args.run_id or not args.run_attempt:
                raise BudgetError("watch requires GH_TOKEN, repository, run ID, and run attempt")
            return watch(
                state,
                fetch_jobs=lambda: _github_jobs(args.repository, args.run_id, args.run_attempt, token),
                required_jobs=args.required_job, protected_jobs=args.protected_job,
                ignored_jobs=args.ignored_job, output=args.output, interval_seconds=args.interval_seconds,
            )
        else:
            raise AssertionError(args.command_name)
    except (BudgetError, BudgetExhausted, OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"release budget failed closed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(document, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
