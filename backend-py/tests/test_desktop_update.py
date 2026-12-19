import base64
import errno
import hashlib
import io
import json
import struct
import subprocess
import sys
import threading
import time
import zipfile
import zlib
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from opendesign_backend.domains import desktop_update as updates

_HTTPX_CLIENT = httpx.Client


def _signed_feed(private_key, version="2.4.0", artifact=None, system="darwin-arm64"):
    artifact = artifact or {"urls": ["https://cdn.example/update.zip"], "sha256": "0" * 64, "size": 1}
    payload = {"schema": 2, "version": version, "commit": "a" * 40, "notes": "notes", "platforms": {system: artifact}}
    raw = json.dumps(payload, separators=(",", ":")).encode()
    envelope = {"payload": base64.b64encode(raw).decode(), "signature": base64.b64encode(private_key.sign(raw)).decode()}
    return json.dumps(envelope).encode()


def _bundle():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("openDesign.app/Contents/MacOS/openDesign", "bin")
        archive.writestr("openDesign.app/Contents/Resources/python-runtime/python", "python")
        archive.writestr("openDesign.app/Contents/Resources/web/index.html", "web")
    return buffer.getvalue()


def test_verify_feed_rejects_tampering():
    key = Ed25519PrivateKey.generate()
    raw = _signed_feed(key)
    payload = json.loads(raw)
    payload["payload"] = base64.b64encode(b"{}").decode()
    with pytest.raises(updates.UpdateError):
        updates.verify_feed(json.dumps(payload).encode(), key.public_key())


@pytest.mark.parametrize("version", ["v2.4.0-beta.1", "2.4.0-rc.1", "02.4.0", "2.04.0", "2.4.00"])
def test_verify_feed_rejects_unstable_versions(version):
    key = Ed25519PrivateKey.generate()
    with pytest.raises(updates.UpdateError):
        updates.verify_feed(_signed_feed(key, version=version), key.public_key())


def test_no_update_clears_verified_download(tmp_path, monkeypatch):
    artifact = {"urls": ["https://cdn.example/update.zip"], "sha256": "0" * 64, "size": 1}
    engine, _ = _engine_with_downloads(tmp_path, monkeypatch, [artifact], [lambda request: httpx.Response(200)], current="2.4.0")

    state = engine.check()

    assert state["status"] == "idle"
    assert state["latestVersion"] == "2.4.0"
    assert engine.verified is None
    with pytest.raises(updates.UpdateError, match="没有可下载的更新"):
        engine.download()


def test_dev_build_can_check_stable_update(tmp_path, monkeypatch):
    artifact = {"urls": ["https://cdn.example/update.zip"], "sha256": "0" * 64, "size": 1}
    engine, _ = _engine_with_downloads(tmp_path, monkeypatch, [artifact], [lambda request: httpx.Response(200)], current="dev")
    assert engine.check()["status"] == "available"


def test_extract_rejects_traversal_and_symlink(tmp_path):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../evil", "x")
    archive_path = tmp_path / "bad.zip"
    archive_path.write_bytes(buffer.getvalue())
    with pytest.raises(updates.UpdateError):
        updates.extract_update(archive_path, tmp_path / "out")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        info = zipfile.ZipInfo("link")
        info.create_system = 3
        info.external_attr = 0o120777 << 16
        archive.writestr(info, "target")
    archive_path.write_bytes(buffer.getvalue())
    with pytest.raises(updates.UpdateError):
        updates.extract_update(archive_path, tmp_path / "out2")


