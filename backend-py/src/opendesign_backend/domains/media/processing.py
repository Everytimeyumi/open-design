"""处理类模型目录（AI 超分 / 视频去字幕）的渠道解析。

超分与去字幕不再绑定官方算力：用户在自己的渠道里挂一个「处理类协议」的模型，
这里负责把「渠道 + 模型」解析成可执行的配置（协议、地址、密钥），并列出可用模型。

协议元数据来自 domains/protocol/builtin.py 的处理类适配器（与 plugin-packages 里的
插件包一一对应）：协议声明了 operations 才能出现在对应功能的模型选择里。
"""
from ...kernel.errors import AppError
from ..protocol import builtin as protocol_builtin

_MANAGED_CHANNEL_ID = "opendesign"
_MANAGED_CREDENTIAL_REF = "opendesign"


def _adapter(protocol):
    return protocol_builtin.processing_adapter(protocol)


def supports_operation(protocol, operation):
    """协议是否声明了某个处理类操作（如 upscale / subtitleErase）。"""
    adapter = _adapter(protocol)
    if adapter is None:
        return False
    return operation in (adapter.get("operations") or [])


def protocol_operations(protocol):
    adapter = _adapter(protocol)
    return list(adapter.get("operations") or []) if adapter is not None else []


def protocol_media_type(protocol):
    adapter = _adapter(protocol)
    return (adapter.get("mediaType") or "") if adapter is not None else ""


def _channel_snapshot(data_dir):
    """读取本地模型配置快照（密钥已解密）；读取失败按空配置处理。"""
    from .. import modelconfig
    try:
        document = modelconfig.ProviderConfig(data_dir)._load_primary_document()
    except Exception:
        return {}
    config = document.get("config")
    return config if isinstance(config, dict) else {}


def _profile_protocol(channel, model):
    for profile in channel.get("modelProfiles") or []:
        if isinstance(profile, dict) and (profile.get("model") or "") == model:
            return (profile.get("protocol") or "").strip()
    return (channel.get("interfaceType") or "").strip()


def _is_managed_channel(channel):
    if (channel.get("credentialRef") or "").strip() == _MANAGED_CREDENTIAL_REF:
        return True
    return (channel.get("id") or "").strip() == _MANAGED_CHANNEL_ID


def list_processing_models(data_dir, operation):
    """列出支持某个处理操作的渠道模型。

    返回 [{channelId, channelName, model, protocol, mediaType, baseUrl, hasKey}]。
    官方托管渠道不在列表里：超分与去字幕只走用户自己的渠道。
    """
    snapshot = _channel_snapshot(data_dir)
    result = []
    for channel in snapshot.get("channels") or []:
        if not isinstance(channel, dict):
            continue
        channel_id = (channel.get("id") or "").strip()
        if channel_id == "" or _is_managed_channel(channel):
            continue
        if channel.get("enabled") is False:
            continue
        base_url = (channel.get("baseUrl") or "").strip()
        api_key = (channel.get("apiKey") or "").strip()
        for model in channel.get("models") or []:
            name = (model or "").strip()
            if name == "":
                continue
            protocol = _profile_protocol(channel, name)
            if not supports_operation(protocol, operation):
                continue
            result.append({"channelId": channel_id,
                           "channelName": (channel.get("name") or channel_id).strip(),
                           "model": name, "protocol": protocol,
                           "mediaType": protocol_media_type(protocol),
                           "baseUrl": base_url, "hasKey": api_key != ""})
    return result


def resolve_processing_model(data_dir, channel_id, model, operation):
    """把「渠道 + 模型」解析成执行配置；不匹配或缺密钥时给出明确原因。"""
    channel_id = (channel_id or "").strip()
    model = (model or "").strip()
    if channel_id == "":
        raise AppError(400, "请选择处理渠道", reason="invalid_argument")
    if model == "":
        raise AppError(400, "请选择处理模型", reason="invalid_argument")
    if channel_id == _MANAGED_CHANNEL_ID:
        raise AppError(400, "官方算力通道已下线，请改用你自己的模型渠道", reason="invalid_argument")
    snapshot = _channel_snapshot(data_dir)
    for channel in snapshot.get("channels") or []:
        if not isinstance(channel, dict) or (channel.get("id") or "").strip() != channel_id:
            continue
        if channel.get("enabled") is False:
            raise AppError(400, "该渠道已停用，请先在设置里启用", reason="invalid_argument")
        protocol = _profile_protocol(channel, model)
        if not supports_operation(protocol, operation):
            raise AppError(400, "该渠道的模型不支持此处理操作", reason="invalid_argument")
        api_key = (channel.get("apiKey") or "").strip()
        base_url = (channel.get("baseUrl") or "").strip()
        if base_url == "":
            raise AppError(400, "该渠道还没有填写上游地址", reason="invalid_argument")
        if api_key == "":
            raise AppError(400, "该渠道还没有填写 API Key", reason="invalid_argument")
        return {"channelId": channel_id,
                "channelName": (channel.get("name") or channel_id).strip(),
                "model": model, "protocol": protocol,
                "mediaType": protocol_media_type(protocol),
                "baseUrl": base_url, "apiKey": api_key}
    raise AppError(400, "找不到该渠道，请重新选择处理渠道", reason="invalid_argument")
