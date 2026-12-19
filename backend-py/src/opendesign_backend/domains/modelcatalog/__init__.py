"""modelcatalog 能力草稿归一入口。

合并、校验、型号特定覆写、本地视频约束与参数收紧。workflow 查找在数据目录没有
已装插件视频工作流时是 no-op；带插件工作流的分支尚未接入（属 P2 插件域）。
"""
import copy
import math

from .. import providerpreset
from .defaults import (
    append_unique_string, contains_capability_string, contains_int,
    default_capability_for_protocol, default_image_size_values,
    default_model_capability_config_for_model, is_seedance2_family, normalize_capability,
    apply_model_specific_image_capability, apply_model_specific_video_capability,
)
from .contract import (
    apply_local_video_contract, apply_seedance_documented_video_pixel_floor,
    tightened_video_capability, video_references_for_operation,
)
from .serialize import m_config, m_image, m_text, m_video, parse_config


class CapabilityError(Exception):
    pass


def _first_non_empty(*values):
    for v in values:
        if v is not None and v != "":
            return v
    return ""


def merge_draft_image_capability(fallback, raw):
    if raw is None:
        return fallback
    result = copy.deepcopy(raw)
    if fallback is not None:
        if result["references"]["promptMaxChars"] <= 0:
            result["references"]["promptMaxChars"] = fallback["references"]["promptMaxChars"]
        if result["maxOutputs"] <= 0:
            result["maxOutputs"] = fallback["maxOutputs"]
        if result["size"]["parameter"] == "":
            result["size"] = copy.deepcopy(fallback["size"])
        elif result["size"]["values"] and all(v == "*" for v in result["size"]["values"]):
            result["size"]["values"] = default_image_size_values()
    return result


def merge_draft_video_capability(fallback, raw):
    if raw is None:
        return fallback
    result = copy.deepcopy(raw)
    if fallback is not None:
        if result["duration"]["selection"] == "":
            result["duration"] = copy.deepcopy(fallback["duration"])
        if not result["operations"]:
            result["operations"] = list(fallback["operations"] or [])
        if result["defaultOperation"].strip() == "" or not contains_capability_string(result["operations"], result["defaultOperation"]):
            result["defaultOperation"] = result["operations"][0] if result["operations"] else fallback["defaultOperation"]
    if result["draft"]["supported"]:
        result["operations"] = append_unique_string(result["operations"], "draft_to_final")
    return result


def validate_text_capability_config(t):
    r = t["references"]
    if r["promptMaxChars"] < 1 or r["promptMaxChars"] > 1000000:
        raise CapabilityError("提示词最大字符数必须在 1-1000000 之间")
    for name, number in (("最大图片引用数", r["maxImages"]), ("最大视频引用数", r["maxVideos"])):
        if number < 0 or number > 100:
            raise CapabilityError(name + "必须在 0-100 之间")
    if r["maxImageBytes"] < 0 or r["maxVideoBytes"] < 0:
        raise CapabilityError("引用素材大小限制不能小于 0")


def _validate_image_preset_selection(profile, quality, ratio):
    size = profile["size"]
    if size["parameter"] != "aspect_ratio" or size["allowCustom"] or not size["presets"] or ratio == "auto":
        return
    tier = {"1k": "1k", "low": "1k", "2k": "2k", "medium": "2k", "4k": "4k", "high": "4k"}.get(quality.strip().lower(), "")
    if tier == "":
        return
    for preset in size["presets"]:
        if preset["tier"] == tier and preset["ratio"] == ratio:
            return
    raise CapabilityError("当前分辨率不支持所选图片宽高比")


