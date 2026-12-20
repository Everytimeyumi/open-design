"""ModelScope 内置渠道：normalize_status succeed 修复、异步生图适配器/解析、
worker 异步图片 dispatch 端到端（mock 上游，合成密钥，绝不使用真实 ms- key）。"""
import base64
import json
import pathlib
import sqlite3
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from opendesign_backend.domains import assets, library, workspace
from opendesign_backend.domains.plugins import catalog as plugins_catalog
from opendesign_backend.domains.protocol import builtin as protocol_builtin
from opendesign_backend.domains.task import (admission as task_admission, list as task_list, reads as task_reads,
                                             worker as task_worker, worker_loop as task_worker_loop)
from opendesign_backend.domains.protocol.helpers import normalize_status

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "src/opendesign_backend/runtime/schema_v29.sql"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (2).to_bytes(4, "big") + (3).to_bytes(4, "big") + b"\x00" * 20
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32
MP3 = b"ID3\x04\x00\x00\x00fake-mp3"


def test_modelscope_plugin_is_bundled():
    root = pathlib.Path(__file__).resolve().parents[2] / "plugin-packages"
    plugins = plugins_catalog.load_bundled_plugins(root)
    plugin = next(item for item in plugins if item["metadata"]["id"] == "opendesign-plugin-modelscope")
    assert plugin["status"] == "enabled"
    assert plugin["client"] == "./client/index.js"
    assert plugin["configuration"]["fields"][0]["name"] == "apiKey"
    assert plugin["contributes"]["providers"][0]["id"] == "modelscope-image"


def test_normalize_status_maps_modelscope_uppercase():
    assert normalize_status("SUCCEED") == "succeeded"
    assert normalize_status("FAILED") == "failed"
    assert normalize_status("RUNNING") == "processing"
    assert normalize_status("PENDING") == "pending"


def test_modelscope_adapter_registered_with_async_headers():
    registry = protocol_builtin.builtins()
    adapter = protocol_builtin.resolve(registry, "modelscope-image")
    assert adapter is not None
    assert adapter["info"]["categories"] == ["image"]
    create = adapter["create"]({"model": "MiniMax/MiniMax-H3-Image", "prompt": "一只金色的猫"})
    assert create["method"] == "POST" and create["path"] == "/images/generations"
    assert create["headers"]["X-ModelScope-Async-Mode"] == "true"
    assert create["body"] == {"model": "MiniMax/MiniMax-H3-Image", "prompt": "一只金色的猫"}
    poll = adapter["poll"]({"taskId": "task-ms-1"})
    assert poll["method"] == "GET" and poll["path"] == "/tasks/task-ms-1"
    assert poll["headers"]["X-ModelScope-Task-Type"] == "image_generation"


def test_modelscope_poll_extracts_output_images():
    succeeded = protocol_builtin.parse_modelscope_poll(
        {"taskId": "t1"}, {"task_status": "SUCCEED", "output_images": ["https://example.com/a.png", "https://example.com/b.png"]})
    assert succeeded["status"] == "succeeded"
    assert succeeded["result"]["images"] == [
        {"url": "https://example.com/a.png", "kind": "image"},
        {"url": "https://example.com/b.png", "kind": "image"},
    ]
    failed = protocol_builtin.parse_modelscope_poll({"taskId": "t1"}, {"task_status": "FAILED", "message": "生成失败"})
    assert failed["status"] == "failed" and failed["message"] == "生成失败"
    running = protocol_builtin.parse_modelscope_poll({"taskId": "t1"}, {"task_status": "RUNNING"})
    assert running["status"] == "processing"


class _Handler(BaseHTTPRequestHandler):
    _MEDIA_PATHS = {"/v1/images/generations": "image", "/v1/videos/generations": "video",
                    "/v1/audios/generations": "audio"}

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/v1/chat/completions":
            self.server.captured["text_body"] = body
            self._json({"choices": [{"message": {"role": "assistant", "content": "OK"}}]})
            return
        if self.path == "/api/v1/rm/uploadUrl":
            self.server.captured["upload_auth"] = self.headers.get("Authorization")
            self.server.captured["upload_cookie"] = self.headers.get("Cookie")
            self.server.captured["upload_request"] = body
            port = self.server.server_address[1]
            self._json({"Data": {"success": True, "data": {
                "UploadUrl": f"http://127.0.0.1:{port}/oss/upload-1?Signature=test"}}})
            return
        if self.path == "/api/v1/rm/downloadUrl":
            self.server.captured["download_request"] = body
            port = self.server.server_address[1]
            self._json({"Data": {"success": True, "data": {
                "DownloadUrl": f"http://127.0.0.1:{port}/hosted/reference.png"}}})
            return
        kind = self._MEDIA_PATHS.get(self.path, "image")
        # 图片沿用 create_* 键名（现有断言不变），视频/音频各用自己的前缀。
        prefix = "create" if kind == "image" else kind + "_create"
        self.server.captured[prefix + "_path"] = self.path
        self.server.captured[prefix + "_body"] = body
        self.server.captured[prefix + "_async_mode"] = self.headers.get("X-ModelScope-Async-Mode")
        if "提交失败" in (body.get("prompt") or ""):
            self._json({"status": "FAILED", "errors": [{"message": "提示词包含非法内容"}]})
            return
        if "额度不足" in (body.get("prompt") or ""):
            # ModelScope 免费额度耗尽时回 429 + {"errors": {"message": "insufficient balance"}}。
            self._json({"errors": {"message": "insufficient balance"}}, code=429)
            return
        self._json({"task_id": "task-" + kind + "-1", "status": "PENDING"})

    def do_PUT(self):
        length = int(self.headers.get("Content-Length", 0))
        self.server.captured["uploaded_bytes"] = self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        port = self.server.server_address[1]
        if self.path.startswith("/v1/tasks/"):
            self.server.captured["poll_task_type"] = self.headers.get("X-ModelScope-Task-Type")
            self.server.captured["poll_path"] = self.path
            self.server.polls += 1
            if self.server.polls < 2:
                self._json({"task_status": "RUNNING"})
                return
            task_id = self.path.rsplit("/", 1)[-1]
            if task_id == "task-video-1":
                self._json({"task_status": "SUCCEED", "outputs": {"url": f"http://127.0.0.1:{port}/clip.mp4"}})
            elif task_id == "task-audio-1":
                self._json({"task_status": "SUCCEED", "outputs": {"url": f"http://127.0.0.1:{port}/song.mp3"}})
            else:
                self._json({"task_status": "SUCCEED",
                            "output_images": [f"http://127.0.0.1:{port}/cat.png"]})
        elif self.path == "/cat.png":
            self._binary(PNG, "image/png")
        elif self.path == "/clip.mp4":
            self._binary(MP4, "video/mp4")
        elif self.path == "/song.mp3":
            self._binary(MP3, "audio/mpeg")
        else:
            self.send_response(404)
            self.end_headers()

    def _binary(self, payload, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture()
def upstream():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    server.polls = 0
    server.captured = {}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


def _uid(conn):
    return conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]


