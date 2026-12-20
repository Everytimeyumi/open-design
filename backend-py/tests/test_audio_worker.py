"""音频生成链路：generation/executor.run_audio_task、task/worker.execute_audio_task、
media/materialize.materialize_audio_resource、task/worker_loop 路由与 task/capability 校验。

覆盖：
- 同步渠道 POST /audio/speech → 音频 bytes + MIME；
- 未知接口格式显式失败，不会退回图片或视频通道；
- 音频物化只认 audio/*，非音频内容被拒；
- worker_loop 不再把 canvas_audio 路由到托管媒体（超分/去字幕）分支；
- capability 不再对 mode=="audio" 无条件放行。
"""
import base64
import json
import pathlib
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.generation import executor as generation_executor
from opendesign_backend.domains.media import materialize as media_materialize
from opendesign_backend.domains.operations.errors import OperationError
from opendesign_backend.domains.task import capability as task_capability
from opendesign_backend.domains.task import reads as task_reads
from opendesign_backend.domains.task import worker as task_worker
from opendesign_backend.domains.task import worker_loop as task_worker_loop

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "src/opendesign_backend/runtime/schema_v29.sql"


class _AudioHandler(BaseHTTPRequestHandler):
    audio = b"ID3\x04\x00\x00\x00fake-mp3"
    content_type = "audio/mpeg"
    status = 200
    last_body = None
    last_path = None

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        _AudioHandler.last_body = json.loads(self.rfile.read(length))
        _AudioHandler.last_path = self.path
        self.send_response(_AudioHandler.status)
        self.send_header("Content-Type", _AudioHandler.content_type)
        self.send_header("Content-Length", str(len(_AudioHandler.audio)))
        self.end_headers()
        self.wfile.write(_AudioHandler.audio)

    def log_message(self, *args):
        pass


