"""生成模型解析。

节点显式模型优先于全局默认（imageModel/videoModel/audioModel）；显式但不可解析的选择
绝不变成付费默认。kind 冲突/匹配按渠道 modelProfiles capability 判定。propose 冻结模型的基础。
"""
from ..assistant.provider import (assistant_channel_has_model, assistant_model_alias,
                                 find_enabled_assistant_channel, split_model_key)


def normalize_capability(value):
    normalized = (value or "").strip().lower()
    return normalized if normalized in ("text", "image", "video", "audio") else ""


def capability_from_task_type(task_type):
    value = (task_type or "").lower()
    for capability in ("video", "image", "audio", "text"):
        if capability in value:
            return capability
    return ""


def encode_assistant_model_key(channel_id, model_id):
    channel_id = (channel_id or "").strip()
    model_id = (model_id or "").strip()
    return model_id if not channel_id else channel_id + "::" + model_id


def assistant_generation_model_key(snapshot, kind):
    model_key = (snapshot.get({"image": "imageModel", "video": "videoModel", "audio": "audioModel"}.get(kind, "")) or "").strip()
    _, display = split_model_key(model_key)
    return display, model_key


def _profile_capability(profile):
    capability = normalize_capability(profile.get("capability"))
    if capability:
        return capability
    return normalize_capability(capability_from_task_type(profile.get("protocol")))


def _generation_model_capability(snapshot, model_key):
    channel_id, model_id = split_model_key(model_key)
    if not model_id:
        return "", False
    for channel in snapshot.get("channels") or []:
        if not channel.get("enabled"):
            continue
        if channel_id and channel.get("id") != channel_id:
            continue
        for profile in channel.get("modelProfiles") or []:
            if (profile.get("model") or "").strip() != model_id:
                continue
            capability = _profile_capability(profile)
            if not capability:
                return "", False
            return capability, True
    return "", False


def _find_channel_for_model(snapshot, model_id):
    for channel in snapshot.get("channels") or []:
        if not channel.get("enabled"):
            continue
        if assistant_channel_has_model(channel, assistant_model_alias(channel, model_id)) \
                or assistant_channel_has_model(channel, model_id):
            return channel, True
    return None, False


def _normalize_generation_model(snapshot, value):
    value = (value or "").strip()
    if not value:
        return ""
    channel_id, model_id = split_model_key(value)
    if not model_id:
        return ""
    if channel_id:
        channel, ok = find_enabled_assistant_channel(snapshot, channel_id)
        if not ok:
            return ""
        resolved = assistant_model_alias(channel, model_id)
        if not assistant_channel_has_model(channel, resolved):
            return ""
        return encode_assistant_model_key(channel.get("id"), resolved)
    channel, ok = _find_channel_for_model(snapshot, model_id)
    if not ok:
        return ""
    resolved = assistant_model_alias(channel, model_id)
    return encode_assistant_model_key(channel.get("id"), resolved)


def _matches_kind(snapshot, model_key, kind):
    if kind not in ("image", "video", "audio"):
        return False
    model_key = (model_key or "").strip()
    if not model_key:
        return False
    _, default_key = assistant_generation_model_key(snapshot, kind)
    if model_key == default_key:
        return True
    capability, found = _generation_model_capability(snapshot, model_key)
    return found and capability == kind


def _conflicts_kind(snapshot, model_key, kind):
    if kind not in ("image", "video", "audio"):
        return True
    model_key = (model_key or "").strip()
    if not model_key:
        return False
    for other in ("image", "video", "audio"):
        if other == kind:
            continue
        _, other_default = assistant_generation_model_key(snapshot, other)
        if other_default and model_key == other_default:
            return True
    capability, found = _generation_model_capability(snapshot, model_key)
    if not found or not capability:
        return False
    return capability != kind


def resolve_assistant_generation_model(snapshot, kind, selected_model):
    kind = normalize_capability(kind)
    selected = (selected_model or "").strip()
    if selected:
        normalized = _normalize_generation_model(snapshot, selected)
        if normalized:
            if _conflicts_kind(snapshot, normalized, kind):
                return {"kindMismatch": True, "display": "", "modelKey": "", "fromNode": False}
            if _matches_kind(snapshot, normalized, kind):
                _, display = split_model_key(normalized)
                return {"display": display, "modelKey": normalized, "fromNode": True, "kindMismatch": False}
        return {"display": "", "modelKey": "", "fromNode": False, "kindMismatch": False}
    display, model_key = assistant_generation_model_key(snapshot, kind)
    return {"display": display, "modelKey": model_key, "fromNode": False, "kindMismatch": False}