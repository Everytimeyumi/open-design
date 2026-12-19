#!/usr/bin/env python3
"""scripts/update_release.py 的单元测试。"""
from __future__ import annotations

import base64
import json
import os
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import update_release as ur  # noqa: E402


def make_tree(root: Path, version: str = "v1.0.0", big_payload: bytes | None = None) -> Path:
    bundle = root / ur.LINUX_BUNDLE
    executable = bundle / ur.LINUX_EXECUTABLE
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"#!/bin/sh\necho openDesign\n")
    executable.chmod(0o755)
    for resource in (ur.PYTHON_RUNTIME_DIR, ur.WEB_DIR):
        (bundle / ur.RESOURCES_DIR / resource).mkdir(parents=True)
    (bundle / ur.RESOURCES_DIR / ur.WEB_DIR / "index.html").write_text(f"<html>{version}</html>")
    (bundle / ur.RESOURCES_DIR / ur.PYTHON_RUNTIME_DIR / "runtime.bin").write_bytes(b"runtime" + version.encode())
    if big_payload is not None:
        (bundle / ur.RESOURCES_DIR / ur.WEB_DIR / "bundle.js").write_bytes(big_payload)
    return bundle


def run_cli(*args: str) -> int:
    return ur.main(list(args))


def read_output(capsys) -> dict[str, str]:
    text = capsys.readouterr().out
    result = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            result[key] = value
    return result


