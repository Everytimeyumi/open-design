"""助手 provider 解析单测：/assistant/status 契约形状 + 官方算力通道退役后的解析规则。

status 只含 available/reason/model，不外泄 baseUrl；
官方算力通道已下线：助手只解析用户自己的渠道，不再注入托管密钥。
"""
import json

import pytest

from opendesign_backend.domains.assistant import provider as ap
from opendesign_backend.domains import modelconfig

_ENV_KEYS = ("OPENDESIGN_AGENT_BASE_URL", "OPENDESIGN_AGENT_API_KEY", "OPENDESIGN_AGENT_MODEL", "OPENDESIGN_AGENT_PROTOCOL",
             "OPENDESIGN_MEDIA_BASE_URL")


@pytest.fixture(autouse=True)
def no_env_override(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _use_env_provider(monkeypatch, protocol):
    monkeypatch.setenv("OPENDESIGN_AGENT_BASE_URL", "https://upstream.invalid/v1")
    monkeypatch.setenv("OPENDESIGN_AGENT_API_KEY", "k")
    monkeypatch.setenv("OPENDESIGN_AGENT_MODEL", "MiniMax-M3")
    monkeypatch.setenv("OPENDESIGN_AGENT_PROTOCOL", protocol)


def test_status_shape_matches_go(monkeypatch, tmp_path):
    _use_env_provider(monkeypatch, "chat-completion")
    assert ap.assistant_status(str(tmp_path)) == {
        "available": True,
        "model": {"id": "MiniMax-M3", "channelId": "env", "channelName": "环境变量"}}


def test_status_reports_unsupported_protocol(monkeypatch, tmp_path):
    # 进程内引擎只驱动 OpenAI 兼容协议：其余协议必须落到机器可读原因，不能假装可用。
    _use_env_provider(monkeypatch, "claude-api")
    assert ap.assistant_status(str(tmp_path)) == {"available": False, "reason": "model_protocol_unsupported"}


def test_status_reports_missing_model(tmp_path):
    assert ap.assistant_status(str(tmp_path)) == {"available": False, "reason": "model_not_configured"}


def _store_channel(tmp_path, channel):
    modelconfig.ProviderConfig(str(tmp_path)).save(
        json.dumps({"channels": [channel]}).encode())
    return str(tmp_path)


def test_assistant_uses_user_channel_credentials(tmp_path):
    data_dir = _store_channel(tmp_path, {"id": "my-channel", "name": "我的渠道", "enabled": True,
                                          "apiKey": "user-key", "baseUrl": "https://upstream.invalid/v1",
                                          "models": ["gpt-4o-mini"], "interfaceType": "chat-completion",
                                          "modelProfiles": [{"model": "gpt-4o-mini", "capability": "text",
                                                             "protocol": "chat-completion"}]})
    provider, reason = ap.resolve_model_provider(data_dir, "my-channel::gpt-4o-mini")
    assert reason == ""
    assert provider["apiKey"] == "user-key"
    assert provider["baseUrl"] == "https://upstream.invalid/v1"
    assert provider["channelId"] == "my-channel"


def test_retired_managed_channel_is_not_a_model_source(tmp_path):
    """官方算力通道已下线：历史配置里的托管渠道不再被助手解析。"""
    data_dir = _store_channel(tmp_path, {"id": "opendesign", "name": "OpenDesign", "enabled": True,
                                          "pinned": True, "credentialRef": "opendesign",
                                          "apiKey": "stored-key", "baseUrl": "https://example.test",
                                          "models": ["deepseek-v4.1-flash"]})
    provider, reason = ap.resolve_model_provider(data_dir, "opendesign::deepseek-v4.1-flash")
    assert provider is None
    assert reason == ap.REASON_MODEL_NOT_CONFIGURED


def test_unreadable_config_is_reported_as_missing_model(tmp_path):
    # 配置损坏不能把 status/chat 打成 500：按「没有可用模型」处理。
    (tmp_path / modelconfig.CONFIG_FILE).write_bytes(b"not json")
    assert ap.assistant_status(str(tmp_path)) == {"available": False, "reason": "model_not_configured"}