def test_check_download_and_install_request(tmp_path, monkeypatch):
    private_key = Ed25519PrivateKey.generate()
    bundle = _bundle()
    artifact = {"urls": ["https://cdn.example/update.zip"], "sha256": hashlib.sha256(bundle).hexdigest(), "size": len(bundle)}
    feed = _signed_feed(private_key, artifact=artifact)
    monkeypatch.setattr(updates, "_config", lambda: ("https://feed.example/update.json", private_key.public_key()))
    monkeypatch.setattr(updates, "_fetch_feed", lambda client, url: feed)
    monkeypatch.setattr(updates, "current_platform", lambda: "darwin-arm64")

    real_client = httpx.Client

    def client_with_transport(*args, **kwargs):
        def handler(request):
            if request.headers.get("range"):
                start = int(request.headers["range"].split("=")[1].split("-")[0])
                return httpx.Response(206, content=bundle[start:], headers={"Content-Range": f"bytes {start}-{len(bundle) - 1}/{len(bundle)}"})
            return httpx.Response(200, content=bundle)

        return real_client(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(updates.httpx, "Client", client_with_transport)
    engine = updates.UpdateEngine(tmp_path, "2.3.0")
    assert engine.check()["status"] == "available"
    assert engine.download()["status"] == "ready"
    assert (Path(engine.staged["path"]) / "openDesign.app/Contents/Resources/web/index.html").exists()

    app = tmp_path / "openDesign.app"
    executable = app / "Contents/MacOS/openDesign"
    executable.parent.mkdir(parents=True)
    executable.write_text("bin")
    monkeypatch.setenv("OPENDESIGN_APP_EXECUTABLE", str(executable))
    monkeypatch.setenv("OPENDESIGN_APP_PID", "123")
    profile = tmp_path / "electron-profile"
    monkeypatch.setenv("OPENDESIGN_WEB_VIEW_PROFILE_DIR", str(profile))
    spawned = {}
    monkeypatch.setattr(updates.subprocess, "Popen", lambda args, **kwargs: spawned.setdefault("args", args))
    engine.install()
    request = json.loads(Path(spawned["args"][2]).read_text())
    assert Path(spawned["args"][2]).parent.parent == tmp_path / "cache" / "updates"
    assert request["targetPath"] == str(app)
    assert request["stagedPath"] == engine.staged["path"]
    assert spawned["args"] == [str(executable), "--opendesign-update-helper", spawned["args"][2],
                               "--data-dir", str(tmp_path), f"--user-data-dir={profile}"]
    assert engine.status()["installPrepared"] is True
    assert json.loads(engine.state_path.read_text())["recovery"]["status"] == "prepared"
    result_path = json.loads(engine.state_path.read_text())["recovery"]["resultPath"]
    Path(result_path).write_text(json.dumps({"status": "launched", "phase": "done", "error": ""}))
    restarted = updates.UpdateEngine(tmp_path, "2.3.0")
    restarted.confirm_startup()
    assert restarted.status()["status"] == "idle"
    assert restarted.staged is None


def _patch(old, new):
    # One literal-diff control followed by one literal-extra control (BTDELTA1).
    suffix = new[len(old):]
    diff = bytes((n - o) & 0xff for o, n in zip(old, new))
    controls = struct.pack("<IIQ", len(old), 0, 0) + struct.pack("<IIQ", 0, len(suffix), 0)
    compressor = zlib.compressobj(wbits=-15)
    compressed = compressor.compress(controls + diff + suffix) + compressor.flush()
    return b"BTDELTA1" + struct.pack("<QQ", len(new), 2) + compressed


def _delta_bundle(from_root, bundle, corrupt_patch=False, manifest_path="app.bin"):
    payload = {}
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        for info in archive.infolist():
            payload[info.filename] = archive.read(info)
    payload["openDesign.app/Contents/Resources/web/index.html"] = b"new web"
    payload[manifest_path] = b"replacement"
    old = payload["openDesign.app/Contents/MacOS/openDesign"]
    new = b"new " + old
    expected = {**payload, "openDesign.app/Contents/MacOS/openDesign": new}
    patch = _patch(old, new)
    if corrupt_patch:
        patch = patch[:-1] + bytes([patch[-1] ^ 1])
    entries = []
    delta = io.BytesIO()
    with zipfile.ZipFile(delta, "w") as archive:
        for name, content in sorted(payload.items()):
            source = from_root / name
            if name.endswith("python-runtime/python"):
                op, extra = "copy", {"size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
            elif name.endswith("MacOS/openDesign"):
                op = "patch"
                extra = {"size": len(new), "sha256": hashlib.sha256(new).hexdigest(),
                         "fromSize": len(old), "fromSha256": hashlib.sha256(old).hexdigest(),
                         "patchSize": len(patch), "patchSha256": hashlib.sha256(patch).hexdigest()}
                archive.writestr("patches/" + name + ".patch", patch)
            else:
                op = "replace"
                extra = {"size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
                archive.writestr("files/" + name, content)
            entries.append({"path": name, "mode": 0o755 if name.endswith("MacOS/openDesign") else 0o644,
                            "op": op, **extra})
        manifest = {"schema": 1, "fromVersion": "2.3.0", "toVersion": "2.4.0",
                    "platform": "darwin-arm64", "toSha256": hashlib.sha256(bundle).hexdigest(),
                    "toSize": len(bundle), "entries": entries}
        archive.writestr("delta-manifest.json", json.dumps(manifest))
    return delta.getvalue(), expected


def _engine_with_downloads(tmp_path, monkeypatch, artifacts, handlers, current="2.3.0"):
    key = Ed25519PrivateKey.generate()
    feed = _signed_feed(key, artifact=artifacts[0])
    monkeypatch.setattr(updates, "_config", lambda: ("https://feed.example/update.json", key.public_key()))
    monkeypatch.setattr(updates, "_fetch_feed", lambda client, url: feed)
    monkeypatch.setattr(updates, "current_platform", lambda: "darwin-arm64")
    def client_with_transport(*args, **kwargs):
        return _HTTPX_CLIENT(transport=httpx.MockTransport(handlers[0]))

    monkeypatch.setattr(updates.httpx, "Client", client_with_transport)
    return updates.UpdateEngine(tmp_path, current), key


def test_download_falls_back_to_second_source(tmp_path, monkeypatch):
    bundle = _bundle()
    artifact = {"urls": ["https://first.example/update.zip", "https://second.example/update.zip"],
                "sha256": hashlib.sha256(bundle).hexdigest(), "size": len(bundle)}
    calls = []

    def handler(request):
        calls.append(request.url.host)
        if request.url.host == "first.example":
            return httpx.Response(503)
        return httpx.Response(200, content=bundle)

    engine, _ = _engine_with_downloads(tmp_path, monkeypatch, [artifact], [handler])
    engine.check()
    assert engine.download()["status"] == "ready"
    assert calls == ["first.example", "second.example"]


def test_request_follows_https_redirect_and_rejects_downgrade():
    calls = []

    def allowed(request):
        calls.append(str(request.url))
        if request.url.host == "first.example":
            return httpx.Response(302, headers={"Location": "https://second.example/update.zip"})
        return httpx.Response(200, content=b"ok")

    with _HTTPX_CLIENT(transport=httpx.MockTransport(allowed)) as client:
        responses = list(updates._request(client, "https://first.example/update.zip"))
        assert responses[0].read() == b"ok"
    assert calls == ["https://first.example/update.zip", "https://second.example/update.zip"]

    def downgrade(request):
        return httpx.Response(302, headers={"Location": "http://second.example/update.zip"})

    with _HTTPX_CLIENT(transport=httpx.MockTransport(downgrade)) as client:
        with pytest.raises(updates.UpdateError, match="更新地址无效"):
            list(updates._request(client, "https://first.example/update.zip"))


def test_download_cancellation_interrupts_stream_without_source_retry(tmp_path, monkeypatch):
    bundle = _bundle()
    artifact = {"urls": ["https://cdn.example/update.zip"], "sha256": hashlib.sha256(bundle).hexdigest(), "size": len(bundle)}
    entered = threading.Event()
    release = threading.Event()
    calls = []

    class BlockingStream(httpx.SyncByteStream):
        def __iter__(self):
            yield bundle[:16]
            entered.set()
            if not release.wait(2):
                raise RuntimeError("test stream was not released")
            yield bundle[16:]

    def handler(request):
        calls.append(request.url)
        return httpx.Response(200, stream=BlockingStream())

    engine, _ = _engine_with_downloads(tmp_path, monkeypatch, [artifact], [handler])
    engine.check()
    errors = []

    def run():
        try:
            engine.download()
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=run)
    worker.start()
    assert entered.wait(2)
    assert engine.cancel() == {"cancelled": True}
    release.set()
    worker.join(2)
    assert not worker.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], updates.UpdateCancelled)
    assert len(calls) == 1
    assert engine.status()["status"] == "idle"
    assert engine.status()["error"] == "更新下载已取消"
    assert 0 <= list(engine.root.glob("*.part"))[0].stat().st_size < len(bundle)


