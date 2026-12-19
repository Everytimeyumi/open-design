"""视频去字幕（渠道化）：smart_erase 选项归一化复用、参数预览、提交载荷前置闸门。

去字幕不再绑定官方算力：模型来自用户自己的渠道，协议声明 operations=["subtitleErase"]
才会出现在去字幕入口（domains/media/processing.py）。
"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.kernel.errors import AppError
from opendesign_backend.domains import (
    modelconfig, resource_store, smart_erase, video_subtitle_erase, workspace,
)

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "src/opendesign_backend/runtime/schema_v29.sql"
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


def _seed_video(conn, uid, tmp_path):
    import base64
    data_url = "data:video/mp4;base64," + base64.b64encode(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32).decode()
    return resource_store.store_data_url(conn, str(tmp_path), uid, data_url, "video")["resourceId"]


def _write_channel(data_dir):
    channel = {"id": "volc-channel", "name": "volc-channel",
               "baseUrl": "https://mediakit.cn-beijing.volces.com", "apiKey": "synthetic-key",
               "enabled": True, "models": [VOLC_MODEL],
               "modelProfiles": [{"model": VOLC_MODEL, "capability": "video",
                                  "protocol": "volcengine-subtitle-erase-standard"}]}
    modelconfig.ProviderConfig(str(data_dir)).save(json.dumps({"channels": [channel]}))


def test_smart_erase_options_reused():
    opts = smart_erase.normalize_smart_erase_options({"eraseType": "watermark", "eraseMethod": "auto"})
    assert opts["eraseType"] == "watermark" and opts["watermarkModel"] == "advanced"
    with pytest.raises(RuntimeError):
        smart_erase.normalize_smart_erase_options({"eraseType": "bogus"})


@pytest.mark.asyncio
async def test_estimate_happy(conn, tmp_path):
    uid = _uid(conn)
    rid = _seed_video(conn, uid, tmp_path)
    _write_channel(tmp_path)
    est = await video_subtitle_erase.estimate(conn, uid, {
        "resourceId": rid, "channelId": "volc-channel", "model": VOLC_MODEL,
        "options": {"eraseType": "subtitle", "eraseMethod": "auto"}}, str(tmp_path))
    assert est["mediaType"] == "video" and est["cloudProcessing"] is True
    # 费用预估已下线：不再返回官方托管的预占金额口径。
    assert "reservation" not in est and "currency" not in est


@pytest.mark.asyncio
async def test_estimate_rejects_image(conn, tmp_path):
    uid = _uid(conn)
    import base64
    png = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c626001000000ffff03000006000557bfabd40000000049454e44ae426082")
    rid = resource_store.store_data_url(conn, str(tmp_path), uid, "data:image/png;base64," + base64.b64encode(png).decode(), "image")["resourceId"]
    _write_channel(tmp_path)
    req = {"resourceId": rid, "channelId": "volc-channel", "model": VOLC_MODEL, "options": {"eraseType": "subtitle"}}
    with pytest.raises(AppError, match="视频智能擦除仅支持视频素材"):
        await video_subtitle_erase.estimate(conn, uid, req, str(tmp_path))


@pytest.mark.asyncio
async def test_create_requires_client_operation_id(conn, tmp_path):
    uid = _uid(conn)
    rid = _seed_video(conn, uid, tmp_path)
    _write_channel(tmp_path)
    req = {"resourceId": rid, "channelId": "volc-channel", "model": VOLC_MODEL,
           "sourceUrl": "https://cdn.invalid/a.mp4", "options": {"eraseType": "subtitle"}}
    with pytest.raises(AppError, match="缺少本次确认的操作 ID"):
        await video_subtitle_erase.create(conn, uid, req, str(tmp_path))


@pytest.mark.asyncio
async def test_estimate_requires_channel_and_model(conn, tmp_path):
    uid = _uid(conn)
    rid = _seed_video(conn, uid, tmp_path)
    _write_channel(tmp_path)
    with pytest.raises(AppError, match="请选择处理渠道"):
        await video_subtitle_erase.estimate(conn, uid, {"resourceId": rid, "options": {}}, str(tmp_path))
    with pytest.raises(AppError, match="请选择处理模型"):
        await video_subtitle_erase.estimate(conn, uid, {
            "resourceId": rid, "channelId": "volc-channel", "options": {}}, str(tmp_path))
    with pytest.raises(AppError, match="找不到该渠道"):
        await video_subtitle_erase.estimate(conn, uid, {
            "resourceId": rid, "channelId": "missing", "model": VOLC_MODEL, "options": {}}, str(tmp_path))


@pytest.mark.asyncio
async def test_official_channel_is_not_a_processing_option(conn, tmp_path):
    uid = _uid(conn)
    rid = _seed_video(conn, uid, tmp_path)
    _write_channel(tmp_path)
    with pytest.raises(AppError, match="官方算力通道已下线"):
        await video_subtitle_erase.estimate(conn, uid, {
            "resourceId": rid, "channelId": "opendesign", "model": "video-subtitle-erase",
            "options": {}}, str(tmp_path))
