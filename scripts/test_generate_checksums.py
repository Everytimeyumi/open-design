#!/usr/bin/env python3
"""scripts/generate_checksums.py 的单元测试。"""
from __future__ import annotations

import contextlib
import hashlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_checksums as gc  # noqa: E402


def run_cli(*args: str) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = gc.main(list(args))
    return code, stdout.getvalue(), stderr.getvalue()


class GenerateChecksumsTests(unittest.TestCase):
    def test_generates_sorted_checksum_lines_with_lf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets = root / "release-assets"
            assets.mkdir()
            (assets / "openDesign-1.0.0-x64.exe").write_bytes(b"windows-installer")
            (assets / "openDesign-1.0.0-arm64.dmg").write_bytes(b"macos-installer")
            output = assets / "SHA256SUMS.txt"

            code, stdout, stderr = run_cli(str(assets), "--output", str(output))

            self.assertEqual(code, 0, stderr)
            raw = output.read_bytes()
            self.assertNotIn(b"\r\n", raw)
            expected = (
                f"{hashlib.sha256(b'macos-installer').hexdigest()}  openDesign-1.0.0-arm64.dmg\n"
                f"{hashlib.sha256(b'windows-installer').hexdigest()}  openDesign-1.0.0-x64.exe\n"
            )
            self.assertEqual(raw.decode("utf-8"), expected)
            self.assertIn(expected, stdout)

    def test_rerun_skips_output_file_and_hidden_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.dmg").write_bytes(b"dmg")
            (root / ".DS_Store").write_bytes(b"junk")
            output = root / "SHA256SUMS.txt"

            self.assertEqual(run_cli(str(root), "--output", str(output))[0], 0)
            self.assertEqual(run_cli(str(root), "--output", str(output))[0], 0)

            lines = output.read_text(encoding="utf-8").splitlines()
            self.assertEqual([line.split("  ", 1)[1] for line in lines], ["app.dmg"])

    def test_single_files_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "a.bin"
            second = root / "b.bin"
            first.write_bytes(b"a")
            second.write_bytes(b"b")
            output = root / "out" / "SUMS.txt"

            code, _stdout, _stderr = run_cli(str(second), str(first), "--output", str(output))

            self.assertEqual(code, 0)
            self.assertEqual(
                output.read_text(encoding="utf-8"),
                f"{hashlib.sha256(b'a').hexdigest()}  a.bin\n{hashlib.sha256(b'b').hexdigest()}  b.bin\n",
            )

    def test_missing_input_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _stdout, stderr = run_cli(str(Path(tmp) / "missing"), "--output", str(Path(tmp) / "SHA256SUMS.txt"))
            self.assertEqual(code, 2)
            self.assertIn("路径不存在", stderr)

    def test_empty_directory_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _stdout, stderr = run_cli(tmp, "--output", str(Path(tmp) / "SHA256SUMS.txt"))
            self.assertEqual(code, 2)
            self.assertIn("没有可生成校验和的文件", stderr)

    def test_duplicate_basename_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("mac", "win"):
                folder = root / name
                folder.mkdir()
                (folder / "openDesign.dmg").write_bytes(name.encode())
            code, _stdout, stderr = run_cli(str(root / "mac"), str(root / "win"), "--output", str(root / "SHA256SUMS.txt"))
            self.assertEqual(code, 2)
            self.assertIn("校验文件名重复", stderr)


if __name__ == "__main__":
    unittest.main()