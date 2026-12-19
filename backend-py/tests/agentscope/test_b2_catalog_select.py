"""B2 模型目录准入选择早期闸门单测（谓词 + 渠道/模型 lookup + logicalModelId 失配 + 自定义直通）。

系统渠道 config 重建/能力规格引擎随 B2b；此处验证早期拒绝闸门与渠道归属谓词的文案/reason。
"""
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains.modelcatalog import admission as mca
from opendesign_backend.domains import workspace
from opendesign_backend.kernel.errors import AppError

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"
TS = "2026-01-02 03:00:00.000000+00:00"


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.execute("INSERT INTO model_channels (id, user_id, scope, enabled, name, base_url, api_format, created_at, updated_at) "
              "VALUES ('ch1', '', 'system', 1, '渠道一', 'https://api.example.com', 'openai', ?, ?)", (TS, TS))
    c.execute("INSERT INTO model_channels (id, user_id, scope, enabled, name, base_url, api_format, created_at, updated_at) "
              "VALUES ('ch-off', '', 'system', 0, '停用渠道', 'https://off.example.com', 'openai', ?, ?)", (TS, TS))
    c.execute("INSERT INTO channel_models (id, channel_id, model_key, capability, protocol, enabled, capability_config_json, created_at, updated_at) "
              "VALUES ('cm1', 'ch1', 'gpt-4o', 'text', 'openai', 1, ?, ?, ?)",
              ('{"text":{"references":{"promptMaxChars":32000,"maxImages":0,"maxVideos":0}}}', TS, TS))
    c.execute("INSERT INTO channel_models (id, channel_id, model_key, capability, protocol, enabled, created_at, updated_at) "
              "VALUES ('cm-noproto', 'ch1', 'nop', 'text', '', 1, ?, ?)", (TS, TS))
    c.commit()
    yield c
    c.close()


def _input(config):
    return {"config": config}


def test_custom_channel_predicate():
    assert mca.task_input_uses_custom_channel(_input({"baseUrl": "https://x.com/v1", "model": "m"}))
    assert not mca.task_input_uses_custom_channel(_input({"channelId": "ch1", "model": "m"}))
    assert not mca.task_input_uses_custom_channel(_input({"baseUrl": "https://x.com/api/ai/system/ch1", "model": "m"}))
    # opendesign 托管需 baseUrl+apiKey 同时存在
    assert not mca.task_input_uses_custom_channel(_input({"credentialRef": "opendesign", "baseUrl": "https://x.com"}))
    assert mca.task_input_uses_custom_channel(_input({"credentialRef": "opendesign", "baseUrl": "https://x.com", "apiKey": "k"}))
    assert not mca.task_input_uses_custom_channel({})


def test_system_channel_predicate():
    assert mca.task_input_uses_system_channel(_input({"channelId": "ch1"}))
    assert not mca.task_input_uses_system_channel(_input({"baseUrl": "https://x.com"}))


def test_system_channel_id_from_base_url():
    assert mca.system_channel_id_from_base_url("https://api.example.com/api/ai/system/ch1") == "ch1"
    assert mca.system_channel_id_from_base_url("/api/ai/system/ch1?x=1") == "ch1"
    assert mca.system_channel_id_from_base_url("https://api.example.com/v1") == ""


def test_logical_model_id_mismatch(conn):
    with pytest.raises(AppError) as ei:
        mca.select_task_model(conn, _input({"channelId": "ch1", "model": "gpt-4o"}), "lm-1", "text", "")
    assert ei.value.status == 400 and ei.value.reason == "model_catalog_mismatch"
    assert ei.value.message == "模型目录已更新，请重新选择"


def test_missing_config(conn):
    with pytest.raises(AppError) as ei:
        mca.select_task_model(conn, {}, "", "text", "")
    assert ei.value.reason == "invalid_model_selection" and ei.value.message == "缺少模型配置"


def test_missing_channel_model(conn):
    with pytest.raises(AppError) as ei:
        mca.select_task_model(conn, _input({"channelId": "ch1"}), "", "text", "")
    assert ei.value.message == "必须指定系统渠道和模型"


def test_unknown_channel(conn):
    with pytest.raises(AppError) as ei:
        mca.select_task_model(conn, _input({"channelId": "ghost", "model": "m"}), "", "text", "")
    assert ei.value.message == "指定的渠道不存在"


def test_disabled_channel(conn):
    with pytest.raises(AppError) as ei:
        mca.select_task_model(conn, _input({"channelId": "ch-off", "model": "m"}), "", "text", "")
    assert ei.value.message == "指定的渠道不存在"


