"""助手 provider 解析。

status/health 路由的模型/凭据解析；宿主子进程生命周期管理随 P5-B1。
"""
import os

from .. import modelconfig

REASON_MODEL_NOT_CONFIGURED = "model_not_configured"
REASON_CREDENTIAL_MISSING = "credential_missing"
REASON_PROTOCOL_UNSUPPORTED = "model_protocol_unsupported"

_ASSISTANT_PROTOCOLS = {
    "chat-completion": "chat-completion", "claude-api": "claude-api",
    "responses": "responses", "openai-response": "responses",
    "gemini-generate-content": "gemini-generate-content",
    "google-gemini-generate-content": "gemini-generate-content",
}
_RETIRED_CHANNEL_ID = "opendesign"


def is_retired_managed_channel(channel):
    """官方算力通道已下线：助手不再把它当作可用的模型来源。"""
    if not isinstance(channel, dict):
        return False
    if (channel.get("id") or "").strip() != _RETIRED_CHANNEL_ID:
        return False
    return bool(channel.get("pinned")) or (channel.get("credentialRef") or "").strip() == _RETIRED_CHANNEL_ID


def split_model_key(value):
    trimmed = (value or "").strip()
    idx = trimmed.find("::")
    if idx >= 0:
        return trimmed[:idx].strip(), trimmed[idx + 2:].strip()
    return "", trimmed


def assistant_model_alias(channel, model_id):
    alias = (channel.get("modelAliases") or {}).get(model_id, "")
    if isinstance(alias, str) and alias.strip():
        return alias.strip()
    return (model_id or "").strip()


def assistant_channel_has_model(channel, model_id):
    model_id = (model_id or "").strip()
    if not model_id:
        return False
    listed = False
    for name in channel.get("models") or []:
        name = (name or "").strip()
        if not name:
            continue
        listed = True
        if name == model_id:
            return True
    if listed:
        return False
    for profile in channel.get("modelProfiles") or []:
        if (profile.get("model") or "").strip() == model_id:
            return True
    return False


def find_enabled_assistant_channel(snapshot, channel_id):
    for channel in snapshot.get("channels") or []:
        if channel.get("enabled") and channel.get("id") == channel_id:
            return channel, True
    return None, False


def find_assistant_channel(channels, channel_id, model_id):
    if channel_id:
        return find_enabled_assistant_channel({"channels": channels}, channel_id)
    for channel in channels or []:
        if not channel.get("enabled"):
            continue
        if assistant_channel_has_model(channel, assistant_model_alias(channel, model_id)):
            return channel, True
    return None, False


def assistant_channel_name(channel):
    name = (channel.get("name") or "").strip()
    return name or channel.get("id", "")


def channel_default_text_protocol(channel):
    declared = (channel.get("interfaceType") or "").strip()
    if not declared:
        fmt = (channel.get("apiFormat") or "").strip()
        if fmt in ("", "openai"):
            declared = "chat-completion"
        elif fmt == "claude":
            declared = "claude-api"
        elif fmt == "gemini":
            declared = "gemini-generate-content"
        else:
            return "", True
    return _ASSISTANT_PROTOCOLS.get(declared, ""), True


def default_text_model_protocol(snapshot, channel, model_id):
    if channel.get("scope") == "system" or channel.get("pinned") or channel.get("credentialRef"):
        return "", False
    for profile in channel.get("modelProfiles") or []:
        if (profile.get("model") or "").strip() == model_id:
            return "", False
    text_channel_id, text_model_id = split_model_key(snapshot.get("textModel"))
    text_channel, found = find_assistant_channel(snapshot.get("channels"), text_channel_id, text_model_id)
    if not found or text_channel.get("id") != channel.get("id") or assistant_model_alias(channel, text_model_id) != model_id:
        return "", False
    return channel_default_text_protocol(channel)


def channel_model_protocol(channel, model_id):
    for profile in channel.get("modelProfiles") or []:
        if profile.get("model") != model_id:
            continue
        capability = (profile.get("capability") or "").strip()
        if capability and capability != "text":
            return "", False
        declared = (profile.get("protocol") or "").strip()
        if not declared:
            return channel_default_text_protocol(channel)
        if declared not in _ASSISTANT_PROTOCOLS:
            return "", True
        return _ASSISTANT_PROTOCOLS[declared], True
    return "", False


def channel_model_limits(channel, model_id):
    for profile in channel.get("modelProfiles") or []:
        if (profile.get("model") or "").strip() != model_id:
            continue
        return max(0, profile.get("contextWindow", 0)), max(0, profile.get("maxTokens", 0))
    return 0, 0


