"""模型能力规格引擎（spec 构建 + 能力匹配/变体选择 + defaults/options 助手）。
系统渠道准入 config 重建的核心。

复用 modelcatalog.normalize_model_capability_config_for_model（配置归一化/校验）与
modelcatalog_defaults（normalize_capability/contains_capability_string/legacy_image_size_values）。
结构以 dict 表达，键名即对外 JSON 字段名：spec{version,capability,operations,inputs,options,imageSize}，
intent{capability,operation,inputs,options}，option constraint{values|min,max,step}。
任务时 validateImageTask/validateVideoTask 属 B3 能力门（gate15），不在本规格匹配引擎。
"""
import json
import math

from ...kernel.errors import AppError
from .. import modelcatalog
from .defaults import (contains_capability_string, legacy_image_size_values,
                                    normalize_capability)


def _invalid_selection(message):
    return AppError(400, message, reason="invalid_model_selection")


def capability_from_task_type(task_type):
    value = (task_type or "").lower()
    for capability in ("video", "image", "audio", "text"):
        if capability in value:
            return capability
    if "storyboard" in value or "agent" in value:
        return "text"
    return ""


def _normalize_capability_value(value):
    return (value or "").strip().lower()


def normalized_channel_model_capability(model):
    capability = model.get("capability") or ""
    if capability == "audio":
        return None
    if normalize_capability(capability) not in ("text", "image", "video"):
        raise _invalid_selection(f"不支持的渠道模型能力：{capability}")
    raw = (model.get("capability_config_json") or "").strip()
    config = None
    if raw:
        try:
            parsed = json.loads(raw)
        except ValueError:
            raise _invalid_selection("解析渠道模型能力配置失败")
        if isinstance(parsed, dict):
            from .serialize import parse_config
            config = parse_config(parsed)
    model_name = model.get("provider_model_key") or model.get("model_key") or ""
    try:
        return modelcatalog.normalize_model_capability_config_for_model(
            capability, model.get("protocol") or "", model_name, config)
    except modelcatalog.CapabilityError as e:
        raise _invalid_selection(str(e))


# ---- spec 构建助手 ----

def _any_values(values):
    return {"values": list(values)}


def _bool_values(supports_true):
    return {"values": [False, True] if supports_true else [False]}


def _numeric_range(minimum, maximum, step):
    return {"min": minimum, "max": maximum, "step": step}


def _add_input_constraint(inputs, name, minimum, maximum):
    if minimum <= 0 and maximum <= 0:
        return
    inputs[name] = {"min": minimum, "max": maximum}


def _image_size_option_constraint(size):
    values, seen = [], set()
    for value in size.get("values") or []:
        value = (value or "").strip()
        if value == "" or value == "*" or value in seen:
            continue
        seen.add(value)
        values.append(value)
    if size.get("allowCustom"):
        if not values:
            for value in legacy_image_size_values():
                seen.add(value)
                values.append(value)
        values.append("*")
    return _any_values(values)


def _capability_image_size_from_config(size):
    parameter = size.get("parameter") or ""
    if parameter == "" or parameter == "none":
        return None
    result = {"parameter": parameter, "allowCustom": bool(size.get("allowCustom"))}
    presets = []
    for preset in size.get("presets") or []:
        tier = (preset.get("tier") or "").strip().lower()
        ratio = (preset.get("ratio") or "").strip()
        value = (preset.get("size") or "").strip()
        if tier == "" or ratio == "" or value == "":
            continue
        presets.append({"size": value, "tier": tier, "ratio": ratio,
                        "width": preset.get("width") or 0, "height": preset.get("height") or 0})
    if presets:
        result["presets"] = presets
    return result


def _video_duration_supported(video):
    return video is None or video.get("durationSupported") is None or video.get("durationSupported")


def _duration_minimum(duration):
    if duration.get("continuous") and (duration.get("fractionalMin") or 0) > 0:
        return duration["fractionalMin"]
    return float(duration.get("min") or 0)


