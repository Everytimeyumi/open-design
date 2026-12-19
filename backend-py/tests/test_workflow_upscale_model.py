"""画布工作流的 AI 超分节点：模型来自用户自己的渠道（渠道::模型），不再有官方算力。

覆盖：节点请求解析（缺模型/非法倍率）、操作清单里的超分模型选项、以及
「模型不在已启用渠道或协议不支持超分」时的明确失败。
"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.canvas import workflow_compile
from opendesign_backend.kernel.errors import AppError

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "src/opendesign_backend/runtime/schema_v29.sql"

FAL_IMAGE_MODEL = "fal-ai/topaz/upscale/image"
FAL_VIDEO_MODEL = "fal-ai/topaz/upscale/video"


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


def _write_channels(data_dir):
    from opendesign_backend.domains import modelconfig
    modelconfig.ProviderConfig(str(data_dir)).save(json.dumps({"channels": [
        {"id": "fal-channel", "name": "fal", "enabled": True, "baseUrl": "https://fal.run",
         "apiKey": "synthetic-key", "models": [FAL_IMAGE_MODEL, FAL_VIDEO_MODEL],
         "modelProfiles": [
             {"model": FAL_IMAGE_MODEL, "capability": "image", "protocol": "fal-upscale-image",
              "displayName": "Topaz 图片超分"},
             {"model": FAL_VIDEO_MODEL, "capability": "video", "protocol": "fal-upscale-video",
              "displayName": "Topaz 视频超分"}]},
        {"id": "text-channel", "name": "text", "enabled": True, "baseUrl": "https://text.invalid",
         "apiKey": "synthetic-key", "models": ["gpt-4o-mini"],
         "modelProfiles": [{"model": "gpt-4o-mini", "capability": "text",
                            "protocol": "chat-completion", "displayName": "gpt-4o-mini"}]}]}).encode())


class _FakeHost:
    def __init__(self, data_dir):
        self.data_dir = data_dir

    def provider_config(self):
        from opendesign_backend.domains import modelconfig
        effective, _ = modelconfig.ProviderConfig(self.data_dir).load_effective()
        return effective["config"]


def test_upscale_request_parses_channel_and_model():
    node = {"id": "n1", "operationId": "image.ai-upscale", "mediaType": "image",
            "config": {"modelOption": "fal-channel::" + FAL_IMAGE_MODEL, "scale": 2, "outputFormat": "png"}}
    req = workflow_compile.upscale_request(node)
    assert req["ChannelID"] == "fal-channel"
    assert req["Model"] == FAL_IMAGE_MODEL
    assert req["Scale"] == 2
    assert req["OutputFormat"] == "png"


def test_upscale_request_requires_model_option():
    node = {"id": "n1", "operationId": "image.ai-upscale", "mediaType": "image",
            "config": {"scale": 2}}
    assert isinstance(workflow_compile.upscale_request(node), AppError)


def test_upscale_request_rejects_fractional_scale():
    node = {"id": "n1", "operationId": "video.ai-upscale", "mediaType": "video",
            "config": {"modelOption": "fal-channel::" + FAL_VIDEO_MODEL, "scale": 2.5}}
    assert isinstance(workflow_compile.upscale_request(node), AppError)


def test_present_operations_lists_user_channel_upscale_models(tmp_path):
    _write_channels(tmp_path)
    ops = workflow_compile.present_operations(_FakeHost(tmp_path))
    upscale = [op for op in ops if op["id"] == "image.ai-upscale"]
    assert len(upscale) == 1
    fields = {field["key"]: field for field in upscale[0]["fields"]}
    assert "channelId" not in fields and "preset" not in fields
    options = fields["modelOption"].get("options") or []
    assert [option["value"] for option in options] == ["fal-channel::" + FAL_IMAGE_MODEL]
    assert all(option["value"] != "opendesign" for option in options)


def test_present_operations_video_upscale_uses_video_protocol(tmp_path):
    _write_channels(tmp_path)
    ops = workflow_compile.present_operations(_FakeHost(tmp_path))
    upscale = [op for op in ops if op["id"] == "video.ai-upscale"][0]
    fields = {field["key"]: field for field in upscale["fields"]}
    options = fields["modelOption"].get("options") or []
    assert [option["value"] for option in options] == ["fal-channel::" + FAL_VIDEO_MODEL]


def test_upscale_available_accepts_user_channel_model(conn, tmp_path):
    _write_channels(tmp_path)
    host = workflow_compile.CompileHost(conn, str(tmp_path))
    host.upscale_available("fal-channel", FAL_IMAGE_MODEL, "image")


def test_upscale_available_rejects_unknown_channel(conn, tmp_path):
    _write_channels(tmp_path)
    host = workflow_compile.CompileHost(conn, str(tmp_path))
    with pytest.raises(AppError, match="超分模型不可用"):
        host.upscale_available("opendesign", "topaz-standard-v2", "image")


def test_upscale_available_rejects_non_processing_model(conn, tmp_path):
    _write_channels(tmp_path)
    host = workflow_compile.CompileHost(conn, str(tmp_path))
    with pytest.raises(AppError, match="超分模型不可用"):
        host.upscale_available("text-channel", "gpt-4o-mini", "image")
