"""模型目录准入选择（任务模型选择 + 系统渠道模型选择解析的早期闸门 + 渠道归属谓词）。

B2 落地早期拒绝闸门（logicalModelId 失配 / 缺 config / 渠道模型 lookup + enabled/scope/protocol）与
自定义/系统渠道谓词；系统渠道 config 重建（剥客户端密钥/填服务端值 + 能力规格 MatchCapability + 变体选择）
依赖能力规格引擎，随 B2b 补齐——在此之前合法系统渠道
config 直通（不切流，安全）。前台模型加权路由（FrontendEnabled）延后；local 模式 flag 恒 OFF。

ModelError 投影：AppError(400, reason=<ErrorCode>)，无 details 键（kernel.AppError.Details nil）。
"""
from ...kernel.errors import AppError
from . import spec

_MANAGED_CHANNEL_ID = "opendesign"
_MANAGED_CREDENTIAL_REF = "opendesign"
_STRIP_CONFIG_KEYS = ("channelId", "channelModelKey", "variantId", "providerModelKey", "apiFormat",
                      "interfaceType", "baseUrl", "apiKey", "secretKey", "headers", "model", "capabilityConfig")


def _admission_string(value):
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text == "<nil>" else text


def _invalid_selection(message):
    return AppError(400, message, reason="invalid_model_selection")


def system_channel_id_from_base_url(base_url):
    value = (base_url or "").strip()
    lower = value.lower()
    markers = ["/api/ai/system/"]
    if value.startswith("/") and not value.startswith("//"):
        markers.append("/api/")
    for marker in markers:
        index = lower.rfind(marker)
        if index < 0:
            continue
        id_ = value[index + len(marker):].strip("/")
        for sep in ("?", "#"):
            pos = id_.find(sep)
            if pos >= 0:
                id_ = id_[:pos]
        if "/" in id_:
            continue
        id_ = id_.strip()
        if id_:
            return id_
    return ""


def task_input_uses_custom_channel(input_):
    config = (input_ or {}).get("config")
    if not isinstance(config, dict):
        return False
    channel_id = config.get("channelId") if isinstance(config.get("channelId"), str) else ""
    base_url = config.get("baseUrl") if isinstance(config.get("baseUrl"), str) else ""
    api_key = config.get("apiKey") if isinstance(config.get("apiKey"), str) else ""
    credential_ref = config.get("credentialRef") if isinstance(config.get("credentialRef"), str) else ""
    if credential_ref.strip().lower() == _MANAGED_CREDENTIAL_REF or channel_id.strip() == _MANAGED_CHANNEL_ID:
        return base_url.strip() != "" and api_key.strip() != ""
    if channel_id.strip() != "" or system_channel_id_from_base_url(base_url) != "":
        return False
    return base_url.strip() != ""


def task_input_uses_system_channel(input_):
    config = (input_ or {}).get("config")
    if not isinstance(config, dict):
        return False
    channel_id = config.get("channelId")
    return isinstance(channel_id, str) and channel_id.strip() != ""


def _system_channel(conn, channel_id):
    return conn.execute(
        "SELECT * FROM model_channels WHERE id = ? AND scope = 'system' AND enabled = 1 AND deleted_at IS NULL LIMIT 1",
        (channel_id,)).fetchone()


def _channel_model_by_key(conn, channel_id, model_key):
    return conn.execute(
        "SELECT * FROM channel_models WHERE channel_id = ? AND model_key = ? AND enabled = 1 AND deleted_at IS NULL LIMIT 1",
        (channel_id, model_key)).fetchone()


def _row_dict(conn, table, row):
    columns = [d[0] for d in conn.execute(f"SELECT * FROM {table} LIMIT 0").description]
    return dict(zip(columns, row))


def _channel_model_variants(conn, channel_model_id):
    rows = conn.execute(
        "SELECT * FROM channel_model_variants WHERE channel_model_id = ? AND deleted_at IS NULL "
        "ORDER BY selector_key ASC, created_at ASC", (channel_model_id,)).fetchall()
    return [_row_dict(conn, "channel_model_variants", row) for row in rows]


def _capability_not_supported(message):
    return AppError(400, message, reason="model_capability_not_supported")


