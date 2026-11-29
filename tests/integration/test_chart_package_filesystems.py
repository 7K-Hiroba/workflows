from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "scripts/package-chart.py"
SOURCE = ROOT / "scaffold/charts/workflows-scaffold"
REAL_HELM = shutil.which("helm") or "/opt/bin/helm"


class ChartPackageFilesystemTests(unittest.TestCase):
    def test_independent_tmp_and_tmpfs_builds_are_byte_identical(self) -> None:
        required = os.environ.get("HIROBA_REQUIRE_CROSS_FILESYSTEM") == "1"
        shared_memory = Path("/dev/shm")
        available = shared_memory.is_dir() and os.access(shared_memory, os.W_OK)
        if not available or shared_memory.stat().st_dev == Path(tempfile.gettempdir()).stat().st_dev:
            if required:
                self.fail("required independent tmpfs filesystem is unavailable")
            self.skipTest("independent tmpfs filesystem is unavailable")

        with tempfile.TemporaryDirectory(prefix="hiroba-chart-ext4-") as first_temporary, tempfile.TemporaryDirectory(
            prefix="hiroba chart tmpfs ", dir=shared_memory,
        ) as second_temporary:
            first_root = Path(first_temporary)
            second_root = Path(second_temporary)
            first_chart = first_root / "chart"
            second_chart = second_root / "chart"
            shutil.copytree(SOURCE, first_chart)
            shutil.copytree(SOURCE, second_chart)
            for root, mode in ((first_chart, 0o600), (second_chart, 0o640)):
                for path in root.rglob("*"):
                    if path.is_file():
                        path.chmod(mode)
                        os.utime(path, (1000, 1000))
            outputs = [first_root / "canonical.tgz", second_root / "canonical.tgz"]
            environment = os.environ.copy()
            environment["HELM_PLUGINS"] = str(first_root / "plugins")
            for chart, output in zip((first_chart, second_chart), outputs):
                result = subprocess.run([
                    sys.executable, str(CLI), "--chart", str(chart), "--output", str(output), "--helm", REAL_HELM,
                ], text=True, capture_output=True, check=False, env=environment, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(outputs[0].read_bytes(), outputs[1].read_bytes())
            self.assertEqual(
                hashlib.sha256(outputs[0].read_bytes()).hexdigest(),
                hashlib.sha256(outputs[1].read_bytes()).hexdigest(),
            )


if __name__ == "__main__":
    unittest.main()