def capability_spec_from_model_capability_config(config, capability):
    spec = {"version": 1, "capability": capability, "inputs": {}, "options": {}}
    if capability == "audio":
        return spec
    if config is None:
        raise _invalid_selection({"text": "渠道文本模型尚未配置能力参数", "image": "渠道图片模型尚未配置能力参数",
                                  "video": "渠道视频模型尚未配置能力参数"}.get(capability, "渠道模型尚未配置能力参数"))
    if capability == "text":
        text = config.get("text")
        if text is None:
            raise _invalid_selection("渠道文本模型尚未配置能力参数")
        refs = text.get("references") or {}
        _add_input_constraint(spec["inputs"], "image", 0, refs.get("maxImages") or 0)
        _add_input_constraint(spec["inputs"], "video", 0, refs.get("maxVideos") or 0)
    elif capability == "image":
        image = config.get("image")
        if image is None:
            raise _invalid_selection("渠道图片模型尚未配置能力参数")
        refs = image.get("references") or {}
        _add_input_constraint(spec["inputs"], "image", 0, refs.get("maxImages") or 0)
        if refs.get("maskSupported"):
            _add_input_constraint(spec["inputs"], "mask", 0, 1)
        size = image.get("size") or {}
        if (size.get("parameter") or "") != "none":
            spec["options"]["size"] = _image_size_option_constraint(size)
            spec["imageSize"] = _capability_image_size_from_config(size)
        quality = image.get("quality") or {}
        if quality.get("supported"):
            spec["options"]["quality"] = _any_values(quality.get("values") or [])
        spec["options"]["transparentBackground"] = _bool_values(bool((image.get("transparentBackground") or {}).get("supported")))
        spec["options"]["count"] = _numeric_range(1, float(image.get("maxOutputs") or 0), 1)
        if (image.get("fixedOutputs") or 0) > 0:
            fixed = float(image["fixedOutputs"])
            spec["options"]["count"] = _numeric_range(fixed, fixed, fixed)
    elif capability == "video":
        video = config.get("video")
        if video is None:
            raise _invalid_selection("渠道视频模型尚未配置能力参数")
        if video.get("operations"):
            spec["operations"] = list(video["operations"])
        refs = video.get("references") or {}
        _add_input_constraint(spec["inputs"], "image", refs.get("minImages") or 0, refs.get("maxImages") or 0)
        _add_input_constraint(spec["inputs"], "video", 0, refs.get("maxVideos") or 0)
        _add_input_constraint(spec["inputs"], "audio", 0, refs.get("maxAudios") or 0)
        duration = video.get("duration") or {}
        if duration.get("selection") == "enum":
            spec["options"]["videoSeconds"] = {"values": list(duration.get("values") or [])}
        else:
            constraint = _numeric_range(_duration_minimum(duration), float(duration.get("max") or 0), float(duration.get("step") or 0))
            if duration.get("continuous"):
                constraint["step"] = None
            spec["options"]["videoSeconds"] = constraint
        spec["options"]["size"] = _any_values(video.get("ratios") or [])
        if video.get("resolutions"):
            spec["options"]["vquality"] = _any_values(video["resolutions"])
        spec["options"]["videoGenerateAudio"] = _bool_values(bool((video.get("generateAudio") or {}).get("supported")))
        spec["options"]["videoWatermark"] = _bool_values(bool((video.get("watermark") or {}).get("supported")))
    else:
        raise _invalid_selection("未知模型能力类型")
    return spec


# ---- option 名称/值归一化 ----

def canonical_capability_option_name(value):
    name = (value or "").strip()
    return {"duration": "videoSeconds", "aspectRatio": "size", "resolution": "vquality"}.get(name, name)


def is_capability_option_for(capability, name):
    capability = normalize_capability(capability)
    if capability == "image":
        return name in ("size", "quality", "transparentBackground", "count")
    if capability == "video":
        return name in ("size", "videoSeconds", "vquality", "videoGenerateAudio", "videoWatermark")
    if capability == "audio":
        return name in ("audioVoice", "audioFormat", "audioSpeed", "audioInstructions")
    return False