def resolve_channel_model(snapshot, model_key):
    if not model_key:
        return None, REASON_MODEL_NOT_CONFIGURED
    channel_id, model_id = split_model_key(model_key)
    if not model_id:
        return None, REASON_MODEL_NOT_CONFIGURED
    channel, found = find_assistant_channel(snapshot.get("channels"), channel_id, model_id)
    if not found:
        return None, REASON_MODEL_NOT_CONFIGURED
    if is_retired_managed_channel(channel):
        return None, REASON_MODEL_NOT_CONFIGURED
    model_id = assistant_model_alias(channel, model_id)
    if not assistant_channel_has_model(channel, model_id):
        return None, REASON_MODEL_NOT_CONFIGURED
    protocol, ok = channel_model_protocol(channel, model_id)
    if not ok:
        protocol, ok = default_text_model_protocol(snapshot, channel, model_id)
    if not ok:
        return None, REASON_MODEL_NOT_CONFIGURED
    if not protocol:
        return None, REASON_PROTOCOL_UNSUPPORTED
    context_window, max_tokens = channel_model_limits(channel, model_id)
    provider = {"channelId": channel.get("id", ""), "channelName": assistant_channel_name(channel),
                "model": model_id, "modelKey": model_key, "protocol": protocol,
                "baseUrl": (channel.get("baseUrl") or "").strip(), "apiKey": (channel.get("apiKey") or "").strip(),
                "contextWindow": context_window, "maxTokens": max_tokens}
    if not provider["baseUrl"]:
        provider["baseUrl"] = (snapshot.get("baseUrl") or "").strip()
    if not provider["apiKey"]:
        return None, REASON_CREDENTIAL_MISSING
    if not provider["baseUrl"]:
        return None, REASON_MODEL_NOT_CONFIGURED
    return provider, ""


def assistant_config(data_dir):
    provider = modelconfig.ProviderConfig(data_dir)
    effective, _ = provider.load_effective()
    config = effective.get("config") or {}
    snapshot = dict(config)
    snapshot["revision"] = effective.get("revision", 0)
    return snapshot


def _read_local_model_config(data_dir):
    def read():
        try:
            document = modelconfig.ProviderConfig(data_dir)._load_primary_document()
        except Exception:
            return None
        return document.get("config")
    return read


def resolve_model_provider(data_dir, model_key):
    """按助手配置的模型标识解析 provider；解析失败由调用方决定回退全局模型。"""
    if not model_key:
        return None, REASON_MODEL_NOT_CONFIGURED
    try:
        snapshot = assistant_config(data_dir)
    except Exception:
        return None, REASON_MODEL_NOT_CONFIGURED
    return resolve_channel_model(snapshot, model_key)


def resolve_assistant_provider(data_dir):
    override = {"baseUrl": os.environ.get("OPENDESIGN_AGENT_BASE_URL", "").strip(),
                "apiKey": os.environ.get("OPENDESIGN_AGENT_API_KEY", "").strip(),
                "model": os.environ.get("OPENDESIGN_AGENT_MODEL", "").strip(),
                "protocol": os.environ.get("OPENDESIGN_AGENT_PROTOCOL", "").strip()}
    if override["baseUrl"] and override["apiKey"] and override["model"]:
        if not override["protocol"]:
            override["protocol"] = "chat-completion"
        override.update(channelId="env", channelName="环境变量", modelKey=override["model"])
        return override, ""
    try:
        snapshot = assistant_config(data_dir)
    except Exception:
        return None, REASON_MODEL_NOT_CONFIGURED
    selection = (snapshot.get("assistantModel") or "").strip() or (snapshot.get("textModel") or "").strip()
    return resolve_channel_model(snapshot, selection)


def assistant_status(data_dir):
    provider, reason = resolve_assistant_provider(data_dir)
    if reason:
        return {"available": False, "reason": reason}
    # 生成由进程内 AgentScope 驱动，不存在宿主子进程，宿主态 reason 不再产生；
    # 但只驱动 OpenAI 兼容协议，其余协议沿用宿主缺失时的机器可读原因。
    from ..assistant_engine.engine_port import SUPPORTED_MODEL_PROTOCOLS
    if provider["protocol"] not in SUPPORTED_MODEL_PROTOCOLS:
        return {"available": False, "reason": REASON_PROTOCOL_UNSUPPORTED}
    return {"available": True,
            "model": {"id": provider["model"], "channelId": provider.get("channelId", ""),
                      "channelName": provider.get("channelName", "")}}