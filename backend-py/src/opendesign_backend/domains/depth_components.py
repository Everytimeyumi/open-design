"""User-consented depth component downloads for the darwin/arm64 MPS runtime.

Status only inspects local files and (once) signed release metadata. Only
start_download transfers component bytes. The state file is the recovery log;
partial files themselves are the resume checkpoints.
"""
from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import ipaddress
import json
import os
import platform as host_platform
import re
import shutil
import socket
import stat
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import urljoin, urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

MODEL_SIZE = 116440756
MODEL_SHA256 = "13379300b739e659f076a59d52e9801bd8d38c541a7e71f73bbca4dcfb013609"
MAX_MANIFEST_BYTES = 1 << 20
MAX_ARCHIVE_FILES = 50_000
MAX_EXPANDED_BYTES = 3 << 30
SPACE_RESERVE_BYTES = 256 << 20
PAUSE_MESSAGE = "下载已暂停，已下载的文件会保留。点击继续下载即可续传。"
_HEX256 = re.compile(r"^[0-9a-fA-F]{64}$")
_CHUNK = 1 << 20


class DepthComponentError(Exception):
    """An actionable component metadata, network, integrity or installation error."""


@dataclass(frozen=True)
class _Layout:
    root: Path
    python: Path
    bundled_python: Path
    worker: Path
    archive: Path
    model: Path


def _layout(data_dir: Path) -> _Layout:
    root = data_dir / "runtimes" / "depth" / "v1" / "darwin-arm64"
    return _Layout(
        root, root / ".venv" / "bin" / "python", root / ".python" / "bin" / "python3.11",
        root / "worker", data_dir / "downloads" / "depth-runtime-v1-darwin-arm64.zip",
        data_dir / "models" / "video-depth-anything-small" / "v1" / "checkpoints" / "video_depth_anything_vits.pth",
    )


def _strict_json(raw: bytes) -> dict:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result
    value = json.loads(raw, object_pairs_hook=pairs)
    if not isinstance(value, dict):
        raise ValueError("expected JSON object")
    return value


def _public_key() -> Ed25519PublicKey:
    encoded = os.environ.get("OPENDESIGN_DEPTH_PUBLIC_KEY", "").strip()
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) != 32:
            raise ValueError
        return Ed25519PublicKey.from_public_bytes(raw)
    except (ValueError, binascii.Error) as error:
        raise DepthComponentError("缺少可信的深度组件公钥 OPENDESIGN_DEPTH_PUBLIC_KEY") from error


def _verify_manifest(raw: bytes) -> dict:
    if len(raw) > MAX_MANIFEST_BYTES:
        raise DepthComponentError("深度组件清单超过大小限制")
    try:
        envelope = _strict_json(raw)
        if set(envelope) != {"payload", "signature"}:
            raise ValueError
        payload = base64.b64decode(envelope["payload"], validate=True)
        signature = base64.b64decode(envelope["signature"], validate=True)
        if len(signature) != 64:
            raise ValueError
        _public_key().verify(signature, payload)
        manifest = _strict_json(payload)
        if set(manifest) - {"version", "runtime", "runtimes", "model"}:
            raise ValueError
        if manifest.get("version") not in (1, 2) or not isinstance(manifest.get("model"), dict):
            raise ValueError
        return manifest
    except (ValueError, KeyError, TypeError, InvalidSignature, binascii.Error) as error:
        raise DepthComponentError("深度组件清单签名验证失败") from error


