from __future__ import annotations

import gzip
import hashlib
import io
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from lib.chart_lifecycle import canonicalize_package  # noqa: E402


CHART_YAML = b"apiVersion: v2\nname: example\nversion: 0.1.0\n"
ENTRIES = {
    "example/Chart.yaml": CHART_YAML,
    "example/values.yaml": b"replicas: 1\n",
    "example/templates/configmap.yaml": b"apiVersion: v1\nkind: ConfigMap\n",
    "example/templates/executable.sh": b"#!/bin/sh\nexit 0\n",
}


class ChartPackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def raw_package(
        self,
        path: Path,
        *,
        reverse: bool = False,
        mode_offset: int = 0,
        entries: dict[str, bytes] | None = None,
        member_type: str = "file",
    ) -> None:
        selected = entries or ENTRIES
        with path.open("wb") as output:
            with gzip.GzipFile(filename="ambient.tgz", mode="wb", fileobj=output, compresslevel=6, mtime=123456) as compressed:
                with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
                    for index, name in enumerate(sorted(selected, reverse=reverse)):
                        member = tarfile.TarInfo(name)
                        member.mtime = 1000 + index
                        member.uid = 1000 + index
                        member.gid = 2000 + index
                        member.uname = "ambient-user"
                        member.gname = "ambient-group"
                        member.mode = (0o755 if name.endswith(".sh") else 0o600 + mode_offset)
                        member.pax_headers = {"comment": "ambient metadata"}
                        if member_type == "symlink":
                            member.type = tarfile.SYMTYPE
                            member.linkname = "target"
                            archive.addfile(member)
                            continue
                        data = selected[name]
                        member.size = len(data)
                        archive.addfile(member, io.BytesIO(data))

    def payload(self, package: Path) -> dict[str, str]:
        with tarfile.open(package, "r:gz") as archive:
            return {
                member.name: hashlib.sha256(archive.extractfile(member).read()).hexdigest()
                for member in archive.getmembers()
                if member.isfile()
            }

    def test_canonicalization_is_order_metadata_and_gzip_independent(self) -> None:
        first_raw = self.root / "first-raw.tgz"
        second_raw = self.root / "second-raw.tgz"
        self.raw_package(first_raw)
        self.raw_package(second_raw, reverse=True, mode_offset=0o040)
        self.assertNotEqual(first_raw.read_bytes(), second_raw.read_bytes())

        first = self.root / "first.tgz"
        second = self.root / "second.tgz"
        canonicalize_package(first_raw, first)
        canonicalize_package(second_raw, second)

        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(self.payload(first_raw), self.payload(first))
        self.assertEqual(first.read_bytes()[:10], bytes.fromhex("1f8b08000000000002ff"))
        with tarfile.open(first, "r:gz") as archive:
            members = archive.getmembers()
            self.assertEqual([member.name for member in members], sorted(ENTRIES))
            for member in members:
                self.assertTrue(member.isfile())
                self.assertEqual(member.mtime, 0)
                self.assertEqual((member.uid, member.gid, member.uname, member.gname), (0, 0, "", ""))
                self.assertEqual(member.pax_headers, {})
                expected_mode = 0o755 if member.name.endswith(".sh") else 0o644
                self.assertEqual(member.mode, expected_mode)

    def test_second_canonicalization_does_not_rewrite_identical_output(self) -> None:
        raw = self.root / "raw.tgz"
        output = self.root / "canonical.tgz"
        self.raw_package(raw)
        canonicalize_package(raw, output)
        os.utime(output, (1_000_000, 1_000_000))
        before = (output.read_bytes(), output.stat().st_ino, output.stat().st_mtime_ns)

        canonicalize_package(raw, output)

        self.assertEqual((output.read_bytes(), output.stat().st_ino, output.stat().st_mtime_ns), before)

    def test_invalid_chart_members_fail_without_replacing_existing_output(self) -> None:
        cases: dict[str, dict[str, bytes]] = {
            "duplicate root metadata": {"example/Chart.yaml": CHART_YAML, "other/values.yaml": b"{}\n"},
            "parent traversal": {"example/Chart.yaml": CHART_YAML, "example/../escape": b"bad"},
            "ambiguous current directory": {"example/Chart.yaml": CHART_YAML, "./example/values.yaml": b"{}\n"},
            "backslash path": {"example/Chart.yaml": CHART_YAML, "example\\values.yaml": b"{}\n"},
            "missing metadata": {"example/values.yaml": b"{}\n"},
            "wrong chart root": {"wrong/Chart.yaml": CHART_YAML},
        }
        for label, entries in cases.items():
            with self.subTest(label=label):
                raw = self.root / (label.replace(" ", "-") + ".tgz")
                output = self.root / "protected.tgz"
                self.raw_package(raw, entries=entries)
                output.write_bytes(b"known-good")
                with self.assertRaises(ValueError):
                    canonicalize_package(raw, output)
                self.assertEqual(output.read_bytes(), b"known-good")

    def test_non_regular_members_are_rejected(self) -> None:
        raw = self.root / "symlink.tgz"
        self.raw_package(raw, member_type="symlink")
        with self.assertRaisesRegex(ValueError, "non-regular"):
            canonicalize_package(raw, self.root / "output.tgz")


if __name__ == "__main__":
    unittest.main()