def normalize_model_request_option(name, value):
    canonical = canonical_capability_option_name(name)
    if canonical in ("quality", "size"):
        return value.strip().lower() if isinstance(value, str) else value
    if canonical != "vquality" or not isinstance(value, str):
        return value
    return {"low": "480p", "480": "480p", "480p": "480p", "720": "720p", "720p": "720p",
            "1080": "1080p", "1080p": "1080p", "2k": "1440p", "1440": "1440p", "1440p": "1440p",
            "4k": "2160p", "2160": "2160p", "2160p": "2160p"}.get(value.strip().lower(), value)


def provider_config_option_value(value):
    if isinstance(value, str):
        return value
    return _fmt_sprint(value)


def _fmt_sprint(value):
    if value is None:
        return "<nil>"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return _format_float(value)
    return str(value)


def _format_float(value):
    if value == int(value) and not math.isinf(value):
        return str(int(value))
    return repr(value)


# ---- intent ----

def model_request_intent_from_task_input(input_, task_type, operation):
    capability = normalize_capability(_fmt_sprint(input_.get("mode")))
    if capability == "":
        capability = capability_from_task_type(task_type)
    intent = {"capability": capability, "operation": (operation or "").strip(), "inputs": {}, "options": {}}
    for input_type, key in (("image", "referenceImages"), ("video", "referenceVideos"), ("audio", "referenceAudios")):
        values = input_.get(key)
        if isinstance(values, list):
            intent["inputs"][input_type] = len(values)
    if input_.get("mask") is not None:
        intent["inputs"]["mask"] = 1
    explicit_options = False
    options = input_.get("capabilityOptions")
    if isinstance(options, dict):
        explicit_options = True
        for key, value in options.items():
            name = canonical_capability_option_name(key)
            if name == "quality" and isinstance(value, str) and value.strip().lower() in ("auto", "any"):
                continue
            intent["options"][name] = normalize_model_request_option(name, value)
    config = input_.get("config")
    if isinstance(config, dict) and not explicit_options:
        for key, value in config.items():
            if key in ("channelId", "apiFormat", "interfaceType", "baseUrl", "apiKey", "secretKey", "headers", "model", "capabilityConfig"):
                continue
            canonical = canonical_capability_option_name(key)
            if is_capability_option_for(capability, canonical) and value is not None and _fmt_sprint(value).strip() != "":
                intent["options"][canonical] = normalize_model_request_option(canonical, value)
    return intent


# ---- 匹配 ----

_INPUT_LABELS = {"image": "参考图片", "video": "参考视频", "audio": "参考音频", "mask": "蒙版"}
_OPTION_LABELS = {"size": "画面尺寸", "quality": "生成质量", "transparentBackground": "透明背景", "count": "输出数量",
                  "videoSeconds": "视频时长", "vquality": "输出分辨率", "videoGenerateAudio": "同步音频",
                  "videoWatermark": "水印设置", "audioVoice": "音色", "audioFormat": "音频格式",
                  "audioSpeed": "语速", "audioInstructions": "朗读指令"}


def _input_label(name):
    return _INPUT_LABELS.get(_normalize_capability_value(name), name)


def _option_label(name):
    return _OPTION_LABELS.get(canonical_capability_option_name(name), name)