def _artifact(value: object, *, expanded: bool = False) -> dict:
    if not isinstance(value, dict):
        raise DepthComponentError("深度组件描述无效")
    allowed = {"urls", "size", "sha256", "parts"} | ({"files", "expandedSize"} if expanded else set())
    if set(value) - allowed:
        raise DepthComponentError("深度组件描述包含未知字段")
    size = value.get("size")
    digest = value.get("sha256")
    if type(size) is not int or size <= 0 or not isinstance(digest, str) or not _HEX256.fullmatch(digest):
        raise DepthComponentError("深度组件下载大小或哈希无效")
    urls = value.get("urls") or []
    parts = value.get("parts") or []
    if (not isinstance(urls, list) or any(not isinstance(url, str) for url in urls)
            or (not urls and not isinstance(parts, list)) or (not urls and not parts)):
        raise DepthComponentError("深度组件下载地址无效")
    for url in urls:
        _safe_url(url)
    result = {**value, "sha256": digest.lower()}
    if parts:
        if expanded and (not isinstance(parts, list) or len(parts) > 16):
            raise DepthComponentError("深度组件分片数量超过限制")
        checked = []
        total = 0
        for part in parts:
            item = _artifact(part)
            if item["size"] >= 2 << 30:
                raise DepthComponentError("深度组件分片描述无效")
            total += item["size"]
            checked.append(item)
        if total != size:
            raise DepthComponentError("深度组件分片大小与完整包不一致")
        result["parts"] = checked
    if expanded:
        files, expanded_size = value.get("files", 0), value.get("expandedSize", 0)
        if type(files) is not int or type(expanded_size) is not int:
            raise DepthComponentError("深度组件解压描述无效")
        if files < 0 or files > MAX_ARCHIVE_FILES or expanded_size < 0 or expanded_size > MAX_EXPANDED_BYTES:
            raise DepthComponentError("深度组件解压体积或文件数超过安全上限")
    return result


def _manifest_source() -> str:
    value = os.environ.get("OPENDESIGN_DEPTH_MANIFEST_URL", "").strip()
    if not value:
        raise DepthComponentError("深度组件下载地址未配置，暂不可用")
    return value


def _manifest_artifacts(raw: bytes) -> tuple[dict, dict]:
    manifest = _verify_manifest(raw)
    try:
        runtime = manifest.get("runtime")
        if runtime is None and isinstance(manifest.get("runtimes"), dict):
            runtime = manifest["runtimes"]["darwin-arm64/mps"]
        return _artifact(runtime, expanded=True), _artifact(manifest["model"])
    except KeyError as error:
        raise DepthComponentError("深度组件清单缺少对应的 darwin-arm64/mps 运行包") from error


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.lower() == "localhost"