def test_download_throttle_uses_configured_byte_rate(tmp_path, monkeypatch):
    clock = [100.0]
    waits = []

    class Cancel:
        def is_set(self):
            return False

        def wait(self, delay):
            waits.append(delay)
            clock[0] += delay
            return False

    monkeypatch.setattr(updates.time, "monotonic", lambda: clock[0])
    engine = updates.UpdateEngine(tmp_path, "2.3.0")
    engine._rate_limit = 10
    engine._cancel = Cancel()
    engine._throttle(4)
    engine._throttle(4)
    assert waits == pytest.approx([0.4, 0.4])
    assert engine._pace_bytes == 8


def test_download_rejects_hash_tampering_and_invalid_layout(tmp_path, monkeypatch):
    bundle = _bundle()
    artifact = {"urls": ["https://cdn.example/update.zip"], "sha256": hashlib.sha256(bundle).hexdigest(), "size": len(bundle)}
    engine, _ = _engine_with_downloads(tmp_path, monkeypatch, [artifact], [lambda request: httpx.Response(200, content=bundle + b"tampered")])
    engine.check()
    with pytest.raises(updates.UpdateError):
        engine.download()
    assert engine.status()["status"] == "error"
    assert not list(engine.root.glob("*/update.zip"))

    incomplete = io.BytesIO()
    with zipfile.ZipFile(incomplete, "w") as archive:
        archive.writestr("openDesign.app/Contents/MacOS/openDesign", "bin")
    artifact = {"urls": ["https://cdn.example/update.zip"], "sha256": hashlib.sha256(incomplete.getvalue()).hexdigest(), "size": len(incomplete.getvalue())}
    engine, _ = _engine_with_downloads(tmp_path, monkeypatch, [artifact], [lambda request: httpx.Response(200, content=incomplete.getvalue())])
    engine.check()
    with pytest.raises(updates.UpdateError):
        engine.download()
    assert engine.status()["status"] == "error"