def _normalized_scalar(value):
    if isinstance(value, str):
        return _normalize_capability_value(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return _format_float(value)
    if isinstance(value, int):
        return str(value)
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _numeric_scalar(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _capability_option_values_equal(name, candidate, value):
    left = _normalized_scalar(candidate)
    right = _normalized_scalar(value)
    if canonical_capability_option_name(name) == "vquality":
        left = _normalized_scalar(normalize_model_request_option(name, left)).removesuffix("p")
        right = _normalized_scalar(normalize_model_request_option(name, right)).removesuffix("p")
    return left == right


def _match_option_constraint(name, constraint, value):
    values = constraint.get("values")
    if values:
        for candidate in values:
            if _normalized_scalar(candidate) == "*":
                return True
            if _capability_option_values_equal(name, candidate, value):
                return True
        return False
    number = _numeric_scalar(value)
    if number is None:
        return False
    if constraint.get("min") is not None and number < constraint["min"]:
        return False
    if constraint.get("max") is not None and number > constraint["max"]:
        return False
    if constraint.get("step") is not None and constraint.get("min") is not None:
        steps = (number - constraint["min"]) / constraint["step"]
        return abs(steps - round(steps)) < 1e-9
    return True


def match_capability(spec, intent):
    reasons = []
    if normalize_capability(intent["capability"]) != normalize_capability(spec["capability"]):
        reasons.append("能力类型不匹配")
    operation = _normalize_capability_value(intent.get("operation"))
    spec_operations = spec.get("operations") or []
    if operation != "" and spec_operations and not any(_normalize_capability_value(v) == operation for v in spec_operations):
        reasons.append("不支持操作 " + intent.get("operation", ""))
    for input_type, count in intent["inputs"].items():
        if count < 0:
            reasons.append("输入数量不能小于 0")
            continue
        constraint = spec["inputs"].get(input_type)
        if constraint is None:
            if count > 0:
                reasons.append("不支持 " + _input_label(input_type) + "输入")
            continue
        if count < constraint["min"] or count > constraint["max"]:
            reasons.append(f"{_input_label(input_type)}数量需在 {constraint['min']}-{constraint['max']} 之间")
    for input_type, constraint in spec["inputs"].items():
        if intent["inputs"].get(input_type, 0) < constraint["min"]:
            reasons.append(f"至少需要 {constraint['min']} 个{_input_label(input_type)}")
    for name, value in intent["options"].items():
        constraint = spec["options"].get(canonical_capability_option_name(name))
        if constraint is None:
            reasons.append("不支持参数 " + _option_label(name))
            continue
        if not _match_option_constraint(name, constraint, value):
            reasons.append("参数 " + _option_label(name) + "超出支持范围")
    return {"matched": len(reasons) == 0, "reasons": reasons}


# ---- defaults / options ----

def _set_default(config, key, value):
    existing = config.get(key)
    if existing is None or _fmt_sprint(existing).strip() == "":
        config[key] = _fmt_sprint(value)


def apply_channel_capability_defaults(config, capability, profile):
    capability = normalize_capability(capability)
    if capability == "image":
        image = (profile or {}).get("image")
        if image is None:
            return
        size = image.get("size") or {}
        if (size.get("parameter") or "") != "none":
            _set_default(config, "size", size.get("default") or "")
        quality = image.get("quality") or {}
        if quality.get("supported"):
            _set_default(config, "quality", quality.get("default") or "")
            value = _fmt_sprint(config.get("quality")).strip().lower()
            if value in ("auto", "any") and not contains_capability_string(quality.get("values") or [], "auto"):
                config["quality"] = quality.get("default") or ""
        _set_default(config, "transparentBackground", (image.get("transparentBackground") or {}).get("default"))
        _set_default(config, "count", 1)
    elif capability == "video":
        video = (profile or {}).get("video")
        if video is None:
            return
        if _video_duration_supported(video):
            _set_default(config, "videoSeconds", (video.get("duration") or {}).get("default"))
        _set_default(config, "size", video.get("defaultRatio") or "")
        _set_default(config, "vquality", video.get("defaultResolution") or "")
        _set_default(config, "videoGenerateAudio", (video.get("generateAudio") or {}).get("default"))
        _set_default(config, "videoWatermark", (video.get("watermark") or {}).get("default"))


def capability_options_from_config(capability, config, declared):
    options = {}
    for key, value in config.items():
        canonical = canonical_capability_option_name(key)
        if not is_capability_option_for(capability, canonical) or value is None or _fmt_sprint(value).strip() == "":
            continue
        if declared is not None and canonical not in declared:
            continue
        options[canonical] = value
    return options


def channel_api_format_for_protocol(channel_default, protocol):
    if protocol in ("gemini-veo", "gemini-image"):
        return "gemini"
    if protocol == "claude-api":
        return "claude"
    if protocol == "":
        return (channel_default or "").strip()
    return "openai"


# ---- 变体/SKU 选择 ----

def _decode_sku_selector(raw):
    if not (raw or "").strip():
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return {k: v for k, v in parsed.items() if isinstance(v, str)} if isinstance(parsed, dict) else {}


def _normalize_channel_model_tier_resolution(raw):
    value = (raw or "").strip()
    if value == "" or value == "*" or value.lower() == "any":
        return "*"
    normalized = normalize_model_request_option("vquality", value)
    return _fmt_sprint(normalized).strip().lower()


def _normalize_image_price_quality(raw_quality, raw_size):
    quality = (raw_quality or "").strip().lower()
    if quality != "" and quality not in ("auto", "any"):
        return quality
    parts = (raw_size or "").strip().lower().split("x")
    if len(parts) != 2:
        return ""
    try:
        width, height = int(parts[0].strip()), int(parts[1].strip())
    except ValueError:
        return ""
    if width <= 0 or height <= 0 or width > (1 << 32) // height:
        return ""
    pixels = width * height
    if pixels <= 2_000_000:
        return "1k"
    if pixels <= 4_300_000:
        return "2k"
    if pixels <= 8_294_400:
        return "4k"
    return ""


def _sku_selector_for_intent(intent):
    selector = {}
    operation = (intent.get("operation") or "").strip().lower()
    if operation != "":
        selector["operation"] = operation
    capability = normalize_capability(intent["capability"])
    if capability == "video":
        if intent["inputs"].get("video", 0) > 0:
            selector["operation"] = "video_to_video"
        elif intent["inputs"].get("image", 0) > 0:
            selector["operation"] = "image_to_video"
        count = intent["inputs"].get("image", 0)
        if count > 0:
            selector["imageCount"] = str(count)
        value = _normalize_channel_model_tier_resolution(_fmt_sprint(intent["options"].get("vquality")))
        if value != "*":
            selector["vquality"] = value
        try:
            seconds = int(_fmt_sprint(intent["options"].get("videoSeconds")).strip())
            if seconds > 0:
                selector["videoSeconds"] = str(seconds)
        except ValueError:
            pass
    elif capability == "image":
        selector["operation"] = "image_to_image" if intent["inputs"].get("image", 0) > 0 else "text_to_image"
        raw_quality = intent["options"].get("quality") if isinstance(intent["options"].get("quality"), str) else ""
        raw_size = intent["options"].get("size") if isinstance(intent["options"].get("size"), str) else ""
        quality = _normalize_image_price_quality(raw_quality, raw_size)
        if quality != "":
            selector["quality"] = quality
        for key in ("quality", "size"):
            if key == "quality" and selector.get("quality"):
                continue
            text = intent["options"].get(key) if isinstance(intent["options"].get(key), str) else ""
            value = text.strip().lower()
            if value != "" and value not in ("auto", "any"):
                selector[key] = value
    return selector


def _sku_selector_for_tier(tier):
    selector = _decode_sku_selector(tier.get("selector_json") or "")
    if not selector:
        resolution = _normalize_channel_model_tier_resolution(tier.get("resolution") or "")
        if resolution != "*":
            selector["vquality"] = resolution
        if (tier.get("video_seconds") or 0) > 0:
            selector["videoSeconds"] = str(tier["video_seconds"])
    return selector


def _match_sku_selector(tier, requested):
    score = 0
    for key, expected in tier.items():
        expected = (expected or "").strip()
        if expected == "" or expected == "*":
            continue
        if requested.get(key) != expected:
            return False, 0
        score += 1
    return True, score


def channel_model_variant_for_intent(variants, intent):
    selector = _sku_selector_for_intent(intent)
    best, best_score = None, -1
    for tier in variants:
        if not tier.get("enabled"):
            continue
        matched, score = _match_sku_selector(_sku_selector_for_tier(tier), selector)
        if not matched:
            continue
        if score > best_score:
            best, best_score = tier, score
    return best