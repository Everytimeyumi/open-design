"""处理类协议（fal 超分 / 火山 MediaKit 去字幕）的适配器与执行链路。

覆盖：请求构造（fal 模型 ID 的斜杠不能被转义）、响应解析、鉴权头，
以及处理任务在 worker 里的端到端执行（提交 → 轮询 → 产物物化）。
"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import resource_store, workspace
from opendesign_backend.domains import video_subtitle_erase as subtitle_erase
from opendesign_backend.domains.protocol import builtin as protocol_builtin
from opendesign_backend.domains.task import processing_worker
from opendesign_backend.kernel.errors import AppError

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "src/opendesign_backend/runtime/schema_v29.sql"

FAL_IMAGE_MODEL = "fal-ai/topaz/upscale/image"
VOLC_MODEL = "volcengine-subtitle-erase-standard"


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


def _write_channel(data_dir):
    from opendesign_backend.domains import modelconfig
    channel = {"id": "volc-channel", "name": "volc-channel",
               "baseUrl": "https://mediakit.cn-beijing.volces.com", "apiKey": "synthetic-key",
               "enabled": True, "models": [VOLC_MODEL],
               "modelProfiles": [{"model": VOLC_MODEL, "capability": "video",
                                  "protocol": "volcengine-subtitle-erase-standard"}]}
    modelconfig.ProviderConfig(str(data_dir)).save(json.dumps({"channels": [channel]}))


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class FakeClient:
    """记录请求的假上游：提交一次，之后每次轮询都回同一个响应。"""

    def __init__(self, post_payload, get_payload, status_code=200):
        self.post_payload = post_payload
        self.get_payload = get_payload
        self.status_code = status_code
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None, headers=None):
        self.calls.append(("POST", url, json, headers))
        return FakeResponse(self.post_payload, self.status_code)

    async def get(self, url, headers=None):
        self.calls.append(("GET", url, None, headers))
        return FakeResponse(self.get_payload, self.status_code)


def _install(monkeypatch, fake):
    monkeypatch.setattr(processing_worker.httpx, "AsyncClient", lambda *a, **k: fake)
    monkeypatch.setattr(processing_worker, "PROCESSING_POLL_INTERVAL", 0)


def test_fal_adapter_keeps_model_slashes_in_path():
    adapter = protocol_builtin.processing_adapter(protocol_builtin.FAL_UPSCALE_IMAGE_PROTOCOL)
    spec = adapter["create"]({"model": FAL_IMAGE_MODEL, "sourceURL": "https://cdn.invalid/a.png",
                              "upscaleFactor": 2})
    assert spec["path"] == "/fal-ai/topaz/upscale/image"
    assert spec["body"] == {"model": FAL_IMAGE_MODEL, "image_url": "https://cdn.invalid/a.png",
                            "upscale_factor": 2}
    poll = adapter["poll"]({"taskId": "req-1", "model": FAL_IMAGE_MODEL})
    assert poll["path"] == "/fal-ai/topaz/upscale/image/requests/req-1"
    assert adapter["operations"] == ["upscale"] and adapter["mediaType"] == "image"
    assert adapter["auth"]["prefix"] == "Key "


def test_fal_video_adapter_uses_video_url():
    adapter = protocol_builtin.processing_adapter(protocol_builtin.FAL_UPSCALE_VIDEO_PROTOCOL)
    spec = adapter["create"]({"model": "fal-ai/topaz/upscale/video",
                              "sourceURL": "https://cdn.invalid/a.mp4", "upscaleFactor": 4})
    assert spec["body"]["video_url"] == "https://cdn.invalid/a.mp4"
    assert spec["body"]["upscale_factor"] == 4


def test_fal_parsers_read_queue_payloads():
    created = protocol_builtin.parse_fal_queue_create({"request_id": "req-9", "status": "IN_QUEUE"})
    assert created["taskId"] == "req-9"
    pending = protocol_builtin.parse_fal_queue_poll({"taskId": "req-9"}, {"status": "IN_PROGRESS"})
    assert pending["status"] == "processing"
    done = protocol_builtin.parse_fal_queue_poll({"taskId": "req-9"},
                                                 {"status": "COMPLETED",
                                                  "response": {"images": [{"url": "https://cdn.invalid/o.png"}]}})
    assert done["status"] == "succeeded"
    assert done["result"]["images"] == [{"url": "https://cdn.invalid/o.png", "kind": "image"}]
    failed = protocol_builtin.parse_fal_queue_poll({"taskId": "req-9"},
                                                    {"status": "FAILED", "error": {"message": "额度不足"}})
    assert failed["status"] == "failed" and failed["message"] == "额度不足"


def test_volcengine_adapter_and_parsers():
    adapter = protocol_builtin.processing_adapter(protocol_builtin.VOLCENGINE_SUBTITLE_ERASE_STANDARD_PROTOCOL)
    spec = adapter["create"]({"model": VOLC_MODEL, "sourceURL": "https://cdn.invalid/a.mp4"})
    assert spec["path"] == "/api/v1/tools/erase-video-subtitle"
    assert spec["body"] == {"video_url": "https://cdn.invalid/a.mp4"}
    assert adapter["poll"]({"taskId": "task-1"})["path"] == "/api/v1/tasks/task-1"
    created = protocol_builtin.parse_volcengine_subtitle_create({"task_id": "task-1"})
    assert created["taskId"] == "task-1"
    running = protocol_builtin.parse_volcengine_subtitle_poll({"taskId": "task-1"}, {"status": "running"})
    assert running["status"] == "processing"
    done = protocol_builtin.parse_volcengine_subtitle_poll(
        {"taskId": "task-1"}, {"status": "completed", "result": {"video_url": "https://cdn.invalid/o.mp4"}})
    assert done["status"] == "succeeded"
    assert done["result"]["videos"] == [{"url": "https://cdn.invalid/o.mp4", "kind": "video"}]
    failed = protocol_builtin.parse_volcengine_subtitle_poll(
        {"taskId": "task-1"}, {"status": "failed", "error": {"message": "视频无法访问"}})
    assert failed["status"] == "failed" and failed["message"] == "视频无法访问"


def test_volcengine_pro_adapter_sends_model_version():
    adapter = protocol_builtin.processing_adapter(protocol_builtin.VOLCENGINE_SUBTITLE_ERASE_PRO_PROTOCOL)
    spec = adapter["create"]({"model": VOLC_MODEL, "sourceURL": "https://cdn.invalid/a.mp4",
                              "modelVersion": "v5.6"})
    assert spec["path"] == "/api/v1/tools/erase-video-subtitle-pro"
    assert spec["body"]["model_version"] == "v5.6"


@pytest.mark.asyncio
async def test_execute_processing_task_records_provider_request_id(conn, monkeypatch, tmp_path):
    uid = _uid(conn)
    tid = "task-processing-1"
    input_ = {"mode": "image", "mediaType": "image", "sourceURL": "https://cdn.invalid/a.png",
              "config": {"model": FAL_IMAGE_MODEL, "baseUrl": "http://127.0.0.1:9999",
                         "apiKey": "synthetic-key", "protocol": "fal-upscale-image"},
              "upscale": {"factor": 2, "outputFormat": "png"}}
    conn.execute("INSERT INTO tasks (id, user_id, type, status, stage, prompt, operation, provider, model, input_json, created_at, updated_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 (tid, uid, "canvas_image", "queued", "等待", "AI 超分", "upscale", "fal-channel",
                  FAL_IMAGE_MODEL, json.dumps(input_), "2026-01-01 00:00:00", "2026-01-01 00:00:00"))
    conn.commit()
    fake = FakeClient({"request_id": "req-7", "status": "IN_QUEUE"},
                      {"status": "COMPLETED", "response": {"images": [{"url": "https://cdn.invalid/o.png"}]}})
    _install(monkeypatch, fake)
    config = input_["config"]
    # 产物物化要下载图片，这里只验证提交与轮询请求本身。
    monkeypatch.setattr(processing_worker, "_materialize_result",
                        lambda *args, **kwargs: _async_identity(args[3]))
    result = await processing_worker.execute_processing_task(conn, uid, tid, config, None)
    row = conn.execute("SELECT status, progress, provider_request_id FROM tasks WHERE id=?", (tid,)).fetchone()
    assert row[0] == "succeeded" and row[1] == 100
    assert row[2] == "req-7"
    assert result["providerRequestId"] == "req-7"
    post_call = fake.calls[0]
    assert post_call[0] == "POST" and post_call[1].endswith("/fal-ai/topaz/upscale/image")
    assert post_call[3]["Authorization"] == "Key synthetic-key"
    assert fake.calls[1][1].endswith("/fal-ai/topaz/upscale/image/requests/req-7")


async def _async_identity(value):
    return value


@pytest.mark.asyncio
async def test_subtitle_erase_requires_public_video_url(conn, tmp_path):
    uid = _uid(conn)
    _write_channel(tmp_path)
    stored = resource_store.store_resource(conn, str(tmp_path), uid, b"\x00\x00\x00 ftypisom", "video/mp4", "video")
    with pytest.raises(AppError, match="可公开访问的视频链接"):
        await subtitle_erase.create(conn, uid, {
            "resourceId": stored["resourceId"], "channelId": "volc-channel", "model": VOLC_MODEL,
            "clientOperationId": "op-1"}, str(tmp_path))


@pytest.mark.asyncio
async def test_subtitle_erase_rejects_non_subtitle_options(conn, tmp_path):
    uid = _uid(conn)
    _write_channel(tmp_path)
    stored = resource_store.store_resource(conn, str(tmp_path), uid, b"\x00\x00\x00 ftypisom", "video/mp4", "video")
    with pytest.raises(AppError, match="只支持视频去字幕"):
        await subtitle_erase.create(conn, uid, {
            "resourceId": stored["resourceId"], "channelId": "volc-channel", "model": VOLC_MODEL,
            "sourceUrl": "https://cdn.invalid/a.mp4", "options": {"eraseType": "watermark"},
            "clientOperationId": "op-1"}, str(tmp_path))


def _manifest(package):
    root = pathlib.Path(__file__).resolve().parents[2] / "plugin-packages" / package
    return json.loads((root / "manifest.json").read_text(encoding="utf-8"))


def test_fal_upscale_manifest_declares_upscale_operation_and_recommendations():
    """插件包是处理类能力的唯一事实来源：界面上的模型清单来自 manifest。"""
    providers = _manifest("fal-upscale")["contributes"]["providers"]
    by_id = {provider["id"]: provider for provider in providers}
    assert set(by_id) == {"fal-upscale-image", "fal-upscale-video"}
    for provider in by_id.values():
        assert provider["operations"] == ["upscale"]
        assert provider["recommendedModels"], "每个处理类接口都要给出推荐模型"
        assert all(item.get("label") for item in provider["recommendedModels"])
    assert by_id["fal-upscale-image"]["recommendedModels"][0]["model"] == FAL_IMAGE_MODEL


def test_volcengine_manifest_declares_subtitle_erase_operation():
    providers = _manifest("volcengine-mediakit-subtitle-erase")["contributes"]["providers"]
    by_id = {provider["id"]: provider for provider in providers}
    assert set(by_id) == {"volcengine-subtitle-erase-standard", "volcengine-subtitle-erase-pro"}
    for provider in by_id.values():
        assert provider["operations"] == ["subtitleErase"]
        assert provider["recommendedModels"]
