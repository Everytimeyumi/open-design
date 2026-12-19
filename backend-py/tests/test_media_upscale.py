"""AI 超分（渠道化）：处理类模型解析、参数预览、提交载荷。

超分不再绑定官方算力：模型来自用户自己的渠道，协议声明 operations=["upscale"]
才会出现在入口（domains/media/processing.py）。
"""
import base64
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import modelconfig, resource_store, workspace
from opendesign_backend.domains.media import processing as media_processing
from opendesign_backend.domains.media import upscale as media_upscale
from opendesign_backend.kernel.errors import AppError

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "src/opendesign_backend/runtime/schema_v29.sql"
PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000d49444154789c626001000000ffff03000006000557bfabd40000000049454e44ae426082")

FAL_MODEL = "fal-ai/topaz/upscale/image"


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


def _seed_image(conn, uid, tmp_path):
    data_url = "data:image/png;base64," + base64.b64encode(PNG_1PX).decode()
    return resource_store.store_data_url(conn, str(tmp_path), uid, data_url, "image")["resourceId"]


def _channel(channel_id, protocol, models, api_key="synthetic-key"):
    return {"id": channel_id, "name": channel_id, "baseUrl": "https://queue.fal.run",
            "apiKey": api_key, "enabled": True, "models": list(models),
            "modelProfiles": [{"model": model, "capability": "image", "protocol": protocol}
                              for model in models]}


def _write_config(data_dir, channels):
    modelconfig.ProviderConfig(str(data_dir)).save(json.dumps({"channels": channels}))


def _fal_config(data_dir):
    _write_config(data_dir, [
        _channel("fal-channel", "fal-upscale-image", [FAL_MODEL]),
        _channel("chat-channel", "chat-completion", ["gpt-4o-mini"]),
        {"id": "opendesign", "name": "OpenDesign", "baseUrl": "https://managed.invalid",
         "apiKey": "managed", "enabled": True, "models": ["topaz-standard-v2"],
         "modelProfiles": [{"model": "topaz-standard-v2", "capability": "image",
                            "protocol": "fal-upscale-image"}]},
    ])


def test_list_processing_models_only_lists_declared_protocols(tmp_path):
    _fal_config(tmp_path)
    models = media_processing.list_processing_models(str(tmp_path), "upscale")
    assert [(item["channelId"], item["model"]) for item in models] == [("fal-channel", FAL_MODEL)]
    assert models[0]["protocol"] == "fal-upscale-image"
    assert models[0]["mediaType"] == "image"
    assert media_processing.list_processing_models(str(tmp_path), "subtitleErase") == []


def test_resolve_processing_model_rejects_official_channel(tmp_path):
    _fal_config(tmp_path)
    with pytest.raises(AppError, match="官方算力通道已下线"):
        media_processing.resolve_processing_model(str(tmp_path), "opendesign", "topaz-standard-v2", "upscale")


def test_resolve_processing_model_requires_credential(tmp_path):
    _write_config(tmp_path, [_channel("fal-channel", "fal-upscale-image", [FAL_MODEL], api_key="")])
    with pytest.raises(AppError, match="API Key"):
        media_processing.resolve_processing_model(str(tmp_path), "fal-channel", FAL_MODEL, "upscale")


def test_resolve_processing_model_rejects_unsupported_operation(tmp_path):
    _fal_config(tmp_path)
    with pytest.raises(AppError, match="不支持此处理操作"):
        media_processing.resolve_processing_model(str(tmp_path), "fal-channel", FAL_MODEL, "subtitleErase")


@pytest.mark.asyncio
async def test_estimate_is_local_and_has_no_price_quote(conn, tmp_path):
    uid = _uid(conn)
    rid = _seed_image(conn, uid, tmp_path)
    _fal_config(tmp_path)
    est = await media_upscale.estimate(conn, uid, {
        "resourceId": rid, "channelId": "fal-channel", "model": FAL_MODEL, "scale": 2}, str(tmp_path))
    assert est["mediaType"] == "image" and est["cloudProcessing"] is True
    assert est["output"]["width"] == est["source"]["width"] * 2
    # 费用预估已下线：不再返回官方托管的预占金额口径。
    assert "reservation" not in est and "currency" not in est


@pytest.mark.asyncio
async def test_estimate_rejects_bad_scale(conn, tmp_path):
    uid = _uid(conn)
    rid = _seed_image(conn, uid, tmp_path)
    _fal_config(tmp_path)
    for scale in (0, 5, 2.5, "x"):
        with pytest.raises(AppError, match="1–4 倍整数倍率"):
            await media_upscale.estimate(conn, uid, {
                "resourceId": rid, "channelId": "fal-channel", "model": FAL_MODEL, "scale": scale}, str(tmp_path))


@pytest.mark.asyncio
async def test_estimate_missing_resource(conn, tmp_path):
    uid = _uid(conn)
    _fal_config(tmp_path)
    with pytest.raises(AppError, match="输入素材不存在或未就绪"):
        await media_upscale.estimate(conn, uid, {
            "resourceId": "nope", "channelId": "fal-channel", "model": FAL_MODEL, "scale": 2}, str(tmp_path))


@pytest.mark.asyncio
async def test_create_requires_client_operation_id(conn, tmp_path):
    uid = _uid(conn)
    rid = _seed_image(conn, uid, tmp_path)
    _fal_config(tmp_path)
    with pytest.raises(AppError, match="缺少本次确认的操作 ID"):
        await media_upscale.create(conn, uid, {
            "resourceId": rid, "channelId": "fal-channel", "model": FAL_MODEL, "scale": 2}, str(tmp_path))