def test_legacy_materialized_asset_detail_is_client_complete(conn):
    uid = _uid(conn)
    asset_id = "generation_legacy"
    resource_id = "resource-legacy"
    now = "2026-01-01 00:00:00+00:00"
    conn.execute(
        "INSERT INTO resources (id, user_id, kind, status, provider, mime_type, size, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (resource_id, uid, "image", "ready", "local", "image/png", 123, now, now),
    )
    conn.execute(
        "INSERT INTO assets (id, user_id, kind, category, status, title, payload_json, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (asset_id, uid, "image", "generation", "ready", "生成结果", json.dumps({
            "resourceId": resource_id,
            "storageKey": "resource:" + resource_id,
            "content": "/api/resources/" + resource_id + "/file",
            "mimeType": "image/png",
            "bytes": 123,
        }), now, now),
    )
    conn.commit()

    asset = assets.asset_detail(conn, uid, asset_id)

    assert asset["id"] == asset_id
    assert asset["kind"] == "image"
    assert asset["title"] == "生成结果"
    assert asset["coverUrl"] == "/api/resources/" + resource_id + "/file"
    assert asset["data"] == {
        "dataUrl": "/api/resources/" + resource_id + "/file",
        "storageKey": "resource:" + resource_id,
        "width": 1,
        "height": 1,
        "bytes": 123,
        "mimeType": "image/png",
    }
    library.validate_document(json.dumps(asset).encode())
    assert library.upsert_user_asset(conn, uid, json.dumps(asset).encode())["id"] == asset_id


@pytest.mark.asyncio
async def test_modelscope_image_task_progresses_end_to_end(conn, upstream, tmp_path):
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_image", "prompt": "一只金色的猫",
        "input": {"config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3-Image"},
                  "metadata": {"clientOperationId": "op-ms-001"}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-H3-Image", "protocol": "modelscope-image"}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute("SELECT status, progress, result_json FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "succeeded" and row[1] == 100
    result = json.loads(row[2])
    assert result["mode"] == "image" and result["images"]
    assert result["images"][0]["resourceId"]
    assert "dataUrl" not in result["images"][0]
    detail = task_reads.task_detail(conn, uid, summary["id"])
    assert detail["resultState"] == "READY"
    assert detail["outcome"]["phase"] == "ready"
    assert detail["outputs"][0]["materializedAssetId"]
    assert conn.execute("SELECT COUNT(*) FROM assets WHERE id = ? AND user_id = ?",
                        (detail["outputs"][0]["materializedAssetId"], uid)).fetchone()[0] == 1
    asset = assets.asset_detail(conn, uid, detail["outputs"][0]["materializedAssetId"])
    assert asset["id"] == detail["outputs"][0]["materializedAssetId"]
    assert asset["kind"] == "image"
    assert asset["data"]["storageKey"] == "resource:" + result["images"][0]["resourceId"]
    assert asset["data"]["width"] == 2
    assert asset["data"]["height"] == 3
    library.validate_document(json.dumps(asset).encode())
    library.upsert_user_asset(conn, uid, json.dumps(asset).encode())
    listed = task_list.task_summaries(conn, uid, 50, "", False)[0]
    assert listed["resultState"] == "READY" and listed["outcome"]["phase"] == "ready"
    assert listed["stage"] == "已完成"
    assert listed["outputs"][0]["materializedAssetId"] == detail["outputs"][0]["materializedAssetId"]
    # 异步契约：create 带 X-ModelScope-Async-Mode，poll 带 X-ModelScope-Task-Type
    assert upstream.captured["create_async_mode"] == "true"
    assert upstream.captured["create_path"] == "/v1/images/generations"
    assert upstream.captured["create_body"]["model"] == "MiniMax/MiniMax-H3-Image"
    assert upstream.captured["poll_task_type"] == "image_generation"
    assert upstream.captured["poll_path"] == "/v1/tasks/task-image-1"