def test_disk_full_and_resume(tmp_path, monkeypatch):
    bundle = _bundle()
    artifact = {"urls": ["https://cdn.example/update.zip"], "sha256": hashlib.sha256(bundle).hexdigest(), "size": len(bundle)}

    engine, _ = _engine_with_downloads(tmp_path, monkeypatch, [artifact], [lambda request: httpx.Response(200, content=bundle)])
    engine.check()
    real_open = Path.open

    class FullFile:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.handle.close()

        def write(self, chunk):
            if self.handle.tell() == 0 and len(chunk) > 20:
                self.handle.write(chunk[:20])
            raise OSError(errno.ENOSPC, "disk full")

    def full_open(path, mode="r", *args, **kwargs):
        handle = real_open(path, mode, *args, **kwargs)
        return FullFile(handle) if path.suffix == ".part" and mode == "ab" else handle

    with monkeypatch.context() as patcher:
        patcher.setattr(Path, "open", full_open)
        with pytest.raises(updates.UpdateError):
            engine.download()
    assert engine.status()["status"] == "error"
    assert [path.stat().st_size for path in engine.root.glob("*.part")] == [20]

    ranges = []

    def resume(request):
        if request.headers.get("range"):
            start = int(request.headers["range"].split("=")[1].split("-")[0])
            ranges.append(start)
            return httpx.Response(206, content=bundle[start:], headers={"Content-Range": f"bytes {start}-{len(bundle) - 1}/{len(bundle)}"})
        return httpx.Response(200, content=bundle)

    engine, _ = _engine_with_downloads(tmp_path, monkeypatch, [artifact], [resume])
    engine.check()
    assert list(engine.root.glob("*.part"))[0].stat().st_size == 20
    assert engine.download()["status"] == "ready"
    assert ranges == [20]


