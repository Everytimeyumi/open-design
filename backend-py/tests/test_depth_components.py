import base64
import hashlib
import io
import json
import os
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

# Keep the standalone suite runnable in an uninstalled source checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from opendesign_backend.domains import depth_components as dc
from opendesign_backend.domains import desktop_bridge


def _zip_bytes(entries=None, comment=b""):
    entries = entries or {
        ".venv/bin/python": b"#!/bin/sh\n",
        ".python/bin/python3.11": b"#!/bin/sh\n",
        "worker/depth_capture/__init__.py": b"",
    }
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_STORED) as bundle:
        bundle.comment = comment
        for name, body in entries.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (0o100755 if "python" in name else 0o100644) << 16
            bundle.writestr(info, body)
    return output.getvalue()


class Release:
    def __init__(self, tmp_path):
        self.key = Ed25519PrivateKey.generate()
        self.runtime = _zip_bytes()
        self.model = b"depth-model" * 100
        self.manifest = None
        self.hits = []
        self.ranges = []
        self.files = {}
        self.gate = None
        self.hold_chunks = False
        self.entered = threading.Event()
        self.release = threading.Event()
        self.chunk_release = threading.Event()
        self.server = None

    def sign(self):
        manifest = {
            "version": 1,
            "runtime": {"urls": [f"{self.url}/runtime.zip"], "size": len(self.runtime),
                        "sha256": hashlib.sha256(self.runtime).hexdigest(), "files": 3,
                        "expandedSize": sum(len(value) for value in {
                            ".venv/bin/python": b"#!/bin/sh\n", ".python/bin/python3.11": b"#!/bin/sh\n",
                            "worker/depth_capture/__init__.py": b""}.values())},
            "model": {"urls": [f"{self.url}/model.pth"], "size": len(self.model),
                      "sha256": hashlib.sha256(self.model).hexdigest()},
        }
        self.manifest = manifest
        payload = json.dumps(manifest, separators=(",", ":")).encode()
        self.signed = json.dumps({"payload": base64.b64encode(payload).decode(),
                                  "signature": base64.b64encode(self.key.sign(payload)).decode()}).encode()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def start(self):
        release = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                release.hits.append(self.path)
                if self.path == "/manifest":
                    body, kind = release.signed, "application/json"
                elif self.path == "/runtime.zip":
                    body, kind = release.runtime, "application/zip"
                elif self.path == "/model.pth":
                    body, kind = release.model, "application/octet-stream"
                elif self.path in release.files:
                    body, kind = release.files[self.path], "application/octet-stream"
                else:
                    self.send_error(404)
                    return
                offset = int(self.headers.get("Range", "bytes=0-").split("=")[1].split("-")[0])
                if offset:
                    release.ranges.append(offset)
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {offset}-{len(body) - 1}/{len(body)}")
                    body = body[offset:]
                else:
                    self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Type", kind)
                self.end_headers()
                if release.gate and self.path == release.gate:
                    head = min(max(16, len(body) // 2), 64 << 10)
                    self.wfile.write(body[:head])
                    self.wfile.flush()
                    release.entered.set()
                    if release.hold_chunks:
                        release.chunk_release.wait(10)
                    else:
                        release.release.wait(10)
                    self.wfile.write(body[head:])
                else:
                    self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.sign()

    def close(self):
        self.release.set()
        self.chunk_release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


@pytest.fixture
def release(tmp_path, monkeypatch):
    value = Release(tmp_path)
    value.start()
    monkeypatch.setenv("OPENDESIGN_DEPTH_MANIFEST_URL", value.url + "/manifest")
    monkeypatch.setenv("OPENDESIGN_DEPTH_PUBLIC_KEY", base64.b64encode(value.key.public_key().public_bytes_raw()).decode())
    yield value
    value.close()


def manager(tmp_path, **kwargs):
    return dc.ComponentManager(tmp_path / "data", platform="darwin-arm64",
                               client=httpx.Client(trust_env=False), **kwargs)


def wait_for(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition timed out")


def ready(tmp_path):
    return (manager(tmp_path).status()["status"] == "ready")


def test_status_contract_never_downloads_and_unsupported(release, tmp_path):
    component = manager(tmp_path)
    state = component.status()
    assert set(state) == {"status", "variant", "dataDir", "downloadBytes", "requiredBytes", "freeBytes", "downloadedBytes"}
    assert state["status"] == "not_installed"
    assert state["variant"] == "mps"
    assert state["downloadBytes"] == len(release.runtime) + len(release.model)
    assert state["requiredBytes"] > state["downloadBytes"]
    assert state["freeBytes"] > 0
    assert release.hits == ["/manifest"]
    component.close()
    unsupported = dc.ComponentManager(tmp_path, platform="windows-amd64")
    assert unsupported.status()["status"] == "unsupported"
    with pytest.raises(dc.DepthComponentError):
        unsupported.start_download()
    assert release.hits == ["/manifest"]


def test_missing_public_key_fails_closed(release, tmp_path, monkeypatch):
    monkeypatch.delenv("OPENDESIGN_DEPTH_PUBLIC_KEY")
    component = manager(tmp_path)
    state = component.status()
    assert state["status"] == "error"
    assert "公钥" in state["error"]
    assert release.hits == ["/manifest"]
    component.close()


def test_missing_manifest_configuration_fails_closed(release, tmp_path, monkeypatch):
    monkeypatch.delenv("OPENDESIGN_DEPTH_MANIFEST_URL")
    component = manager(tmp_path)
    state = component.status()
    assert state["status"] == "error"
    assert "未配置" in state["error"]
    assert release.hits == []
    component.close()


@pytest.mark.parametrize("tamper", ["signature", "unsigned"])
def test_signature_and_hash_failures(release, tmp_path, tamper):
    if tamper == "signature":
        envelope = json.loads(release.signed)
        envelope["signature"] = base64.b64encode(b"x" * 64).decode()
        release.signed = json.dumps(envelope).encode()
    elif tamper == "unsigned":
        release.signed = json.dumps(release.manifest).encode()
    else:
        release.manifest["model"]["sha256"] = "0" * 64
        payload = json.dumps(release.manifest, separators=(",", ":")).encode()
        release.signed = json.dumps({"payload": base64.b64encode(payload).decode(),
                                     "signature": base64.b64encode(release.key.sign(payload)).decode()}).encode()
    component = manager(tmp_path)
    state = component.status()
    assert state["status"] == "error"
    assert state["error"]
    assert all(hit == "/manifest" for hit in release.hits)
    component.close()


def test_downloaded_hash_failure_enters_error(release, tmp_path):
    original = release.model
    release.model = b"x" * len(original)
    component = manager(tmp_path)
    component.start_download()
    wait_for(lambda: not component._thread or not component._thread.is_alive())
    assert component.status()["status"] == "error"
    assert "SHA-256" in component.status()["error"]
    assert not component.layout.model.exists()
    assert not component.layout.model.with_name(component.layout.model.name + ".download").exists()
    component.close()


@pytest.mark.parametrize("name", ["../escape", "/absolute", "C:/windows", "..\\escape", "link"])
def test_zip_path_traversal_and_symlink_rejected(release, tmp_path, name):
    if name == "link":
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as bundle:
            info = zipfile.ZipInfo("link")
            info.create_system = 3
            info.external_attr = 0o120777 << 16
            bundle.writestr(info, "../../outside")
        release.runtime = output.getvalue()
    else:
        release.runtime = _zip_bytes({name: b"bad"})
    release.sign()
    component = manager(tmp_path)
    component.start_download()
    wait_for(lambda: not component._thread or not component._thread.is_alive())
    assert component.status()["status"] == "error"
    assert not (tmp_path / "escape").exists()
    assert not component.layout.root.exists()
    component.close()


def test_unsafe_urls_rejected(release, tmp_path, monkeypatch):
    for url in ("file:///etc/passwd", "http://example.com/runtime.zip", "https://user:pass@example.com/a",
                "https://127.0.0.1@evil.example/a", "https://[::1/a"):
        release.manifest["model"]["urls"] = [url]
        payload = json.dumps(release.manifest, separators=(",", ":")).encode()
        release.signed = json.dumps({"payload": base64.b64encode(payload).decode(),
                                     "signature": base64.b64encode(release.key.sign(payload)).decode()}).encode()
        component = manager(tmp_path)
        assert component.status()["status"] == "error"
        component.close()


def test_insufficient_space(release, tmp_path, monkeypatch):
    monkeypatch.setattr(dc.shutil, "disk_usage", lambda _: type("Usage", (), {"free": 1})())
    component = manager(tmp_path)
    component.status()
    component.start_download()
    wait_for(lambda: not component._thread or not component._thread.is_alive())
    assert component.status()["status"] == "error"
    assert "空间不足" in component.status()["error"]
    assert release.hits == ["/manifest", "/manifest"]
    component.close()


def test_single_flight_and_pause_resume(release, tmp_path):
    release.gate = "/runtime.zip"
    component = manager(tmp_path)
    component.status()
    component.start_download()
    assert release.entered.wait(5)
    component.start_download()
    assert sum(hit == "/runtime.zip" for hit in release.hits) == 1
    pause_result = []
    pause = threading.Thread(target=lambda: pause_result.append(component.pause_download()))
    pause.start()
    wait_for(component._stop.is_set)
    release.release.set()
    release.chunk_release.set()
    pause.join(10)
    assert not pause.is_alive()
    assert pause_result[0]["status"] == "paused"
    assert component.status()["downloadedBytes"] > 0
    assert component.status()["status"] == "paused"
    assert component.layout.archive.with_name(component.layout.archive.name + ".download").stat().st_size > 0
    release.gate = None
    component.start_download()
    wait_for(ready_after(component), 15)
    assert component.status()["status"] == "ready"
    assert component.status()["downloadedBytes"] == component.status()["downloadBytes"]
    assert sum(hit == "/runtime.zip" for hit in release.hits) == 2
    assert release.ranges
    component.close()
    assert manager(tmp_path).status()["status"] == "ready"


def test_desktop_bridge_download_pause_and_resume(release, tmp_path, monkeypatch):
    release.gate = "/runtime.zip"
    component = manager(tmp_path)
    data_dir = str(tmp_path / "data")
    monkeypatch.setitem(desktop_bridge._DEPTH_ENGINES, os.path.realpath(data_dir), component)
    started = desktop_bridge.dispatch(None, data_dir, "DownloadDepthComponents", [])
    assert started["ok"] and started["result"]["status"] == "downloading"
    assert release.entered.wait(5)
    single_flight = desktop_bridge.dispatch(None, data_dir, "DownloadDepthComponents", [])
    assert single_flight["ok"] and sum(hit == "/runtime.zip" for hit in release.hits) == 1
    paused = []
    pause = threading.Thread(target=lambda: paused.append(desktop_bridge.dispatch(None, data_dir, "PauseDepthComponentDownload", [])))
    pause.start()
    wait_for(component._stop.is_set)
    release.release.set()
    release.chunk_release.set()
    pause.join(10)
    assert not pause.is_alive()
    assert paused[0]["ok"] and paused[0]["result"]["status"] == "paused"
    status = desktop_bridge.dispatch(None, data_dir, "DepthComponentStatus", [False])
    assert status["ok"] and status["result"]["status"] == "paused"
    release.gate = None
    resumed = desktop_bridge.dispatch(None, data_dir, "DownloadDepthComponents", [])
    assert resumed["ok"]
    wait_for(ready_after(component), 15)
    component.close()


def ready_after(component):
    return lambda: component.status()["status"] == "ready"


def test_restart_recovers_partial_progress_without_implicit_download(release, tmp_path):
    first = manager(tmp_path)
    first.status()
    # Simulate a process crash after a persisted checkpoint, without a clean close.
    partial = first.layout.archive.with_name(first.layout.archive.name + ".download")
    partial.parent.mkdir(parents=True, exist_ok=True)
    partial.write_bytes(release.runtime[:32])
    first._state.update(status="downloading", downloadedBytes=32)
    first._save_locked()
    first._client.close()
    hits_before_restart = list(release.hits)
    second = manager(tmp_path)
    recovered = second.status()
    assert recovered["status"] == "paused"
    assert recovered["downloadedBytes"] == 32
    assert release.hits == hits_before_restart
    second.start_download()
    wait_for(lambda: second.status()["status"] == "ready", 15)
    assert release.ranges == [32]
    second.close()
    assert manager(tmp_path).status()["status"] == "ready"


def test_multipart_download_reassembles_and_verifies(release, tmp_path):
    split = len(release.runtime) // 2
    first, second = release.runtime[:split], release.runtime[split:]
    release.files = {"/part1": first, "/part2": second}
    release.manifest["runtime"] = {
        "parts": [
            {"urls": [release.url + "/part1"], "size": len(first), "sha256": hashlib.sha256(first).hexdigest()},
            {"urls": [release.url + "/part2"], "size": len(second), "sha256": hashlib.sha256(second).hexdigest()},
        ],
        "size": len(release.runtime), "sha256": hashlib.sha256(release.runtime).hexdigest(),
        "files": 3, "expandedSize": release.manifest["runtime"]["expandedSize"],
    }
    release.sign()
    component = manager(tmp_path)
    component.start_download()
    wait_for(lambda: component.status()["status"] == "ready", 15)
    assert component.layout.archive.read_bytes() == release.runtime
    assert not list(component.layout.archive.parent.glob(component.layout.archive.name + ".part-*"))
    component.close()


def test_atomic_install_failure_restores_previous_root(release, tmp_path, monkeypatch):
    component = manager(tmp_path)
    component.start_download()
    wait_for(lambda: component.status()["status"] == "ready", 15)
    component.close()
    # Keep the verified archive, but make the runtime incomplete and retain an old root.
    marker = component.layout.root / "previous-marker"
    marker.write_text("keep")
    component.layout.python.unlink()
    component.layout.model.unlink()
    real_replace = os.replace
    failed = False

    def fail_publish(source, destination):
        nonlocal failed
        if Path(destination) == component.layout.root and ".depth-runtime-stage-" in str(source) and not failed:
            failed = True
            raise OSError("simulated publish failure")
        return real_replace(source, destination)

    monkeypatch.setattr(dc.os, "replace", fail_publish)
    retry = manager(tmp_path)
    retry.start_download()
    wait_for(lambda: retry.status()["status"] in ("error", "ready"), 15)
    assert failed, (retry.status()["error"], release.hits)
    assert retry.status()["status"] == "error"
    assert marker.read_text() == "keep"
    assert not component.layout.python.exists()
    assert not list(component.layout.root.parent.glob(".depth-runtime-backup-*"))
    retry.close()


def test_manifest_change_requires_new_consent(release, tmp_path):
    component = manager(tmp_path)
    component.status()
    release.model += b"changed"
    release.sign()
    component.start_download()
    wait_for(lambda: component.status()["status"] == "error", 10)
    assert "重新检查" in component.status()["error"]
    assert "/runtime.zip" not in release.hits
    component.close()


def test_refresh_failure_preserves_confirmed_plan(release, tmp_path):
    component = manager(tmp_path)
    confirmed = component.status()
    release.signed = b"broken"
    assert component.status(refresh=True) == confirmed
    component.close()


def test_close_prevents_new_download(release, tmp_path):
    component = manager(tmp_path)
    component.close()
    with pytest.raises(dc.DepthComponentError):
        component.start_download()
