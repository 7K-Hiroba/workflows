from __future__ import annotations

import copy
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import jsonschema

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from lib.release_budget import (  # noqa: E402
    BUDGET_SECONDS,
    BudgetError,
    BudgetExhausted,
    active_union_seconds,
    begin_stage,
    execute_guarded,
    finish_stage,
    new_budget,
    observe_jobs,
    pause_for_protected_wait,
    remaining,
    resume,
    set_schedule,
    terminal_evidence,
    validate_ledger,
)

RUN = "46999999999"
SOURCE = "a" * 40
WORKFLOW = "b" * 40


def state(now: float = 0, stages: tuple[str, ...] = ("plan", "evidence", "publish", "indexes", "channels", "finalize", "result")) -> dict:
    return new_budget(RUN, "1", SOURCE, WORKFLOW, now=now, stages=stages)


class FakeClock:
    def __init__(self, now: float = 0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class ReleaseBudgetTests(unittest.TestCase):
    def test_exact_boundaries_and_conservative_rounding(self) -> None:
        for elapsed, expected in ((0, 1800), (0.001, 1799), (1, 1799), (1799, 1), (1800, 0), (1801, 0)):
            with self.subTest(elapsed=elapsed):
                value = state()
                self.assertEqual(remaining(value, now=elapsed), expected)
        value = state()
        begin_stage(value, "plan", 60, now=0)
        checkpoint = finish_stage(value, "plan", now=0.001)
        self.assertEqual(checkpoint["activeSeconds"], 1)
        self.assertEqual(checkpoint["remainingSeconds"], 1799)

    def test_finish_terminal_and_validation_share_fail_closed_1800_boundary(self) -> None:
        for elapsed, expected_status, expected_remaining in ((1799, "passed", 1), (1800, "timed-out", 0), (1801, "timed-out", 0)):
            with self.subTest(elapsed=elapsed):
                value = state(stages=("plan", "result"))
                begin_stage(value, "plan", 60, now=0)
                checkpoint = finish_stage(value, "plan", now=elapsed)
                terminal = terminal_evidence(value, now=elapsed, status="passed")
                self.assertEqual(checkpoint["status"], expected_status)
                self.assertEqual(checkpoint["remainingSeconds"], expected_remaining)
                self.assertEqual(terminal["status"], expected_status)
                if expected_status == "passed":
                    self.assertTrue(validate_ledger([checkpoint], terminal=terminal, expected_stages=["plan"]))
                else:
                    with self.assertRaises(BudgetError):
                        validate_ledger([checkpoint], terminal=terminal, expected_stages=["plan"])

    def test_inconsistent_zero_remaining_passing_ledger_is_rejected(self) -> None:
        value = state(stages=("plan", "result"))
        begin_stage(value, "plan", 60, now=0)
        plan = finish_stage(value, "plan", now=1)
        begin_stage(value, "result", 60, now=1)
        result = finish_stage(value, "result", now=2)
        result["remainingSeconds"] = 0
        terminal = terminal_evidence(value, now=2, status="passed")
        with self.assertRaisesRegex(BudgetError, "remaining|exhausted|inconsistent"):
            validate_ledger([plan, result], terminal=terminal, expected_stages=["plan", "result"])

    def test_parallel_overlap_counts_once_and_serial_stages_accumulate(self) -> None:
        self.assertEqual(active_union_seconds([(0, 10), (5, 15), (20, 25)]), 20)
        self.assertEqual(active_union_seconds([(0.1, 1.0), (0.5, 2.0)]), 2)
        value = state(stages=("plan", "evidence", "result"))
        begin_stage(value, "plan", 60, now=0)
        first = finish_stage(value, "plan", now=10)
        begin_stage(value, "evidence", 600, now=10)
        second = finish_stage(value, "evidence", now=25)
        self.assertEqual((first["activeSeconds"], second["activeSeconds"]), (10, 15))
        self.assertEqual(second["activeSeconds"], 15)
        self.assertEqual(remaining(value, now=25), 1775)

    def test_only_declared_exclusive_protected_wait_is_excluded(self) -> None:
        value = state(stages=("plan", "result"))
        begin_stage(value, "plan", 60, now=0)
        finish_stage(value, "plan", now=10)
        pause_for_protected_wait(
            value, now=10, waiting_jobs=["approval"], unfinished_jobs=["approval"], protected_jobs=["approval"],
        )
        resumed = resume(value, now=70)
        self.assertEqual(resumed["excludedProtectedWaitSeconds"], 60)
        self.assertEqual(resumed["protectedWaitOrQueueSeconds"], 60)
        self.assertEqual(remaining(value, now=70), 1790)
        begin_stage(value, "result", 60, now=70)
        finish_stage(value, "result", now=80)
        self.assertEqual(remaining(value, now=80), 1780)

    def test_unknown_or_nonexclusive_waiting_does_not_pause(self) -> None:
        for waiting, unfinished, protected in (
            (["unknown"], ["unknown"], ["approval"]),
            (["approval"], ["approval", "tests"], ["approval"]),
            ([], ["approval"], ["approval"]),
        ):
            with self.subTest(waiting=waiting, unfinished=unfinished):
                value = state()
                with self.assertRaises(BudgetError):
                    pause_for_protected_wait(
                        value, now=10, waiting_jobs=waiting, unfinished_jobs=unfinished, protected_jobs=protected,
                    )
                self.assertEqual(remaining(value, now=20), 1780)

    def test_post_approval_resume_preserves_remaining_and_deadline(self) -> None:
        value = state(now=100, stages=("plan", "result"))
        begin_stage(value, "plan", 60, now=100)
        finish_stage(value, "plan", now=130)
        pause_for_protected_wait(value, now=130, waiting_jobs=["approval"], unfinished_jobs=["approval"], protected_jobs=["approval"])
        resume(value, now=1130)
        self.assertEqual(value["deadlineEpoch"], 2900)
        self.assertEqual(remaining(value, now=1130), 1770)
        begin_stage(value, "result", 60, now=1130)
        with self.assertRaises(BudgetExhausted):
            execute_guarded(value, ["ignored"], now=2900, reservation_seconds=0)

    def test_stage_reservation_and_order_are_fail_closed(self) -> None:
        value = state(stages=("plan", "evidence", "result"))
        with self.assertRaises(BudgetError):
            begin_stage(value, "evidence", 60, now=0)
        with self.assertRaises(BudgetError):
            begin_stage(value, "plan", 1801, now=0)
        begin_stage(value, "plan", 60, now=0)
        with self.assertRaises(BudgetError):
            begin_stage(value, "plan", 60, now=0)
        finish_stage(value, "plan", now=1)
        with self.assertRaises(BudgetError):
            finish_stage(value, "plan", now=2)
        with self.assertRaises(BudgetError):
            begin_stage(value, "result", 60, now=2)

    def test_post_plan_schedule_is_bounded_and_cannot_hide_required_stages(self) -> None:
        value = state()
        begin_stage(value, "plan", 60, now=0)
        finish_stage(value, "plan", now=1)
        set_schedule(value, [("plan", 60), ("evidence", 600), ("publish", 600), ("result", 60)])
        with self.assertRaises(BudgetError):
            begin_stage(value, "evidence", 599, now=1)
        begin_stage(value, "evidence", 600, now=1)
        for schedule in (
            [("plan", 60), ("evidence", 1800), ("result", 60)],
            [("plan", 60), ("evidence", 600)],
            [("plan", 60), ("publish", 600), ("result", 60)],
        ):
            changed = state()
            begin_stage(changed, "plan", 60, now=0)
            finish_stage(changed, "plan", now=1)
            with self.subTest(schedule=schedule):
                with self.assertRaises(BudgetError):
                    set_schedule(changed, schedule)

    def test_finish_rejects_future_negative_nan_overflow_and_clock_skew(self) -> None:
        for now in (-1, math.nan, math.inf, 10**30):
            with self.subTest(now=now):
                value = state()
                begin_stage(value, "plan", 60, now=0)
                with self.assertRaises((BudgetError, ValueError, OverflowError)):
                    finish_stage(value, "plan", now=now)
        value = state()
        begin_stage(value, "plan", 60, now=10)
        with self.assertRaises(BudgetError):
            finish_stage(value, "plan", now=9)

    def test_long_step_is_killed_once_without_retry_and_writes_timeout_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "attempts"
            value = state(now=time.time() - (BUDGET_SECONDS - 1.5))
            command = [sys.executable, "-c", "from pathlib import Path; import os,time; p=Path(os.environ['MARKER']); p.write_text(p.read_text()+'x' if p.exists() else 'x'); time.sleep(10)"]
            with mock_environ({"MARKER": str(marker)}):
                result = execute_guarded(value, command, reservation_seconds=1)
            self.assertEqual(result.returncode, 124)
            self.assertEqual(marker.read_text(), "x")
            terminal = terminal_evidence(value, status="timed-out", error="step exceeded remaining deadline")
            self.assertEqual(terminal["status"], "timed-out")
            self.assertEqual(terminal["remainingSeconds"], 0)

    def test_zero_budget_and_insufficient_reservation_never_start_command(self) -> None:
        value = state()
        with self.assertRaises(BudgetExhausted):
            execute_guarded(value, ["should-not-run"], now=1800, reservation_seconds=0)
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "ran"
            with self.assertRaises(BudgetExhausted):
                execute_guarded(value, ["touch", str(marker)], now=1700, reservation_seconds=101)
            self.assertFalse(marker.exists())

    def test_ledger_rejects_missing_duplicate_order_and_identity_tampering(self) -> None:
        value = state(stages=("plan", "evidence", "result"))
        begin_stage(value, "plan", 60, now=0)
        plan = finish_stage(value, "plan", now=1)
        begin_stage(value, "evidence", 600, now=1)
        evidence = finish_stage(value, "evidence", now=2)
        begin_stage(value, "result", 60, now=2)
        result = finish_stage(value, "result", now=3)
        terminal = terminal_evidence(value, now=3, status="passed")
        validate_ledger([plan, evidence, result], terminal=terminal, expected_stages=["plan", "evidence", "result"])
        for checkpoints in (
            [plan, result],
            [plan, evidence, evidence, result],
            [evidence, plan, result],
        ):
            with self.subTest(stages=[item["stage"] for item in checkpoints]):
                with self.assertRaises(BudgetError):
                    validate_ledger(checkpoints, terminal=terminal, expected_stages=["plan", "evidence", "result"])
        for field, replacement in (("runId", "1"), ("runAttempt", "2"), ("sourceSha", "c" * 40), ("workflowSha", "d" * 40)):
            changed = copy.deepcopy(evidence)
            changed[field] = replacement
            with self.subTest(field=field):
                with self.assertRaises(BudgetError):
                    validate_ledger([plan, changed, result], terminal=terminal, expected_stages=["plan", "evidence", "result"])
        for field, replacement in (("activeSeconds", -1), ("activeSeconds", 1801), ("remainingSeconds", 1799), ("protectedWaitOrQueueSeconds", 1), ("endedAt", "1970-01-01T00:00:00Z")):
            changed_terminal = copy.deepcopy(terminal)
            changed_terminal[field] = replacement
            with self.subTest(terminal_field=field, replacement=replacement):
                with self.assertRaises(BudgetError):
                    validate_ledger([plan, evidence, result], terminal=changed_terminal, expected_stages=["plan", "evidence", "result"])

    def test_timeout_terminal_evidence_blocks_later_stages(self) -> None:
        value = state(stages=("plan", "evidence", "publish", "indexes", "channels", "finalize", "result"))
        begin_stage(value, "plan", 60, now=0)
        plan = finish_stage(value, "plan", now=1)
        begin_stage(value, "evidence", 600, now=1)
        evidence = finish_stage(value, "evidence", now=2)
        begin_stage(value, "publish", 600, now=2)
        publish = finish_stage(value, "publish", now=1801, status="timed-out")
        terminal = terminal_evidence(value, now=1801, status="timed-out")
        with self.assertRaises(BudgetError):
            validate_ledger([plan, evidence, publish], terminal=terminal, expected_stages=["plan", "evidence", "publish", "indexes", "channels", "finalize", "result"])
        with self.assertRaises(BudgetError):
            begin_stage(value, "indexes", 60, now=1801)
        self.assertEqual(terminal["status"], "timed-out")

    def test_watchdog_observation_pauses_only_exclusive_declared_wait(self) -> None:
        value = state(now=0, stages=("plan", "result"))
        begin_stage(value, "plan", 60, now=0)
        finish_stage(value, "plan", now=10)
        waiting = [{"name": "approval", "status": "waiting", "started_at": None, "completed_at": None}]
        self.assertTrue(observe_jobs(value, waiting, now=10, protected_jobs=["approval"], ignored_jobs=["watchdog", "result"]))
        self.assertTrue(observe_jobs(value, waiting, now=70, protected_jobs=["approval"], ignored_jobs=["watchdog", "result"]))
        running = [{"name": "approval", "status": "in_progress", "started_at": "1970-01-01T00:01:10Z", "completed_at": None}]
        self.assertTrue(observe_jobs(value, running, now=70, protected_jobs=["approval"], ignored_jobs=["watchdog", "result"]))
        self.assertEqual(remaining(value, now=70), 1790)
        self.assertEqual(value["excludedProtectedWaitSeconds"], 60)

    def test_watchdog_ignores_prefixed_self_but_not_similar_or_real_work(self) -> None:
        value = state(now=0)
        jobs = [
            {"name": "release / watchdog", "status": "in_progress", "started_at": "1970-01-01T00:00:00Z", "completed_at": None},
            {"name": "release / result", "status": "queued", "started_at": None, "completed_at": None},
        ]
        self.assertFalse(observe_jobs(value, jobs, now=1, protected_jobs=["approval"], ignored_jobs=["watchdog", "result"]))
        for name in ("release / watchdog-child", "other / tests", "release / watchdog / child"):
            with self.subTest(name=name):
                control = state(now=0)
                work = [{"name": name, "status": "queued", "started_at": None, "completed_at": None}]
                self.assertTrue(observe_jobs(control, work, now=1, protected_jobs=["approval"], ignored_jobs=["watchdog", "result"]))

    def test_watchdog_unknown_queue_duplicate_and_missing_timestamp_fail_closed(self) -> None:
        cases = (
            [{"name": "unknown", "status": "waiting", "started_at": None, "completed_at": None}],
            [{"name": "approval", "status": "waiting", "started_at": None, "completed_at": None}] * 2,
            [{"name": "tests", "status": "in_progress", "started_at": None, "completed_at": None}],
        )
        for jobs in cases:
            with self.subTest(jobs=jobs):
                value = state(now=0)
                with self.assertRaises(BudgetError):
                    observe_jobs(value, jobs, now=10, protected_jobs=["approval"], ignored_jobs=["watchdog", "result"])
        value = state(now=0)
        ordinary = [
            {"name": "approval", "status": "waiting", "started_at": None, "completed_at": None},
            {"name": "tests", "status": "queued", "started_at": None, "completed_at": None},
        ]
        self.assertTrue(observe_jobs(value, ordinary, now=10, protected_jobs=["approval"], ignored_jobs=["watchdog", "result"]))
        self.assertIsNone(value["pausedAtMicros"])
        self.assertEqual(remaining(value, now=20), 1780)

    def test_cli_begin_remaining_exec_and_finish(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            budget = root / "state.json"
            cli = ROOT / "scripts/release-budget.py"
            base = [sys.executable, str(cli), "begin", "--state", str(budget), "--run-id", RUN, "--run-attempt", "1", "--source-sha", SOURCE, "--workflow-sha", WORKFLOW, "--stage", "plan", "--reservation-seconds", "60", "--stages", "plan,result"]
            self.assertEqual(subprocess.run(base, text=True, capture_output=True, check=False).returncode, 0)
            marker = root / "executed"
            execute = [sys.executable, str(cli), "exec", "--state", str(budget), "--reservation-seconds", "0", "--", sys.executable, "-c", "from pathlib import Path; import sys; Path(sys.argv[1]).write_text('once')", str(marker)]
            result = subprocess.run(execute, text=True, capture_output=True, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(marker.read_text(), "once")
            finish = [sys.executable, str(cli), "finish", "--state", str(budget), "--stage", "plan", "--output", str(root / "plan.json")]
            self.assertEqual(subprocess.run(finish, text=True, capture_output=True, check=False).returncode, 0)
            remain = subprocess.run([sys.executable, str(cli), "remaining", "--state", str(budget), "--reservation-seconds", "1"], text=True, capture_output=True, check=False)
            self.assertEqual(remain.returncode, 0, remain.stdout + remain.stderr)
            self.assertLessEqual(json.loads(remain.stdout)["remainingSeconds"], 1800)

    def test_fake_watchdog_separates_wait_and_emits_terminal_evidence(self) -> None:
        cli = __import__("release-budget")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "terminal.json"
            value = state(now=0, stages=("plan", "result"))
            observations = [
                [{"name": "approval", "status": "waiting", "started_at": None, "completed_at": None}],
                [{"name": "approval", "status": "in_progress", "started_at": "1970-01-01T00:00:05Z", "completed_at": None}],
                [{"name": "approval", "status": "completed", "started_at": "1970-01-01T00:00:05Z", "completed_at": "1970-01-01T00:00:10Z"}],
            ]
            clock = FakeClock()
            code = cli.watch(
                value, fetch_jobs=lambda: observations.pop(0), required_jobs=["approval"],
                protected_jobs=["approval"], ignored_jobs=["watchdog", "result"], output=output,
                clock=clock, sleep=clock.advance, interval_seconds=5,
            )
            self.assertEqual(code, 0)
            document = json.loads(output.read_text())
            self.assertEqual(document["activeSeconds"], 5)
            self.assertEqual(document["protectedWaitOrQueueSeconds"], 5)
            self.assertEqual(document["remainingSeconds"], 1795)
            self.assertTrue(document["observationsComplete"])

    def test_fake_watchdog_timeout_is_terminal_and_fail_closed(self) -> None:
        cli = __import__("release-budget")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "terminal.json"
            value = state(now=0)
            clock = FakeClock()
            queued = [{"name": "tests", "status": "queued", "started_at": None, "completed_at": None}]
            code = cli.watch(
                value, fetch_jobs=lambda: queued, required_jobs=["tests"], protected_jobs=["approval"],
                ignored_jobs=["watchdog", "result"], output=output, clock=clock,
                sleep=clock.advance, interval_seconds=30,
            )
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(output.read_text())["status"], "timed-out")
            self.assertFalse(json.loads(output.read_text())["observationsComplete"])

    def test_initial_protected_wait_is_reported_without_consuming_active_budget(self) -> None:
        value = new_budget(RUN, "1", SOURCE, WORKFLOW, now=1000, stages=("finalize", "result"), pre_start_protected_wait_seconds=120)
        self.assertEqual(remaining(value, now=1000), 1800)
        terminal = terminal_evidence(value, now=1000, status="passed")
        self.assertEqual(terminal["protectedWaitOrQueueSeconds"], 120)
        self.assertEqual(terminal["initialQueueOrProtectedWaitSeconds"], 120)
        self.assertEqual(terminal["excludedProtectedWaitSeconds"], 0)
        self.assertEqual(terminal["activeSeconds"], 0)

    def test_checkpoints_and_terminal_match_strict_schema(self) -> None:
        schema = json.loads((ROOT / "schemas/release-budget-v1.schema.json").read_text())
        value = state(stages=("plan", "result"))
        begin_stage(value, "plan", 60, now=0)
        checkpoint = finish_stage(value, "plan", now=1)
        begin_stage(value, "result", 60, now=1)
        result = finish_stage(value, "result", now=2)
        terminal = terminal_evidence(value, now=2, status="passed")
        for document in (checkpoint, result, terminal):
            jsonschema.validate(document, schema)
        invalid = copy.deepcopy(terminal)
        invalid["unexpected"] = True
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(invalid, schema)


class mock_environ:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values
        self.old: dict[str, str | None] = {}

    def __enter__(self) -> None:
        for key, value in self.values.items():
            self.old[key] = os.environ.get(key)
            os.environ[key] = value

    def __exit__(self, *args: object) -> None:
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