def validate_image_capability_config(i):
    r = i["references"]
    if r["promptMaxChars"] < 0 or r["promptMaxChars"] > 1000000:
        raise CapabilityError("提示词最大字符数必须在 0-1000000 之间，0 表示交由服务商校验")
    if r["maxImages"] < 0 or r["maxImages"] > 100 or r["maxImageBytes"] < 0:
        raise CapabilityError("图片引用限制无效")
    if i["maxOutputs"] < 1 or i["maxOutputs"] > 100:
        raise CapabilityError("单次图片数量必须在 1-100 之间")
    if i["fixedOutputs"] < 0 or i["fixedOutputs"] > i["maxOutputs"]:
        raise CapabilityError("固定图片数量必须在单次图片数量范围内")
    fmt = i["responseFormat"]["value"].strip().lower()
    if fmt:
        if fmt not in ("b64_json", "url"):
            raise CapabilityError("图片响应格式仅支持 b64_json 或 url")
        i["responseFormat"]["value"] = fmt
    size = i["size"]
    if size["parameter"] == "none":
        size["values"] = []
        size["presets"] = None
        size["default"] = "auto"
        size["allowCustom"] = False
    elif size["parameter"] in ("size", "aspect_ratio"):
        if size["default"].strip() == "":
            raise CapabilityError("请配置默认图片尺寸或比例")
        if not size["allowCustom"] and not contains_capability_string(size["values"], size["default"]):
            raise CapabilityError("默认图片尺寸必须属于支持值")
    else:
        raise CapabilityError("尺寸参数仅支持不发送、size 或 aspect_ratio")
    seen = set()
    for preset in size["presets"] or []:
        if preset["tier"] not in ("1k", "2k", "4k"):
            raise CapabilityError("图片分辨率档位仅支持 1K、2K、4K")
        parts = preset["ratio"].split(":")
        if len(parts) != 2:
            raise CapabilityError("图片预设比例格式无效")
        try:
            w, h = int(parts[0]), int(parts[1])
        except ValueError:
            raise CapabilityError("图片预设比例无效")
        if w <= 0 or h <= 0 or w > 100000 or h > 100000 or max(w, h) > min(w, h) * 3:
            raise CapabilityError("图片预设比例无效")
        pw, ph = preset["width"], preset["height"]
        if pw <= 0 or ph <= 0 or max(pw, ph) > 3840 or max(pw, ph) > min(pw, ph) * 3 or pw * ph < 655360 or pw * ph > 8294400 or preset["size"] != f"{pw}x{ph}":
            raise CapabilityError("图片预设像素尺寸无效")
        if abs(pw * h - ph * w) * 1000 > ph * w * 25:
            raise CapabilityError("图片预设像素尺寸与宽高比不一致")
        a, b = w, h
        while b:
            a, b = b, a % b
        key = f"{preset['tier']}:{w // a}:{h // a}"
        if key in seen:
            raise CapabilityError("图片尺寸预设重复")
        seen.add(key)
        request_value = preset["ratio"] if size["parameter"] == "aspect_ratio" else preset["size"]
        if not contains_capability_string(size["values"], request_value):
            raise CapabilityError("图片预设必须包含在尺寸支持值中")
    q = i["quality"]
    if q["supported"]:
        if not q["values"] or q["default"].strip() == "" or not contains_capability_string(q["values"], q["default"]):
            raise CapabilityError("请配置图片质量支持值和默认值")
    else:
        q["values"] = []
        q["default"] = "auto"
    try:
        _validate_image_preset_selection(i, q["default"], size["default"])
    except CapabilityError:
        raise CapabilityError("默认图片分辨率与宽高比不在已配置的组合中")
    if not i["transparentBackground"]["supported"]:
        i["transparentBackground"]["default"] = False


def _validate_video_duration(d):
    sel = d["selection"]
    if sel == "range":
        fm = d["fractionalMin"]
        if math.isnan(fm) or math.isinf(fm) or (fm != 0 and (not d["continuous"] or fm < .92 or fm > d["min"])):
            raise CapabilityError("视频小数时长范围无效")
        if d["min"] < 1 or d["max"] < d["min"] or d["max"] > 3600 or d["step"] < 1 or d["default"] < d["min"] or d["default"] > d["max"] or (not d["continuous"] and (d["default"] - d["min"]) % d["step"] != 0):
            raise CapabilityError("视频时长范围或默认值无效")
    elif sel == "enum":
        values = d["values"] or []
        if len(values) == 0 or len(values) > 100:
            raise CapabilityError("视频固定时长至少需要一个选项")
        ordered = sorted(values)
        for index, item in enumerate(ordered):
            if (item < 1 and item != -1) or item > 3600 or (index > 0 and ordered[index - 1] == item):
                raise CapabilityError("视频固定时长选项无效或重复")
        if not contains_int(values, d["default"]):
            raise CapabilityError("视频默认时长必须属于固定时长选项")
    else:
        raise CapabilityError("视频时长选择方式仅支持范围或固定值")