def test_download_process_exit_resumes_in_fresh_engine(tmp_path):
    bundle = _bundle()
    artifact = {"urls": ["https://cdn.example/update.zip"], "sha256": hashlib.sha256(bundle).hexdigest(), "size": len(bundle)}
    child = r'''
import base64, hashlib, json, sys, time
from pathlib import Path
import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
sys.path.insert(0, sys.argv[1])
from opendesign_backend.domains import desktop_update as updates
root = Path(sys.argv[2])
real_open = Path.open
def unbuffered_open(self, mode="r", *args, **kwargs):
    if mode == "ab":
        kwargs["buffering"] = 0
    return real_open(self, mode, *args, **kwargs)
Path.open = unbuffered_open
def immediate_bytes(self, chunk_size=None):
    yield from self.stream
httpx.Response.iter_bytes = immediate_bytes
bundle = bytes.fromhex(sys.argv[3])
artifact = {"urls": ["https://cdn.example/update.zip"], "sha256": hashlib.sha256(bundle).hexdigest(), "size": len(bundle)}
key = Ed25519PrivateKey.generate()
payload = {"schema": 2, "version": "2.4.0", "commit": "a" * 40, "notes": "notes", "platforms": {"darwin-arm64": artifact}}
raw = json.dumps(payload, separators=(",", ":")).encode()
feed = json.dumps({"payload": base64.b64encode(raw).decode(), "signature": base64.b64encode(key.sign(raw)).decode()}).encode()
updates._config = lambda: ("https://feed.example/update.json", key.public_key())
updates._fetch_feed = lambda client, url: feed
updates.current_platform = lambda: "darwin-arm64"
class SlowStream(httpx.SyncByteStream):
    def __iter__(self):
        yield bundle[:20]
        time.sleep(30)
        yield bundle[20:]
real_client = httpx.Client
updates.httpx.Client = lambda *args, **kwargs: real_client(transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=SlowStream())))
engine = updates.UpdateEngine(root, "2.3.0")
engine.check()
engine.download()
'''
    process = subprocess.Popen(
        [sys.executable, "-c", child, str(Path(updates.__file__).resolve().parents[2]), str(tmp_path), bundle.hex()],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 15
        partial = None
        while time.monotonic() < deadline:
            partial = next(tmp_path.rglob("*.part"), None)
            if partial is not None and partial.stat().st_size >= 20:
                break
            if process.poll() is not None:
                raise AssertionError(process.stderr.read().decode())
            time.sleep(0.02)
        assert partial is not None and partial.stat().st_size == 20
        process.kill()
        process.wait(timeout=5)
        assert process.returncode != 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

    ranges = []

    def resume(request):
        start = int(request.headers["range"].split("=")[1].split("-")[0])
        ranges.append(start)
        return httpx.Response(206, content=bundle[start:], headers={"Content-Range": f"bytes {start}-{len(bundle) - 1}/{len(bundle)}"})

    with pytest.MonkeyPatch.context() as patcher:
        engine, _ = _engine_with_downloads(tmp_path, patcher, [artifact], [resume])
        engine.check()
        assert engine.download()["status"] == "ready"
    assert ranges == [20]


def test_delta_success_and_corruption_falls_back_to_verified_full(tmp_path, monkeypatch):
    bundle = _bundle()
    app = tmp_path / "openDesign.app"
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        archive.extractall(app.parent)
    monkeypatch.setenv("OPENDESIGN_APP_EXECUTABLE", str(app / "Contents/MacOS/openDesign"))
    delta, expected = _delta_bundle(app.parent, bundle)
    full = {"urls": ["https://cdn.example/update.zip"], "sha256": hashlib.sha256(bundle).hexdigest(), "size": len(bundle)}
    artifact = {**full, "deltas": {"2.3.0": {"urls": ["https://cdn.example/update.delta.zip"],
                                             "sha256": hashlib.sha256(delta).hexdigest(), "size": len(delta)}}}
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, content=delta if request.url.path.endswith("delta.zip") else bundle)

    engine, _ = _engine_with_downloads(tmp_path / "data", monkeypatch, [artifact], [handler])
    assert engine.check()["totalBytes"] == len(delta)
    assert engine._delta_candidate(engine.verified["artifact"], engine.verified["platform"]) is not None
    assert engine.download()["status"] == "ready"
    assert engine.staged["isDelta"] is True
    assert calls == ["/update.delta.zip"]
    staged = Path(engine.staged["path"])
    for name, content in expected.items():
        assert (staged / name).read_bytes() == content

    corrupted, _ = _delta_bundle(app.parent, bundle, corrupt_patch=True)
    assert hashlib.sha256(corrupted).digest() != hashlib.sha256(delta).digest()
    artifact["deltas"]["2.3.0"].update(sha256=hashlib.sha256(corrupted).hexdigest(), size=len(corrupted))
    calls.clear()
    engine, _ = _engine_with_downloads(tmp_path / "fallback", monkeypatch, [artifact], [handler])
    # Serve the corrupted archive under its signed digest, with an internally invalid patch stream.
    def fallback_handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, content=corrupted if request.url.path.endswith("delta.zip") else bundle)

    monkeypatch.setattr(updates.httpx, "Client", lambda *a, **kw: _HTTPX_CLIENT(transport=httpx.MockTransport(fallback_handler)))
    engine.check()
    assert engine.download()["status"] == "ready"
    assert engine.staged["isDelta"] is False
    assert calls == ["/update.delta.zip", "/update.zip"]
    assert not list(engine.root.glob("*/update.delta.zip"))
    assert (Path(engine.staged["path"]) / "openDesign.app/Contents/MacOS/openDesign").read_bytes() == b"bin"