def _resolve_system_channel_model_selection(conn, input_, task_type, operation):
    config = input_.get("config")
    if not isinstance(config, dict):
        raise _invalid_selection("缺少模型配置")
    channel_id = _admission_string(config.get("channelId"))
    model_key = _admission_string(config.get("model"))
    if model_key.startswith("models/"):
        model_key = model_key[len("models/"):]
    if not channel_id or not model_key:
        raise _invalid_selection("必须指定系统渠道和模型")
    channel_row = _system_channel(conn, channel_id)
    if channel_row is None:
        raise _invalid_selection("指定的渠道不存在")
    channel = _row_dict(conn, "model_channels", channel_row)
    model_row = _channel_model_by_key(conn, channel_id, model_key)
    if model_row is None:
        raise _invalid_selection("指定的模型不存在")
    model = _row_dict(conn, "channel_models", model_row)
    if not model.get("protocol"):
        raise _invalid_selection("指定的模型未配置请求协议")

    capability = model.get("capability") or ""
    next_config = {k: v for k, v in config.items() if k not in _STRIP_CONFIG_KEYS}
    options = input_.get("capabilityOptions")
    if isinstance(options, dict):
        for key, value in options.items():
            canonical = spec.canonical_capability_option_name(key)
            if spec.is_capability_option_for(capability, canonical):
                next_config[canonical] = spec.provider_config_option_value(value)
    try:
        capability_config = spec.normalized_channel_model_capability(model)
    except AppError:
        raise _invalid_selection("指定的模型能力配置无效，请联系管理员")
    capability_spec = None
    if spec.normalize_capability(capability) != "audio":
        try:
            capability_spec = spec.capability_spec_from_model_capability_config(capability_config, capability)
        except AppError:
            raise _invalid_selection("指定的模型能力配置无效，请联系管理员")
    spec.apply_channel_capability_defaults(next_config, capability, capability_config)
    input_["config"] = next_config
    declared = capability_spec["options"] if capability_spec is not None else None
    input_["capabilityOptions"] = spec.capability_options_from_config(capability, next_config, declared)

    intent = spec.model_request_intent_from_task_input(input_, task_type, operation)
    if spec.normalize_capability(intent["capability"]) != spec.normalize_capability(capability):
        raise _capability_not_supported("所选模型与任务能力不匹配")
    if spec.normalize_capability(capability) != "audio":
        if capability_spec is None:
            raise _invalid_selection("指定的模型能力配置无效，请联系管理员")
        match = spec.match_capability(capability_spec, intent)
        if not match["matched"]:
            raise _capability_not_supported("所选模型不支持当前请求：" + "；".join(match["reasons"]))

    variant_intent = intent
    if spec.normalize_capability(capability) == "image":
        variant_options = dict(intent["options"])
        raw_quality = spec._fmt_sprint(next_config.get("quality")).strip().lower()
        if raw_quality not in ("", "<nil>", "auto", "any"):
            variant_options["quality"] = raw_quality
        elif variant_options.get("quality") in (None, "", "auto"):
            variant_options["quality"] = "1k"
        raw_size = spec._fmt_sprint(next_config.get("size")).strip().lower()
        if raw_size not in ("", "<nil>", "auto"):
            variant_options["size"] = raw_size
        variant_intent = {**intent, "options": variant_options}
    variants = _channel_model_variants(conn, model["id"])
    variant = spec.channel_model_variant_for_intent(variants, variant_intent)
    if variant is None:
        variant = spec.channel_model_variant_for_intent(variants, intent)
    if variants and variant is None:
        raise _capability_not_supported("指定的模型不支持当前规格")

    next_config["channelId"] = channel["id"]
    next_config["model"] = model["model_key"]
    next_config["channelModelKey"] = model["model_key"]
    if variant is not None:
        next_config["variantId"] = variant["id"]
        next_config["providerModelKey"] = (variant.get("provider_model_key") or model.get("provider_model_key")
                                           or model["model_key"])
    else:
        next_config.pop("variantId", None)
        next_config["providerModelKey"] = model.get("provider_model_key") or model["model_key"]
    next_config["interfaceType"] = model["protocol"]
    next_config["apiFormat"] = spec.channel_api_format_for_protocol(channel.get("api_format") or "", model["protocol"])
    return input_


def _require_processing_protocol(config, operation):
    """超分/去字幕必须落在用户自己的处理类渠道上。

    协议必须声明了对应的处理操作（operations），否则请求体与产物字段无从谈起；
    官方托管渠道已经下线，不再是这两个功能的执行路径。
    """
    from ..media import processing
    if (config.get("channelId") or "").strip() == "opendesign":
        raise AppError(400, "官方算力通道已下线，请改用你自己的模型渠道")
    protocol = (config.get("protocol") or config.get("interfaceType") or "").strip()
    if not processing.supports_operation(protocol, operation):
        raise AppError(400, "当前模型的接口不支持此处理操作，请先在设置里给模型选择支持的处理协议")


def _select_guards(input_, task_type, model, data_dir):
    # 选择前置守卫：处理类模型守卫 + 超分/去字幕的类型一致性 + 处理协议闸门。
    config = input_.get("config") if isinstance(input_.get("config"), dict) else {}
    name = config.get("model") if isinstance(config.get("model"), str) else ""
    from ..media import processing
    protocol = (config.get("protocol") or config.get("interfaceType") or "").strip()
    processing_ops = processing.protocol_operations(protocol)
    if processing_ops and input_.get("upscale") is None and input_.get("subtitleErase") is None:
        raise AppError(400, "该模型是处理类模型，请从素材节点的 AI 超分或视频去字幕入口使用")
    if input_.get("upscale") is not None:
        kind = input_.get("mode") if isinstance(input_.get("mode"), str) else ""
        if kind not in ("image", "video"):
            raise AppError(400, "超分模型与任务类型不一致")
        if model != name or task_type != "canvas_" + kind or kind != input_.get("mode"):
            raise AppError(400, "超分模型与任务类型不一致")
        _require_processing_protocol(config, "upscale")
    if input_.get("subtitleErase") is not None:
        if model != name or task_type != "canvas_video" or input_.get("mode") != "video":
            raise AppError(400, "视频去字幕模型与任务类型不一致")
        _require_processing_protocol(config, "subtitleErase")


def select_task_model(conn, input_, logical_model_id, task_type, operation, frontend_enabled=False,
                      model="", data_dir=None):
    """返回 (input, binding)。Topaz/超分/去字幕守卫→早期闸门→自定义直通/系统渠道 config 重建。"""
    _select_guards(input_, task_type, model, data_dir)
    custom = task_input_uses_custom_channel(input_)
    if frontend_enabled and not task_input_uses_system_channel(input_) and not custom:
        # 前台加权路由引擎延后；flag-OFF（local）不进入此分支。
        raise _invalid_selection("前台模型模式下必须指定 logicalModelId")
    if (logical_model_id or "").strip():
        raise AppError(400, "模型目录已更新，请重新选择", reason="model_catalog_mismatch")
    if not custom:
        input_ = _resolve_system_channel_model_selection(conn, input_, task_type, operation)
    return input_, None