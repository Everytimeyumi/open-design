#!/usr/bin/env python3
"""OpenDesign 桌面更新发布工具（唯一发布工具）。

维护者独立 CLI：打包 Electron 产物、生成/校验带签名的 desktop-update.json、
构建/校验增量 delta、签名 Windows 深度组件清单。运行时不依赖桌面二进制。

依赖：Python 3.10+（仅标准库；Ed25519 为内置 RFC 8032 实现）。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import stat
import struct
import sys
import tempfile
import zipfile
import zlib

try:
    import hashlib as _hashlib
except ImportError as exc:  # pragma: no cover
    raise SystemExit(1) from exc

# ── Ed25519（RFC 8032，纯标准库实现，避免发布机额外依赖） ─────────────────────

_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


class SignatureError(Exception):
    pass


def _inv(value: int) -> int:
    return pow(value, _P - 2, _P)


def _point_add(p1, p2):
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = 2 * _D * t1 * t2 % _P
    d = 2 * z1 * z2 % _P
    e = b - a
    f = d - c
    g = d + c
    h = b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _point_double(point):
    x1, y1, z1, _t1 = point
    a = x1 * x1 % _P
    b = y1 * y1 % _P
    c = 2 * z1 * z1 % _P
    d = -a % _P
    e = ((x1 + y1) * (x1 + y1) - a - b) % _P
    g = d + b
    f = (g - c) % _P
    h = (d - b) % _P
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _scalar_mult(scalar: int, point):
    result = (0, 1, 1, 0)
    addend = point
    while scalar > 0:
        if scalar & 1:
            result = _point_add(result, addend)
        addend = _point_double(addend)
        scalar >>= 1
    return result


def _point_encode(point) -> bytes:
    x, y, z, _t = point
    zinv = _inv(z)
    x = x * zinv % _P
    y = y * zinv % _P
    encoded = y | ((x & 1) << 255)
    return encoded.to_bytes(32, "little")


def _point_decode(data: bytes):
    if len(data) != 32:
        raise SignatureError("invalid Ed25519 point length")
    value = int.from_bytes(data, "little")
    sign = value >> 255
    y = value & ((1 << 255) - 1)
    if y >= _P:
        raise SignatureError("non-canonical Ed25519 point")
    u = (y * y - 1) % _P
    v = (_D * y * y + 1) % _P
    x = u * pow(v, 3, _P) * pow(u * pow(v, 7, _P) % _P, (_P - 5) // 8, _P) % _P
    if v * x * x % _P != u:
        x = x * _SQRT_M1 % _P
    if v * x * x % _P != u:
        raise SignatureError("invalid Ed25519 point")
    if x == 0 and sign == 1:
        raise SignatureError("invalid Ed25519 point sign")
    if (x & 1) != sign:
        x = _P - x
    return (x, y, 1, x * y % _P)


def _base_point():
    y = 4 * _inv(5) % _P
    x = _recover_x(y, 0)
    return (x, y, 1, x * y % _P)


def _recover_x(y: int, sign: int) -> int:
    u = (y * y - 1) % _P
    v = (_D * y * y + 1) % _P
    x = u * pow(v, 3, _P) * pow(u * pow(v, 7, _P) % _P, (_P - 5) // 8, _P) % _P
    if v * x * x % _P != u:
        x = x * _SQRT_M1 % _P
    if v * x * x % _P != u:
        raise SignatureError("invalid Ed25519 point")
    if (x & 1) != sign:
        x = _P - x
    return x


_G = _base_point()


def _expand_seed(seed: bytes):
    digest = _hashlib.sha512(seed).digest()
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    return scalar, digest[32:]


def _public_from_seed(seed: bytes) -> bytes:
    scalar, _prefix = _expand_seed(seed)
    return _point_encode(_scalar_mult(scalar, _G))


def _sign_seed(seed: bytes, message: bytes) -> bytes:
    scalar, prefix = _expand_seed(seed)
    public = _public_from_seed(seed)
    r = int.from_bytes(_hashlib.sha512(prefix + message).digest(), "little") % _L
    r_encoded = _point_encode(_scalar_mult(r, _G))
    k = int.from_bytes(_hashlib.sha512(r_encoded + public + message).digest(), "little") % _L
    s = (r + k * scalar) % _L
    return r_encoded + s.to_bytes(32, "little")


def _verify_raw(public: bytes, signature: bytes, message: bytes) -> None:
    if len(public) != 32 or len(signature) != 64:
        raise SignatureError("invalid Ed25519 signature length")
    a_point = _point_decode(public)
    r_point = _point_decode(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        raise SignatureError("non-canonical Ed25519 signature")
    k = int.from_bytes(_hashlib.sha512(signature[:32] + public + message).digest(), "little") % _L
    if _point_encode(_scalar_mult(s, _G)) != _point_encode(_point_add(r_point, _scalar_mult(k, a_point))):
        raise SignatureError("Ed25519 signature mismatch")


class PublicKey:
    def __init__(self, raw: bytes):
        if len(raw) != 32:
            raise SignatureError("public key must be 32 raw Ed25519 bytes")
        self.raw = bytes(raw)

    def verify(self, signature: bytes, message: bytes) -> None:
        _verify_raw(self.raw, signature, message)


class PrivateKey:
    def __init__(self, seed: bytes):
        if len(seed) != 32:
            raise SignatureError("private seed must be 32 bytes")
        self.seed = bytes(seed)

    def public(self) -> PublicKey:
        return PublicKey(_public_from_seed(self.seed))

    def sign(self, message: bytes) -> bytes:
        return _sign_seed(self.seed, message)

PRIVATE_KEY_ENV = "OPENDESIGN_UPDATER_PRIVATE_KEY"
PUBLIC_KEY_ENV = "OPENDESIGN_UPDATER_PUBLIC_KEY"

PAYLOAD_SCHEMA = 1
PAYLOAD_SCHEMA_V2 = 2

PLATFORMS = ("darwin-arm64", "darwin-amd64", "windows-amd64", "linux-amd64")
MAC_BUNDLE = "openDesign.app"
MAC_EXECUTABLE_REL = "Contents/MacOS/openDesign"
LINUX_BUNDLE = "openDesign-linux"
LINUX_EXECUTABLE = "openDesign"
WINDOWS_BUNDLE = "openDesign-win-unpacked"
WINDOWS_EXECUTABLE = "openDesign.exe"
RESOURCES_DIR = "resources"
PYTHON_RUNTIME_DIR = "python-runtime"
WEB_DIR = "web"

MAX_ZIP_FILES = 50000
MAX_ZIP_ENTRY = 1 << 30
MAX_ZIP_TOTAL = 2 << 30
MAX_PATCH_CONTROLS = 4 * 1024 * 1024
MIN_PATCH_INPUT = 64 * 1024

DELTA_SCHEMA = 1
DELTA_MANIFEST_NAME = "delta-manifest.json"
DELTA_FILES_PREFIX = "files/"
DELTA_PATCHES_PREFIX = "patches/"
DELTA_PATCH_SUFFIX = ".patch"
PATCH_MAGIC = b"BTDELTA1"
PATCH_HEADER = 24

STABLE_VERSION_RE = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
SHA256_TEXT_RE = re.compile(r"^[0-9a-fA-F]{64}$")
ZIP_UNSAFE_CHARS = set(':<>"|?*')
WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
                    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"}


class ToolError(Exception):
    pass


def _fail(message: str) -> None:
    raise ToolError(message)


# ── 版本与提交 ────────────────────────────────────────────────────────────────

def parse_stable_version(text: str) -> tuple[int, int, int]:
    match = STABLE_VERSION_RE.fullmatch((text or "").strip())
    if match is None:
        _fail(f"VERSION {text!r} is not a stable vMAJOR.MINOR.PATCH tag; "
              "updater releases reject prerelease labels and raw commit SHAs")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def format_version(version: tuple[int, int, int]) -> str:
    return f"v{version[0]}.{version[1]}.{version[2]}"


def compare_versions(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    return (a > b) - (a < b)


def parse_commit_sha(text: str) -> str:
    value = (text or "").strip().lower()
    if len(value) not in (40, 64) or any(ch not in "0123456789abcdef" for ch in value):
        _fail("commit must be a full 40- or 64-character Git SHA")
    return value


# ── 密钥 ──────────────────────────────────────────────────────────────────────

def _decode_key(label: str, text: str) -> bytes:
    value = (text or "").strip()
    if not value:
        _fail(f"{label} is empty")
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            raw = decoder(value + "=" * (-len(value) % 4), validate=True)
            break
        except Exception:  # noqa: BLE001 - 两种 base64 变体都尝试
            raw = None
    if raw is None:
        _fail(f"{label} must be standard base64 of raw Ed25519 key bytes")
    return raw


def _read_key_material(label: str, path: str | None, env_name: str) -> str:
    if path and path.strip():
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return handle.read()
        except OSError as exc:
            _fail(f"read {label} file: {exc}")
    value = (os.environ.get(env_name) or "").strip()
    if not value:
        _fail(f"{label} is required via --private-key/--public-key or {env_name}")
    return value


def parse_private_key(text: str) -> PrivateKey:
    raw = _decode_key("private key", text)
    if len(raw) == 32:
        return PrivateKey(raw)
    if len(raw) == 64:
        seed = raw[:32]
        key = PrivateKey(seed)
        if key.public().raw != raw[32:]:
            _fail("private key public half does not match its seed")
        return key
    _fail("private key must decode to 32-byte seed or 64-byte Ed25519 private key")


def parse_public_key(text: str) -> PublicKey:
    raw = _decode_key("public key", text)
    if len(raw) != 32:
        _fail("public key must decode to 32 raw Ed25519 bytes")
    return PublicKey(raw)


def _public_raw(key: PrivateKey) -> bytes:
    return key.public().raw


def _load_private_key(path: str | None) -> PrivateKey:
    return parse_private_key(_read_key_material("private key", path, PRIVATE_KEY_ENV))


def _load_public_key(path: str | None, inline: str | None) -> PublicKey:
    if inline and inline.strip():
        return parse_public_key(inline.strip())
    return parse_public_key(_read_key_material("public key", path, PUBLIC_KEY_ENV))


def _write_key_file(path: str, contents: str, mode: int) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(contents + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(path, mode)


def cmd_gen_key(args: argparse.Namespace) -> None:
    private_path = (args.private_key or "").strip()
    if not private_path:
        _fail("gen-key requires --private-key <path>; refusing to write a private key to the terminal")
    if os.path.exists(private_path):
        _fail(f"refusing to overwrite existing private key file {private_path}")
    public_path = (args.public_key or "").strip()
    if public_path and os.path.exists(public_path):
        _fail(f"refusing to overwrite existing public key file {public_path}")
    key = PrivateKey(os.urandom(32))
    private_raw = key.seed
    public_text = base64.b64encode(_public_raw(key)).decode("ascii")
    _write_key_file(private_path, base64.b64encode(private_raw).decode("ascii"), 0o600)
    if public_path:
        _write_key_file(public_path, public_text, 0o644)
    print(f"public_key={public_text}")
    if public_path:
        print(f"public_key_file={public_path}")
    print(f"private_key_file={private_path}")


def cmd_public_key(args: argparse.Namespace) -> None:
    key = _load_private_key(args.private_key)
    print(base64.b64encode(_public_raw(key)).decode("ascii"))


# ── JSON 与信封 ───────────────────────────────────────────────────────────────

def _reject_constant(value: str):
    raise ValueError(f"invalid JSON constant {value}")


def strict_json(data: bytes):
    try:
        return json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        _fail(f"invalid JSON: {exc}")


def canonical_json(value, escape_html: bool = False) -> bytes:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    text = text.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    if escape_html:
        text = text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return text.encode("utf-8")


def _require_object(value, label: str) -> dict:
    if not isinstance(value, dict):
        _fail(f"{label} must be a JSON object")
    return value


def _check_keys(value: dict, allowed: set[str], label: str, required: set[str] | None = None) -> None:
    unknown = set(value) - allowed
    if unknown:
        _fail(f"{label} has unknown fields: {', '.join(sorted(unknown))}")
    missing = (required or set()) - set(value)
    if missing:
        _fail(f"{label} is missing fields: {', '.join(sorted(missing))}")


def _require_str(value, label: str) -> str:
    if not isinstance(value, str):
        _fail(f"{label} must be a string")
    return value


def _require_int(value, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        _fail(f"{label} must be an integer")
    return value


def _clean_https_url(raw: str, label: str) -> None:
    from urllib.parse import urlsplit
    value = (raw or "").strip()
    parts = urlsplit(value)
    if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or not parts.path or ".." in parts.path):
        _fail(f"url {raw!r} must be clean HTTPS")
    host = parts.hostname.lower()
    if host in ("example.com", "example.org", "example.net") or "owner-provided" in host or "placeholder" in host:
        _fail(f"placeholder download domain {parts.hostname}")


def _validate_asset_map(platforms: dict, schema: int, target_version: tuple[int, int, int]) -> None:
    for platform, asset in platforms.items():
        if platform not in PLATFORMS:
            _fail(f"unsupported platform {platform!r}")
        asset = _require_object(asset, f"platform {platform}")
        _check_keys(asset, {"url", "urls", "sha256", "size", "deltas"}, f"platform {platform}")
        urls = asset.get("urls") or []
        deltas = asset.get("deltas") or {}
        if schema == PAYLOAD_SCHEMA:
            if urls or deltas or not str(asset.get("url") or "").startswith("https://"):
                _fail(f"platform {platform} schema-1 url must be HTTPS without urls or deltas")
        else:
            if str(asset.get("url") or "").strip():
                _fail(f"platform {platform} schema-2 requires urls without legacy url")
            if not isinstance(urls, list) or not urls:
                _fail(f"platform {platform} schema-2 requires urls")
            _validate_url_list(f"platform {platform}", urls)
            if deltas:
                if not isinstance(deltas, dict):
                    _fail(f"platform {platform} deltas must be an object")
                for from_version, delta in deltas.items():
                    parsed = parse_stable_version(from_version)
                    if compare_versions(target_version, parsed) <= 0:
                        _fail(f"platform {platform} has invalid delta fromVersion {from_version}")
                    delta = _require_object(delta, f"platform {platform} delta {from_version}")
                    _check_keys(delta, {"urls", "sha256", "size"}, f"platform {platform} delta {from_version}",
                                {"urls", "sha256", "size"})
                    if not isinstance(delta["urls"], list) or not delta["urls"]:
                        _fail(f"platform {platform} delta {from_version} requires urls")
                    _validate_url_list(f"platform {platform} delta {from_version}", delta["urls"])
                    if len(_require_str(delta["sha256"], "delta sha256")) != 64 or _require_int(delta["size"], "delta size") <= 0:
                        _fail(f"platform {platform} delta {from_version} has invalid digest or size")
        sha = _require_str(asset.get("sha256", ""), f"platform {platform} sha256")
        if len(sha) != 64:
            _fail(f"platform {platform} sha256 must be 64 hex characters")
        if _require_int(asset.get("size"), f"platform {platform} size") <= 0:
            _fail(f"platform {platform} size must be positive")


def _validate_url_list(label: str, urls: list) -> None:
    seen = set()
    for url in urls:
        if not isinstance(url, str):
            _fail(f"{label} url must be a string")
        if url in seen:
            _fail(f"{label} has duplicate url {url}")
        seen.add(url)
        _clean_https_url(url, label)


def verify_envelope(data: bytes, public: PublicKey) -> dict:
    envelope = _require_object(strict_json(data), "envelope JSON")
    _check_keys(envelope, {"payload", "signature"}, "envelope JSON", {"payload", "signature"})
    try:
        payload_bytes = base64.b64decode(_require_str(envelope["payload"], "payload"), validate=True)
        signature = base64.b64decode(_require_str(envelope["signature"], "signature"), validate=True)
    except Exception:  # noqa: BLE001 - base64 解码失败统一报错
        _fail("envelope payload is not base64")
    try:
        public.verify(signature, payload_bytes)
    except SignatureError:
        _fail("updater signature verification failed")
    body = _require_object(strict_json(payload_bytes), "payload JSON")
    _check_keys(body, {"schema", "version", "commit", "notes", "platforms"},
                "payload JSON", {"schema", "version", "commit", "notes", "platforms"})
    schema = _require_int(body["schema"], "schema")
    if schema not in (PAYLOAD_SCHEMA, PAYLOAD_SCHEMA_V2):
        _fail(f"unsupported updater payload schema {schema}")
    version = parse_stable_version(_require_str(body["version"], "version"))
    parse_commit_sha(_require_str(body["commit"], "commit"))
    if not _require_str(body["notes"], "notes").strip():
        _fail("payload notes are empty")
    platforms = _require_object(body["platforms"], "platforms")
    if not platforms:
        _fail("payload has no platforms")
    _validate_asset_map(platforms, schema, version)
    return body


def verify_envelope_file(path: str, public: PublicKey) -> dict:
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        _fail(str(exc))
    return verify_envelope(data, public)


# ── 哈希与文件工具 ────────────────────────────────────────────────────────────

def file_sha256_and_size(path: str) -> tuple[str, int]:
    try:
        with open(path, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            if size <= 0:
                _fail(f"{path} is empty")
            digest = hashlib.sha256()
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
    except OSError as exc:
        _fail(str(exc))
    return digest.hexdigest(), size


def artifact_file_name(version: str, platform: str) -> str:
    return f"openDesign-{version}-{platform}.zip"


def delta_artifact_file_name(version: str, platform: str, from_version: str) -> str:
    return f"openDesign-{version}-{platform}-from-{from_version}.delta.zip"


# ── package ───────────────────────────────────────────────────────────────────

def _resolve_bundle_root(platform: str, input_path: str) -> tuple[str, str]:
    absolute = os.path.abspath(input_path)
    try:
        info = os.lstat(absolute)
    except OSError as exc:
        _fail(f"package input: {exc}")
    if stat.S_ISLNK(info.st_mode):
        _fail("package input must be a real directory, not a symlink")
    if not stat.S_ISDIR(info.st_mode):
        _fail("package input must be an Electron application directory")
    if platform.startswith("darwin-"):
        if os.path.basename(absolute) != MAC_BUNDLE:
            candidate = os.path.join(absolute, MAC_BUNDLE)
            try:
                candidate_info = os.lstat(candidate)
            except OSError:
                candidate_info = None
            if candidate_info is None or not stat.S_ISDIR(candidate_info.st_mode) or stat.S_ISLNK(candidate_info.st_mode):
                _fail(f"macOS package input must be {MAC_BUNDLE} or contain it")
            absolute = candidate
        return absolute, MAC_BUNDLE
    archive_root = WINDOWS_BUNDLE if platform == "windows-amd64" else LINUX_BUNDLE
    return absolute, archive_root


def _reject_user_data_dir(root: str) -> None:
    for marker in ("open_ai_canvas.db", ".settings-key", "local-model-config.json"):
        if os.path.exists(os.path.join(root, marker)):
            _fail(f"refusing to package user data directory {root}")
    slash = os.path.abspath(root).replace(os.sep, "/")
    if sys.platform == "darwin" and "/Application Support/openDesign" in slash and MAC_BUNDLE not in slash:
        _fail("refusing to package the macOS user data directory")
    if sys.platform == "win32" and "/appdata/roaming/opendesign" in slash.lower():
        _fail("refusing to package the Windows user data directory")


def _validate_electron_tree(root: str, platform: str) -> None:
    if platform.startswith("darwin-"):
        executable = os.path.join(root, *MAC_EXECUTABLE_REL.split("/"))
        resources = os.path.join(root, "Contents", "Resources")
        require_executable = True
    elif platform == "windows-amd64":
        executable = os.path.join(root, WINDOWS_EXECUTABLE)
        resources = os.path.join(root, RESOURCES_DIR)
        require_executable = False
    else:
        executable = os.path.join(root, LINUX_EXECUTABLE)
        resources = os.path.join(root, RESOURCES_DIR)
        require_executable = True
    try:
        info = os.lstat(executable)
    except OSError as exc:
        _fail(f"invalid Electron executable: {exc}")
    if (not stat.S_ISREG(info.st_mode) or info.st_size == 0
            or (require_executable and not info.st_mode & 0o111)):
        _fail("invalid Electron executable: must be a nonempty regular file")
    for name in (PYTHON_RUNTIME_DIR, WEB_DIR):
        path = os.path.join(resources, name)
        try:
            info = os.lstat(path)
        except OSError:
            _fail(f"missing Electron resource directory {name}")
        if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
            _fail(f"missing Electron resource directory {name}")


def _is_excluded_name(name: str) -> bool:
    base = os.path.basename(name)
    if base in (".env", ".settings-key", ".DS_Store", "Thumbs.db", ".git"):
        return True
    if base.startswith(".env.") or base.startswith("._"):
        return True
    if base == "opendesign-connection.json" or base.startswith(".opendesign-connection-"):
        return True
    return any(base.endswith(suffix) for suffix in (".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm"))


def _reject_unsafe_zip_name(name: str) -> None:
    value = (name or "").strip()
    if not value or value == "." or "\\" in value or value.startswith("/"):
        _fail(f"unsafe zip entry {name!r}")
    if ".." in value.split("/"):
        _fail(f"zip entry {name!r} contains ..")


def _within_root(root: str, candidate: str) -> bool:
    root = os.path.abspath(root)
    candidate = os.path.abspath(candidate)
    return candidate == root or candidate.startswith(root + os.sep)


def _lstat_deref(jail_root: str, abs_path: str) -> tuple[str, os.stat_result]:
    info = os.lstat(abs_path)
    if not stat.S_ISLNK(info.st_mode):
        return os.path.abspath(abs_path), info
    target = os.readlink(abs_path)
    if not os.path.isabs(target):
        target = os.path.join(os.path.dirname(abs_path), target)
    target = os.path.normpath(target)
    if not _within_root(jail_root, target):
        _fail(f"refusing symlink {abs_path}: path escapes package root")
    info = os.stat(abs_path)
    return target, info


def _zip_dir_info(name: str, mode: int) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name.rstrip("/") + "/", date_time=(1980, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = (((mode & 0o7777) | stat.S_IFDIR) << 16) | 0x10
    info.compress_type = zipfile.ZIP_STORED
    return info


def _zip_file_info(name: str, mode: int, compress_type: int = zipfile.ZIP_DEFLATED) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.create_system = 3
    info.external_attr = (mode & 0o7777) << 16
    info.compress_type = compress_type
    return info


def _add_tree(zf: zipfile.ZipFile, bundle_parent: str, abs_path: str, zip_name: str, visited: set[str]) -> None:
    abs_path = os.path.normpath(abs_path)
    resolved, info = _lstat_deref(bundle_parent, abs_path)
    if _is_excluded_name(abs_path):
        return
    zip_name = "/".join(part for part in zip_name.split("/") if part)
    _reject_unsafe_zip_name(zip_name)
    if stat.S_ISDIR(info.st_mode):
        real = os.path.realpath(abs_path)
        if real in visited:
            return
        visited.add(real)
        zf.writestr(_zip_dir_info(zip_name, info.st_mode), b"")
        for entry in sorted(os.listdir(resolved)):
            _add_tree(zf, bundle_parent, os.path.join(abs_path, entry), zip_name + "/" + entry, visited)
        return
    if not stat.S_ISREG(info.st_mode):
        _fail(f"unsupported file type for {abs_path}")
    with open(resolved, "rb") as handle:
        zf.writestr(_zip_file_info(zip_name, info.st_mode), handle.read())


def _entry_unix_mode(info: zipfile.ZipInfo) -> int:
    return (info.external_attr >> 16) & 0xFFFF if info.create_system == 3 else 0


def _entry_is_symlink(info: zipfile.ZipInfo) -> bool:
    unix_mode = _entry_unix_mode(info)
    return (unix_mode & 0o170000) == 0o120000


def _entry_is_dir(info: zipfile.ZipInfo) -> bool:
    if info.is_dir():
        return True
    return (_entry_unix_mode(info) & 0o170000) == 0o040000


def _archive_contract(platform: str) -> tuple[str, str]:
    if platform.startswith("darwin-"):
        return MAC_BUNDLE, MAC_EXECUTABLE_REL
    if platform == "windows-amd64":
        return WINDOWS_BUNDLE, WINDOWS_EXECUTABLE
    return LINUX_BUNDLE, LINUX_EXECUTABLE


def validate_archive(platform: str, zip_path: str) -> None:
    if platform not in PLATFORMS:
        _fail(f"unsupported platform {platform!r}")
    root_name, executable = _archive_contract(platform)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
    except (OSError, zipfile.BadZipFile) as exc:
        _fail(f"invalid archive: {exc}")
    if not infos:
        _fail("packaged zip is empty")
    found = {"executable": False, "python-runtime/": False, "web/": False}
    for info in infos:
        name = info.filename
        _reject_unsafe_zip_name(name.rstrip("/"))
        if name != root_name + "/" and not name.startswith(root_name + "/"):
            _fail(f"archive contains files outside {root_name}: {name}")
        if _entry_is_symlink(info):
            _fail(f"archive must materialize regular files and directories: {name}")
        unix_type = _entry_unix_mode(info) & 0o170000
        if unix_type not in (0, 0o040000, 0o100000):
            _fail(f"archive must materialize regular files and directories: {name}")
        if _is_excluded_name(name.rstrip("/")) or "open_ai_canvas.db" in name:
            _fail(f"archive contains secret or user data: {name}")
        rel = name[len(root_name) + 1:]
        if rel == executable:
            if (_entry_is_dir(info) or info.file_size == 0
                    or (platform != "windows-amd64" and not (_entry_unix_mode(info) & 0o111))):
                _fail(f"Electron executable is invalid: {name}")
            found["executable"] = True
        haystack = "/" + name
        for resource in ("python-runtime/", "web/"):
            if "/" + resource in haystack:
                found[resource] = True
    if not found["executable"] or not found["python-runtime/"] or not found["web/"]:
        _fail(f"archive is missing executable or Electron resources under {root_name}")


def cmd_package(args: argparse.Namespace) -> None:
    platform = (args.platform or "").strip()
    if platform not in PLATFORMS:
        _fail("unsupported platform" if platform else "platform is required")
    if not (args.input or "").strip() or not (args.output or "").strip():
        _fail("package requires --input and --output")
    root, archive_root = _resolve_bundle_root(platform, args.input)
    _reject_user_data_dir(root)
    _validate_electron_tree(root, platform)
    output = os.path.abspath(args.output)
    os.makedirs(os.path.dirname(output), exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".opendesign-update-", suffix=".zip", dir=os.path.dirname(output))
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp_name, "w", allowZip64=True) as zf:
            _add_tree(zf, root, root, archive_root, set())
        validate_archive(platform, tmp_name)
        os.replace(tmp_name, output)
    finally:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
    digest, size = file_sha256_and_size(output)
    print(f"path={args.output}")
    print(f"sha256={digest}")
    print(f"size={size}")


# ── 增量 delta ────────────────────────────────────────────────────────────────

def _sanitize_zip_name(name: str) -> tuple[str, bool]:
    value = (name or "").strip()
    if not value or "\x00" in value or "\\" in value or value.startswith("/") or value.startswith("//"):
        _fail("invalid archive entry name")
    if len(value) >= 2 and value[1] == ":":
        _fail("invalid archive entry name")
    dir_entry = value.endswith("/")
    trimmed = value.rstrip("/")
    cleaned = os.path.normpath(trimmed).replace(os.sep, "/")
    if cleaned != trimmed or cleaned in (".", "..") or cleaned.startswith("../"):
        _fail("invalid archive entry name")
    for part in cleaned.split("/"):
        if not part or part in (".", "..") or any(ch in ZIP_UNSAFE_CHARS for ch in part) \
                or part.rstrip(". ") != part or part.split(".")[0].upper() in WINDOWS_RESERVED:
            _fail("invalid archive entry name")
    return cleaned, dir_entry


def _index_archive_entries(zip_path: str) -> tuple[list[dict], dict[str, dict]]:
    try:
        zf = zipfile.ZipFile(zip_path)
    except (OSError, zipfile.BadZipFile):
        _fail("invalid archive")
    with zf:
        infos = zf.infolist()
        if not infos or len(infos) > MAX_ZIP_FILES:
            _fail("invalid archive")
        seen: set[str] = set()
        entries: list[dict] = []
        by_path: dict[str, dict] = {}
        total = 0
        for info in infos:
            rel, dir_only = _sanitize_zip_name(info.filename)
            key = rel.lower()
            if key in seen:
                _fail("invalid archive")
            seen.add(key)
            if _entry_is_symlink(info):
                _fail("invalid archive")
            is_dir = dir_only or _entry_is_dir(info)
            mode = _entry_unix_mode(info) & 0o777
            if is_dir:
                entry = {"rel": rel, "dir_only": True, "mode": mode or 0o755}
                entries.append(entry)
                by_path[rel] = entry
                continue
            if not mode:
                mode = 0o644
            if info.file_size > MAX_ZIP_ENTRY or total + info.file_size > MAX_ZIP_TOTAL:
                _fail("invalid archive")
            total += info.file_size
            with zf.open(info) as handle:
                digest = hashlib.sha256()
                size = 0
                while chunk := handle.read(1024 * 1024):
                    digest.update(chunk)
                    size += len(chunk)
            if size != info.file_size:
                _fail("invalid archive")
            entry = {"rel": rel, "dir_only": False, "mode": mode, "size": size, "sha256": digest.hexdigest()}
            entries.append(entry)
            by_path[rel] = entry
        return entries, by_path


def _read_zip_entry_bytes(zf: zipfile.ZipFile, rel: str, expected_size: int) -> bytes:
    for info in zf.infolist():
        try:
            clean, dir_only = _sanitize_zip_name(info.filename)
        except ToolError:
            continue
        if dir_only or clean != rel:
            continue
        with zf.open(info) as handle:
            data = handle.read(expected_size + 1)
        if len(data) != expected_size:
            _fail("invalid archive")
        return data
    _fail("invalid archive")


def build_binary_patch(old: bytes, new: bytes) -> bytes:
    """生成合法 BTDELTA1 补丁。

    相比旧实现的近似块匹配，这里用「公共前缀 + 字面中段 + 公共后缀」的
    等价控制流：结果格式完全一致、客户端可解，但压缩率取决于中段大小。
    """
    if len(old) > MAX_ZIP_ENTRY or len(new) > MAX_ZIP_ENTRY:
        _fail("invalid archive")
    limit = min(len(old), len(new))
    prefix = 0
    block = 64 * 1024
    while prefix + block <= limit and old[prefix:prefix + block] == new[prefix:prefix + block]:
        prefix += block
    while prefix < limit and old[prefix] == new[prefix]:
        prefix += 1
    suffix = 0
    max_suffix = limit - prefix
    while suffix + block <= max_suffix and old[len(old) - suffix - block:len(old) - suffix] == new[len(new) - suffix - block:len(new) - suffix]:
        suffix += block
    while suffix < max_suffix and old[len(old) - 1 - suffix] == new[len(new) - 1 - suffix]:
        suffix += 1
    middle = new[prefix:len(new) - suffix]
    controls: list[list[int]] = []
    if prefix:
        controls.append([prefix, 0, 0])
    if middle:
        controls.append([0, len(middle), 0])
    if suffix:
        desired_old_pos = len(old) - suffix
        if controls:
            controls[-1][2] += desired_old_pos - prefix
        else:
            controls.append([0, 0, desired_old_pos])
        controls.append([suffix, 0, 0])
    if not controls:
        controls.append([0, 0, 0])
    control_bytes = b"".join(struct.pack("<IIQ", add, extra, seek) for add, extra, seek in controls)
    diff_bytes = b"\x00" * (prefix + suffix)
    compressor = zlib.compressobj(6, zlib.DEFLATED, -15)
    body = compressor.compress(control_bytes + diff_bytes + middle) + compressor.flush()
    return PATCH_MAGIC + struct.pack("<QQ", len(new), len(controls)) + body


def _apply_binary_patch(old: bytes, patch: bytes) -> bytes:
    if len(patch) < PATCH_HEADER or patch[:8] != PATCH_MAGIC:
        _fail("invalid binary patch header")
    new_size, controls_count = struct.unpack_from("<QQ", patch, 8)
    if new_size > MAX_ZIP_ENTRY or controls_count > MAX_PATCH_CONTROLS or controls_count > new_size + 1:
        _fail("binary patch header exceeds limits")
    try:
        decompressor = zlib.decompressobj(wbits=-15)
        raw_size = controls_count * 16 + new_size
        raw = decompressor.decompress(patch[PATCH_HEADER:], raw_size + 1)
    except zlib.error:
        _fail("invalid binary patch stream")
    if len(raw) != raw_size or not decompressor.eof or decompressor.unused_data:
        _fail("invalid binary patch stream")
    controls = [struct.unpack_from("<IIQ", raw, index * 16) for index in range(controls_count)]
    diff_size = sum(control[0] for control in controls)
    extra_size = sum(control[1] for control in controls)
    if diff_size + extra_size != new_size:
        _fail("patch control lengths do not match target size")
    diff_pos = controls_count * 16
    extra_pos = diff_pos + diff_size
    output = bytearray()
    old_pos = 0
    for add, extra, seek in controls:
        if add:
            if old_pos < 0 or old_pos + add > len(old):
                _fail("patch add range out of bounds")
            source = old[old_pos:old_pos + add]
            output.extend((source[index] + raw[diff_pos + index]) & 0xFF for index in range(add))
            diff_pos += add
            old_pos += add
        if extra:
            output.extend(raw[extra_pos:extra_pos + extra])
            extra_pos += extra
        old_pos += seek
    if len(output) != new_size:
        _fail("incomplete binary patch output")
    return bytes(output)


def _extract_secure(zip_path: str, dest: str) -> None:
    os.makedirs(dest, mode=0o700, exist_ok=True)
    root = os.path.abspath(dest)
    seen: set[str] = set()
    created: set[str] = set()
    with zipfile.ZipFile(zip_path) as zf:
        infos = zf.infolist()
        if not infos or len(infos) > MAX_ZIP_FILES:
            _fail("invalid archive")
        total = 0
        for info in infos:
            rel, dir_only = _sanitize_zip_name(info.filename)
            key = rel.lower()
            if key in seen or _entry_is_symlink(info):
                _fail("invalid archive")
            seen.add(key)
            target = os.path.abspath(os.path.join(root, *rel.split("/")))
            if not _within_root(root, target):
                _fail("invalid archive")
            if dir_only or _entry_is_dir(info):
                os.makedirs(target, mode=0o755, exist_ok=True)
                created.add(target)
                continue
            if info.file_size > MAX_ZIP_ENTRY or total + info.file_size > MAX_ZIP_TOTAL:
                _fail("invalid archive")
            total += info.file_size
            os.makedirs(os.path.dirname(target), mode=0o755, exist_ok=True)
            mode = (_entry_unix_mode(info) & 0o777) or 0o644
            with zf.open(info) as source, open(target, "wb") as sink:
                while chunk := source.read(1024 * 1024):
                    sink.write(chunk)
            os.chmod(target, mode)


def _delta_target_container(target_path: str, platform: str) -> tuple[str, str]:
    absolute = os.path.abspath(target_path)
    if platform.startswith("darwin-"):
        if os.path.basename(absolute) != MAC_BUNDLE:
            _fail("invalid macOS target path")
        return os.path.dirname(absolute), absolute
    if platform == "linux-amd64":
        if os.path.basename(absolute) != LINUX_BUNDLE:
            _fail("invalid Linux target path")
        return os.path.dirname(absolute), absolute
    if os.path.basename(absolute).lower() != WINDOWS_EXECUTABLE.lower():
        _fail("invalid Windows target path")
    return os.path.dirname(absolute), os.path.dirname(absolute)


def _extracted_target_path(extracted_root: str, platform: str) -> str:
    if platform.startswith("darwin-"):
        return os.path.join(extracted_root, MAC_BUNDLE)
    if platform == "linux-amd64":
        return os.path.join(extracted_root, LINUX_BUNDLE)
    return os.path.join(extracted_root, WINDOWS_EXECUTABLE)


def _apply_delta_zip(delta_zip: str, from_target: str, platform: str, dest: str) -> None:
    os.makedirs(dest, mode=0o700, exist_ok=True)
    root = os.path.abspath(dest)
    container, _ = _delta_target_container(from_target, platform)
    with zipfile.ZipFile(delta_zip) as zf:
        manifest = _parse_delta_manifest_reader(zf, platform, "", "")
        zip_files: dict[str, zipfile.ZipInfo] = {}
        for info in zf.infolist():
            clean, dir_only = _sanitize_zip_name(info.filename)
            if not dir_only:
                zip_files[clean] = info
        for entry in manifest["entries"]:
            target = os.path.abspath(os.path.join(root, *entry["path"].split("/")))
            if not _within_root(root, target):
                _fail("invalid archive")
            if entry["op"] == "dir":
                os.makedirs(target, mode=0o755, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), mode=0o755, exist_ok=True)
            mode = (entry.get("mode") or 0o644) & 0o777
            if entry["op"] == "copy":
                source = os.path.join(container, *entry["path"].split("/"))
                with open(source, "rb") as handle:
                    data = handle.read()
            elif entry["op"] == "replace":
                info = zip_files.get(DELTA_FILES_PREFIX + entry["path"])
                if info is None:
                    _fail("invalid archive")
                with zf.open(info) as handle:
                    data = handle.read(MAX_ZIP_ENTRY + 1)
            else:
                info = zip_files.get(DELTA_PATCHES_PREFIX + entry["path"] + DELTA_PATCH_SUFFIX)
                if info is None:
                    _fail("invalid archive")
                with zf.open(info) as handle:
                    patch = handle.read(MAX_ZIP_ENTRY + 1)
                with open(os.path.join(container, *entry["path"].split("/")), "rb") as handle:
                    data = _apply_binary_patch(handle.read(), patch)
            if len(data) != entry["size"] or hashlib.sha256(data).hexdigest().lower() != entry["sha256"].lower():
                _fail(f"tampered delta payload for {entry['path']}")
            with open(target, "wb") as handle:
                handle.write(data)
            os.chmod(target, mode)


def _delta_entry_keys(value: dict, label: str) -> None:
    _check_keys(value, {"path", "mode", "op", "size", "sha256", "fromSize", "fromSha256",
                        "patchSize", "patchSha256"}, label, {"path", "mode", "op"})


def _parse_delta_manifest_reader(zf: zipfile.ZipFile, platform: str, from_version: str, to_version: str) -> dict:
    infos = zf.infolist()
    if not infos or len(infos) > MAX_ZIP_FILES:
        _fail("invalid delta archive")
    zip_files: dict[str, zipfile.ZipInfo] = {}
    for info in infos:
        clean, dir_only = _sanitize_zip_name(info.filename)
        if dir_only or _entry_is_symlink(info) or clean in zip_files:
            _fail("invalid delta archive")
        zip_files[clean] = info
    manifest_info = zip_files.get(DELTA_MANIFEST_NAME)
    if manifest_info is None or manifest_info.file_size > 16 * 1024 * 1024:
        _fail("invalid delta archive")
    with zf.open(manifest_info) as handle:
        manifest_bytes = handle.read(manifest_info.file_size + 1)
    if len(manifest_bytes) != manifest_info.file_size:
        _fail("invalid delta archive")
    manifest = _require_object(strict_json(manifest_bytes), "delta manifest")
    _check_keys(manifest, {"schema", "fromVersion", "toVersion", "platform", "toSha256", "toSize", "entries"},
                "delta manifest", {"schema", "fromVersion", "toVersion", "platform", "toSha256", "toSize", "entries"})
    if _require_int(manifest["schema"], "schema") != DELTA_SCHEMA:
        _fail("invalid delta archive")
    if _require_str(manifest["platform"], "platform") != platform:
        _fail("invalid delta archive")
    entries = manifest["entries"]
    if not isinstance(entries, list) or not entries or len(entries) > MAX_ZIP_FILES:
        _fail("invalid delta archive")
    to_size = _require_int(manifest["toSize"], "toSize")
    if to_size <= 0 or not SHA256_TEXT_RE.fullmatch(_require_str(manifest["toSha256"], "toSha256")):
        _fail("invalid delta archive")
    manifest_from = parse_stable_version(_require_str(manifest["fromVersion"], "fromVersion"))
    manifest_to = parse_stable_version(_require_str(manifest["toVersion"], "toVersion"))
    if from_version and _require_str(manifest["fromVersion"], "fromVersion") != from_version:
        _fail("invalid delta archive")
    if to_version and _require_str(manifest["toVersion"], "toVersion") != to_version:
        _fail("invalid delta archive")
    if compare_versions(manifest_to, manifest_from) <= 0:
        _fail("invalid delta archive")
    seen: set[str] = set()
    total = 0
    for entry in entries:
        entry = _require_object(entry, "delta entry")
        _delta_entry_keys(entry, "delta entry")
        path = _require_str(entry["path"], "entry path")
        clean, dir_only = _sanitize_zip_name(path)
        if dir_only or clean != path or clean.lower() in seen:
            _fail("invalid delta archive")
        seen.add(clean.lower())
        _require_int(entry["mode"], "entry mode")
        op = _require_str(entry["op"], "entry op")
        if op == "dir":
            if any(entry.get(field) for field in ("size", "sha256", "fromSize", "fromSha256", "patchSize", "patchSha256")):
                _fail("invalid delta archive")
            continue
        size = _require_int(entry.get("size", 0), "entry size")
        sha_text = _require_str(entry.get("sha256", ""), "entry sha256")
        if size < 0 or size > MAX_ZIP_ENTRY or not SHA256_TEXT_RE.fullmatch(sha_text):
            _fail("invalid delta archive")
        if total + size > MAX_ZIP_TOTAL:
            _fail("invalid delta archive")
        total += size
        if op == "copy":
            if any(entry.get(field) for field in ("fromSize", "fromSha256", "patchSize", "patchSha256")):
                _fail("invalid delta archive")
        elif op == "replace":
            info = zip_files.get(DELTA_FILES_PREFIX + path)
            if info is None or info.file_size != size:
                _fail("invalid delta archive")
        elif op == "patch":
            from_size = _require_int(entry.get("fromSize", 0), "fromSize")
            patch_size = _require_int(entry.get("patchSize", 0), "patchSize")
            from_sha = _require_str(entry.get("fromSha256", ""), "fromSha256")
            patch_sha = _require_str(entry.get("patchSha256", ""), "patchSha256")
            if (from_size <= 0 or from_size > MAX_ZIP_ENTRY or patch_size <= 0 or patch_size > MAX_ZIP_ENTRY
                    or not SHA256_TEXT_RE.fullmatch(from_sha) or not SHA256_TEXT_RE.fullmatch(patch_sha)):
                _fail("invalid delta archive")
            info = zip_files.get(DELTA_PATCHES_PREFIX + path + DELTA_PATCH_SUFFIX)
            if info is None or info.file_size != patch_size:
                _fail("invalid delta archive")
        else:
            _fail("invalid delta archive")
    return manifest


def _verify_delta_digests(zf: zipfile.ZipFile, manifest: dict) -> None:
    infos = {_sanitize_zip_name(info.filename)[0]: info for info in zf.infolist()}
    for entry in manifest["entries"]:
        if entry["op"] == "replace":
            name = DELTA_FILES_PREFIX + entry["path"]
            expected_size, expected_sha = entry["size"], entry["sha256"]
        elif entry["op"] == "patch":
            name = DELTA_PATCHES_PREFIX + entry["path"] + DELTA_PATCH_SUFFIX
            expected_size, expected_sha = entry["patchSize"], entry["patchSha256"]
        else:
            continue
        info = infos.get(name)
        if info is None or info.file_size != expected_size:
            _fail("invalid delta archive")
        with zf.open(info) as handle:
            digest = hashlib.sha256()
            size = 0
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
                size += len(chunk)
        if size != expected_size or digest.hexdigest().lower() != expected_sha.lower():
            _fail("tampered delta payload")


def build_delta_zip(platform: str, from_version: str, to_version: str,
                    from_zip: str, to_zip: str, output: str) -> None:
    if platform not in PLATFORMS:
        _fail("unsupported platform")
    parsed_from = parse_stable_version(from_version)
    parsed_to = parse_stable_version(to_version)
    if compare_versions(parsed_to, parsed_from) <= 0:
        _fail(f"fromVersion {from_version!r} must be an older stable version than toVersion {to_version!r}")
    from_list, from_map = _index_archive_entries(from_zip)
    to_list, _ = _index_archive_entries(to_zip)
    non_empty_dirs = set()
    for item in to_list:
        parent = os.path.dirname(item["rel"])
        while parent and parent not in (".", "/"):
            non_empty_dirs.add(parent)
            parent = os.path.dirname(parent)
    os.makedirs(os.path.dirname(os.path.abspath(output)), exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".opendesign-delta-", suffix=".zip", dir=os.path.dirname(os.path.abspath(output)))
    os.close(fd)
    entries: list[dict] = []
    try:
        with zipfile.ZipFile(tmp_name, "w", allowZip64=True) as out_zip, \
                zipfile.ZipFile(from_zip) as from_zip_file, zipfile.ZipFile(to_zip) as to_zip_file:
            for item in to_list:
                if item["dir_only"]:
                    if item["rel"] not in non_empty_dirs:
                        entries.append({"path": item["rel"], "mode": item["mode"], "op": "dir"})
                    continue
                previous = from_map.get(item["rel"])
                patched = False
                if previous and not previous["dir_only"]:
                    if previous["size"] == item["size"] and previous["sha256"].lower() == item["sha256"].lower():
                        entries.append({"path": item["rel"], "mode": item["mode"], "op": "copy",
                                        "size": item["size"], "sha256": item["sha256"]})
                        continue
                    if previous["size"] >= MIN_PATCH_INPUT and item["size"] >= MIN_PATCH_INPUT:
                        old_bytes = _read_zip_entry_bytes(from_zip_file, item["rel"], previous["size"])
                        new_bytes = _read_zip_entry_bytes(to_zip_file, item["rel"], item["size"])
                        patch = build_binary_patch(old_bytes, new_bytes)
                        if len(patch) < item["size"] * 4 // 5:
                            out_zip.writestr(_zip_file_info(DELTA_PATCHES_PREFIX + item["rel"] + DELTA_PATCH_SUFFIX,
                                                            0o644, zipfile.ZIP_STORED), patch)
                            entries.append({"path": item["rel"], "mode": item["mode"], "op": "patch",
                                            "size": item["size"], "sha256": item["sha256"],
                                            "fromSize": previous["size"], "fromSha256": previous["sha256"],
                                            "patchSize": len(patch),
                                            "patchSha256": hashlib.sha256(patch).hexdigest()})
                            patched = True
                if patched:
                    continue
                new_bytes = _read_zip_entry_bytes(to_zip_file, item["rel"], item["size"])
                out_zip.writestr(_zip_file_info(DELTA_FILES_PREFIX + item["rel"], item["mode"]), new_bytes)
                entries.append({"path": item["rel"], "mode": item["mode"], "op": "replace",
                                "size": item["size"], "sha256": item["sha256"]})
            entries.sort(key=lambda entry: entry["path"])
            to_sha, to_size = file_sha256_and_size(to_zip)
            manifest = {"schema": DELTA_SCHEMA, "fromVersion": from_version, "toVersion": to_version,
                        "platform": platform, "toSha256": to_sha, "toSize": to_size, "entries": entries}
            out_zip.writestr(_zip_file_info(DELTA_MANIFEST_NAME, 0o644), canonical_json(manifest, escape_html=True))
        _self_verify_delta(tmp_name, from_zip, to_list, platform, from_version, to_version)
        os.replace(tmp_name, output)
    finally:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)


def _self_verify_delta(delta_zip: str, from_zip: str, expected: list[dict], platform: str,
                       from_version: str, to_version: str) -> None:
    with tempfile.TemporaryDirectory(prefix="opendesign-delta-verify-") as work:
        from_root = os.path.join(work, "from")
        _extract_secure(from_zip, from_root)
        target = _extracted_target_path(from_root, platform)
        reconstructed = os.path.join(work, "reconstructed")
        _apply_delta_zip(delta_zip, target, platform, reconstructed)
        expected_files = {item["rel"]: item for item in expected if not item["dir_only"]}
        actual: dict[str, tuple[int, str]] = {}
        for dirpath, _dirnames, filenames in os.walk(reconstructed):
            for name in filenames:
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, reconstructed).replace(os.sep, "/")
                digest, size = file_sha256_and_size(full)
                actual[rel] = (size, digest)
        if set(actual) != set(expected_files):
            _fail("reconstructed file set does not match target archive")
        for rel, item in expected_files.items():
            size, digest = actual[rel]
            if size != item["size"] or digest.lower() != item["sha256"].lower():
                _fail(f"reconstructed file mismatch for {rel}")


def cmd_build_delta(args: argparse.Namespace) -> None:
    platform = (args.platform or "").strip()
    if platform not in PLATFORMS:
        _fail("unsupported platform" if platform else "platform is required")
    parsed_from = parse_stable_version(args.from_version or "")
    parsed_to = parse_stable_version(args.to_version or "")
    if compare_versions(parsed_to, parsed_from) <= 0:
        _fail(f"--to-version {format_version(parsed_to)} must be newer than --from-version {format_version(parsed_from)}")
    if not (args.from_zip or "").strip() or not (args.to_zip or "").strip() or not (args.output or "").strip():
        _fail("build-delta requires --from-zip, --to-zip, and --output")
    try:
        validate_archive(platform, args.to_zip)
    except ToolError as exc:
        _fail(f"--to-zip: {exc}")
    expected = delta_artifact_file_name(format_version(parsed_to), platform, format_version(parsed_from))
    if os.path.basename(args.output) != expected:
        _fail(f"delta output must be named {expected}")
    build_delta_zip(platform, format_version(parsed_from), format_version(parsed_to),
                    args.from_zip, args.to_zip, args.output)
    digest, size = file_sha256_and_size(args.output)
    print(f"path={args.output}")
    print(f"sha256={digest}")
    print(f"size={size}")


def cmd_verify_delta(args: argparse.Namespace) -> None:
    platform = (args.platform or "").strip()
    if platform not in PLATFORMS:
        _fail("unsupported platform" if platform else "platform is required")
    if not (args.input or "").strip():
        _fail("verify-delta requires --input")
    try:
        with zipfile.ZipFile(args.input) as zf:
            manifest = _parse_delta_manifest_reader(zf, platform,
                                                    (args.from_version or "").strip(), (args.to_version or "").strip())
            _verify_delta_digests(zf, manifest)
    except (OSError, zipfile.BadZipFile):
        _fail("invalid delta archive")
    print(f"from={manifest['fromVersion']}")
    print(f"to={manifest['toVersion']}")
    print(f"platform={manifest['platform']}")
    print(f"entries={len(manifest['entries'])}")


# ── sign / verify ─────────────────────────────────────────────────────────────

def _parse_asset_flags(values: list[str]) -> dict[str, str]:
    assets: dict[str, str] = {}
    for value in values:
        platform, sep, path = value.partition("=")
        if not sep or not platform.strip() or not path.strip():
            _fail("--asset must be platform=path")
        platform = platform.strip()
        if platform in assets:
            _fail(f"duplicate --asset for {platform}")
        assets[platform] = path.strip()
    return assets


def _parse_delta_flags(values: list[str]) -> dict[str, dict[str, str]]:
    deltas: dict[str, dict[str, str]] = {}
    for value in values:
        first = value.find("=")
        second = value.find("=", first + 1) if first >= 0 else -1
        if first <= 0 or second <= 0:
            _fail("--delta must be platform=fromVersion=path")
        platform = value[:first].strip()
        from_version = value[first + 1:second].strip()
        path = value[second + 1:].strip()
        if not platform or not from_version or not path:
            _fail("--delta must be platform=fromVersion=path")
        platform_deltas = deltas.setdefault(platform, {})
        if from_version in platform_deltas:
            _fail(f"duplicate --delta for {platform} {from_version}")
        platform_deltas[from_version] = path
    return deltas


def _build_schema_urls(version: str, name: str, download_base: str, domestic_base: str) -> list[str]:
    if not download_base.startswith("https://"):
        _fail("download base must be HTTPS")
    urls = []
    if domestic_base:
        if not domestic_base.startswith("https://"):
            _fail("domestic download base must be HTTPS")
        urls.append(f"{domestic_base}/{version}/{name}")
    urls.append(f"{download_base}/{version}/{name}")
    for url in urls:
        _clean_https_url(url, "download url")
    return urls


def _build_platform_assets(schema: int, version: str, download_base: str, domestic_base: str,
                           assets: dict[str, str]) -> dict[str, dict]:
    if not assets:
        _fail("sign requires at least one --asset platform=path")
    if not download_base.startswith("https://"):
        _fail("download base must be HTTPS")
    built: dict[str, dict] = {}
    for platform, path in assets.items():
        if platform not in PLATFORMS:
            _fail(f"unsupported platform {platform!r}")
        validate_archive(platform, path)
        digest, size = file_sha256_and_size(path)
        name = artifact_file_name(version, platform)
        if os.path.basename(path) != name:
            _fail(f"{platform} artifact must be named {name}")
        if schema == PAYLOAD_SCHEMA_V2:
            built[platform] = {"urls": _build_schema_urls(version, name, download_base, domestic_base),
                               "sha256": digest, "size": size}
        else:
            built[platform] = {"url": f"{download_base}/{version}/{name}", "sha256": digest, "size": size}
    return built


def _resolve_notes(inline: str, notes_file: str, changelog: str, version: str) -> str:
    if (inline or "").strip():
        return inline.strip()
    if (notes_file or "").strip():
        try:
            with open(notes_file, "r", encoding="utf-8") as handle:
                notes = handle.read().strip()
        except OSError as exc:
            _fail(f"read notes file: {exc}")
        if not notes:
            _fail("notes file is empty")
        return notes
    if (changelog or "").strip():
        return extract_changelog_notes(changelog, version)
    _fail("sign requires --notes, --notes-file, or --changelog")


def _attach_delta_assets(version: str, download_base: str, domestic_base: str,
                         built: dict[str, dict], deltas: dict[str, dict[str, str]]) -> None:
    if not deltas:
        return
    target = parse_stable_version(version)
    for platform, by_from in deltas.items():
        asset = built.get(platform)
        if asset is None:
            _fail(f"--delta specified for unknown or missing platform {platform}")
        target_deltas: dict[str, dict] = asset.get("deltas") or {}
        for from_version, path in by_from.items():
            parsed_from = parse_stable_version(from_version)
            if compare_versions(target, parsed_from) <= 0:
                _fail(f"{platform}: invalid delta fromVersion {from_version} for release {version}")
            expected = delta_artifact_file_name(version, platform, format_version(parsed_from))
            if os.path.basename(path) != expected:
                _fail(f"{platform} delta artifact must be named {expected}")
            try:
                with zipfile.ZipFile(path) as zf:
                    manifest = _parse_delta_manifest_reader(zf, platform, format_version(parsed_from), version)
                    _verify_delta_digests(zf, manifest)
            except (OSError, zipfile.BadZipFile):
                _fail(f"{platform} delta ({from_version} -> {version}): invalid delta archive")
            except ToolError as exc:
                _fail(f"{platform} delta ({from_version} -> {version}): {exc}")
            if manifest["toSize"] != asset["size"] or manifest["toSha256"].lower() != asset["sha256"].lower():
                _fail(f"{platform} delta ({from_version} -> {version}): target zip digest/size in delta manifest "
                      "does not match full platform zip")
            digest, size = file_sha256_and_size(path)
            target_deltas[format_version(parsed_from)] = {
                "urls": _build_schema_urls(version, expected, download_base, domestic_base),
                "sha256": digest, "size": size}
        if target_deltas:
            asset["deltas"] = target_deltas


def cmd_sign(args: argparse.Namespace) -> None:
    schema = args.schema
    if schema not in (PAYLOAD_SCHEMA, PAYLOAD_SCHEMA_V2):
        _fail(f"unsupported --schema {schema} (must be 1 or 2)")
    domestic_base = (args.domestic_download_base or "").strip().rstrip("/")
    download_base = (args.download_base or "").strip().rstrip("/")
    if schema == PAYLOAD_SCHEMA and domestic_base:
        _fail("--domestic-download-base requires --schema 2")
    assets = _parse_asset_flags(args.asset or [])
    deltas = _parse_delta_flags(args.delta or [])
    if schema == PAYLOAD_SCHEMA and deltas:
        _fail("--delta requires --schema 2")
    private = _load_private_key(args.private_key)
    derived_public_raw = _public_raw(private)
    if (args.expect_public_key or "").strip():
        expected = parse_public_key(args.expect_public_key.strip())
        if expected.raw != derived_public_raw:
            _fail("private key does not match --expect-public-key")
    required_platforms: list[str] = []
    for part in (args.require_platforms or "").split(","):
        platform = part.strip()
        if platform and platform not in required_platforms:
            required_platforms.append(platform)
    for platform in required_platforms:
        if platform not in PLATFORMS:
            _fail(f"unsupported platform {platform!r}")

    if (args.from_envelope or "").strip():
        if schema != PAYLOAD_SCHEMA_V2:
            _fail("--from-envelope requires --schema 2")
        if assets:
            _fail("--from-envelope cannot be combined with --asset")
        source_public = PublicKey(derived_public_raw)
        try:
            source = verify_envelope_file(args.from_envelope, source_public)
        except ToolError as exc:
            _fail(f"verify --from-envelope: {exc}")
        if (args.version or "").strip() and args.version.strip() != source["version"]:
            _fail(f"--version {args.version} does not match source envelope version {source['version']}")
        if (args.commit or "").strip() and args.commit.strip().lower() != source["commit"].lower():
            _fail("--commit does not match source envelope commit")
        built: dict[str, dict] = {}
        for platform, asset in source["platforms"].items():
            if platform not in PLATFORMS:
                _fail(f"unsupported platform {platform!r}")
            name = artifact_file_name(source["version"], platform)
            urls = _build_schema_urls(source["version"], name, download_base, domestic_base)
            deltas_built = {}
            for from_version, delta in (asset.get("deltas") or {}).items():
                delta_name = delta_artifact_file_name(source["version"], platform, from_version)
                deltas_built[from_version] = {
                    "urls": _build_schema_urls(source["version"], delta_name, download_base, domestic_base),
                    "sha256": delta["sha256"], "size": delta["size"]}
            entry = {"urls": urls, "sha256": asset["sha256"], "size": asset["size"]}
            if deltas_built:
                entry["deltas"] = deltas_built
            built[platform] = entry
        body = {"schema": PAYLOAD_SCHEMA_V2, "version": source["version"], "commit": source["commit"],
                "notes": source["notes"], "platforms": built}
    else:
        version = parse_stable_version(args.version or "")
        commit = parse_commit_sha(args.commit or "")
        notes = _resolve_notes(args.notes or "", args.notes_file or "", args.changelog or "",
                               format_version(version))
        built = _build_platform_assets(schema, format_version(version), download_base, domestic_base, assets)
        body = {"schema": schema, "version": format_version(version), "commit": commit,
                "notes": notes, "platforms": built}
    _attach_delta_assets(body["version"], download_base, domestic_base, body["platforms"], deltas)
    for platform in required_platforms:
        if platform not in body["platforms"]:
            _fail(f"signed feed requires platform {platform}")
    payload_bytes = canonical_json(body)
    signature = private.sign(payload_bytes)
    envelope = {"payload": base64.b64encode(payload_bytes).decode("ascii"),
                "signature": base64.b64encode(signature).decode("ascii")}
    verify_envelope(canonical_json(envelope), PublicKey(derived_public_raw))
    if not (args.output or "").strip():
        _fail("sign requires --output")
    output = os.path.abspath(args.output)
    os.makedirs(os.path.dirname(output), exist_ok=True)
    with open(output, "wb") as handle:
        handle.write(canonical_json(envelope) + b"\n")
    digest, size = file_sha256_and_size(output)
    print(f"path={args.output}")
    print(f"sha256={digest}")
    print(f"size={size}")
    print(f"platforms={len(body['platforms'])}")


def cmd_verify(args: argparse.Namespace) -> None:
    if not (args.envelope or "").strip():
        _fail("verify requires --envelope")
    public = _load_public_key(args.public_key, args.public_key_text)
    body = verify_envelope_file(args.envelope, public)
    print(f"version={body['version']}")
    print(f"commit={body['commit']}")
    print(f"platforms={len(body['platforms'])}")


# ── 版本校验 / changelog ─────────────────────────────────────────────────────

def cmd_validate_version(args: argparse.Namespace) -> None:
    version = parse_stable_version(args.version or "")
    confirm = (args.confirm or "").strip()
    if confirm and confirm != format_version(version):
        _fail(f"confirm_version {confirm!r} does not match VERSION {format_version(version)}")
    if (args.greater_than or "").strip():
        try:
            previous = parse_stable_version(args.greater_than)
        except ToolError as exc:
            _fail(f"latest published version: {exc}")
        if compare_versions(version, previous) <= 0:
            _fail(f"{format_version(version)} is not newer than published {format_version(previous)}; "
                  "updater versions are immutable and cannot be republished or rolled back in place")
    print(format_version(version))


def extract_changelog_notes(path: str, version_text: str) -> str:
    version = parse_stable_version(version_text)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read().replace("\r\n", "\n")
    except OSError as exc:
        _fail(f"read changelog: {exc}")
    heading = "## " + format_version(version)
    collected: list[str] = []
    found = False
    for line in text.split("\n"):
        if not found:
            if line == heading:
                found = True
            continue
        if line.startswith("## "):
            break
        collected.append(line)
    if not found:
        _fail(f"CHANGELOG.md is missing heading {heading}")
    notes = "\n".join(collected).strip()
    if not notes:
        _fail(f"CHANGELOG.md heading {heading} has no release notes")
    return notes


def cmd_changelog(args: argparse.Namespace) -> None:
    if not (args.file or "").strip():
        _fail("changelog requires --file")
    notes = extract_changelog_notes(args.file, args.version or "")
    sys.stdout.write(notes)
    if not notes.endswith("\n"):
        sys.stdout.write("\n")


# ── 深度组件清单 ──────────────────────────────────────────────────────────────

def _validate_depth_artifact(value, label: str) -> dict:
    artifact = _require_object(value, label)
    _check_keys(artifact, {"urls", "size", "sha256", "parts", "files", "expandedSize"}, label)
    if "urls" in artifact and not isinstance(artifact["urls"], list):
        _fail(f"{label} urls must be a list")
    if _require_int(artifact.get("size", 0), f"{label} size") < 0:
        _fail(f"{label} size must be non-negative")
    if not isinstance(artifact.get("sha256", ""), str):
        _fail(f"{label} sha256 must be a string")
    parts = artifact.get("parts")
    if parts is not None:
        if not isinstance(parts, list):
            _fail(f"{label} parts must be a list")
        for part in parts:
            part = _require_object(part, f"{label} part")
            _check_keys(part, {"urls", "size", "sha256"}, f"{label} part", {"urls", "size", "sha256"})
            _validate_url_list(f"{label} part", part["urls"])
            _require_int(part["size"], f"{label} part size")
            _require_str(part["sha256"], f"{label} part sha256")
    return artifact


def verify_depth_manifest(raw: bytes, public: PublicKey) -> dict:
    envelope = _require_object(strict_json(raw), "depth envelope")
    _check_keys(envelope, {"payload", "signature"}, "depth envelope", {"payload", "signature"})
    try:
        payload = base64.b64decode(_require_str(envelope["payload"], "depth payload"), validate=True)
        signature = base64.b64decode(_require_str(envelope["signature"], "depth signature"), validate=True)
    except Exception:  # noqa: BLE001
        _fail("深度组件清单签名验证失败")
    try:
        public.verify(signature, payload)
    except SignatureError:
        _fail("深度组件清单签名验证失败")
    manifest = _require_object(strict_json(payload), "深度组件清单")
    _check_keys(manifest, {"version", "runtime", "runtimes", "model"}, "深度组件清单")
    if _require_int(manifest.get("version"), "version") != 2:
        _fail("深度组件清单版本或运行包为空")
    runtimes = manifest.get("runtimes")
    if not isinstance(runtimes, dict) or not runtimes:
        _fail("深度组件清单版本或运行包为空")
    for label, value in runtimes.items():
        _validate_depth_artifact(value, f"runtime {label}")
    if "runtime" in manifest:
        _validate_depth_artifact(manifest["runtime"], "runtime")
    if "model" in manifest:
        _validate_depth_artifact(manifest["model"], "model")
    for variant in ("cpu", "cuda"):
        artifact = runtimes.get(f"windows-amd64/{variant}")
        if (not artifact or artifact.get("size", 0) <= 0 or artifact.get("files", 0) <= 0
                or artifact.get("expandedSize", 0) <= 0 or len(artifact.get("sha256") or "") != 64
                or (not artifact.get("urls") and not artifact.get("parts"))):
            _fail(f"incomplete Windows {variant} runtime")
    return manifest


def cmd_depth(command: str, args: argparse.Namespace) -> None:
    public = _load_public_key(None, None)
    try:
        with open(args.input, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        _fail(str(exc))
    if command == "sign-depth":
        private = _load_private_key(None)
        if private.public().raw != public.raw:
            _fail("depth signing key mismatch")
        envelope = {"payload": base64.b64encode(raw).decode("ascii"),
                    "signature": base64.b64encode(private.sign(raw)).decode("ascii")}
        raw = canonical_json(envelope, escape_html=True)
    verify_depth_manifest(raw, public)
    if command == "sign-depth":
        with open(args.output, "wb") as handle:
            handle.write(raw)
    print("Verified signed Windows CPU and CUDA depth manifest")


# ── CLI ──────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="update-release", allow_abbrev=False,
                                     description="Package and sign OpenDesign desktop updater artifacts.")
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("gen-key", allow_abbrev=False)
    gen.add_argument("--private-key", required=True)
    gen.add_argument("--public-key")

    pub = sub.add_parser("public-key", allow_abbrev=False)
    pub.add_argument("--private-key", required=True)

    pkg = sub.add_parser("package", allow_abbrev=False)
    pkg.add_argument("--platform", required=True)
    pkg.add_argument("--input", required=True)
    pkg.add_argument("--output", required=True)

    delta = sub.add_parser("build-delta", allow_abbrev=False)
    delta.add_argument("--platform", required=True)
    delta.add_argument("--from-version", required=True)
    delta.add_argument("--to-version", required=True)
    delta.add_argument("--from-zip", required=True)
    delta.add_argument("--to-zip", required=True)
    delta.add_argument("--output", required=True)

    vdelta = sub.add_parser("verify-delta", allow_abbrev=False)
    vdelta.add_argument("--platform", required=True)
    vdelta.add_argument("--from-version", default="")
    vdelta.add_argument("--to-version", default="")
    vdelta.add_argument("--input", required=True)

    sign = sub.add_parser("sign", allow_abbrev=False)
    sign.add_argument("--schema", type=int, default=PAYLOAD_SCHEMA)
    sign.add_argument("--from-envelope", default="")
    sign.add_argument("--version", default="")
    sign.add_argument("--commit", default="")
    sign.add_argument("--notes", default="")
    sign.add_argument("--notes-file", default="")
    sign.add_argument("--changelog", default="")
    sign.add_argument("--private-key", default="")
    sign.add_argument("--expect-public-key", default="")
    sign.add_argument("--output", required=True)
    sign.add_argument("--download-base", default="")
    sign.add_argument("--domestic-download-base", default="")
    sign.add_argument("--require-platforms", default="")
    sign.add_argument("--asset", action="append", default=[])
    sign.add_argument("--delta", action="append", default=[])

    verify = sub.add_parser("verify", allow_abbrev=False)
    verify.add_argument("--envelope", required=True)
    verify.add_argument("--public-key", default="")
    verify.add_argument("--public-key-text", default="")

    log = sub.add_parser("changelog", allow_abbrev=False)
    log.add_argument("--file", required=True)
    log.add_argument("--version", required=True)

    valid = sub.add_parser("validate-version", allow_abbrev=False)
    valid.add_argument("--version", required=True)
    valid.add_argument("--confirm", default="")
    valid.add_argument("--greater-than", default="")

    depth = sub.add_parser("sign-depth", allow_abbrev=False)
    depth.add_argument("--input", required=True)
    depth.add_argument("--output", required=True)
    vdepth = sub.add_parser("verify-depth", allow_abbrev=False)
    vdepth.add_argument("--input", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "gen-key":
            cmd_gen_key(args)
        elif args.command == "public-key":
            cmd_public_key(args)
        elif args.command == "package":
            cmd_package(args)
        elif args.command == "build-delta":
            cmd_build_delta(args)
        elif args.command == "verify-delta":
            cmd_verify_delta(args)
        elif args.command == "sign":
            cmd_sign(args)
        elif args.command == "verify":
            cmd_verify(args)
        elif args.command == "changelog":
            cmd_changelog(args)
        elif args.command == "validate-version":
            cmd_validate_version(args)
        elif args.command in ("sign-depth", "verify-depth"):
            cmd_depth(args.command, args)
        else:  # pragma: no cover - argparse 已限制
            _fail(f"unknown command {args.command!r}")
    except ToolError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