def test_delta_rejects_unsafe_paths_and_base_hash_mismatch(tmp_path, monkeypatch):
    bundle = _bundle()
    app = tmp_path / "openDesign.app"
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        archive.extractall(app.parent)
    monkeypatch.setenv("OPENDESIGN_APP_EXECUTABLE", str(app / "Contents/MacOS/openDesign"))
    delta, _ = _delta_bundle(app.parent, bundle)
    manifest = None
    with zipfile.ZipFile(io.BytesIO(delta)) as archive:
        manifest = json.loads(archive.read("delta-manifest.json"))
    manifest["entries"][0]["path"] = "../escape"
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(delta)) as source, zipfile.ZipFile(buffer, "w") as target:
        for info in source.infolist():
            target.writestr(info.filename, json.dumps(manifest) if info.filename == "delta-manifest.json" else source.read(info))
    delta_path = tmp_path / "bad.delta.zip"
    delta_path.write_bytes(buffer.getvalue())
    with pytest.raises(updates.UpdateError):
        updates.apply_delta_update(delta_path, app.parent, tmp_path / "out", "darwin-arm64", "2.3.0", "2.4.0")
    assert not (tmp_path / "out").exists()
    delta_path.write_bytes(b"not a zip")
    with pytest.raises(updates.UpdateError):
        updates.apply_delta_update(delta_path, app.parent, tmp_path / "out", "darwin-arm64", "2.3.0", "2.4.0")

    delta, _ = _delta_bundle(app.parent, bundle)
    delta_path.write_bytes(delta)
    (app / "Contents/MacOS/openDesign").write_bytes(b"tampered base")
    with pytest.raises(updates.UpdateError):
        updates.apply_delta_update(delta_path, app.parent, tmp_path / "out2", "darwin-arm64", "2.3.0", "2.4.0")
    assert not list((tmp_path / "out2").rglob("openDesign"))


def test_install_preflight_rejects_insufficient_target_space(tmp_path, monkeypatch):
    bundle = _bundle()
    artifact = {"urls": ["https://cdn.example/update.zip"], "sha256": hashlib.sha256(bundle).hexdigest(), "size": len(bundle)}
    engine, _ = _engine_with_downloads(tmp_path, monkeypatch, [artifact], [lambda request: httpx.Response(200, content=bundle)])
    engine.check()
    engine.download()
    app = tmp_path / "openDesign.app"
    executable = app / "Contents/MacOS/openDesign"
    executable.parent.mkdir(parents=True)
    executable.write_text("bin")
    monkeypatch.setenv("OPENDESIGN_APP_EXECUTABLE", str(executable))
    monkeypatch.setenv("OPENDESIGN_APP_PID", "123")
    usage = type("Usage", (), {"free": 1})()
    monkeypatch.setattr(updates.shutil, "disk_usage", lambda _path: usage)
    spawned = []
    monkeypatch.setattr(updates.subprocess, "Popen", lambda *args, **kwargs: spawned.append(args))
    with pytest.raises(updates.UpdateError, match="磁盘空间不足"):
        engine.install()
    assert spawned == []
    assert engine.status()["status"] == "error"
    assert not list(engine.root.glob("install-*"))