def _safe_url(value: str) -> str:
    if not isinstance(value, str) or value != value.strip() or any(ord(char) < 32 for char in value) or "\\" in value:
        raise DepthComponentError("组件下载地址不安全")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError as error:
        raise DepthComponentError("组件下载地址不安全") from error
    if not host or parsed.username is not None or parsed.password is not None or parsed.fragment:
        raise DepthComponentError("组件下载地址不安全")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and _is_loopback(host)):
        raise DepthComponentError("组件下载地址必须使用 HTTPS")
    if port is not None and not 0 < port < 65536:
        raise DepthComponentError("组件下载地址端口无效")
    loopback_host = _is_loopback(host)
    try:
        addresses = socket.getaddrinfo(host, port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except OSError as error:
        raise DepthComponentError("组件下载地址解析失败") from error
    for address in addresses:
        ip = ipaddress.ip_address(address[4][0])
        if loopback_host:
            if not ip.is_loopback:
                raise DepthComponentError("组件下载地址禁止指向非回环网络")
        elif not ip.is_global or ip.is_multicast or ip.is_unspecified:
            raise DepthComponentError("组件下载地址禁止指向本机私网或链路本地网络")
    return value


def _request(client: httpx.Client, url: str, *, headers=None):
    for _ in range(6):
        url = _safe_url(url)
        request = client.build_request("GET", url, headers={"User-Agent": "OpenDesign-DepthRuntime", "Accept-Encoding": "identity", **(headers or {})},
                                       extensions={"timeout": {"connect": 30, "read": 30, "write": 30, "pool": 30}})
        response = client.send(request, stream=True, follow_redirects=False)
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("location")
        response.close()
        if not location:
            raise DepthComponentError("组件下载重定向无效")
        url = urljoin(url, location)
    raise DepthComponentError("组件下载重定向次数过多")


def _fetch_manifest(client: httpx.Client, url: str) -> bytes:
    last_error = None
    for _ in range(3):
        try:
            with contextlib.closing(_request(client, url)) as response:
                if response.status_code != 200:
                    raise DepthComponentError(f"深度组件清单返回 HTTP {response.status_code}")
                chunks, size = [], 0
                for chunk in response.iter_raw():
                    size += len(chunk)
                    if size > MAX_MANIFEST_BYTES:
                        raise DepthComponentError("深度组件清单超过大小限制")
                    chunks.append(chunk)
                return b"".join(chunks)
        except (httpx.HTTPError, DepthComponentError) as error:
            last_error = error
    raise DepthComponentError(f"获取深度组件清单失败：{last_error}")


def _fsync_dir(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=False, sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        _fsync_dir(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _matches(path: Path, artifact: dict) -> bool:
    try:
        info = path.stat()
        return stat.S_ISREG(info.st_mode) and info.st_size == artifact["size"] and _sha256(path) == artifact["sha256"]
    except OSError:
        return False


def _resume_offset(path: Path, artifact: dict) -> int:
    try:
        size = path.stat().st_size
        return size if 0 < size < artifact["size"] else 0
    except OSError:
        return 0


def _download(client: httpx.Client, artifact: dict, target: Path, progress, stop: threading.Event, base: int = 0) -> None:
    partial = target.with_name(target.name + ".download")
    partial.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    if _matches(partial, artifact):
        os.replace(partial, target)
        progress(base + artifact["size"])
        return
    parts = artifact.get("parts") or []
    if parts:
        completed = 0
        for index, part in enumerate(parts):
            _download(client, part, target.with_name(f"{target.name}.part-{index + 1:03d}"),
                      lambda value: progress(base + completed + value), stop)
            completed += part["size"]
        assembled = target.with_name(target.name + ".assemble")
        with assembled.open("wb") as output:
            for index in range(len(parts)):
                with target.with_name(f"{target.name}.part-{index + 1:03d}").open("rb") as source:
                    shutil.copyfileobj(source, output, _CHUNK)
            output.flush()
            os.fsync(output.fileno())
        if not _matches(assembled, artifact):
            assembled.unlink(missing_ok=True)
            raise DepthComponentError("重组深度组件 SHA-256 校验失败")
        os.replace(assembled, target)
        for index in range(len(parts)):
            target.with_name(f"{target.name}.part-{index + 1:03d}").unlink(missing_ok=True)
        progress(base + artifact["size"])
        return

    last_error = None
    for url in artifact["urls"]:
        for _ in range(3):
            if stop.is_set():
                raise _Paused()
            offset = _resume_offset(partial, artifact)
            if offset > artifact["size"]:
                partial.unlink(missing_ok=True)
                offset = 0
            progress(base + offset)
            try:
                with contextlib.closing(_request(client, url, headers={"Range": f"bytes={offset}-"} if offset else None)) as response:
                    if response.status_code in (404, 410):
                        raise DepthComponentError(f"下载源未找到对应组件文件：HTTP {response.status_code}")
                    if response.status_code not in (200, 206):
                        raise DepthComponentError(f"下载源返回 HTTP {response.status_code}")
                    if response.status_code == 200:
                        offset = 0
                    content_range = response.headers.get("content-range", "")
                    expected_range = f"bytes {offset}-" if offset else ""
                    if offset and (response.status_code != 206 or not content_range.startswith(expected_range)):
                        raise DepthComponentError("下载源未正确支持断点续传")
                    mode = "ab" if offset else "wb"
                    with partial.open(mode) as output:
                        downloaded = offset
                        for chunk in response.iter_raw():
                            output.write(chunk)
                            downloaded += len(chunk)
                            if downloaded > artifact["size"]:
                                raise DepthComponentError("下载大小超过清单限制")
                            progress(base + downloaded)
                            if stop.is_set():
                                raise _Paused()
                        output.flush()
                        os.fsync(output.fileno())
                if not _matches(partial, artifact):
                    if partial.exists() and partial.stat().st_size == artifact["size"]:
                        partial.unlink()
                    raise DepthComponentError("组件大小或 SHA-256 校验失败")
                os.replace(partial, target)
                _fsync_dir(target.parent)
                progress(base + artifact["size"])
                return
            except _Paused:
                raise
            except (httpx.HTTPError, OSError, DepthComponentError) as error:
                last_error = error
                if stop.is_set():
                    raise _Paused() from error
                if _matches(partial, artifact):
                    break
    raise DepthComponentError(f"深度组件下载失败：{last_error or '没有可用下载源'}")


def _archive_name(name: str) -> PurePosixPath:
    portable = name.replace("\\", "/")
    path = PurePosixPath(portable)
    if not portable or ":" in portable or path.is_absolute() or ".." in path.parts or "\x00" in portable:
        raise DepthComponentError("深度组件压缩包包含越界路径")
    if path.as_posix() in (".", ""):
        raise DepthComponentError("深度组件压缩包包含无效路径")
    return path


def _extract(archive: Path, destination: Path, artifact: dict, stop: threading.Event) -> None:
    try:
        with zipfile.ZipFile(archive) as bundle:
            infos = bundle.infolist()
            if len(infos) > MAX_ARCHIVE_FILES:
                raise DepthComponentError("深度组件压缩包文件数量超过安全上限")
            expanded = sum(info.file_size for info in infos)
            if expanded > MAX_EXPANDED_BYTES:
                raise DepthComponentError("深度组件解压体积超过安全上限")
            if artifact.get("files") and len(infos) != artifact["files"]:
                raise DepthComponentError("深度组件压缩包文件数量与清单不一致")
            if artifact.get("expandedSize") and expanded != artifact["expandedSize"]:
                raise DepthComponentError("深度组件解压体积与清单不一致")
            seen = set()
            for info in infos:
                if stop.is_set():
                    raise _Paused()
                relative = _archive_name(info.filename)
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode) or (info.create_system == 3 and stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)):
                    raise DepthComponentError("深度组件压缩包不允许符号链接或特殊文件")
                if relative.as_posix() in seen:
                    raise DepthComponentError("深度组件压缩包包含重复路径")
                seen.add(relative.as_posix())
                target = destination.joinpath(*relative.parts)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True, mode=0o750)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
                with bundle.open(info) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output, _CHUNK)
                target.chmod(0o750 if mode & 0o111 else 0o640)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError) as error:
        raise DepthComponentError("深度组件压缩包格式无效") from error