def test_unknown_model(conn):
    with pytest.raises(AppError) as ei:
        mca.select_task_model(conn, _input({"channelId": "ch1", "model": "ghost"}), "", "text", "")
    assert ei.value.message == "指定的模型不存在"


def test_model_no_protocol(conn):
    with pytest.raises(AppError) as ei:
        mca.select_task_model(conn, _input({"channelId": "ch1", "model": "nop"}), "", "text", "")
    assert ei.value.message == "指定的模型未配置请求协议"


def test_custom_channel_passthrough(conn):
    input_ = _input({"baseUrl": "https://x.com/v1", "model": "m"})
    out, binding = mca.select_task_model(conn, input_, "", "text", "")
    assert out is input_ and binding is None


def test_valid_system_channel_rebuild(conn):
    # 早期闸门通过 + config 重建（B2b-engine）：填服务端 channelId/model/interfaceType/apiFormat/providerModelKey。
    out, binding = mca.select_task_model(conn, _input({"channelId": "ch1", "model": "gpt-4o"}), "", "text", "")
    assert binding is None
    cfg = out["config"]
    assert cfg["channelId"] == "ch1" and cfg["model"] == "gpt-4o" and cfg["channelModelKey"] == "gpt-4o"
    assert cfg["interfaceType"] == "openai" and cfg["apiFormat"] == "openai" and cfg["providerModelKey"] == "gpt-4o"
    assert out["capabilityOptions"] == {}

# ---- 规格匹配引擎单测（image options / video duration / variant） ----

def _spec_image():
    from opendesign_backend.domains.modelcatalog import spec as sp
    config = {"image": {"references": {"maxImages": 4, "maskSupported": True},
                        "size": {"parameter": "size", "values": ["1:1", "16:9"], "default": "1:1", "allowCustom": False},
                        "quality": {"supported": True, "values": ["low", "high"], "default": "low"},
                        "transparentBackground": {"supported": False}, "maxOutputs": 4}}
    return sp.capability_spec_from_model_capability_config(config, "image")


def test_match_image_options():
    from opendesign_backend.domains.modelcatalog import spec as sp
    spec = _spec_image()
    intent = {"capability": "image", "operation": "", "inputs": {"image": 2},
              "options": {"size": "1:1", "quality": "high", "count": "2"}}
    assert sp.match_capability(spec, intent)["matched"]
    bad = {**intent, "options": {"size": "4:3", "quality": "high", "count": "2"}}
    res = sp.match_capability(spec, bad)
    assert not res["matched"] and "参数 画面尺寸超出支持范围" in res["reasons"]


def test_match_image_input_range():
    from opendesign_backend.domains.modelcatalog import spec as sp
    spec = _spec_image()
    intent = {"capability": "image", "operation": "", "inputs": {"image": 9}, "options": {}}
    res = sp.match_capability(spec, intent)
    assert not res["matched"] and "参考图片数量需在 0-4 之间" in res["reasons"]


def test_match_video_duration():
    from opendesign_backend.domains.modelcatalog import spec as sp
    config = {"video": {"references": {"minImages": 0, "maxImages": 1, "maxVideos": 0, "maxAudios": 0},
                        "duration": {"selection": "range", "min": 4, "max": 15, "step": 1, "default": 6},
                        "ratios": ["16:9"], "resolutions": ["720p", "1080p"],
                        "generateAudio": {"supported": False}, "watermark": {"supported": False},
                        "operations": ["image_to_video"]}}
    spec = sp.capability_spec_from_model_capability_config(config, "video")
    intent = {"capability": "video", "operation": "image_to_video", "inputs": {"image": 1},
              "options": {"videoSeconds": "10", "size": "16:9", "vquality": "720"}}
    assert sp.match_capability(spec, intent)["matched"]
    bad = {**intent, "options": {"videoSeconds": "20", "size": "16:9", "vquality": "720p"}}
    assert not sp.match_capability(spec, bad)["matched"]


def test_variant_selection():
    from opendesign_backend.domains.modelcatalog import spec as sp
    variants = [
        {"id": "v1", "enabled": True, "selector_json": '{"operation":"image_to_video","vquality":"720p"}',
         "resolution": "*", "video_seconds": 0, "provider_model_key": "m720"},
        {"id": "v2", "enabled": True, "selector_json": '{"operation":"image_to_video","vquality":"1080p"}',
         "resolution": "*", "video_seconds": 0, "provider_model_key": "m1080"},
    ]
    intent = {"capability": "video", "operation": "image_to_video", "inputs": {"image": 1},
              "options": {"vquality": "1080p"}}
    best = sp.channel_model_variant_for_intent(variants, intent)
    assert best["id"] == "v2"