def test_install_rejects_relative_webview_profile(tmp_path, monkeypatch):
    bundle = _bundle()
    artifact = {"urls": ["https://cdn.example/update.zip"], "sha256": hashlib.sha256(bundle).hexdigest(), "size": len(bundle)}
    engine, _ = _engine_with_downloads(tmp_path, monkeypatch, [artifact], [lambda request: httpx.Response(200, content=bundle)])
    engine.check()
    engine.download()
    app = tmp_path / "openDesign.app"
    executable = app / "Contents/MacOS/openDesign"
    executable.parent.mkdir(parents=True)
    executable.write_text("bin")
    monkeypatch.setenv("OPENDESIGN_APP_EXECUTABLE", str(executable))
    monkeypatch.setenv("OPENDESIGN_APP_PID", "123")
    monkeypatch.setenv("OPENDESIGN_WEB_VIEW_PROFILE_DIR", "relative/profile")
    spawned = []
    monkeypatch.setattr(updates.subprocess, "Popen", lambda *args, **kwargs: spawned.append(args))
    with pytest.raises(updates.UpdateError, match="WebView 配置目录无效"):
        engine.install()
    assert spawned == []


def test_duplicate_install_request_is_rejected(tmp_path, monkeypatch):
    bundle = _bundle()
    artifact = {"urls": ["https://cdn.example/update.zip"], "sha256": hashlib.sha256(bundle).hexdigest(), "size": len(bundle)}
    engine, _ = _engine_with_downloads(tmp_path, monkeypatch, [artifact], [lambda request: httpx.Response(200, content=bundle)])
    engine.check()
    engine.download()
    app = tmp_path / "openDesign.app"
    executable = app / "Contents/MacOS/openDesign"
    executable.parent.mkdir(parents=True)
    executable.write_text("bin")
    monkeypatch.setenv("OPENDESIGN_APP_EXECUTABLE", str(executable))
    monkeypatch.setenv("OPENDESIGN_APP_PID", "123")
    spawned = []
    monkeypatch.setattr(updates.subprocess, "Popen", lambda args, **kwargs: spawned.append(args))

    engine.install()

    with pytest.raises(updates.UpdateError, match="更新正在安装"):
        engine.install()
    assert len(spawned) == 1
    assert len(list(engine.root.glob("install-*/request.json"))) == 1


def test_helper_start_failure_preserves_recovery_record(tmp_path, monkeypatch):
    bundle = _bundle()
    artifact = {"urls": ["https://cdn.example/update.zip"], "sha256": hashlib.sha256(bundle).hexdigest(), "size": len(bundle)}
    engine, _ = _engine_with_downloads(tmp_path, monkeypatch, [artifact], [lambda request: httpx.Response(200, content=bundle)])
    engine.check()
    engine.download()
    app = tmp_path / "openDesign.app"
    executable = app / "Contents/MacOS/openDesign"
    executable.parent.mkdir(parents=True)
    executable.write_text("bin")
    monkeypatch.setenv("OPENDESIGN_APP_EXECUTABLE", str(executable))
    monkeypatch.setenv("OPENDESIGN_APP_PID", "123")

    def fail_start(*args, **kwargs):
        raise OSError(errno.EACCES, "denied")

    monkeypatch.setattr(updates.subprocess, "Popen", fail_start)
    with pytest.raises(updates.UpdateError):
        engine.install()
    assert engine.status()["status"] == "error"
    assert engine.status()["installPrepared"] is False
    saved = json.loads(engine.state_path.read_text())
    assert saved["status"] == "error"
    assert saved["recovery"]["status"] == "failed"
    assert saved["recovery"]["phase"] == "prepare"
    assert Path(saved["recovery"]["resultPath"]).exists()
    assert engine.staged is not None
    # A backend restarted before a helper succeeds must retain the failure and allow retry.
    restarted = updates.UpdateEngine(tmp_path, "2.3.0")
    restarted.confirm_startup()
    assert restarted.status()["status"] == "error"
    assert restarted.staged is not None