class Ed25519Tests(unittest.TestCase):
    def test_rfc8032_vectors(self):
        cases = [
            ("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
             "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
             "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
            ("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
             "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
             "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
        ]
        for public_hex, message_hex, signature_hex in cases:
            key = ur.PublicKey(bytes.fromhex(public_hex))
            key.verify(bytes.fromhex(signature_hex), bytes.fromhex(message_hex))
            with self.assertRaises(ur.SignatureError):
                key.verify(bytes.fromhex(signature_hex), bytes.fromhex(message_hex) + b"x")

    def test_seed_key_roundtrip(self):
        seed = bytes(range(32))
        private = ur.PrivateKey(seed)
        public = private.public()
        signature = private.sign(b"openDesign")
        public.verify(signature, b"openDesign")
        self.assertEqual(len(public.raw), 32)
        self.assertEqual(ur.parse_public_key(base64.b64encode(public.raw).decode()).raw, public.raw)


class VersionTests(unittest.TestCase):
    def test_stable_versions(self):
        self.assertEqual(ur.parse_stable_version("v1.2.3"), (1, 2, 3))
        for bad in ("1.2.3", "v01.2.3", "v1.2", "v1.2.3-rc1", "v1.2.3+meta", "v1.2.3.4"):
            with self.assertRaises(ur.ToolError):
                ur.parse_stable_version(bad)

    def test_validate_version_cli(self, ):
        self.assertEqual(run_cli("validate-version", "--version", "v1.6.0", "--confirm", "v1.6.0"), 0)
        self.assertEqual(run_cli("validate-version", "--version", "v1.6.0", "--confirm", "v1.5.9"), 1)
        self.assertEqual(run_cli("validate-version", "--version", "v1.6.0", "--greater-than", "v1.5.9"), 0)
        self.assertEqual(run_cli("validate-version", "--version", "v1.6.0", "--greater-than", "v1.6.0"), 1)

    def test_commit_sha(self):
        self.assertEqual(ur.parse_commit_sha("A" * 40), "a" * 40)
        self.assertEqual(len(ur.parse_commit_sha("b" * 64)), 64)
        for bad in ("c" * 39, "c" * 41, "z" * 40, "c" * 41 + " "):
            with self.assertRaises(ur.ToolError):
                ur.parse_commit_sha(bad)


class ChangelogTests(unittest.TestCase):
    def test_extracts_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "CHANGELOG.md")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("# 更新日志\n\n## v1.2.0\n\n- 新功能 A\n- 修复 B\n\n## v1.1.0\n\n- 旧\n")
            self.assertEqual(ur.extract_changelog_notes(path, "v1.2.0"), "- 新功能 A\n- 修复 B")
            self.assertEqual(run_cli("changelog", "--file", path, "--version", "v1.1.0"), 0)
            self.assertEqual(run_cli("changelog", "--file", path, "--version", "v9.9.9"), 1)


class KeyTests(unittest.TestCase):
    def test_gen_key_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            private = os.path.join(tmp, "updater.key")
            public = os.path.join(tmp, "updater.pub")
            self.assertEqual(run_cli("gen-key", "--private-key", private, "--public-key", public), 0)
            self.assertEqual(stat.S_IMODE(os.stat(private).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(public).st_mode), 0o644)
            self.assertEqual(run_cli("gen-key", "--private-key", private), 1)
            self.assertEqual(run_cli("public-key", "--private-key", private), 0)
            with open(public, "r", encoding="utf-8") as handle:
                public_text = handle.read().strip()
            self.assertEqual(len(base64.b64decode(public_text)), 32)


class PackageTests(unittest.TestCase):
    def test_package_linux_and_validate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_tree(root)
            output = os.path.join(tmp, "openDesign-v1.0.0-linux-amd64.zip")
            self.assertEqual(run_cli("package", "--platform", "linux-amd64", "--input", str(root / ur.LINUX_BUNDLE),
                                     "--output", output), 0)
            ur.validate_archive("linux-amd64", output)
            with zipfile.ZipFile(output) as zf:
                names = set(zf.namelist())
            self.assertIn(ur.LINUX_BUNDLE + "/" + ur.LINUX_EXECUTABLE, names)
            self.assertIn(ur.LINUX_BUNDLE + "/" + ur.RESOURCES_DIR + "/" + ur.WEB_DIR + "/index.html", names)

    def test_package_rejects_user_data_and_bad_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_tree(root)
            (root / ur.LINUX_BUNDLE / "open_ai_canvas.db").write_bytes(b"sqlite")
            output = os.path.join(tmp, "openDesign-v1.0.0-linux-amd64.zip")
            self.assertEqual(run_cli("package", "--platform", "linux-amd64", "--input",
                                     str(root / ur.LINUX_BUNDLE), "--output", output), 1)
            with tempfile.TemporaryDirectory() as empty:
                (Path(empty) / ur.LINUX_BUNDLE).mkdir()
                self.assertEqual(run_cli("package", "--platform", "linux-amd64", "--input",
                                         str(Path(empty) / ur.LINUX_BUNDLE), "--output",
                                         os.path.join(empty, "openDesign-v1.0.0-linux-amd64.zip")), 1)

    def test_validate_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "openDesign-v1.0.0-linux-amd64.zip")
            with zipfile.ZipFile(path, "w") as zf:
                info = zipfile.ZipInfo(ur.LINUX_BUNDLE + "/link", date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(info, "target")
            with self.assertRaises(ur.ToolError):
                ur.validate_archive("linux-amd64", path)


class SignTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.private = os.path.join(self.tmp.name, "updater.key")
        self.public = os.path.join(self.tmp.name, "updater.pub")
        self.assertEqual(run_cli("gen-key", "--private-key", self.private, "--public-key", self.public), 0)
        make_tree(self.root)
        self.zip_path = self.root / "openDesign-v1.0.0-linux-amd64.zip"
        self.assertEqual(run_cli("package", "--platform", "linux-amd64",
                                 "--input", str(self.root / ur.LINUX_BUNDLE),
                                 "--output", str(self.zip_path)), 0)
        with open(self.public, "r", encoding="utf-8") as handle:
            self.public_text = handle.read().strip()

    def test_sign_and_verify_schema1(self, ):
        envelope = self.root / "desktop-update.json"
        code = run_cli("sign", "--version", "v1.0.0", "--commit", "a" * 40, "--notes", "初始版本",
                       "--private-key", self.private, "--output", str(envelope),
                       "--download-base", "https://updates.opendesign.dev",
                       "--asset", f"linux-amd64={self.zip_path}")
        self.assertEqual(code, 0)
        body = ur.verify_envelope_file(str(envelope), ur.parse_public_key(self.public_text))
        self.assertEqual(body["schema"], 1)
        self.assertIn("linux-amd64", body["platforms"])
        self.assertEqual(body["platforms"]["linux-amd64"]["size"], os.path.getsize(self.zip_path))

    def test_sign_requires_https_and_notes(self):
        envelope = self.root / "desktop-update.json"
        self.assertEqual(run_cli("sign", "--version", "v1.0.0", "--commit", "a" * 40, "--notes", "x",
                                 "--private-key", self.private, "--output", str(envelope),
                                 "--download-base", "http://insecure.example.com",
                                 "--asset", f"linux-amd64={self.zip_path}"), 1)
        self.assertEqual(run_cli("sign", "--version", "v1.0.0", "--commit", "a" * 40,
                                 "--private-key", self.private, "--output", str(envelope),
                                 "--download-base", "https://updates.opendesign.dev",
                                 "--asset", f"linux-amd64={self.zip_path}"), 1)

    def test_sign_rejects_wrong_artifact_name(self):
        renamed = self.root / "artifact.zip"
        os.replace(self.zip_path, renamed)
        self.assertEqual(run_cli("sign", "--version", "v1.0.0", "--commit", "a" * 40, "--notes", "x",
                                 "--private-key", self.private,
                                 "--output", str(self.root / "desktop-update.json"),
                                 "--download-base", "https://updates.opendesign.dev",
                                 "--asset", f"linux-amd64={renamed}"), 1)

    def test_verify_rejects_tampering_and_unknown_fields(self):
        envelope = self.root / "desktop-update.json"
        self.assertEqual(run_cli("sign", "--version", "v1.0.0", "--commit", "a" * 40, "--notes", "x",
                                 "--private-key", self.private, "--output", str(envelope),
                                 "--download-base", "https://updates.opendesign.dev",
                                 "--asset", f"linux-amd64={self.zip_path}"), 0)
        data = json.loads(envelope.read_text())
        data["extra"] = True
        envelope.write_text(json.dumps(data))
        self.assertEqual(run_cli("verify", "--envelope", str(envelope), "--public-key-text", self.public_text), 1)
        tampered = json.loads(ur.canonical_json({"payload": data["payload"], "signature": data["signature"]}))
        payload = json.loads(base64.b64decode(tampered["payload"]))
        payload["notes"] = "篡改"
        tampered["payload"] = base64.b64encode(ur.canonical_json(payload)).decode()
        envelope.write_text(json.dumps(tampered))
        self.assertEqual(run_cli("verify", "--envelope", str(envelope), "--public-key-text", self.public_text), 1)


class DeltaTests(unittest.TestCase):
    def _build_pair(self, tmp: str) -> tuple[str, str]:
        from_root = Path(tmp) / "from"
        to_root = Path(tmp) / "to"
        from_root.mkdir()
        to_root.mkdir()
        base = bytes(range(256)) * 1024  # 256 KiB
        changed = bytearray(base)
        changed[128 * 1024] ^= 0xFF
        make_tree(from_root, "v1.0.0", bytes(base))
        make_tree(to_root, "v1.1.0", bytes(changed))
        from_zip = os.path.join(tmp, "openDesign-v1.0.0-linux-amd64.zip")
        to_zip = os.path.join(tmp, "openDesign-v1.1.0-linux-amd64.zip")
        self.assertEqual(run_cli("package", "--platform", "linux-amd64", "--input",
                                 str(from_root / ur.LINUX_BUNDLE), "--output", from_zip), 0)
        self.assertEqual(run_cli("package", "--platform", "linux-amd64", "--input",
                                 str(to_root / ur.LINUX_BUNDLE), "--output", to_zip), 0)
        return from_zip, to_zip

    def test_build_and_verify_delta(self):
        with tempfile.TemporaryDirectory() as tmp:
            from_zip, to_zip = self._build_pair(tmp)
            output = os.path.join(tmp, "openDesign-v1.1.0-linux-amd64-from-v1.0.0.delta.zip")
            self.assertEqual(run_cli("build-delta", "--platform", "linux-amd64",
                                     "--from-version", "v1.0.0", "--to-version", "v1.1.0",
                                     "--from-zip", from_zip, "--to-zip", to_zip, "--output", output), 0)
            self.assertEqual(run_cli("verify-delta", "--platform", "linux-amd64",
                                     "--from-version", "v1.0.0", "--to-version", "v1.1.0",
                                     "--input", output), 0)
            with zipfile.ZipFile(output) as zf:
                manifest = json.loads(zf.read(ur.DELTA_MANIFEST_NAME))
            ops = {entry["path"]: entry["op"] for entry in manifest["entries"]}
            prefix = ur.LINUX_BUNDLE + "/"
            self.assertEqual(ops[prefix + "resources/web/bundle.js"], "patch")
            self.assertEqual(ops[prefix + "resources/web/index.html"], "replace")
            self.assertEqual(ops[prefix + "openDesign"], "copy")
            with zipfile.ZipFile(from_zip) as from_zf, zipfile.ZipFile(to_zip) as to_zf:
                old = from_zf.read(prefix + "resources/web/bundle.js")
                new = to_zf.read(prefix + "resources/web/bundle.js")
                patch_info = "patches/" + prefix + "resources/web/bundle.js.patch"
                with zipfile.ZipFile(output) as delta_zf:
                    patch = delta_zf.read(patch_info)
            self.assertEqual(ur._apply_binary_patch(old, patch), new)

    def test_verify_delta_rejects_truncated_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            from_zip, to_zip = self._build_pair(tmp)
            output = os.path.join(tmp, "openDesign-v1.1.0-linux-amd64-from-v1.0.0.delta.zip")
            self.assertEqual(run_cli("build-delta", "--platform", "linux-amd64",
                                     "--from-version", "v1.0.0", "--to-version", "v1.1.0",
                                     "--from-zip", from_zip, "--to-zip", to_zip, "--output", output), 0)
            with zipfile.ZipFile(output) as source, zipfile.ZipFile(output + ".bad", "w") as sink:
                for info in source.infolist():
                    data = source.read(info)
                    if info.filename.startswith(ur.DELTA_PATCHES_PREFIX):
                        data = data[: len(data) // 2]
                    sink.writestr(info, data)
            self.assertEqual(run_cli("verify-delta", "--platform", "linux-amd64", "--input", output + ".bad"), 1)

    def test_binary_patch_edges(self):
        cases = [(b"", b"abc"), (b"abc", b"abc"), (b"abc", b"abd"), (b"a" * 100, b"a" * 50), (b"a" * 50, b"a" * 100)]
        for old, new in cases:
            self.assertEqual(ur._apply_binary_patch(old, ur.build_binary_patch(old, new)), new)
        with self.assertRaises(ur.ToolError):
            ur._apply_binary_patch(b"abc", b"BADMAGIC" + b"\x00" * 32)


class DepthTests(unittest.TestCase):
    def _manifest(self) -> bytes:
        return json.dumps({
            "version": 2,
            "model": {"urls": ["https://models.opendesign.dev/m.bin"], "size": 10, "sha256": "a" * 64},
            "runtimes": {
                "windows-amd64/cpu": {"urls": ["https://depth.opendesign.dev/cpu.zip"], "size": 1,
                                       "sha256": "b" * 64, "files": 2, "expandedSize": 3},
                "windows-amd64/cuda": {"urls": ["https://depth.opendesign.dev/cuda.zip"], "size": 1,
                                        "sha256": "c" * 64, "files": 2, "expandedSize": 3},
            },
        }).encode()

    def test_sign_and_verify_depth(self):
        with tempfile.TemporaryDirectory() as tmp:
            private = os.path.join(tmp, "depth.key")
            public = os.path.join(tmp, "depth.pub")
            self.assertEqual(run_cli("gen-key", "--private-key", private, "--public-key", public), 0)
            with open(public, "r", encoding="utf-8") as handle:
                public_text = handle.read().strip()
            source = os.path.join(tmp, "manifest.json")
            signed = os.path.join(tmp, "manifest.signed.json")
            with open(source, "wb") as handle:
                handle.write(self._manifest())
            env_backup = {name: os.environ.get(name) for name in (ur.PRIVATE_KEY_ENV, ur.PUBLIC_KEY_ENV)}
            try:
                os.environ[ur.PRIVATE_KEY_ENV] = Path(private).read_text().strip()
                os.environ[ur.PUBLIC_KEY_ENV] = public_text
                self.assertEqual(run_cli("sign-depth", "--input", source, "--output", signed), 0)
                self.assertEqual(run_cli("verify-depth", "--input", signed), 0)
                broken = json.loads(Path(signed).read_text())
                broken["signature"] = base64.b64encode(b"x" * 64).decode()
                Path(signed).write_text(json.dumps(broken))
                self.assertEqual(run_cli("verify-depth", "--input", signed), 1)
            finally:
                for name, value in env_backup.items():
                    if value is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = value


if __name__ == "__main__":
    unittest.main(verbosity=2)