def _publish_directory(stage: Path, destination: Path) -> None:
    """Publish a verified runtime, restoring the previous root if rename fails."""
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    backup = destination.with_name(f".{destination.name}.backup-{uuid.uuid4().hex}")
    existed = destination.exists()
    if existed:
        os.replace(destination, backup)
    try:
        os.replace(stage, destination)
        _fsync_dir(destination.parent)
    except BaseException:
        if existed and not destination.exists():
            os.replace(backup, destination)
            _fsync_dir(destination.parent)
        raise
    if existed:
        shutil.rmtree(backup)


class _Paused(Exception):
    pass


class ComponentManager:
    def __init__(self, data_dir: str | os.PathLike[str], *, platform: str | None = None, client: httpx.Client | None = None):
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.platform = platform or f"{host_platform.system().lower()}-{host_platform.machine().lower()}"
        self.layout = _layout(self.data_dir)
        self._client = client or httpx.Client(trust_env=False)
        self._owns_client = client is None
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._slot = None
        self._closed = False
        self._last_progress_save = 0.0
        self._state_path = self.data_dir / "downloads" / "depth-component-state.json"
        self._state: dict = {"status": "not_installed", "variant": "mps", "dataDir": str(self.data_dir),
                             "downloadBytes": 0, "requiredBytes": 0, "freeBytes": 0, "downloadedBytes": 0}
        persisted = self._read_state()
        if persisted:
            self._state = persisted
            if self._state.get("status") in ("downloading", "installing"):
                self._state.update(status="paused", error=PAUSE_MESSAGE)
        if not self._supported:
            self._state.update(status="unsupported", variant="cpu" if self.platform == "windows-amd64" else "mps",
                               error="当前平台不支持深度组件下载，仅支持 darwin-arm64 MPS")
        if self._installed():
            self._state.update(status="ready", error="")

    @property
    def _supported(self) -> bool:
        return self.platform == "darwin-arm64"

    def _read_state(self) -> dict:
        try:
            value = _strict_json(self._state_path.read_bytes())
            allowed = {"status", "variant", "dataDir", "downloadBytes", "requiredBytes", "freeBytes", "downloadedBytes", "error",
                       "manifestSHA256", "manifestURL", "approvedDownloadBytes", "approvedRequiredBytes", "runtimeSHA256", "modelSHA256", "operation"}
            if set(value) - allowed or value.get("status") not in {"not_installed", "downloading", "installing", "ready", "paused", "error", "unsupported"}:
                return {}
            for key in ("downloadBytes", "requiredBytes", "freeBytes", "downloadedBytes", "approvedDownloadBytes", "approvedRequiredBytes"):
                if key in value and (type(value[key]) is not int or value[key] < 0):
                    return {}
            for key in ("variant", "dataDir", "error", "manifestSHA256", "manifestURL", "operation"):
                if key in value and not isinstance(value[key], str):
                    return {}
            return value
        except (OSError, ValueError, TypeError):
            return {}

    def _save_locked(self) -> None:
        self._state["dataDir"] = str(self.data_dir)
        self._state["variant"] = "mps"
        self._state["freeBytes"] = shutil.disk_usage(self.data_dir if self.data_dir.exists() else self.data_dir.parent).free
        _atomic_json(self._state_path, self._state)

    def _installed(self) -> bool:
        if not self._supported:
            return False
        try:
            receipt = _strict_json((self.layout.root / ".installation.json").read_bytes())
            expected = {"size": receipt["size"], "sha256": receipt["sha256"]}
            if type(expected["size"]) is not int or expected["size"] <= 0 or not _HEX256.fullmatch(expected["sha256"]):
                return False
        except (OSError, ValueError, TypeError, KeyError):
            expected = {"size": MODEL_SIZE, "sha256": MODEL_SHA256}
        try:
            return (stat.S_ISREG(self.layout.python.stat().st_mode) and os.access(self.layout.python, os.X_OK)
                    and stat.S_ISREG(self.layout.bundled_python.stat().st_mode) and os.access(self.layout.bundled_python, os.X_OK)
                    and self.layout.worker.is_dir() and _matches(self.layout.model, expected))
        except OSError:
            return False

    def _runtime_ready(self) -> bool:
        try:
            return all(stat.S_ISREG(path.stat().st_mode) and os.access(path, os.X_OK)
                       for path in (self.layout.python, self.layout.bundled_python)) and self.layout.worker.is_dir()
        except OSError:
            return False

    def _plan(self, raw: bytes) -> tuple[int, int]:
        runtime, model = _manifest_artifacts(raw)
        runtime_ready = self._runtime_ready()
        archive_ready = runtime_ready or _matches(self.layout.archive, runtime)
        model_ready = _matches(self.layout.model, model)
        download = (0 if archive_ready else runtime["size"]) + (0 if model_ready else model["size"])
        required = (0 if archive_ready else runtime["size"] * (2 if runtime.get("parts") else 1))
        required += (0 if runtime_ready else runtime.get("expandedSize") or runtime["size"] * 2)
        required += (0 if model_ready else model["size"]) + SPACE_RESERVE_BYTES
        return download, required

    def _fetch_plan(self) -> tuple[bytes, int, int]:
        source = _manifest_source()
        raw = _fetch_manifest(self._client, source)
        _manifest_artifacts(raw)
        return raw, *self._plan(raw)

    def status(self, refresh: bool = False) -> dict:
        with self._lock:
            if not self._supported:
                state = dict(self._state)
                state.update(status="unsupported", error="当前平台不支持深度组件下载，仅支持 darwin-arm64 MPS")
                return self._public_locked(state)
            if self._thread and self._thread.is_alive():
                return self._public_locked(self._state)
            if self._installed():
                self._state.update(status="ready", error="")
                self._save_locked()
                return self._public_locked(self._state)
            if self._state.get("status") == "error" and not refresh:
                self._save_locked()
                return self._public_locked(self._state)
            needs_metadata = refresh or not self._state.get("manifestSHA256")
            if needs_metadata:
                try:
                    raw, download, required = self._fetch_plan()
                    self._state.update(manifestSHA256=hashlib.sha256(raw).hexdigest(),
                                       manifestURL=_manifest_source(),
                                       downloadBytes=download, requiredBytes=required,
                                       approvedDownloadBytes=download, approvedRequiredBytes=required,
                                       downloadedBytes=max(0, min(download, self._state.get("downloadedBytes", 0))),
                                       error="", status="not_installed")
                except DepthComponentError as error:
                    if refresh and self._state.get("manifestSHA256"):
                        # A failed refresh must not erase the already confirmed plan.
                        return self._public_locked(self._state)
                    self._state.update(status="error", error=str(error), dataDir=str(self.data_dir), variant="mps")
                    self._save_locked()
                    return self._public_locked(self._state)
            else:
                self._state["status"] = "paused" if self._state.get("status") == "paused" or self._state.get("downloadedBytes") else "not_installed"
                if self._state.get("error") and self._state.get("status") == "paused" and "签名" not in self._state["error"]:
                    self._state["error"] = ""
            self._save_locked()
            return self._public_locked(self._state)

    @staticmethod
    def _public_locked(state: dict) -> dict:
        keys = ("status", "variant", "dataDir", "downloadBytes", "requiredBytes", "freeBytes", "downloadedBytes", "error")
        return {key: state.get(key, 0 if key.endswith("Bytes") else "") for key in keys
                if key != "error" or state.get(key)}

    def start_download(self) -> dict:
        import fcntl
        with self._lock:
            if self._closed:
                raise DepthComponentError("工作区正在关闭，请稍后再下载")
            state = self.status()
            if state["status"] == "unsupported":
                raise DepthComponentError(state["error"])
            if state["status"] == "ready":
                return state
            if self._thread and self._thread.is_alive():
                return state
            lock_path = self.data_dir / "downloads" / ".depth-component-install.lock"
            lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
            slot = lock_path.open("a+")
            try:
                fcntl.flock(slot.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                slot.close()
                return self.status()
            self._slot = slot
            self._stop = threading.Event()
            self._state.update(status="downloading", error="", operation=uuid.uuid4().hex)
            self._save_locked()
            self._thread = threading.Thread(target=self._run, name="depth-components", daemon=True)
            self._thread.start()
            return self._public_locked(self._state)

    def pause_download(self) -> dict:
        with self._lock:
            self._stop.set()
            thread = self._thread
        if thread and thread.is_alive():
            thread.join()
        with self._lock:
            if not self._installed() and self._state.get("status") != "error":
                self._state.update(status="paused", error=PAUSE_MESSAGE)
                self._save_locked()
            return self._public_locked(self._state)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self.pause_download()
        if self._owns_client:
            self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _progress(self, base: int, total: int) -> None:
        with self._lock:
            self._state["downloadedBytes"] = min(total, base)
            now = time.monotonic()
            if now - self._last_progress_save >= 0.25:
                self._save_locked()
                self._last_progress_save = now

    def _run(self) -> None:
        operation = self._state["operation"]
        deadline = threading.Timer(2 * 60 * 60, self._stop.set)
        deadline.daemon = True
        deadline.start()
        try:
            with self._lock:
                saved = dict(self._state)
            if not saved.get("manifestSHA256"):
                raise DepthComponentError("缺少已确认的组件下载计划，请重新检查")
            # The approved bytes cannot silently grow between consent and install.
            raw, download, required = self._fetch_plan()
            if (hashlib.sha256(raw).hexdigest() != saved["manifestSHA256"] or download > saved["approvedDownloadBytes"]
                    or required > saved["approvedRequiredBytes"]):
                raise DepthComponentError("组件下载信息已变化，请重新检查大小和空间后再确认下载")
            runtime, model = _manifest_artifacts(raw)
            free = shutil.disk_usage(self.data_dir).free
            if free < required:
                raise DepthComponentError(f"磁盘空间不足：需预留 {required} 字节，当前可用 {free} 字节")
            downloaded = min(saved.get("downloadedBytes", 0), runtime["size"]) if self._runtime_ready() or _matches(self.layout.archive, runtime) else 0
            if not self._runtime_ready():
                if not _matches(self.layout.archive, runtime):
                    self._progress(0, runtime["size"])
                    _download(self._client, runtime, self.layout.archive,
                              lambda value: self._progress(value, runtime["size"]), self._stop)
                    downloaded = runtime["size"]
                with self._lock:
                    self._state.update(status="installing", downloadedBytes=min(download, downloaded))
                    self._save_locked()
                self.layout.root.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
                stage = Path(__import__("tempfile").mkdtemp(prefix=".depth-runtime-stage-", dir=self.layout.root.parent))
                try:
                    _extract(self.layout.archive, stage, runtime, self._stop)
                    python = stage / ".venv" / "bin" / "python"
                    bundled = stage / ".python" / "bin" / "python3.11"
                    if not (python.is_file() and bundled.is_file() and os.access(bundled, os.X_OK) and (stage / "worker" / "depth_capture").is_dir()):
                        raise DepthComponentError("深度组件缺少可执行 Python 或 worker/depth_capture")
                    python.chmod(0o750)
                    if self._stop.is_set():
                        raise _Paused()
                    _publish_directory(stage, self.layout.root)
                finally:
                    if stage.exists():
                        shutil.rmtree(stage)
            if not _matches(self.layout.model, model):
                if self._stop.is_set():
                    raise _Paused()
                self.layout.model.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
                self._progress(downloaded, download)
                _download(self._client, model, self.layout.model, lambda value: self._progress(downloaded + value, download), self._stop)
            if self._stop.is_set():
                raise _Paused()
            _atomic_json(self.layout.root / ".installation.json", {"size": model["size"], "sha256": model["sha256"]})
            with self._lock:
                if self._state.get("operation") != operation:
                    return
                self._state.update(status="ready", downloadedBytes=download, error="")
                self._save_locked()
        except _Paused:
            with self._lock:
                if self._state.get("operation") == operation:
                    self._state.update(status="paused", error=PAUSE_MESSAGE)
                    self._save_locked()
        except Exception as error:
            with self._lock:
                if self._state.get("operation") == operation:
                    message = str(error) if isinstance(error, DepthComponentError) else f"组件安装未完成：{error}"
                    self._state.update(status="ready" if self._installed() else "error", error="" if self._installed() else message)
                    self._save_locked()
        finally:
            deadline.cancel()
            with self._lock:
                self._thread = None
                self._state.pop("operation", None)
                self._save_locked()
                if self._slot is not None:
                    self._slot.close()
                    self._slot = None