def validate_video_capability_config(v):
    r = v["references"]
    if r["promptMaxChars"] < 0 or r["promptMaxChars"] > 1000000:
        raise CapabilityError("提示词最大字符数必须在 0-1000000 之间，0 表示交由服务商校验")
    if r["promptMaxUtf16Units"] < 0 or r["promptMaxUtf16Units"] > 1000000:
        raise CapabilityError("提示词最大 UTF-16 单位数必须在 0-1000000 之间，0 表示交由服务商校验")
    for name, number in (("最少图片引用数", r["minImages"]), ("最大图片引用数", r["maxImages"]),
                         ("最大视频引用数", r["maxVideos"]), ("最大音频引用数", r["maxAudios"])):
        if number < 0 or number > 100:
            raise CapabilityError(name + "必须在 0-100 之间")
    if r["minImages"] > r["maxImages"]:
        raise CapabilityError("最少图片引用数不能超过最大图片引用数")
    if any(r[k] < 0 for k in ("maxImageBytes", "maxVideoBytes", "maxAudioBytes", "maxVideoDurationSeconds",
                              "maxAudioDurationSeconds", "minVideoDurationSeconds", "minAudioDurationSeconds",
                              "maxAudioTotalDurationSeconds", "maxVideoTotalDurationSeconds")):
        raise CapabilityError("引用素材限制不能小于 0")
    if any(r[k] < 0 for k in ("minImageWidth", "maxImageWidth", "minImageHeight", "maxImageHeight",
                              "minVideoWidth", "maxVideoWidth", "minVideoHeight", "maxVideoHeight")):
        raise CapabilityError("引用素材尺寸限制不能小于 0")
    if any(r[k] < 0 for k in ("minImageAspect", "maxImageAspect", "minVideoAspect", "maxVideoAspect",
                              "minImagePixels", "maxImagePixels", "minVideoPixels", "maxVideoPixels")):
        raise CapabilityError("引用素材宽高比或像素限制不能小于 0")
    if (r["maxVideoDurationSeconds"] > 0 and r["minVideoDurationSeconds"] > r["maxVideoDurationSeconds"]) or \
            (r["maxAudioDurationSeconds"] > 0 and r["minAudioDurationSeconds"] > r["maxAudioDurationSeconds"]):
        raise CapabilityError("引用素材最小时长不能超过最大时长")
    _validate_video_duration(v["duration"])
    if not v["ratios"]:
        if v["defaultRatio"].strip() != "":
            raise CapabilityError("未配置画面比例时不能设置默认比例")
    elif v["defaultRatio"].strip() == "" or not contains_capability_string(v["ratios"], v["defaultRatio"]):
        raise CapabilityError("默认画面比例必须属于支持值")
    if not v["resolutions"]:
        if v["defaultResolution"].strip() != "":
            raise CapabilityError("未配置输出分辨率时不能设置默认分辨率")
    elif v["defaultResolution"].strip() == "" or not contains_capability_string(v["resolutions"], v["defaultResolution"]):
        raise CapabilityError("默认输出分辨率必须属于支持值")
    if not v["operations"] or v["defaultOperation"].strip() == "" or not contains_capability_string(v["operations"], v["defaultOperation"]):
        raise CapabilityError("请至少配置一个生成模式，并选择默认模式")
    for operation, limits in (v["operationReferences"] or {}).items():
        if not contains_capability_string(v["operations"], operation):
            raise CapabilityError("参考素材限制对应的生成模式不存在")
        for count in (limits["minImages"], limits["maxImages"], limits["maxVideos"], limits["maxAudios"]):
            if count is not None and (count < 0 or count > 100):
                raise CapabilityError("参考素材数量限制必须在 0-100 之间")
        refs = video_references_for_operation(v, operation)
        if refs["minImages"] > refs["maxImages"]:
            raise CapabilityError("最少图片引用数不能超过最大图片引用数")


def normalize_model_capability_config_for_model(capability, protocol, model_name, input_config):
    if capability not in ("text", "image", "video"):
        return None
    if capability == "text":
        if input_config is None or input_config["text"] is None:
            raise CapabilityError("请配置文本模型能力参数")
        text = copy.deepcopy(input_config["text"])
        if text["streaming"] is None:
            text["streaming"] = True
        if text["thinking"] is None:
            text["thinking"] = protocol.strip().lower() == "openai-response"
        value = {"version": 1, "text": text, "image": None, "video": None}
        validate_text_capability_config(value["text"])
        return value
    if capability == "image":
        if input_config is None or input_config["image"] is None:
            raise CapabilityError("请配置图片模型能力参数")
        value = {"version": 1, "text": None, "image": apply_model_specific_image_capability(input_config["image"], protocol, model_name), "video": None}
        validate_image_capability_config(value["image"])
        return value
    if input_config is None or input_config["video"] is None:
        raise CapabilityError("请配置视频模型能力参数")
    value = {"version": 1, "text": None, "image": None, "video": apply_model_specific_video_capability(input_config["video"], protocol, model_name)}
    validate_video_capability_config(value["video"])
    return value


