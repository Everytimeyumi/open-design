import base64
import hashlib
import io
import json
import os
import stat
import struct
import zlib
import platform as host_platform
import re
import shutil
import subprocess
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

MAX_FEED_BYTES = 1 << 20
MAX_ZIP_FILES = 50_000
MAX_ZIP_ENTRY = 1 << 30
MAX_ZIP_TOTAL = 2 << 30
MAX_DELTA_MANIFEST = 16 << 20
MAX_PATCH_CONTROLS = 4 * 1024 * 1024
_DELTA_MANIFEST = "delta-manifest.json"
_PATCH_MAGIC = b"BTDELTA1"
_PATCH_HEADER = 24
_HEX256 = re.compile(r"^[0-9a-fA-F]{64}$")
_VERSION = re.compile(r"^v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_STATE_GUARD = threading.Lock()
_ENGINES = {}


class UpdateError(Exception):
    pass


class UpdateCancelled(UpdateError):
    pass


def _update_rate_limit():
    value = os.environ.get("OPENDESIGN_UPDATE_MAX_BYTES_PER_SECOND", str(4 << 20)).strip()
    try:
        rate = int(value)
    except ValueError as error:
        raise UpdateError("更新下载限速配置无效") from error
    if rate < 0:
        raise UpdateError("更新下载限速配置无效")
    return rate


def _version(value):
    match = _VERSION.fullmatch((value or "").strip())
    if not match:
        raise UpdateError("更新版本号无效")
    return tuple(int(part) for part in match.groups())


def _compare(left, right):
    try:
        a = _version(left)
    except UpdateError:
        return -1
    b = _version(right)
    return (a > b) - (a < b)


def current_platform():
    value = f"{host_platform.system().lower()}-{host_platform.machine().lower()}"
    return {
        "darwin-arm64": "darwin-arm64",
        "darwin-x86_64": "darwin-amd64",
        "windows-amd64": "windows-amd64",
        "linux-x86_64": "linux-amd64",
    }.get(value, "")


def _https_url(value):
    parsed = urlparse((value or "").strip())
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise UpdateError("更新地址无效")
    return parsed.geturl()


def _public_key():
    raw = base64.b64decode(os.environ.get("OPENDESIGN_UPDATE_PUBLIC_KEY", "").strip(), validate=True)
    if len(raw) != 32:
        raise UpdateError("更新配置无效")
    return Ed25519PublicKey.from_public_bytes(raw)


def _config():
    feed = os.environ.get("OPENDESIGN_UPDATE_FEED_URL", "").strip()
    key = os.environ.get("OPENDESIGN_UPDATE_PUBLIC_KEY", "").strip()
    if not feed and not key:
        return "", None
    if not feed or not key:
        raise UpdateError("更新配置不完整")
    return _https_url(feed), _public_key()


def _artifact_urls(artifact):
    if not isinstance(artifact, dict):
        raise UpdateError("更新包地址无效")
    urls = artifact.get("urls") or ([artifact.get("url")] if artifact.get("url") else [])
    if not isinstance(urls, list) or any(not isinstance(url, str) for url in urls):
        raise UpdateError("更新包地址无效")
    result = []
    for url in urls:
        if not url.strip():
            continue
        normalized = _https_url(url)
        parsed = urlparse(normalized)
        if parsed.query or parsed.fragment:
            raise UpdateError("更新包地址无效")
        result.append(normalized)
    return result


def _validate_artifact(artifact, target_version=None):
    if not isinstance(artifact, dict):
        raise UpdateError("更新包信息无效")
    size = artifact.get("size")
    digest = artifact.get("sha256", "")
    if type(size) is not int or not 0 < size <= MAX_ZIP_TOTAL or not _HEX256.fullmatch(digest):
        raise UpdateError("更新包信息无效")
    if not _artifact_urls(artifact):
        raise UpdateError("更新包地址无效")
    deltas = artifact.get("deltas") or {}
    if not isinstance(deltas, dict):
        raise UpdateError("增量更新包信息无效")
    for from_version, delta in deltas.items():
        if not isinstance(delta, dict):
            raise UpdateError("增量更新包信息无效")
        _version(from_version)
        if target_version and _compare(from_version, target_version) >= 0:
            raise UpdateError("更新版本号无效")
        delta_size = delta.get("size")
        if type(delta_size) is not int or not 0 < delta_size <= MAX_ZIP_TOTAL or not _HEX256.fullmatch(delta.get("sha256", "")):
            raise UpdateError("增量更新包信息无效")
        if not _artifact_urls(delta):
            raise UpdateError("增量更新包地址无效")


def verify_feed(raw, key):
    try:
        envelope = json.loads(raw)
        if set(envelope) != {"payload", "signature"}:
            raise ValueError
        payload_raw = base64.b64decode(envelope["payload"], validate=True)
        signature = base64.b64decode(envelope["signature"], validate=True)
        key.verify(signature, payload_raw)
        payload = json.loads(payload_raw)
        if set(payload) != {"schema", "version", "commit", "notes", "platforms"}:
            raise ValueError
        if payload["schema"] not in (1, 2) or not re.fullmatch(r"[0-9a-fA-F]{40}", payload["commit"]):
            raise ValueError
        _version(payload["version"])
        if not isinstance(payload["platforms"], dict) or not payload["platforms"]:
            raise ValueError
        for artifact in payload["platforms"].values():
            if not isinstance(artifact, dict):
                raise ValueError
            if set(artifact) - {"url", "urls", "sha256", "size", "deltas"}:
                raise ValueError
            _validate_artifact(artifact, payload["version"])
            if payload["schema"] == 2 and (artifact.get("url") or not artifact.get("urls")):
                raise ValueError
            if payload["schema"] == 1 and (artifact.get("urls") or artifact.get("deltas")):
                raise ValueError
            for delta in (artifact.get("deltas") or {}).values():
                if payload["schema"] == 2 and (delta.get("url") or not delta.get("urls")):
                    raise ValueError
        return payload
    except (ValueError, KeyError, TypeError, InvalidSignature, json.JSONDecodeError) as error:
        raise UpdateError("更新信息无法验证") from error


def _request(client, url, headers=None):
    for _ in range(9):
        with client.stream("GET", url, headers=headers or {}, follow_redirects=False, timeout=30) as response:
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if not location:
                    raise UpdateError("更新地址重定向无效")
                url = _https_url(httpx.URL(url).join(location).__str__())
                continue
            yield response
            return
    raise UpdateError("更新地址重定向次数过多")


def _fetch_feed(client, url):
    for response in _request(client, url):
        if response.status_code != 200:
            raise UpdateError("更新服务器暂时不可用")
        data = response.read()
        if len(data) > MAX_FEED_BYTES:
            raise UpdateError("更新信息过大")
        return data
    raise UpdateError("更新服务器暂时不可用")


def _safe_name(name):
    if not isinstance(name, str) or not name or name != name.strip() or "\0" in name:
        raise UpdateError("更新包格式无效")
    if "\\" in name or name.startswith("/") or any(c in name for c in ':< >"|?*'.replace(" ", "")):
        raise UpdateError("更新包格式无效")
    text = name[:-1] if name.endswith("/") else name
    path = PurePosixPath(text)
    if not text or path.as_posix() != text:
        raise UpdateError("更新包格式无效")
    if path.is_absolute() or any(not p or p in (".", "..") or p.rstrip(". ") != p for p in path.parts):
        raise UpdateError("更新包格式无效")
    for part in path.parts:
        base = part.split(".", 1)[0].upper()
        if base in {"CON", "PRN", "AUX", "NUL"} or (len(base) == 4 and base[:3] in {"COM", "LPT"} and base[3] in "123456789"):
            raise UpdateError("更新包格式无效")
    return path


def _within(root, path):
    original_root = Path(root).absolute()
    candidate = Path(path).absolute()
    try:
        candidate.resolve().relative_to(original_root.resolve())
        # Check lexical components as well: resolving alone would hide symlinks
        # inside the tree, including symlinks in not-yet-existing parents.
        current = candidate
        while True:
            if current.is_symlink():
                raise UpdateError("更新包格式无效")
            if current == original_root:
                break
            if current == current.parent:
                raise ValueError
            current = current.parent
    except ValueError as error:
        raise UpdateError("更新包格式无效") from error
    return candidate


def _regular_file(path, expected_size=None, expected_sha=None):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or (expected_size is not None and info.st_size != expected_size):
        raise UpdateError("更新文件损坏或被篡改")
    digest = _sha256(path)
    if expected_sha is not None and digest.lower() != expected_sha.lower():
        raise UpdateError("更新文件损坏或被篡改")
    return digest


def _apply_binary_patch(old, patch):
    if len(patch) < _PATCH_HEADER or patch[:8] != _PATCH_MAGIC:
        raise UpdateError("更新包格式无效")
    new_size, controls_count = struct.unpack_from("<QQ", patch, 8)
    if new_size > MAX_ZIP_ENTRY or controls_count > MAX_PATCH_CONTROLS or controls_count > new_size + 1:
        raise UpdateError("更新包格式无效")
    decoder = zlib.decompressobj(wbits=-15)
    try:
        # The raw stream contains only controls, diff and extra bytes.
        raw_size = controls_count * 16 + new_size
        raw = decoder.decompress(patch[_PATCH_HEADER:], raw_size + 1)
        invalid = len(raw) != raw_size or not decoder.eof or bool(decoder.unused_data) or bool(decoder.unconsumed_tail)
        if invalid:
            raise UpdateError("更新包格式无效")
    except zlib.error as error:
        raise UpdateError("更新包格式无效") from error
    controls = [struct.unpack_from("<IIQ", raw, index * 16) for index in range(controls_count)]
    diff_pos, extra_pos = controls_count * 16, controls_count * 16
    diff_size = sum(control[0] for control in controls)
    extra_pos += diff_size
    if diff_size + sum(control[1] for control in controls) != new_size:
        raise UpdateError("更新包格式无效")
    output = bytearray()
    old_pos = 0
    for add, extra, seek in controls:
        if add:
            if old_pos < 0 or old_pos + add > len(old):
                raise UpdateError("更新包格式无效")
            output.extend((old[old_pos + i] + raw[diff_pos + i]) & 0xff for i in range(add))
            old_pos += add
            diff_pos += add
        if extra:
            output.extend(raw[extra_pos:extra_pos + extra])
            extra_pos += extra
        old_pos += struct.unpack("<q", struct.pack("<Q", seek))[0]
    if len(output) != new_size:
        raise UpdateError("更新包格式无效")
    return bytes(output)


def _read_zip_bytes(bundle, info, limit):
    if info.file_size > limit:
        raise UpdateError("更新包格式无效")
    try:
        with bundle.open(info) as source:
            data = source.read(limit + 1)
    except (OSError, RuntimeError, zipfile.BadZipFile) as error:
        raise UpdateError("更新包格式无效") from error
    if len(data) != info.file_size:
        raise UpdateError("更新文件损坏或被篡改")
    return data


def _delta_manifest(bundle, platform, from_version, to_version):
    infos = bundle.infolist()
    if not infos or len(infos) > MAX_ZIP_FILES:
        raise UpdateError("更新包格式无效")
    files, seen = {}, set()
    total = 0
    for info in infos:
        rel = _safe_name(info.filename).as_posix()
        if info.is_dir() or rel.lower() in seen or stat.S_ISLNK(info.external_attr >> 16):
            raise UpdateError("更新包格式无效")
        if info.file_size > MAX_ZIP_ENTRY or total + info.file_size > MAX_ZIP_TOTAL:
            raise UpdateError("更新包格式无效")
        total += info.file_size
        seen.add(rel.lower())
        files[rel] = info
    info = files.get(_DELTA_MANIFEST)
    if not info:
        raise UpdateError("更新包格式无效")
    try:
        manifest = json.loads(_read_zip_bytes(bundle, info, MAX_DELTA_MANIFEST))
        required = {"schema", "fromVersion", "toVersion", "platform", "toSha256", "toSize", "entries"}
        if set(manifest) != required or manifest["schema"] != 1 or manifest["platform"] != platform:
            raise ValueError
        if manifest["fromVersion"] != from_version or manifest["toVersion"] != to_version:
            raise ValueError
        if type(manifest["toSize"]) is not int or not 0 < manifest["toSize"] <= MAX_ZIP_TOTAL or not _HEX256.fullmatch(manifest["toSha256"]):
            raise ValueError
        _version(from_version)
        _version(to_version)
        if _compare(from_version, to_version) >= 0 or not isinstance(manifest["entries"], list) or not 0 < len(manifest["entries"]) <= MAX_ZIP_FILES:
            raise ValueError
        seen, total = set(), 0
        allowed = {"path", "mode", "op", "size", "sha256", "fromSize", "fromSha256", "patchSize", "patchSha256"}
        for entry in manifest["entries"]:
            if not isinstance(entry, dict) or set(entry) - allowed:
                raise ValueError
            rel = _safe_name(entry.get("path")).as_posix()
            if entry["path"] != rel or rel.lower() in seen or type(entry.get("mode")) is not int or not 0 <= entry["mode"] <= 0o7777:
                raise ValueError
            seen.add(rel.lower())
            op = entry.get("op")
            optional = {"size": 0, "sha256": "", "fromSize": 0, "fromSha256": "", "patchSize": 0, "patchSha256": ""}
            for field, default in optional.items():
                entry.setdefault(field, default)
            if op == "dir":
                if any(entry[field] != default for field, default in optional.items()):
                    raise ValueError
                continue
            if type(entry["size"]) is not int or not 0 <= entry["size"] <= MAX_ZIP_ENTRY or not _HEX256.fullmatch(entry["sha256"]):
                raise ValueError
            total += entry["size"]
            if total > MAX_ZIP_TOTAL:
                raise ValueError
            if op == "copy":
                if any(entry[field] != default for field, default in optional.items() if field not in {"size", "sha256"}):
                    raise ValueError
            elif op == "replace":
                payload = files.get("files/" + rel)
                if any(entry[field] != default for field, default in optional.items() if field not in {"size", "sha256"}):
                    raise ValueError
                if payload is None or payload.file_size != entry["size"]:
                    raise ValueError
            elif op == "patch":
                payload = files.get("patches/" + rel + ".patch")
                valid = all(type(entry[field]) is int and entry[field] > 0 and entry[field] <= MAX_ZIP_ENTRY for field in ("fromSize", "patchSize"))
                if not valid or not _HEX256.fullmatch(entry["fromSha256"]) or not _HEX256.fullmatch(entry["patchSha256"]):
                    raise ValueError
                if payload is None or payload.file_size != entry["patchSize"]:
                    raise ValueError
            else:
                raise ValueError
        return manifest, files
    except (ValueError, KeyError, TypeError, UpdateError) as error:
        raise UpdateError("更新包格式无效") from error


def _write_delta_file(target, source, size, digest, mode):
    written, checksum = 0, hashlib.sha256()
    with target.open("xb") as output:
        while True:
            chunk = source.read(min(256 * 1024, size - written + 1))
            if not chunk:
                break
            written += len(chunk)
            if written > size:
                raise UpdateError("更新文件损坏或被篡改")
            checksum.update(chunk)
            output.write(chunk)
    if written != size or checksum.hexdigest().lower() != digest.lower():
        raise UpdateError("更新文件损坏或被篡改")
    target.chmod((mode & 0o777) or 0o644)


def apply_delta_update(archive, target, destination, platform, from_version, to_version):
    """Apply a signed BTDELTA1 archive into a fresh, verified payload tree."""
    target, destination = Path(target), Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    try:
        with zipfile.ZipFile(archive) as bundle:
            manifest, files = _delta_manifest(bundle, platform, from_version, to_version)
            for entry in manifest["entries"]:
                rel = _safe_name(entry["path"])
                output = _within(destination, destination.joinpath(*rel.parts))
                if entry["op"] == "dir":
                    output.mkdir(parents=True, exist_ok=True)
                    continue
                output.parent.mkdir(parents=True, exist_ok=True)
                op = entry["op"]
                if op == "copy":
                    source = _within(target, target.joinpath(*rel.parts))
                    _regular_file(source, entry["size"], entry["sha256"])
                    with source.open("rb") as handle:
                        _write_delta_file(output, handle, entry["size"], entry["sha256"], entry["mode"])
                elif op == "replace":
                    info = files["files/" + entry["path"]]
                    data = _read_zip_bytes(bundle, info, entry["size"])
                    if hashlib.sha256(data).hexdigest().lower() != entry["sha256"].lower():
                        raise UpdateError("更新文件损坏或被篡改")
                    _write_delta_file(output, io.BytesIO(data), entry["size"], entry["sha256"], entry["mode"])
                else:
                    source = _within(target, target.joinpath(*rel.parts))
                    _regular_file(source, entry["fromSize"], entry["fromSha256"])
                    patch = _read_zip_bytes(bundle, files["patches/" + entry["path"] + ".patch"], entry["patchSize"])
                    if hashlib.sha256(patch).hexdigest().lower() != entry["patchSha256"].lower():
                        raise UpdateError("更新文件损坏或被篡改")
                    data = _apply_binary_patch(source.read_bytes(), patch)
                    if len(data) != entry["size"] or hashlib.sha256(data).hexdigest().lower() != entry["sha256"].lower():
                        raise UpdateError("更新文件损坏或被篡改")
                    _write_delta_file(output, io.BytesIO(data), entry["size"], entry["sha256"], entry["mode"])
        if any(path.is_symlink() for path in destination.rglob("*")):
            raise UpdateError("更新包格式无效")
        return destination
    except (OSError, RuntimeError, zipfile.BadZipFile) as error:
        shutil.rmtree(destination, ignore_errors=True)
        raise UpdateError("更新包格式无效") from error
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise


def extract_update(archive, destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    total = 0
    try:
        with zipfile.ZipFile(archive) as bundle:
            infos = bundle.infolist()
            if not infos or len(infos) > MAX_ZIP_FILES:
                raise UpdateError("更新包格式无效")
            seen = set()
            for info in infos:
                rel = _safe_name(info.filename)
                if rel.as_posix() in seen:
                    raise UpdateError("更新包格式无效")
                seen.add(rel.as_posix())
                mode = info.external_attr >> 16
                if mode & 0o170000 == 0o120000:
                    raise UpdateError("更新包格式无效")
                total += info.file_size
                if info.file_size > MAX_ZIP_ENTRY or total > MAX_ZIP_TOTAL:
                    raise UpdateError("更新包格式无效")
                target = destination.joinpath(*rel.parts)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(info) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)
                if mode & 0o111:
                    target.chmod(0o755)
    except (zipfile.BadZipFile, OSError) as error:
        raise UpdateError("更新包格式无效") from error


def validate_bundle(root, system):
    root = Path(root)
    if system == "darwin-arm64" or system == "darwin-amd64":
        bundle = root / "openDesign.app"
        required = [
            bundle / "Contents" / "MacOS" / "openDesign",
            bundle / "Contents" / "Resources" / "python-runtime",
            bundle / "Contents" / "Resources" / "web",
        ]
    elif system == "windows-amd64":
        required = [root / "openDesign.exe", root / "resources" / "python-runtime", root / "resources" / "web"]
    elif system == "linux-amd64":
        required = [root / "openDesign", root / "resources" / "python-runtime", root / "resources" / "web"]
    else:
        raise UpdateError("当前系统不支持自动更新")
    if any(not path.exists() for path in required):
        raise UpdateError("更新包格式无效")


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _directory_size(path):
    total = 0
    for entry in Path(path).rglob("*"):
        if entry.is_file() and not entry.is_symlink():
            total += entry.stat().st_size
    return total


def _require_install_space(payload, target):
    size = _directory_size(payload)
    required = max(64 << 20, size + size // 10)
    if shutil.disk_usage(Path(target).parent).free < required:
        raise UpdateError("磁盘空间不足，无法安装更新")


class UpdateEngine:
    def __init__(self, data_dir, current_version=None):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "cache" / "updates"
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_path = self.data_dir / "update-state.json"
        self.current_version = current_version or os.environ.get("OPENDESIGN_BUILD_VERSION", "dev")
        self.lock = threading.RLock()
        self._cancel = threading.Event()
        self._rate_limit = _update_rate_limit()
        self._pace_started = 0.0
        self._pace_bytes = 0
        self.state = self._blank_state()
        self.verified = None
        self.staged = None
        self.recovery = None
        self._action = ""
        self._load()

    @contextmanager
    def _gate(self, action):
        """互斥动作闸门：只保证同一时刻一个动作，不把网络等待算进锁里。

        若整段动作都持有 lock，UpdateStatus 会排在下载/检查后面一起卡住，
        因此只在切换动作标记时短暂取锁。
        """
        with self.lock:
            if self._action:
                raise UpdateError("更新任务正在进行")
            if self.state["status"] == "installing":
                raise UpdateError("更新正在安装")
            self._action = action
        try:
            yield
        finally:
            with self.lock:
                self._action = ""

    def _blank_state(self):
        return {"status": "idle", "currentVersion": self.current_version, "latestVersion": "",
                "releaseNotes": "", "downloadedBytes": 0, "totalBytes": 0, "bytesPerSecond": 0,
                "reconnecting": False, "error": "", "phase": "", "completedFiles": 0,
                "totalFiles": 0, "installPrepared": False}

    def _load(self):
        saved = None
        try:
            value = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                saved = value
        except (OSError, ValueError):
            pass
        if saved:
            recovery = saved.get("recovery")
            if saved.get("currentVersion") == self.current_version:
                self.state.update(saved)
                self.verified = saved.get("verified")
                self.staged = saved.get("staged")
                self.recovery = recovery
            elif isinstance(recovery, dict):
                self.recovery = recovery
                self.state.update(status="installing", phase="confirming",
                                  installPrepared=bool(saved.get("installPrepared")))
        try:
            feed, key = _config()
        except UpdateError as error:
            if self.recovery is None:
                self.state.update(status="disabled", error=str(error))
            return
        if not feed and self.recovery is None:
            self.state["status"] = "disabled"

    def _save(self):
        payload = dict(self.state)
        payload["currentVersion"] = self.current_version
        payload["verified"] = self.verified
        payload["staged"] = self.staged
        payload["recovery"] = self.recovery
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.state_path)

    def _set(self, **values):
        with self.lock:
            self.state.update(values)
            self.state["currentVersion"] = self.current_version
            self._save()

    def _fail(self, message):
        self._set(status="error", error=message, reconnecting=False, installPrepared=False, phase="")

    def status(self):
        with self.lock:
            return dict(self.state)

    def cancel(self):
        self._cancel.set()
        return {"cancelled": True}

    def _check_cancelled(self):
        if self._cancel.is_set():
            raise UpdateCancelled("更新下载已取消")

    def _throttle(self, size):
        self._check_cancelled()
        if not self._rate_limit:
            return
        now = time.monotonic()
        if not self._pace_started:
            self._pace_started = now
        expected = self._pace_started + (self._pace_bytes + size) / self._rate_limit
        delay = expected - now
        if delay > 0 and self._cancel.wait(delay):
            raise UpdateCancelled("更新下载已取消")
        self._pace_bytes += size

    def check(self):
        with self._gate("check"):
            try:
                feed_url, key = _config()
                if not feed_url:
                    raise UpdateError("自动更新未开启")
                system = current_platform()
                if not system:
                    raise UpdateError("当前系统不支持自动更新")
                self._set(status="checking", error="", phase="")
                with httpx.Client(follow_redirects=False, timeout=30) as client:
                    payload = verify_feed(_fetch_feed(client, feed_url), key)
                comparison = _compare(self.current_version, payload["version"])
                if comparison > 0:
                    raise UpdateError("更新源版本不是更新的版本")
                artifact = payload["platforms"].get(system)
                if not artifact:
                    raise UpdateError("没有适合当前系统的更新包")
                self.verified = {"payload": payload, "artifact": artifact, "platform": system}
                self.staged = None
                candidate = self._delta_candidate(artifact, system)
                total_bytes = candidate[0]["size"] if candidate else artifact["size"]
                if comparison == 0:
                    self.verified = None
                    self._set(status="idle", latestVersion=payload["version"], releaseNotes=payload["notes"],
                              downloadedBytes=0, totalBytes=0, error="")
                else:
                    self._set(status="available", latestVersion=payload["version"], releaseNotes=payload["notes"],
                              downloadedBytes=0, totalBytes=total_bytes, error="")
                return self.status()
            except UpdateError as error:
                self._fail(str(error))
                raise

    def _download(self, client, artifact, destination):
        self._check_cancelled()
        self._pace_started = 0.0
        self._pace_bytes = 0
        digest = artifact["sha256"].lower()
        partial = self.root / f"{digest}.part"
        offset = partial.stat().st_size if partial.exists() else 0
        if offset > artifact["size"]:
            partial.unlink()
            offset = 0
        if offset == artifact["size"]:
            if _sha256(partial).lower() == digest:
                partial.replace(destination)
                return
            partial.unlink()
            offset = 0
        self._set(status="downloading", downloadedBytes=offset, totalBytes=artifact["size"],
                  bytesPerSecond=0, reconnecting=False, error="", phase="downloading")
        urls = _artifact_urls(artifact)
        last_error = None
        for url in urls:
            try:
                self._check_cancelled()
                headers = {"Range": f"bytes={offset}-"} if offset else {}
                for response in _request(client, url, headers):
                    if response.status_code == 200:
                        offset = 0
                        partial.unlink(missing_ok=True)
                    elif response.status_code != 206:
                        raise UpdateError("更新服务器暂时不可用")
                    expected = artifact["size"]
                    content_range = response.headers.get("content-range", "")
                    match = re.fullmatch(rf"bytes {offset}-{expected - 1}/{expected}", content_range)
                    if response.status_code == 206 and (not offset or not match):
                        raise UpdateError("网络连接中断")
                    if response.headers.get("content-length") and int(response.headers["content-length"]) != expected - offset:
                        raise UpdateError("更新文件损坏或被篡改")
                    started = time.monotonic()
                    with partial.open("ab") as output:
                        for chunk in response.iter_bytes(256 * 1024):
                            self._throttle(len(chunk))
                            output.write(chunk)
                            offset += len(chunk)
                            if offset > artifact["size"]:
                                raise UpdateError("更新文件损坏或被篡改")
                            elapsed = max(time.monotonic() - started, 0.001)
                            self._set(downloadedBytes=offset, bytesPerSecond=int(len(chunk) / elapsed))
                    break
                if offset != artifact["size"] or _sha256(partial).lower() != digest:
                    partial.unlink(missing_ok=True)
                    offset = 0
                    raise UpdateError("更新文件损坏或被篡改")
                partial.replace(destination)
                return
            except UpdateCancelled:
                raise
            except (httpx.HTTPError, UpdateError, OSError) as error:
                last_error = error
                continue
        if partial.exists() and partial.stat().st_size and last_error:
            raise UpdateError("网络不稳定，已保留下载进度")
        raise UpdateError(str(last_error) if last_error else "无法完成更新，请稍后重试")

    def _target_path(self, system=None):
        system = system or self.verified["platform"]
        executable = os.environ.get("OPENDESIGN_APP_EXECUTABLE", "").strip()
        if not executable:
            raise UpdateError("找不到当前应用安装位置")
        executable = Path(executable)
        if not executable.is_file() or executable.is_symlink():
            raise UpdateError("找不到当前应用安装位置")
        if system.startswith("darwin"):
            target = executable.resolve().parent.parent.parent
            if target.name != "openDesign.app":
                raise UpdateError("当前应用包名称不支持自动更新")
            return target
        if system == "windows-amd64":
            return executable.resolve().parent
        if system == "linux-amd64":
            target = executable.resolve().parent
            if target.name != "openDesign-linux":
                raise UpdateError("当前应用包名称不支持自动更新")
            return target
        raise UpdateError("当前系统不支持自动更新")

    def _delta_candidate(self, artifact, system):
        delta = (artifact.get("deltas") or {}).get(self.current_version)
        if not delta:
            return None
        try:
            target = self._target_path(system)
            container = target.parent if system.startswith("darwin") else target
            validate_bundle(container, system)
            return delta, target, container
        except (UpdateError, OSError):
            return None

    def download(self):
        with self._gate("download"):
            accepted = False
            stage = None
            self._cancel.clear()
            try:
                if not self.verified:
                    raise UpdateError("没有可下载的更新")
                system = self.verified["platform"]
                artifact = self.verified["artifact"]
                version = self.verified["payload"]["version"]
                candidate = self._delta_candidate(artifact, system)
                initial = candidate[0] if candidate else artifact
                self._set(status="downloading", downloadedBytes=0, totalBytes=initial["size"], phase="downloading",
                          bytesPerSecond=0, reconnecting=False, installPrepared=False, error="")
                stage = self.root / f"{version}-{os.urandom(4).hex()}"
                stage.mkdir(parents=True)
                payload = stage / "payload"
                archive = None
                is_delta = False
                with httpx.Client(follow_redirects=False, timeout=60) as client:
                    if candidate:
                        delta, target, container = candidate
                        delta_archive = stage / "update.delta.zip"
                        try:
                            self._download(client, delta, delta_archive)
                            apply_delta_update(delta_archive, container, payload, system, self.current_version, version)
                            validate_bundle(payload, system)
                            archive, is_delta = delta_archive, True
                        except Exception as error:
                            if isinstance(error, UpdateCancelled):
                                raise
                            delta_archive.unlink(missing_ok=True)
                            shutil.rmtree(payload, ignore_errors=True)
                            # A partially downloaded delta has no fallback value.
                            for path in self.root.glob(f"{delta['sha256'].lower()}.part"):
                                path.unlink(missing_ok=True)
                            if isinstance(error, (KeyboardInterrupt, SystemExit)):
                                raise
                            self._set(downloadedBytes=0, totalBytes=artifact["size"], phase="downloading",
                                      bytesPerSecond=0, reconnecting=False)
                    if archive is None:
                        archive = stage / "update.zip"
                        self._download(client, artifact, archive)
                        extract_update(archive, payload)
                        validate_bundle(payload, system)
                self.staged = {"version": version, "path": str(payload), "archive": str(archive),
                               "platform": system, "artifact": artifact if not is_delta else delta, "isDelta": is_delta}
                accepted = True
                self.recovery = None
                self._set(status="ready", downloadedBytes=self.staged["artifact"]["size"], totalBytes=self.staged["artifact"]["size"],
                          bytesPerSecond=0, phase="", installPrepared=False, error="")
                return self.status()
            except UpdateCancelled as error:
                self._set(status="idle", downloadedBytes=self.state["downloadedBytes"],
                          bytesPerSecond=0, reconnecting=False, phase="", error=str(error))
                raise
            except Exception as error:
                self._fail(str(error) if isinstance(error, UpdateError) else "无法完成更新，请稍后重试")
                if isinstance(error, UpdateError):
                    raise
                raise UpdateError("无法完成更新，请稍后重试") from error
            finally:
                if not accepted and stage is not None:
                    shutil.rmtree(stage, ignore_errors=True)

    def install(self):
        with self._gate("install"):
            accepted = False
            try:
                if not self.staged:
                    raise UpdateError("更新尚未准备好安装")
                executable = os.environ.get("OPENDESIGN_APP_EXECUTABLE", "").strip()
                parent_pid = int(os.environ.get("OPENDESIGN_APP_PID", "0") or 0)
                if not executable or parent_pid <= 0:
                    raise UpdateError("安装更新由桌面壳处理")
                system = self.staged["platform"]
                if not system.startswith("darwin"):
                    raise UpdateError("当前系统不支持自动更新")
                target = str(self._target_path(system))
                staged_artifact = self.staged["artifact"]
                archive = Path(self.staged["archive"])
                if archive.stat().st_size != staged_artifact["size"] or _sha256(archive).lower() != staged_artifact["sha256"].lower():
                    raise UpdateError("更新文件损坏或被篡改")
                if not Path(self.staged["path"]).is_dir():
                    raise UpdateError("更新尚未准备好安装")
                validate_bundle(self.staged["path"], system)
                _require_install_space(self.staged["path"], target)
                work = self.root / f"install-{os.urandom(6).hex()}"
                work.mkdir(parents=True)
                accepted = True  # Recovery records must survive helper/launch failures.
                request = work / "request.json"
                result = work / "result.json"
                backup = work / "backup.app"
                body = {"schema": 1, "dataDir": str(self.data_dir), "parentPid": parent_pid,
                        "platform": system, "targetPath": target, "stagedPath": self.staged["path"],
                        "backupPath": str(backup), "preparedPath": str(work / "prepared"),
                        "resultPath": str(result), "waitTimeoutSec": 120}
                self.recovery = {"status": "failed", "phase": "prepare", "error": "更新助手尚未启动",
                                 "backupPath": str(backup), "restored": False, "launched": False,
                                 "parentExited": False, "resultPath": str(result), "requestPath": str(request)}
                self._set(status="installing", phase="preparing", installPrepared=False, error="")
                request.write_text(json.dumps(body), encoding="utf-8")
                result.write_text(json.dumps(self.recovery), encoding="utf-8")
                relaunch_args = ["--data-dir", str(self.data_dir)]
                # --data-dir isolates Python storage, not Chromium's profile. A
                # caller that launched Electron with an explicit profile must
                # preserve that flag across the helper's detached relaunch too.
                profile_dir = os.environ.get("OPENDESIGN_WEB_VIEW_PROFILE_DIR", "").strip()
                if profile_dir:
                    profile = Path(profile_dir)
                    if not profile.is_absolute() or "\0" in profile_dir:
                        raise UpdateError("WebView 配置目录无效")
                    relaunch_args.append(f"--user-data-dir={profile}")
                subprocess.Popen([executable, "--opendesign-update-helper", str(request), *relaunch_args],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
                self.recovery.update(status="prepared", phase="wait_parent", error="")
                self._set(installPrepared=True, phase="restarting")
                return None
            except Exception as error:
                message = "应用无法退出，已取消安装" if isinstance(error, OSError) else str(error)
                if not isinstance(error, UpdateError):
                    message = "无法准备安装更新"
                self._fail(message)
                raise UpdateError(message) from error
            finally:
                if not accepted:
                    self.recovery = None

    def confirm_startup(self):
        with self.lock:
            recovery = self.recovery
            if not recovery:
                return None
            result_path = recovery.get("resultPath")
            if result_path:
                try:
                    value = json.loads(Path(result_path).read_text(encoding="utf-8"))
                    if isinstance(value, dict) and value.get("status") in {"failed", "prepared", "rolled_back", "launched"}:
                        recovery = {**recovery, **value}
                except (OSError, ValueError):
                    pass
            self.recovery = recovery
            if recovery.get("status") == "launched":
                self.staged = None
                self.verified = None
                self.recovery = None
                self._set(status="idle", phase="", installPrepared=False, error="")
                return None
            message = recovery.get("error") or "更新助手未完成安装，已保留原应用"
            self._set(status="error", phase="recovery", installPrepared=False, error=str(message))
            return None


def engine_for(data_dir):
    key = str(Path(data_dir).resolve())
    with _STATE_GUARD:
        return _ENGINES.setdefault(key, UpdateEngine(key))
