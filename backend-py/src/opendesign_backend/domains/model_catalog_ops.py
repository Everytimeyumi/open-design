"""model.catalog 读 op：agent 按类型查可用模型/参考能力。

从 config snapshot 渠道 modelProfiles 构建目录（models/channels，capability 标注）；
按 capability(text/image/video/audio) 过滤；渠道模型剥离 raw pricing（成本经 estimate/
提案传递，避免每次目录读放大）。完整目录响应结构随 B11 目录层。
"""
from .assistant.provider import assistant_model_alias
from .canvas.ops_read import _decode
from .generation.model import normalize_capability
from .operations.errors import invalid_arg
from .operations.registry import Op

_CAPABILITIES = ("text", "image", "video", "audio")


def agent_model_catalog(snapshot):
    models, channels = [], []
    for channel in snapshot.get("channels") or []:
        if not channel.get("enabled"):
            continue
        channel_models = []
        for profile in channel.get("modelProfiles") or []:
            model_id = (profile.get("model") or "").strip()
            if not model_id:
                continue
            capability = normalize_capability(profile.get("capability")) or normalize_capability(profile.get("protocol"))
            model_key = f"{channel.get('id')}::{model_id}"
            entry = {"modelKey": model_key, "model": model_id, "capability": capability,
                     "display": model_id, "channelId": channel.get("id"),
                     "pricing": profile.get("pricing")}
            models.append(entry)
            channel_models.append({"model": model_id, "capability": capability,
                                   "pricing": profile.get("pricing")})
        channels.append({"id": channel.get("id"), "name": channel.get("name") or channel.get("id"),
                         "models": channel_models})
    return {"source": "local", "models": models, "channels": channels}


def model_price_table(snapshot, model_key):
    """估价用的价目表来源：已存模型目录里 profile 的 pricing 字段（不联网）。"""
    catalog = agent_model_catalog(snapshot)
    model = next((m for m in catalog["models"] if m["modelKey"] == model_key), None)
    if model is None:
        return None
    return model.get("pricing")


def op_model_catalog(ctx, params, snapshot_getter):
    args = _decode(params)
    capability = args.get("capability") or ""
    capabilities = args.get("capabilities") or []
    if capability and capabilities:
        raise invalid_arg("invalid_capability", "capability 与 capabilities 请选择一种")
    if capability:
        capabilities = [capability]
    wanted = set()
    for cap in capabilities:
        if cap not in _CAPABILITIES:
            raise invalid_arg("invalid_capability", "请选择 text、image、video 或 audio")
        wanted.add(cap)
    catalog = agent_model_catalog(snapshot_getter())
    all_caps = not wanted
    filtered_models = [m for m in catalog["models"] if all_caps or m["capability"] in wanted]
    filtered_channels = []
    for channel in catalog["channels"]:
        models = [m for m in channel["models"] if all_caps or m["capability"] in wanted]
        if all_caps or models:
            filtered_channels.append({**channel, "models": models})
    return {"source": catalog["source"], "models": filtered_models, "channels": filtered_channels}


def register_model_catalog_op(registry, snapshot_getter):
    import json
    schema = json.dumps({"type": "object", "properties": {
        "capability": {"type": "string", "enum": list(_CAPABILITIES)},
        "capabilities": {"type": "array", "items": {"type": "string", "enum": list(_CAPABILITIES)}}}}).encode()
    registry.register(Op(id="model.catalog", summary="按类型查询可用模型、参考能力与报价",
                         read_only=True, scope="workspace_read", assistant_canvas=True,
                         params=schema,
                         handler=lambda ctx, params: op_model_catalog(ctx, params, snapshot_getter)))