def normalize_model_capability_draft(draft):
    version = draft.get("videoCapabilitiesVersion")
    input_config = parse_config(draft.get("capabilityConfig"))
    if version is not None and version.strip() != "":
        if input_config is None or input_config["video"] is None:
            raise CapabilityError("当前视频模型能力尚未加载，请在设置中刷新模型列表")
        validate_video_capability_config(input_config["video"])
        return {"version": 1, "text": None, "image": None, "video": input_config["video"]}
    model_name = (draft.get("model") or "").strip()
    protocol = _first_non_empty(draft.get("protocol"), draft.get("interfaceType")).strip().lower()
    raw_capability = _first_non_empty(draft.get("capability"), draft.get("type"), draft.get("category")).strip()
    capability = normalize_capability(raw_capability)
    if raw_capability != "" and capability == "":
        raise CapabilityError("模型能力类型无效")
    base_url = (draft.get("baseUrl") or "").strip()
    channel_id = (draft.get("channelId") or "").strip()
    is_opendesign_route = providerpreset.is_opendesign_endpoint(base_url)
    if is_opendesign_route:
        contract, ok = providerpreset.opendesign_tv_video_contract(model_name)
        if ok:
            protocol = contract["protocol"]
            capability = "video"
        elif is_seedance2_family("newapi", model_name) and protocol in ("", "openai", "openai-response", "chat-completion", "openai-videos", "newapi-channel-1", "newapi-channel-2"):
            protocol = "newapi"
            capability = "video"
    if protocol == "":
        protocol = {"image": "openai-image", "video": "newapi", "audio": "openai-audio"}.get(capability, "openai")
    if capability == "":
        capability = default_capability_for_protocol(protocol)
    result = default_model_capability_config_for_model(protocol, model_name)
    local_item = {"channelId": channel_id, "baseURL": base_url, "model": model_name,
                  "capability": capability, "protocol": protocol, "videoCapabilitiesVersion": version}
    if input_config is not None:
        if input_config["text"] is not None:
            text = copy.deepcopy(input_config["text"])
            if text["streaming"] is None and result["text"] is not None:
                text["streaming"] = result["text"]["streaming"]
            if text["thinking"] is None and result["text"] is not None:
                text["thinking"] = result["text"]["thinking"]
            if text["references"]["promptMaxChars"] <= 0 and result["text"] is not None:
                text["references"]["promptMaxChars"] = result["text"]["references"]["promptMaxChars"]
            normalized = normalize_model_capability_config_for_model("text", protocol, model_name, {"version": 1, "text": text, "image": None, "video": None})
            result["text"] = normalized["text"]
        if input_config["image"] is not None:
            fixed_opendesign_image = False
            if protocol.lower() == "openai-image" and is_opendesign_route:
                contract, ok = providerpreset.opendesign_tv_image_contract(model_name)
                if ok and contract.get("fixedOutputs", 0) > 0:
                    fixed_opendesign_image = True
            if not fixed_opendesign_image:
                image = merge_draft_image_capability(result["image"], input_config["image"])
                normalized = normalize_model_capability_config_for_model("image", protocol, model_name, {"version": 1, "text": None, "image": image, "video": None})
                result["image"] = normalized["image"]
        if input_config["video"] is not None:
            merged = merge_draft_video_capability(result["video"], input_config["video"])
            repaired = apply_local_video_contract(local_item, {"version": 1, "text": None, "image": None, "video": merged})
            rv = repaired["video"]
            if is_seedance2_family(protocol, model_name) and rv is not None and rv["duration"]["selection"].lower() == "enum" and rv["duration"]["values"] is not None and len(rv["duration"]["values"]) == 0:
                result["video"] = apply_model_specific_video_capability(rv, protocol, model_name)
            else:
                normalized = normalize_model_capability_config_for_model("video", protocol, model_name, repaired)
                result["video"] = normalized["video"]
        else:
            result = apply_local_video_contract(local_item, result)
    else:
        result = apply_local_video_contract(local_item, result)
    if result["video"] is not None:
        task_cfg = {"channelId": channel_id, "baseURL": base_url, "interfaceType": protocol,
                    "model": model_name, "capabilityConfig": result, "videoCapabilitiesVersion": version}
        result["video"] = tightened_video_capability(task_cfg, result["video"])
        apply_seedance_documented_video_pixel_floor(task_cfg, result["video"]["references"])
    return result


def capability_response(result):
    return {
        "version": result["version"],
        "text": m_text(result["text"]) if result["text"] is not None else None,
        "image": m_image(result["image"]) if result["image"] is not None else None,
        "video": m_video(result["video"]) if result["video"] is not None else None,
        "capabilityConfig": m_config(result),
    }