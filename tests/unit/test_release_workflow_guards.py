from __future__ import annotations

import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"


def evaluate_job_condition(expression: str, *, needs: dict[str, str], inputs: dict[str, bool]) -> bool:
    """Evaluate the reviewed, deliberately small GitHub-expression subset."""
    text = expression.replace("always()", "True")
    text = re.sub(
        r"needs\.([a-z0-9-]+)\.(?:result|outputs\.status)",
        lambda match: repr(needs.get(match.group(1), "skipped")),
        text,
    )
    text = re.sub(r"inputs\.([a-z0-9-]+)", lambda match: repr(inputs[match.group(1)]), text)
    text = text.replace("&&", " and ").replace("||", " or ")
    text = re.sub(r"\btrue\b", "True", text)
    text = re.sub(r"\bfalse\b", "False", text)
    return bool(eval(text, {"__builtins__": {}}, {}))  # noqa: S307 - test-only evaluated policy fixture


class ReleaseWorkflowGuardTests(unittest.TestCase):
    def test_release_please_callers_grant_only_required_write_and_watchdog_read(self) -> None:
        paths = (
            WORKFLOWS / "library-release-please.yml",
            ROOT / "scaffold/.github/workflows/release-please.yml.template",
        )
        for path in paths:
            with self.subTest(path=path.name):
                workflow = yaml.safe_load(path.read_text())
                self.assertEqual(
                    workflow["jobs"]["propose"]["permissions"],
                    {"contents": "write", "pull-requests": "write", "actions": "read"},
                )

    def test_chart_rejected_failed_cancelled_and_exhausted_approval_cannot_mutate(self) -> None:
        workflow = yaml.safe_load((WORKFLOWS / "release-chart.yml").read_text())
        publish = workflow["jobs"]["publish"]
        condition = publish["if"]
        inputs = {"standalone": False}
        healthy = {"budget": "success", "test": "skipped", "stack": "skipped", "ready": "success", "approval": "success"}
        self.assertTrue(evaluate_job_condition(condition, needs=healthy, inputs=inputs))
        cases = {
            "rejected": {"approval": "failure"},
            "cancelled": {"approval": "cancelled"},
            "failed-ready": {"ready": "failure"},
            "exhausted": {"budget": "failure", "approval": "failure"},
        }
        for name, override in cases.items():
            with self.subTest(name=name):
                statuses = {**healthy, **override}
                permitted = evaluate_job_condition(condition, needs=statuses, inputs=inputs)
                self.assertFalse(permitted, "a skipped job cannot execute checkout, registry mutation, or signing steps")
        self.assertIn("release-chart.sh", yaml.safe_dump(publish["steps"]))
        self.assertIn("sign-and-attest.sh", yaml.safe_dump(publish["steps"]))
        result = workflow["jobs"]["result"]
        for name in ("ready", "approval"):
            self.assertIn(name, result["needs"])
        result_step = result["steps"][0]
        self.assertEqual(result_step["env"]["READY"], "${{ needs.ready.result }}")
        self.assertEqual(result_step["env"]["APPROVAL"], "${{ needs.approval.result }}")
        self.assertIn('"$READY" == success', result_step["run"])
        self.assertIn('"$APPROVAL" == success', result_step["run"])

    def test_extension_ui_blocked_with_backend_enabled_or_disabled(self) -> None:
        workflow = yaml.safe_load((WORKFLOWS / "release-extension.yml").read_text())
        ui = workflow["jobs"]["ui"]
        for backend_enabled in (False, True):
            healthy = {
                "budget": "success", "ready": "success", "approval": "success",
                "backend": "success" if backend_enabled else "skipped",
            }
            inputs = {"ui-enabled": True, "backend-enabled": backend_enabled}
            with self.subTest(backend_enabled=backend_enabled, control="success"):
                self.assertTrue(evaluate_job_condition(ui["if"], needs=healthy, inputs=inputs))
            for failed_job in ("ready", "approval", "budget"):
                with self.subTest(backend_enabled=backend_enabled, failed_job=failed_job):
                    permitted = evaluate_job_condition(ui["if"], needs={**healthy, failed_job: "failure"}, inputs=inputs)
                    self.assertFalse(permitted, "no UI build, registry mutation, or signing step may run")
            if backend_enabled:
                with self.subTest(backend_enabled=True, failed_job="backend"):
                    self.assertFalse(evaluate_job_condition(ui["if"], needs={**healthy, "backend": "failure"}, inputs=inputs))
        self.assertIn("package-and-publish.sh", yaml.safe_dump(ui["steps"]))
        self.assertIn("sign-and-attest.sh", yaml.safe_dump(ui["steps"]))
        result = workflow["jobs"]["result"]
        for name in ("ready", "approval"):
            self.assertIn(name, result["needs"])
        result_step = result["steps"][0]
        self.assertEqual(result_step["env"]["READY"], "${{ needs.ready.result }}")
        self.assertEqual(result_step["env"]["APPROVAL"], "${{ needs.approval.result }}")
        self.assertIn('"$READY" == success', result_step["run"])
        self.assertIn('"$APPROVAL" == success', result_step["run"])


if __name__ == "__main__":
    unittest.main()
