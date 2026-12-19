"""任务人工恢复：处理类任务（AI 超分 / 视频去字幕）按用户自己的处理协议恢复。

官方托管媒体服务已下线：恢复路径不再有「冻结原请求补交」的服务端语义。
现在的恢复只认上游回执（provider_request_id），按协议适配器查一次上游状态，
成功就补回结果；处理类任务永远走用户自己的渠道。
"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.task import lifecycle as task_lifecycle
from opendesign_backend.domains.task import processing_worker
from opendesign_backend.kernel.errors import AppError

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "src/opendesign_backend/runtime/schema_v29.sql"

FAL_IMAGE_MODEL = "fal-ai/topaz/upscale/image"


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


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class FakeClient:
    """只回放一次轮询响应的假上游。"""

    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None, headers=None):
        self.calls.append(("POST", url, json, headers))
        return FakeResponse(self.payload, self.status_code)

    async def get(self, url, headers=None):
        self.calls.append(("GET", url, None, headers))
        return FakeResponse(self.payload, self.status_code)


def _seed_processing_task(conn, uid, tid, status="failed", provider_id="req-7", protocol="fal-upscale-image",
                          model=FAL_IMAGE_MODEL, operation="media.upscale", ttype="canvas_image"):
    now = "2026-01-01 00:00:00"
    input_ = {"mode": "image", "mediaType": "image", "sourceURL": "https://cdn.invalid/a.png",
              "config": {"model": model, "baseUrl": "http://127.0.0.1:9999",
                         "apiKey": "synthetic-key", "protocol": protocol},
              "upscale": {"factor": 2, "outputFormat": "png"}}
    conn.execute(
        "INSERT INTO tasks (id, user_id, type, status, stage, progress, prompt, operation, provider, model, "
        "provider_request_id, input_json, error, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (tid, uid, ttype, status, "生成失败", 0, "AI 超分", operation, "fal-channel", model,
         provider_id, json.dumps(input_), "生成失败", now, now))
    conn.commit()
    return input_


async def _async_identity(value):
    return value


def _install(monkeypatch, fake):
    monkeypatch.setattr(processing_worker.httpx, "AsyncClient", lambda *a, **k: fake)
    monkeypatch.setattr(processing_worker, "_materialize_result",
                        lambda *args, **kwargs: _async_identity(args[3]))


@pytest.mark.asyncio
async def test_recover_processing_task_completes_from_upstream_receipt(conn, monkeypatch):
    uid = _uid(conn)
    input_ = _seed_processing_task(conn, uid, "t-ok")
    fake = FakeClient({"status": "COMPLETED", "response": {"images": [{"url": "https://cdn.invalid/o.png"}]}})
    _install(monkeypatch, fake)
    result = await processing_worker.recover_processing_task(conn, uid, "t-ok", None)
    row = conn.execute("SELECT status, result_json FROM tasks WHERE id=?", ("t-ok",)).fetchone()
    assert row[0] == "succeeded"
    assert json.loads(row[1])["providerRequestId"] == "req-7"
    assert result["id"] == "t-ok"
    assert fake.calls[0][1].endswith("/fal-ai/topaz/upscale/image/requests/req-7")


@pytest.mark.asyncio
async def test_recover_processing_task_requires_upstream_receipt(conn):
    uid = _uid(conn)
    _seed_processing_task(conn, uid, "t-no-receipt", provider_id="")
    with pytest.raises(AppError, match="没有可恢复的上游回执"):
        await processing_worker.recover_processing_task(conn, uid, "t-no-receipt", None)


@pytest.mark.asyncio
async def test_recover_processing_task_reports_still_processing(conn, monkeypatch):
    uid = _uid(conn)
    _seed_processing_task(conn, uid, "t-running")
    _install(monkeypatch, FakeClient({"status": "IN_PROGRESS"}))
    with pytest.raises(AppError, match="仍在处理中"):
        await processing_worker.recover_processing_task(conn, uid, "t-running", None)


@pytest.mark.asyncio
async def test_recover_processing_task_reports_upstream_failure(conn, monkeypatch):
    uid = _uid(conn)
    _seed_processing_task(conn, uid, "t-failed")
    _install(monkeypatch, FakeClient({"status": "FAILED", "error": {"message": "额度不足"}}))
    with pytest.raises(AppError, match="额度不足"):
        await processing_worker.recover_processing_task(conn, uid, "t-failed", None)


@pytest.mark.asyncio
async def test_recover_processing_task_rejects_retired_protocol(conn):
    uid = _uid(conn)
    _seed_processing_task(conn, uid, "t-retired", protocol="managed-media-v1")
    with pytest.raises(AppError, match="处理协议已不可用"):
        await processing_worker.recover_processing_task(conn, uid, "t-retired", None)


@pytest.mark.asyncio
async def test_recover_task_routes_processing_task_to_processing_recovery(conn, monkeypatch):
    uid = _uid(conn)
    _seed_processing_task(conn, uid, "t-route")
    _install(monkeypatch, FakeClient({"status": "COMPLETED",
                                      "response": {"images": [{"url": "https://cdn.invalid/o.png"}]}}))
    result = await task_lifecycle.recover_task(conn, uid, "t-route", None, manual=True)
    assert result["id"] == "t-route"
    row = conn.execute("SELECT status FROM tasks WHERE id=?", ("t-route",)).fetchone()
    assert row[0] == "succeeded"


@pytest.mark.asyncio
async def test_query_provider_rejects_video_protocol_without_adapter(conn):
    uid = _uid(conn)
    now = "2026-01-01 00:00:00"
    conn.execute(
        "INSERT INTO tasks (id, user_id, type, status, stage, progress, prompt, operation, provider, model, "
        "provider_request_id, input_json, error, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("t-video", uid, "canvas_video", "failed", "生成失败", 0, "视频", "video.generate", "own-channel",
         "some-video-model", "up-1", json.dumps({"mode": "video", "config": {}}), "生成失败", now, now))
    conn.commit()
    with pytest.raises(AppError, match="视频协议查询在本地版尚未适配"):
        await task_lifecycle.query_failed_video_task(conn, uid, "t-video", None, manual=True)