@pytest.mark.asyncio
async def test_modelscope_image_sends_size_from_config(conn, upstream, tmp_path):
    """缺陷 Bug-01：尺寸只落在 config.size 时也必须发给上游（原先只读 metadata/顶层 → 静默丢参）。"""
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_image", "prompt": "一只金色的猫",
        "input": {"mode": "image", "config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3-Image",
                                               "interfaceType": "modelscope-image", "size": "1024x1024"},
                  "metadata": {"clientOperationId": "op-ms-size-001"}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-H3-Image", "protocol": "modelscope-image"}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    assert upstream.captured["create_body"]["size"] == "1024x1024"
    row = conn.execute("SELECT status, result_json FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "succeeded"
    # 上游 mock 返回 2x3 的 PNG，与请求的 1024x1024 不一致 → 必须带尺寸提示（不阻断生成）
    warnings = json.loads(row[1]).get("warnings") or []
    assert warnings and warnings[0]["code"] == "size_mismatch"
    assert warnings[0]["requested"] == "1024x1024" and warnings[0]["actual"] == "2x3"


@pytest.mark.asyncio
async def test_modelscope_image_sends_reference_images_as_data_urls(conn, upstream, tmp_path):
    """缺陷 Bug-02：参考图必须以 image_url 数组发给上游（原先只发 model/prompt/size → 参考图被静默丢弃）。"""
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    object_key = "objects/ref-1.png"
    blob = tmp_path / "resources" / object_key
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(PNG)
    now = "2026-01-01 00:00:00+00:00"
    conn.execute(
        "INSERT INTO resources (id, user_id, kind, status, provider, object_key, mime_type, size, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("res-ref-1", uid, "image", "ready", "local", object_key, "image/png", len(PNG), now, now),
    )
    conn.commit()
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_image", "prompt": "基于参考图换视角",
        "input": {"mode": "image", "config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3-Image",
                                               "interfaceType": "modelscope-image"},
                  "referenceImages": [{"id": "node-1", "name": "reference-node-1.png", "type": "image/png",
                                       "dataUrl": "", "storageKey": "resource:res-ref-1"}],
                  "metadata": {"clientOperationId": "op-ms-ref-001", "edit": "angle"}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-H3-Image", "protocol": "modelscope-image"}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    body = upstream.captured["create_body"]
    assert body["image_url"] == ["data:image/png;base64," + __import__("base64").b64encode(PNG).decode("ascii")]
    assert conn.execute("SELECT status FROM tasks WHERE id = ?", (summary["id"],)).fetchone()[0] == "succeeded"


@pytest.mark.asyncio
async def test_modelscope_image_fails_loudly_when_reference_unreadable(conn, upstream, tmp_path):
    """参考图资源在库但文件读不到时必须报错，不能静默按纯文字生成。"""
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    now = "2026-01-01 00:00:00+00:00"
    conn.execute(
        "INSERT INTO resources (id, user_id, kind, status, provider, object_key, mime_type, size, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("res-no-blob", uid, "image", "ready", "local", "objects/missing.png", "image/png", 10, now, now),
    )
    conn.commit()
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_image", "prompt": "基于参考图换视角",
        "input": {"mode": "image", "config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3-Image",
                                               "interfaceType": "modelscope-image"},
                  "referenceImages": [{"id": "node-x", "name": "missing.png", "type": "image/png",
                                       "dataUrl": "", "storageKey": "resource:res-no-blob"}],
                  "metadata": {"clientOperationId": "op-ms-ref-002"}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-H3-Image", "protocol": "modelscope-image"}
    with pytest.raises(Exception):
        await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute("SELECT status, error FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "failed"
    assert "参考图片无法读取" in (row[1] or "")
    assert "create_body" not in upstream.captured


@pytest.mark.asyncio
async def test_modelscope_image_uses_long_poll_budget(conn, upstream, tmp_path, monkeypatch):
    """缺陷 Bug-05：异步生图实测 3~5 分钟，复用视频默认 60×2s=120s 会把仍在生成的任务判成「生成轮询超时」，
    批量生成时就会在画布上留下一个失败子节点。图片必须有分钟级轮询预算。"""
    from opendesign_backend.domains.generation import video as generation_video

    captured: dict = {}
    real_run = generation_video.run_video_task

    async def spy(config, create_path, create_body, poll_path_template, **kwargs):
        captured.update(kwargs)
        return await real_run(config, create_path, create_body, poll_path_template, **kwargs)

    monkeypatch.setattr(generation_video, "run_video_task", spy)
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_image", "prompt": "一只金色的猫",
        "input": {"mode": "image", "config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3-Image",
                                               "interfaceType": "modelscope-image"},
                  "metadata": {"clientOperationId": "op-ms-poll-001"}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-H3-Image", "protocol": "modelscope-image"}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    assert conn.execute("SELECT status FROM tasks WHERE id = ?", (summary["id"],)).fetchone()[0] == "succeeded"
    assert captured.get("interval") and captured.get("max_attempts")
    assert captured["interval"] * captured["max_attempts"] >= 600, captured


def test_image_task_with_references_rejected_for_unsupported_protocol(conn):
    """缺陷 Bug-03：参考图只允许发给真正支持参考图的图片协议，其余协议在准入阶段就拒绝。"""
    uid = _uid(conn)
    with pytest.raises(Exception) as excinfo:
        task_admission.admit(conn, uid, {
            "type": "canvas_image", "prompt": "基于参考图换视角",
            "input": {"mode": "image", "config": {"baseUrl": "http://127.0.0.1:9/v1", "model": "m",
                                                   "interfaceType": "openai-image"},
                      "referenceImages": [{"id": "n1", "dataUrl": "data:image/png;base64,AAAA", "type": "image/png"}],
                      "metadata": {"clientOperationId": "op-ref-reject-001"}}})
    assert "不支持参考图" in str(excinfo.value)
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_sync_image_still_dispatches_without_modelscope_protocol(conn, upstream, tmp_path):
    """非 modelscope 协议的 canvas_image 仍走同步路径（dispatch 不回归）。"""
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_image", "prompt": "猫",
        "input": {"config": {"baseUrl": base, "model": "m"}, "metadata": {"clientOperationId": "op-sync-001"}}})
    # 同步 OpenAI 图片执行器收到 mock 的 {task_id}（而非 data[]）→ no_images 失败并上抛，
    # 证明走了同步分支（未发异步 header），而非异步 modelscope 分支。
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key", "model": "m"}
    with pytest.raises(Exception):
        await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute("SELECT status FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "failed"
    assert upstream.captured.get("create_async_mode") is None


@pytest.mark.asyncio
async def test_text_task_executes_chat_completion(conn, upstream, tmp_path):
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_text", "operation": "text", "prompt": "Reply with OK.",
        "model": "MiniMax/MiniMax-M3.1-Flash",
        "input": {"mode": "text", "prompt": "Reply with OK.",
                  "config": {"baseUrl": base, "apiKey": "synthetic-key", "model": "MiniMax/MiniMax-M3.1-Flash",
                             "interfaceType": "chat-completion", "systemPrompt": "Be concise."},
                  "textHistory": [{"role": "user", "content": "Hello"}],
                  "textOptions": {"stream": False, "thinking": False},
                  "metadata": {"clientOperationId": "op-text-001"}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-M3.1-Flash", "protocol": "chat-completion"}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute("SELECT status, progress, result_json FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "succeeded" and row[1] == 100
    assert json.loads(row[2]) == {"mode": "text", "text": "OK"}
    assert upstream.captured["text_body"]["model"] == "MiniMax/MiniMax-M3.1-Flash"
    assert upstream.captured["text_body"]["messages"] == [
        {"role": "system", "content": "Be concise."},
        {"role": "user", "content": "Hello"},
        {"role": "user", "content": "Reply with OK."},
    ]


@pytest.mark.asyncio
async def test_unsupported_task_becomes_terminal_instead_of_reclaim_loop(conn, tmp_path):
    uid = _uid(conn)
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_text", "prompt": "test",
        "input": {"mode": "text", "prompt": "test", "config": {"model": "m", "baseUrl": "http://127.0.0.1/v1"},
                  "metadata": {"clientOperationId": "op-unsupported-001"}}})
    conn.execute("UPDATE tasks SET type = 'unsupported' WHERE id = ?", (summary["id"],))
    conn.commit()
    outcome = await task_worker_loop.process_next_task(conn, str(tmp_path), "worker-1", lambda task: {})
    assert outcome == {"taskId": summary["id"], "failed": True, "reason": "unsupported_type"}
    row = conn.execute("SELECT status, lease_owner, lease_expires_at FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row == ("failed", "", None)
    assert await task_worker_loop.process_next_task(conn, str(tmp_path), "worker-1", lambda task: {}) is None


# ---------------------------------------------------------------- 视频 / 音频 / 视觉（文档 §5、§7、§8）


def test_modelscope_video_and_audio_adapters_registered():
    registry = protocol_builtin.builtins()
    video = protocol_builtin.resolve(registry, protocol_builtin.MODELSCOPE_VIDEO_PROTOCOL)
    audio = protocol_builtin.resolve(registry, protocol_builtin.MODELSCOPE_AUDIO_PROTOCOL)
    assert video["info"]["categories"] == ["video"] and audio["info"]["categories"] == ["audio"]

    video_create = video["create"]({"model": "MiniMax/MiniMax-H3", "prompt": "A cat walking on the street"})
    assert video_create["method"] == "POST" and video_create["path"] == "/videos/generations"
    assert video_create["headers"]["X-ModelScope-Async-Mode"] == "true"
    assert video["poll"]({"taskId": "task-video-1"})["headers"]["X-ModelScope-Task-Type"] == "video_generation"

    audio_create = audio["create"]({"model": "ACE-Step/acestep-v15-xl-sft", "prompt": "温暖的原声流行",
                                    "extra": {"lyrics": "[Verse] 微风吹过", "duration": 30}})
    assert audio_create["path"] == "/audios/generations"
    assert audio_create["body"] == {"model": "ACE-Step/acestep-v15-xl-sft", "prompt": "温暖的原声流行",
                                    "lyrics": "[Verse] 微风吹过", "duration": 30}
    assert audio["poll"]({"taskId": "task-audio-1"})["headers"]["X-ModelScope-Task-Type"] == "audio_generation"


def test_modelscope_media_poll_reads_outputs_url():
    succeeded = protocol_builtin.parse_modelscope_media_poll(
        {"taskId": "v1"}, {"task_status": "SUCCEED", "outputs": {"url": "https://example.com/a.mp4"}}, "video")
    assert succeeded["status"] == "succeeded"
    assert succeeded["result"]["videos"] == [{"url": "https://example.com/a.mp4", "kind": "video"}]
    running = protocol_builtin.parse_modelscope_media_poll({"taskId": "a1"}, {"task_status": "RUNNING"}, "audio")
    assert running["status"] == "processing" and running["result"] is None
    failed = protocol_builtin.parse_modelscope_media_poll(
        {"taskId": "a1"}, {"task_status": "FAILED", "errors": ["额度不足", {"message": "并发限制"}]}, "audio")
    assert failed["status"] == "failed"
    assert "额度不足" in failed["message"] and "并发限制" in failed["message"]
    with pytest.raises(protocol_builtin.ProtocolError):
        protocol_builtin.parse_modelscope_media_poll({"taskId": "i1"}, {"task_status": "SUCCEED"}, "image")


def test_modelscope_create_parser_rejects_submit_failure():
    """文档 §9：提交阶段可能直接回 status=FAILED，必须在拿 task_id 之前判错。"""
    with pytest.raises(protocol_builtin.ProtocolError) as err:
        protocol_builtin.parse_modelscope_create({"status": "FAILED", "errors": [{"message": "参数非法"}]})
    assert "参数非法" in str(err.value)
    assert protocol_builtin.parse_modelscope_create({"task_id": "t9", "status": "PENDING"})["taskId"] == "t9"


def test_modelscope_image_adapter_forwards_document_params():
    spec = protocol_builtin.resolve(protocol_builtin.builtins(), "modelscope-image")["create"]({
        "model": "m", "prompt": "p",
        "extra": {"negative_prompt": "模糊", "seed": 7, "steps": 20, "guidance": 4.5, "loras": {"a/b": 1.0}}})
    assert spec["body"]["negative_prompt"] == "模糊" and spec["body"]["seed"] == 7
    assert spec["body"]["steps"] == 20 and spec["body"]["guidance"] == 4.5
    assert spec["body"]["loras"] == {"a/b": 1.0}


@pytest.mark.asyncio
async def test_modelscope_video_task_uses_async_protocol(conn, upstream, tmp_path):
    """canvas_video 默认落托管媒体分支；modelscope-video 必须走渠道原生异步任务。"""
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_video", "prompt": "苹果旋转",
        "input": {"mode": "video", "config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3",
                                              "interfaceType": "modelscope-video", "size": "768x1280"},
                  "metadata": {"clientOperationId": "op-ms-video-001", "videoSeconds": 5}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-H3", "protocol": "modelscope-video"}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute("SELECT status, result_json FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "succeeded", row
    result = json.loads(row[1])
    assert result["mode"] == "video" and result["videos"][0]["resourceId"]
    assert upstream.captured["video_create_path"] == "/v1/videos/generations"
    assert upstream.captured["video_create_async_mode"] == "true"
    body = upstream.captured["video_create_body"]
    assert body["model"] == "MiniMax/MiniMax-H3" and body["duration"] == 5 and body["size"] == "768x1280"
    assert upstream.captured["poll_task_type"] == "video_generation"
    detail = task_reads.task_detail(conn, uid, summary["id"])
    assert detail["resultState"] == "READY"
    assert detail["outcome"]["phase"] == "ready"
    asset_id = detail["outputs"][0]["materializedAssetId"]
    assert asset_id
    asset = assets.asset_detail(conn, uid, asset_id)
    assert asset["kind"] == "video"
    assert asset["data"]["storageKey"] == "resource:" + result["videos"][0]["resourceId"]
    library.validate_document(json.dumps(asset).encode())
    library.upsert_user_asset(conn, uid, json.dumps(asset).encode())
    listed = task_list.task_summaries(conn, uid, 50, "", False)[0]
    assert listed["id"] == summary["id"]
    assert listed["resultState"] == "READY"
    assert listed["outcome"]["phase"] == "ready"
    assert listed["stage"] == "已完成"
    assert listed["outputs"][0]["materializedAssetId"] == asset_id


@pytest.mark.asyncio
async def test_modelscope_video_sends_single_reference_image_as_media(conn, upstream, tmp_path):
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    object_key = "objects/frame-1.png"
    blob = tmp_path / "resources" / object_key
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(PNG)
    now = "2026-01-01 00:00:00+00:00"
    conn.execute(
        "INSERT INTO resources (id, user_id, kind, status, provider, object_key, mime_type, size, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("res-frame-1", uid, "image", "ready", "local", object_key, "image/png", len(PNG), now, now))
    conn.commit()
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_video", "prompt": "让画面里的猫走动",
        "input": {"mode": "video", "config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3",
                                              "interfaceType": "modelscope-video"},
                  "referenceImages": [{"id": "node-1", "storageKey": "resource:res-frame-1",
                                       "name": "frame.png", "type": "image/png"}],
                  "metadata": {"clientOperationId": "op-ms-video-002", "videoSeconds": 3}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-H3", "protocol": "modelscope-video"}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    media = upstream.captured["video_create_body"]["media"]
    assert len(media) == 1 and media[0]["type"] == "image"
    assert media[0]["url"] == f"http://127.0.0.1:{upstream.server_address[1]}/hosted/reference.png"
    assert upstream.captured["uploaded_bytes"] == PNG
    assert upstream.captured["upload_auth"] == "Bearer synthetic-key"
    assert upstream.captured["upload_cookie"] == "m_session_id=synthetic-key"
    assert upstream.captured["upload_request"]["Type"] == "AIGC_MUSE_IMG_PRIVATEZONE"
    assert upstream.captured["download_request"]["FileUrl"] == f"http://127.0.0.1:{upstream.server_address[1]}/oss/upload-1"
    assert conn.execute("SELECT status FROM tasks WHERE id = ?", (summary["id"],)).fetchone()[0] == "succeeded"


@pytest.mark.asyncio
async def test_modelscope_video_rejects_reference_video(conn, upstream, tmp_path):
    """ModelScope 视频接口只有 media 一张图；参考视频必须报错（否则二创诉求会被静默降级成文生视频）。"""
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_video", "prompt": "接着这段视频往下拍",
        "input": {"mode": "video", "config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3",
                                              "interfaceType": "modelscope-video"},
                  "referenceVideos": [{"id": "node-v", "url": "http://127.0.0.1:9/a.mp4"}],
                  "metadata": {"clientOperationId": "op-ms-video-003"}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-H3", "protocol": "modelscope-video"}
    with pytest.raises(Exception):
        await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute("SELECT status, error FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "failed" and "不支持参考视频" in (row[1] or "")
    assert "video_create_body" not in upstream.captured


@pytest.mark.asyncio
async def test_modelscope_video_snaps_minimax_duration_and_warns(conn, upstream, tmp_path):
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_video", "prompt": "苹果旋转",
        "input": {"mode": "video", "config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3",
                                              "interfaceType": "modelscope-video"},
                  "metadata": {"clientOperationId": "op-ms-video-004", "videoSeconds": 7}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-H3", "protocol": "modelscope-video"}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    assert upstream.captured["video_create_body"]["duration"] == 5
    warnings = json.loads(conn.execute("SELECT result_json FROM tasks WHERE id = ?",
                                       (summary["id"],)).fetchone()[0]).get("warnings") or []
    assert warnings and warnings[0]["code"] == "duration_adjusted"
    assert warnings[0]["requested"] == 7 and warnings[0]["actual"] == 5


@pytest.mark.asyncio
async def test_modelscope_audio_task_materializes_music(conn, upstream, tmp_path):
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_audio", "prompt": "一首温暖的原声流行歌曲",
        "input": {"mode": "audio", "prompt": "一首温暖的原声流行歌曲",
                  "config": {"baseUrl": base, "model": "ACE-Step/acestep-v15-xl-sft",
                             "interfaceType": "modelscope-audio"},
                  "metadata": {"clientOperationId": "op-ms-audio-001",
                               "audioLyrics": "[Verse] 微风吹过夏日的街道", "audioDuration": 30}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "ACE-Step/acestep-v15-xl-sft", "protocol": "modelscope-audio"}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute("SELECT status, result_json FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "succeeded", row
    result = json.loads(row[1])
    assert result["mode"] == "audio"
    assert result["audio"]["resourceId"] and result["audio"]["storageKey"] == "resource:" + result["audio"]["resourceId"]
    assert result["outputs"][0]["mediaType"] == "audio"
    assert result["audios"][0]["resourceId"] == result["audio"]["resourceId"]
    detail = task_reads.task_detail(conn, uid, summary["id"])
    assert detail["resultState"] == "READY"
    assert detail["outcome"]["phase"] == "ready"
    asset_id = detail["outputs"][0]["materializedAssetId"]
    assert asset_id
    assert detail["outputs"][0]["resourceId"] == result["audio"]["resourceId"]
    asset = assets.asset_detail(conn, uid, asset_id)
    assert asset["kind"] == "audio"
    assert asset["data"]["storageKey"] == "resource:" + result["audio"]["resourceId"]
    assert asset["data"]["mimeType"] == "audio/mpeg"
    library.validate_document(json.dumps(asset).encode())
    listed = task_list.task_summaries(conn, uid, 50, "", False)[0]
    assert listed["resultState"] == "READY" and listed["outcome"]["phase"] == "ready"
    assert listed["outputs"][0]["materializedAssetId"] == asset_id
    body = upstream.captured["audio_create_body"]
    assert body["lyrics"] == "[Verse] 微风吹过夏日的街道" and body["duration"] == 30
    assert upstream.captured["poll_task_type"] == "audio_generation"


@pytest.mark.asyncio
async def test_repair_missing_audio_outputs_restores_legacy_task(conn, upstream, tmp_path):
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_audio", "prompt": "一首温暖的原声流行歌曲",
        "input": {"mode": "audio", "prompt": "一首温暖的原声流行歌曲",
                  "config": {"baseUrl": base, "model": "ACE-Step/acestep-v15-xl-sft",
                             "interfaceType": "modelscope-audio"},
                  "metadata": {"clientOperationId": "op-ms-audio-repair",
                               "audioDuration": 30}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "ACE-Step/acestep-v15-xl-sft", "protocol": "modelscope-audio"}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    asset_id = task_reads.task_detail(conn, uid, summary["id"])["outputs"][0]["materializedAssetId"]
    conn.execute("DELETE FROM results WHERE task_id = ?", (summary["id"],))
    conn.execute("DELETE FROM assets WHERE id = ?", (asset_id,))
    conn.commit()
    legacy = task_reads.task_detail(conn, uid, summary["id"])
    assert legacy["status"] == "succeeded"
    assert legacy["resultState"] == "PENDING_MATERIALIZATION"
    assert legacy["outcome"]["phase"] == "fetching"

    assert task_worker.repair_missing_audio_outputs(conn, str(tmp_path), task_id=summary["id"]) == 1
    repaired = task_reads.task_detail(conn, uid, summary["id"])
    assert repaired["resultState"] == "READY"
    assert repaired["outcome"]["phase"] == "ready"
    assert repaired["outputs"][0]["materializedAssetId"] == asset_id
    assert assets.asset_detail(conn, uid, asset_id)["kind"] == "audio"
    assert task_worker.repair_missing_audio_outputs(conn, str(tmp_path), task_id=summary["id"]) == 0


@pytest.mark.asyncio
async def test_modelscope_audio_requires_duration(conn, upstream, tmp_path):
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_audio", "prompt": "一首轻快的钢琴曲",
        "input": {"mode": "audio", "prompt": "一首轻快的钢琴曲",
                  "config": {"baseUrl": base, "model": "ACE-Step/acestep-v15-xl-sft",
                             "interfaceType": "modelscope-audio"},
                  "metadata": {"clientOperationId": "op-ms-audio-002"}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "ACE-Step/acestep-v15-xl-sft", "protocol": "modelscope-audio"}
    with pytest.raises(Exception):
        await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute("SELECT status, error FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "failed" and "缺少时长" in (row[1] or "")
    assert "audio_create_body" not in upstream.captured


@pytest.mark.asyncio
async def test_modelscope_image_rejects_mask(conn, upstream, tmp_path):
    """局部重绘依赖蒙版，ModelScope 图片接口没有该字段 → 必须报错而不是按纯文字重画。"""
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    object_key = "objects/mask-1.png"
    blob = tmp_path / "resources" / object_key
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(PNG)
    now = "2026-01-01 00:00:00+00:00"
    conn.execute(
        "INSERT INTO resources (id, user_id, kind, status, provider, object_key, mime_type, size, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("res-mask-1", uid, "image", "ready", "local", object_key, "image/png", len(PNG), now, now))
    conn.commit()
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_image", "prompt": "只改这片区域",
        "input": {"mode": "image", "config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3-Image",
                                              "interfaceType": "modelscope-image"},
                  "referenceImages": [{"id": "n1", "storageKey": "resource:res-mask-1"}],
                  "mask": {"id": "m1", "storageKey": "resource:res-mask-1"},
                  "metadata": {"clientOperationId": "op-ms-mask-001"}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-H3-Image", "protocol": "modelscope-image"}
    with pytest.raises(Exception):
        await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute("SELECT status, error FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "failed" and "不支持局部重绘" in (row[1] or "")
    assert "create_body" not in upstream.captured


@pytest.mark.asyncio
async def test_modelscope_image_fails_when_submit_rejected(conn, upstream, tmp_path):
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_image", "prompt": "提交失败的场景",
        "input": {"mode": "image", "config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3-Image",
                                              "interfaceType": "modelscope-image"},
                  "metadata": {"clientOperationId": "op-ms-submit-fail-001"}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-H3-Image", "protocol": "modelscope-image"}
    with pytest.raises(Exception):
        await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute("SELECT status, error FROM tasks WHERE id = ?", (summary["id"],)).fetchone()
    assert row[0] == "failed" and "提示词包含非法内容" in (row[1] or "")
    assert "poll_path" not in upstream.captured


@pytest.mark.asyncio
async def test_text_task_sends_vision_images_as_content_array(conn, upstream, tmp_path):
    """反推提示词：参考图此前被静默丢弃（模型只收到文字），现在必须进 messages content 数组。"""
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    object_key = "objects/describe-1.png"
    blob = tmp_path / "resources" / object_key
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(PNG)
    now = "2026-01-01 00:00:00+00:00"
    conn.execute(
        "INSERT INTO resources (id, user_id, kind, status, provider, object_key, mime_type, size, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("res-describe-1", uid, "image", "ready", "local", object_key, "image/png", len(PNG), now, now))
    conn.commit()
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_text", "operation": "text", "prompt": "描述这幅图",
        "input": {"mode": "text", "prompt": "描述这幅图",
                  "config": {"baseUrl": base, "apiKey": "synthetic-key", "model": "Qwen/Qwen3.5-35B-A3B",
                             "interfaceType": "chat-completion",
                             "capabilityConfig": {"version": 1, "text": {
                                 "references": {"promptMaxChars": 12000, "maxImages": 8,
                                                "maxImageBytes": 10485760}}}},
                  "referenceImages": [{"id": "node-1", "storageKey": "resource:res-describe-1"}],
                  "metadata": {"clientOperationId": "op-ms-vision-001"}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "Qwen/Qwen3.5-35B-A3B", "protocol": "chat-completion"}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    assert conn.execute("SELECT status FROM tasks WHERE id = ?", (summary["id"],)).fetchone()[0] == "succeeded"
    messages = upstream.captured["text_body"]["messages"]
    content = messages[-1]["content"]
    assert isinstance(content, list) and content[0] == {"type": "text", "text": "描述这幅图"}
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_modelscope_plugin_declares_three_media_providers():
    root = pathlib.Path(__file__).resolve().parents[2] / "plugin-packages"
    plugins = plugins_catalog.load_bundled_plugins(root)
    plugin = next(item for item in plugins if item["metadata"]["id"] == "opendesign-plugin-modelscope")
    providers = {item["id"]: item for item in plugin["contributes"]["providers"]}
    assert set(providers) == {"modelscope-image", "modelscope-video", "modelscope-audio"}
    for provider in providers.values():
        # baseUrl 已含 /v1，声明的 path 不能再重复 /v1，否则打包版会拼出 /v1/v1/...
        assert provider["create"]["path"].startswith("/") and not provider["create"]["path"].startswith("/v1/")
        assert provider["create"]["headers"]["X-ModelScope-Async-Mode"] == "true"
        assert provider["poll"]["path"] == "/tasks/{{taskId}}"
        assert provider["poll"]["headers"]["X-ModelScope-Task-Type"].endswith("_generation")


def test_modelscope_presets_cover_all_document_capabilities():
    presets_path = pathlib.Path(__file__).resolve().parents[2] / "plugin-packages/opendesign-plugin-modelscope/client/index.js"
    source = presets_path.read_text()
    for protocol in ("modelscope-image", "modelscope-video", "modelscope-audio", "chat-completion"):
        assert f'protocol: "{protocol}"' in source, protocol
    assert '"MiniMax/MiniMax-H3"' in source and '"ACE-Step/acestep-v15-xl-sft"' in source


@pytest.mark.asyncio
async def test_modelscope_image_surfaces_upstream_error_reason(conn, upstream, tmp_path):
    """上游 429 只报状态码会让人以为可以重试；必须带上额度原因，且文案按能力说「图片」。"""
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_image", "prompt": "额度不足的场景",
        "input": {"mode": "image", "config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3-Image",
                                              "interfaceType": "modelscope-image"},
                  "metadata": {"clientOperationId": "op-ms-429-001"}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-H3-Image", "protocol": "modelscope-image"}
    with pytest.raises(Exception):
        await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute(
        "SELECT status, error, error_code, failure_diagnostics FROM tasks WHERE id = ?",
        (summary["id"],)).fetchone()
    assert row[0] == "failed"
    assert "图片提交接口返回 429" in (row[1] or ""), row[1]
    assert "insufficient balance" in (row[1] or ""), row[1]
    assert row[2] == "quota_unknown"
    diagnostics = json.loads(row[3])
    assert diagnostics["source"] == "upstream_http"
    assert diagnostics["httpStatus"] == 429
    assert diagnostics["stage"] == "提交请求"
    assert "insufficient balance" in diagnostics["summary"]
    detail = task_reads.task_detail(conn, uid, summary["id"])
    assert "429" in detail["error"] and "insufficient balance" in detail["error"]
    assert detail["errorCode"] == "quota_unknown"
    assert detail["failureDiagnostics"]["httpStatus"] == 429
    assert detail["outcome"] == {"phase": "failed", "regenerate": "allowed", "reason": "task_failed"}


@pytest.mark.asyncio
async def test_modelscope_video_quota_failure_surfaces_explicit_upstream_status(conn, upstream, tmp_path):
    """视频提交被上游 429 明确拒绝时，任务 API 必须透出原始状态、原因，并允许直接重新生成。"""
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    summary = task_admission.admit(conn, uid, {
        "type": "canvas_video", "prompt": "额度不足的镜头",
        "input": {"mode": "video", "config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3",
                                              "interfaceType": "modelscope-video"},
                  "metadata": {"clientOperationId": "op-ms-video-429", "videoSeconds": 3}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-H3", "protocol": "modelscope-video"}
    with pytest.raises(Exception):
        await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    row = conn.execute(
        "SELECT status, stage, progress, error, error_code, failure_diagnostics FROM tasks WHERE id = ?",
        (summary["id"],)).fetchone()
    assert row[0] == "failed"
    assert row[1] == "生成失败" and row[2] == 100
    assert "视频提交接口返回 429" in (row[3] or "") and "insufficient balance" in (row[3] or ""), row[3]
    assert row[4] == "quota_unknown"
    listed = task_list.task_summaries(conn, uid, 50, "", False)[0]
    assert listed["stage"] == "生成失败" and listed["progress"] == 100
    detail = task_reads.task_detail(conn, uid, summary["id"])
    assert "视频提交接口返回 429" in detail["error"] and "insufficient balance" in detail["error"]
    assert detail["errorCode"] == "quota_unknown"
    assert detail["failureDiagnostics"]["source"] == "upstream_http"
    assert detail["failureDiagnostics"]["httpStatus"] == 429
    assert detail["failureDiagnostics"]["stage"] == "提交请求"
    assert detail["outcome"] == {"phase": "failed", "regenerate": "allowed", "reason": "task_failed"}


def test_modelscope_size_normalization():
    """节点里存的可能是比例，ModelScope 只吃 WxH：必须折算而不是原样发。"""
    from opendesign_backend.domains.task import worker as task_worker

    assert task_worker._modelscope_size_value("1024x1024") == "1024x1024"
    assert task_worker._modelscope_size_value("1280*720") == "1280x720"
    assert task_worker._modelscope_size_value("1:1") == "1024x1024"
    assert task_worker._modelscope_size_value("16:9") == "1024x576"
    assert task_worker._modelscope_size_value("9:16") == "576x1024"
    assert task_worker._modelscope_size_value("auto") == ""


def test_modelscope_video_size_from_ratio_and_pixels():
    from opendesign_backend.domains.task import worker as task_worker

    assert task_worker._modelscope_video_size_value("16:9", "720p") == "1280x720"
    assert task_worker._modelscope_video_size_value("9:16", "720p") == "720x1280"
    assert task_worker._modelscope_video_size_value("1:1", "1080p") == "1080x1080"
    assert task_worker._modelscope_video_size_value("768x1280", "") == "768x1280"


def test_modelscope_video_compacts_oversized_reference_image(monkeypatch):
    """大图 base64 会超过上游请求体上限：视频参考图要先转成小 JPEG。"""
    from opendesign_backend.domains.task import worker as task_worker

    small_jpeg = b"\xff\xd8fakejpeg\xff\xd9"
    big = b"\x89PNG" + b"0" * (500 * 1024)
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["input"] = kwargs.get("input")
        return subprocess.CompletedProcess(cmd, 0, stdout=small_jpeg, stderr=b"")

    monkeypatch.setattr(task_worker.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(task_worker.subprocess, "run", fake_run)

    url = task_worker._compact_image_data_url(big, "image/png")
    assert seen["input"] == big
    assert url.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == small_jpeg

    compacted_inline = task_worker._compact_data_url(
        "data:image/png;base64," + base64.b64encode(big).decode("ascii"))
    assert compacted_inline.startswith("data:image/jpeg;base64,")
    assert compacted_inline.endswith(base64.b64encode(small_jpeg).decode("ascii"))


@pytest.mark.asyncio
async def test_modelscope_video_sends_pixel_size_from_ratio(conn, upstream, tmp_path):
    """画布视频节点存的是 size=比例 + vquality=档位，上游要收到换算后的像素。"""
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    task_admission.admit(conn, uid, {
        "type": "canvas_video", "prompt": "苹果旋转",
        "input": {"mode": "video", "config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3",
                                              "interfaceType": "modelscope-video", "size": "9:16", "vquality": "720p"},
                  "metadata": {"clientOperationId": "op-ms-video-005", "videoSeconds": 3}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key", "model": "MiniMax/MiniMax-H3",
                                    "protocol": "modelscope-video", "size": "9:16", "vquality": "720p"}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    assert upstream.captured["video_create_body"]["size"] == "720x1280"


@pytest.mark.asyncio
async def test_modelscope_image_sends_pixel_size_from_ratio(conn, upstream, tmp_path):
    uid = _uid(conn)
    base = f"http://127.0.0.1:{upstream.server_address[1]}/v1"
    task_admission.admit(conn, uid, {
        "type": "canvas_image", "prompt": "一只金色的猫",
        "input": {"mode": "image", "config": {"baseUrl": base, "model": "MiniMax/MiniMax-H3-Image",
                                              "interfaceType": "modelscope-image", "size": "16:9"},
                  "metadata": {"clientOperationId": "op-ms-size-ratio-001"}}})
    config_resolver = lambda task: {"baseURL": base, "apiKey": "synthetic-key",
                                    "model": "MiniMax/MiniMax-H3-Image", "protocol": "modelscope-image"}
    await task_worker_loop.run_worker_loop(conn, str(tmp_path), "worker-1", config_resolver, max_iterations=5)
    assert upstream.captured["create_body"]["size"] == "1024x576"


def test_modelscope_text_to_image_model_rejects_references_by_capability(conn, upstream):
    """同为 modelscope-image，声明 maxImages=0 的文生图模型（MOSS-Image-SFT）带参考图必须在准入就拦下，
    否则会「提交成功、生成失败」白烧一次额度。"""
    uid = _uid(conn)
    with pytest.raises(Exception) as excinfo:
        task_admission.admit(conn, uid, {
            "type": "canvas_image", "prompt": "把这只狗画成水彩",
            "input": {"mode": "image", "config": {"baseUrl": "http://127.0.0.1:9/v1", "model": "openmoss/MOSS-Image-SFT",
                                                  "interfaceType": "modelscope-image",
                                                  "capabilityConfig": {"version": 1, "image": {
                                                      "references": {"promptMaxChars": 2000, "maxImages": 0,
                                                                     "maxImageBytes": 0, "maskSupported": False}}}},
                      "referenceImages": [{"id": "n1", "dataUrl": "data:image/png;base64,AAAA", "type": "image/png"}],
                      "metadata": {"clientOperationId": "op-ms-t2i-ref-001"}}})
    assert "不支持参考图" in str(excinfo.value)
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0


def _modelscope_presets():
    """解析插件预置里的 capabilityConfig（生成时写成严格 JSON，便于在 Python 侧校验）。"""
    import re

    text = (pathlib.Path(__file__).resolve().parents[2]
            / "plugin-packages/opendesign-plugin-modelscope/client/index.js").read_text()

    def balanced(start):
        depth = 0
        for index in range(start, len(text)):
            if text[index] == "{":
                depth += 1
            elif text[index] == "}":
                depth -= 1
                if depth == 0:
                    return text[start:index + 1]
        raise ValueError("capabilityConfig 没有闭合")

    presets = []
    for match in re.finditer(r"capabilityConfig: \{", text):
        head = text[max(0, match.start() - 800):match.start()]
        presets.append({
            "model": re.findall(r'model: "([^"]+)"', head)[-1],
            "protocol": re.findall(r'protocol: "([^"]+)"', head)[-1],
            "capability": re.findall(r'capability: "([^"]+)"', head)[-1],
            "capabilityConfig": json.loads(balanced(match.end() - 1)),
        })
    return presets


def test_modelscope_presets_are_complete_capability_configs():
    """预置的 capabilityConfig 会被 BYOK 任务准入直接校验，残缺对象会让生成在准入阶段 500。"""
    from opendesign_backend.domains import modelcatalog

    presets = _modelscope_presets()
    assert {item["model"] for item in presets} == {
        "MiniMax/MiniMax-H3-Image", "openmoss/MOSS-Image-SFT", "Qwen/Qwen-Image-2.1-Turbo",
        "MiniMax/MiniMax-H3", "Qwen/Qwen3.5-35B-A3B"}
    for item in presets:
        normalized = modelcatalog.normalize_model_capability_config_for_model(
            item["capability"], item["protocol"], item["model"], item["capabilityConfig"])
        assert normalized[item["capability"]] == item["capabilityConfig"][item["capability"]], item["model"]


def test_modelscope_presets_cover_verified_model_capabilities():
    """预置必须与实测能力一致：MOSS 纯文生图、Qwen-2.1-Turbo 支持两张参考图、H3 视频时长 3/5/10。"""
    presets = {item["model"]: item["capabilityConfig"] for item in _modelscope_presets()}
    moss = presets["openmoss/MOSS-Image-SFT"]["image"]["references"]
    assert moss["maxImages"] == 0 and moss["maskSupported"] is False, "MOSS 应为纯文生图"
    qwen = presets["Qwen/Qwen-Image-2.1-Turbo"]["image"]["references"]
    assert qwen["maxImages"] == 2 and qwen["maskSupported"] is False, "Qwen-2.1-Turbo 应支持两张参考图"
    h3_image = presets["MiniMax/MiniMax-H3-Image"]["image"]
    assert h3_image["references"]["maxImages"] == 1 and h3_image["references"]["maskSupported"] is False
    video = presets["MiniMax/MiniMax-H3"]["video"]
    assert video["duration"]["selection"] == "enum" and video["duration"]["values"] == [3, 5, 10]
    assert video["references"]["maxImages"] == 1 and video["references"]["maxVideos"] == 0
    text = (pathlib.Path(__file__).resolve().parents[2]
            / "plugin-packages/opendesign-plugin-modelscope/client/index.js").read_text()
    for model in ("MiniMax/MiniMax-Music3", "ACE-Step/acestep-v15-xl-sft"):
        assert f'model: "{model}"' in text, model