@pytest.fixture()
def upstream():
    server = HTTPServer(("127.0.0.1", 0), _AudioHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _config(base_url, protocol="openai-audio"):
    return {"baseURL": base_url, "apiKey": "test-key", "model": "tts-1", "protocol": protocol}


@pytest.mark.asyncio
async def test_audio_sync_returns_bytes_and_mime(upstream):
    _AudioHandler.audio = b"ID3\x04\x00\x00\x00fake-mp3"
    _AudioHandler.content_type = "audio/mpeg"
    result = await generation_executor.run_audio_task(_config(upstream), "把春天带回家", {
        "audioVoice": "female-tianmei", "audioFormat": "mp3", "audioSpeed": "1.1",
    })
    assert result["mode"] == "audio"
    audio = result["audio"]
    assert audio["mimeType"] == "audio/mpeg"
    assert audio["dataUrl"].startswith("data:audio/mpeg;base64,")
    assert base64.b64decode(audio["dataUrl"].split(",", 1)[1]) == b"ID3\x04\x00\x00\x00fake-mp3"
    assert _AudioHandler.last_path == "/audio/speech"
    body = _AudioHandler.last_body
    assert body["model"] == "tts-1"
    assert body["input"] == "把春天带回家"
    assert body["response_format"] == "mp3"
    assert body["voice"] == "female-tianmei"
    assert body["speed"] == pytest.approx(1.1)


@pytest.mark.asyncio
async def test_audio_unknown_protocol_fails_explicitly(upstream):
    with pytest.raises(OperationError) as ei:
        await generation_executor.run_audio_task(_config(upstream, protocol="mystery-audio"), "台词")
    assert ei.value.reason == "unsupported_audio_protocol"


@pytest.mark.asyncio
async def test_audio_non_audio_response_is_rejected(upstream):
    _AudioHandler.content_type = "application/json"
    _AudioHandler.audio = b'{"error":"nope"}'
    try:
        with pytest.raises(OperationError) as ei:
            await generation_executor.run_audio_task(_config(upstream), "台词")
        assert ei.value.reason == "invalid_media"
    finally:
        _AudioHandler.content_type = "audio/mpeg"
        _AudioHandler.audio = b"ID3\x04\x00\x00\x00fake-mp3"


@pytest.mark.asyncio
async def test_materialize_audio_rejects_non_audio_mime(conn, tmp_path):
    data_url = "data:application/json;base64," + base64.b64encode(b"{}").decode()
    with pytest.raises(OperationError) as ei:
        await media_materialize.materialize_audio_resource({"dataUrl": data_url}, conn, str(tmp_path), "u1")
    assert ei.value.reason == "invalid_media"


@pytest.mark.asyncio
async def test_materialize_audio_stores_resource(conn, tmp_path):
    payload = b"ID3\x04\x00\x00\x00fake-mp3"
    data_url = "data:audio/mpeg;base64," + base64.b64encode(payload).decode()
    stored = await media_materialize.materialize_audio_resource({"dataUrl": data_url}, conn, str(tmp_path), "u1")
    assert stored["mimeType"] == "audio/mpeg"
    assert stored["resourceId"]
    assert "dataUrl" not in stored
    row = conn.execute("SELECT kind, mime_type FROM resources WHERE id = ?", (stored["resourceId"],)).fetchone()
    assert row[0] == "audio" and row[1] == "audio/mpeg"


def test_worker_loop_routes_canvas_audio_to_audio_worker():
    calls = []

    class _FakeWorker:
        async def execute_audio_task(self, conn, user_id, task_id, config, data_dir=None):
            calls.append(("audio", task_id))
            return {"mode": "audio"}

    class _FakeRuntime:
        @staticmethod
        def claim_next_task(conn, owner, lease_seconds):
            return {"id": "task-1", "user_id": "u1", "type": "canvas_audio", "operation": ""}

    original_worker = task_worker_loop.task_worker
    original_runtime = task_worker_loop.task_runtime
    task_worker_loop.task_worker = _FakeWorker()
    task_worker_loop.task_runtime = _FakeRuntime()
    try:
        import asyncio
        asyncio.run(task_worker_loop.process_next_task(None, None, "owner", lambda task: {}))
    finally:
        task_worker_loop.task_worker = original_worker
        task_worker_loop.task_runtime = original_runtime
    assert calls == [("audio", "task-1")]


def test_worker_loop_rejects_canvas_video_without_native_protocol(conn):
    """官方托管媒体服务已下线：没有原生协议的通用视频任务明确失败，不再回落到托管媒体。"""
    calls = []

    class _FakeWorker:
        async def execute_audio_task(self, conn, user_id, task_id, config, data_dir=None):
            calls.append(("audio", task_id))
            return {"mode": "audio"}

    class _FakeRuntime:
        @staticmethod
        def claim_next_task(conn, owner, lease_seconds):
            return {"id": "task-2", "user_id": "u1", "type": "canvas_video", "operation": ""}

    original_worker = task_worker_loop.task_worker
    original_runtime = task_worker_loop.task_runtime
    task_worker_loop.task_worker = _FakeWorker()
    task_worker_loop.task_runtime = _FakeRuntime()
    try:
        import asyncio
        outcome = asyncio.run(task_worker_loop.process_next_task(conn, None, "owner", lambda task: {}))
    finally:
        task_worker_loop.task_worker = original_worker
        task_worker_loop.task_runtime = original_runtime
    assert calls == []
    assert outcome["failed"] is True and outcome["reason"] == "protocol_not_adapted"


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


def test_audio_capability_requires_model_and_text(conn):
    config = {"baseUrl": "https://example.test", "model": "", "protocol": "openai-audio"}
    with pytest.raises(Exception) as ei:
        task_capability.validate_configured_task(conn, {"mode": "audio", "prompt": "台词", "config": config})
    assert "音频模型" in str(ei.value)


def test_audio_capability_rejects_unknown_protocol(conn):
    config = {"baseUrl": "https://example.test", "model": "tts", "protocol": "mystery-audio"}
    with pytest.raises(Exception) as ei:
        task_capability.validate_configured_task(conn, {"mode": "audio", "prompt": "台词", "config": config})
    assert "接口类型" in str(ei.value)


def test_audio_capability_requires_prompt(conn):
    config = {"baseUrl": "https://example.test", "model": "tts", "protocol": "openai-audio"}
    with pytest.raises(Exception) as ei:
        task_capability.validate_configured_task(conn, {"mode": "audio", "prompt": "", "config": config})
    assert "配音文本" in str(ei.value)


def test_audio_capability_accepts_byok_channel(conn):
    config = {"baseUrl": "https://example.test", "model": "tts", "protocol": "openai-audio"}
    result = task_capability.validate_configured_task(conn, {"mode": "audio", "prompt": "台词", "config": config})
    assert result["mode"] == "audio"


@pytest.mark.asyncio
async def test_execute_audio_task_writes_fixed_result_shape(conn, tmp_path, monkeypatch):
    payload = b"ID3\x04\x00\x00\x00fake-mp3"
    data_url = "data:audio/mpeg;base64," + base64.b64encode(payload).decode()

    async def _fake_run(config, text, params=None, submission_key=""):
        assert text == "把春天带回家"
        assert params["audioVoice"] == "female-tianmei"
        return {"mode": "audio", "audio": {"dataUrl": data_url, "mimeType": "audio/mpeg"}}

    monkeypatch.setattr(task_worker.generation_executor, "run_audio_task", _fake_run)
    user_id = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    task_id = "audio-task-1"
    conn.execute("INSERT INTO tasks (id, user_id, type, status, stage, prompt, model, input_json, created_at, updated_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?,?)",
                 (task_id, user_id, "canvas_audio", "queued", "等待队列调度", "把春天带回家", "tts-1",
                  json.dumps({"mode": "audio", "prompt": "把春天带回家",
                              "config": {"baseUrl": "https://example.test", "model": "tts-1"},
                              "metadata": {"audioVoice": "female-tianmei", "audioFormat": "mp3"}}), "2026-01-01 00:00:00", "2026-01-01 00:00:00"))
    conn.commit()
    result = await task_worker.execute_audio_task(conn, user_id, task_id, {"model": "tts-1"}, str(tmp_path))
    assert result["mode"] == "audio"
    assert result["audio"]["mimeType"] == "audio/mpeg"
    assert result["audio"]["storageKey"].startswith("resource:")
    assert result["audio"]["url"].startswith("/api/resources/")
    assert result["outputs"][0]["mediaType"] == "audio"
    row = conn.execute("SELECT status, result_json FROM tasks WHERE id = ?", (task_id,)).fetchone()
    assert row[0] == "succeeded"
    stored = json.loads(row[1])
    assert stored["mode"] == "audio"
    assert stored["audio"]["storageKey"].startswith("resource:")
    detail = task_reads.task_detail(conn, user_id, task_id)
    assert detail["resultState"] == "READY"
    assert detail["outcome"]["phase"] == "ready"
    asset_id = detail["outputs"][0]["materializedAssetId"]
    assert asset_id
    asset_row = conn.execute("SELECT kind FROM assets WHERE id = ? AND user_id = ?", (asset_id, user_id)).fetchone()
    assert asset_row and asset_row[0] == "audio"