def test_startup_confirmation_consumes_rollback_result_after_version_change(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDESIGN_UPDATE_FEED_URL", "https://feed.example/update.json")
    monkeypatch.setenv("OPENDESIGN_UPDATE_PUBLIC_KEY", base64.b64encode(bytes(range(32))).decode())
    result = tmp_path / "result.json"
    result.write_text(json.dumps({"status": "rolled_back", "error": "新版本启动失败，已恢复旧版本"}))
    (tmp_path / "update-state.json").write_text(json.dumps({
        "currentVersion": "2.3.0", "status": "installing", "installPrepared": True,
        "staged": {"version": "2.4.0"}, "recovery": {"status": "prepared", "resultPath": str(result)},
    }))
    engine = updates.UpdateEngine(tmp_path, "2.4.0")
    engine.confirm_startup()
    assert engine.status()["status"] == "error"
    assert engine.status()["error"] == "新版本启动失败，已恢复旧版本"
    assert engine.status()["installPrepared"] is False


def test_startup_confirmation_consumes_launched_result_after_version_change(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDESIGN_UPDATE_FEED_URL", "https://feed.example/update.json")
    monkeypatch.setenv("OPENDESIGN_UPDATE_PUBLIC_KEY", base64.b64encode(bytes(range(32))).decode())
    result = tmp_path / "result.json"
    result.write_text(json.dumps({"status": "launched", "phase": "done", "error": ""}))
    (tmp_path / "update-state.json").write_text(json.dumps({
        "currentVersion": "2.3.0", "status": "installing", "installPrepared": True,
        "verified": {"payload": {"version": "2.4.0"}}, "staged": {"version": "2.4.0"},
        "recovery": {"status": "prepared", "resultPath": str(result)},
    }))
    engine = updates.UpdateEngine(tmp_path, "2.4.0")
    engine.confirm_startup()
    assert engine.status()["status"] == "idle"
    assert engine.status()["currentVersion"] == "2.4.0"
    assert engine.status()["installPrepared"] is False
    assert engine.staged is None and engine.verified is None and engine.recovery is None
    saved = json.loads(engine.state_path.read_text())
    assert saved["currentVersion"] == "2.4.0"
    assert saved["status"] == "idle"
    assert saved["installPrepared"] is False
    assert saved["staged"] is None and saved["verified"] is None and saved["recovery"] is None
    restarted_again = updates.UpdateEngine(tmp_path, "2.4.0")
    assert restarted_again.recovery is None


def test_helper_failure_result_is_not_overwritten_by_install_caller(tmp_path, monkeypatch):
    bundle = _bundle()
    artifact = {"urls": ["https://cdn.example/update.zip"], "sha256": hashlib.sha256(bundle).hexdigest(), "size": len(bundle)}
    engine, _ = _engine_with_downloads(tmp_path, monkeypatch, [artifact], [lambda request: httpx.Response(200, content=bundle)])
    engine.check()
    engine.download()
    app = tmp_path / "openDesign.app"
    executable = app / "Contents/MacOS/openDesign"
    executable.parent.mkdir(parents=True)
    executable.write_text("bin")
    monkeypatch.setenv("OPENDESIGN_APP_EXECUTABLE", str(executable))
    monkeypatch.setenv("OPENDESIGN_APP_PID", "123")

    def fail_immediately(argv, **kwargs):
        request = json.loads(Path(argv[2]).read_text())
        Path(request["resultPath"]).write_text(json.dumps({"status": "failed", "phase": "validate", "error": "暂存包无效"}))
        return object()

    monkeypatch.setattr(updates.subprocess, "Popen", fail_immediately)
    engine.install()
    restarted = updates.UpdateEngine(tmp_path, "2.3.0")
    restarted.confirm_startup()
    assert restarted.status()["status"] == "error"
    assert restarted.status()["error"] == "暂存包无效"


def test_disabled_status(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENDESIGN_UPDATE_FEED_URL", raising=False)
    monkeypatch.delenv("OPENDESIGN_UPDATE_PUBLIC_KEY", raising=False)
    engine = updates.UpdateEngine(tmp_path, "dev")
    assert engine.status()["status"] == "disabled"
