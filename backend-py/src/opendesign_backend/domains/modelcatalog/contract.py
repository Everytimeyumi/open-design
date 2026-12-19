"""modelcatalog 本地视频约束与 Seedance 参数收紧。

TaskConfig / LocalChannelModel 用 dict 表示（interfaceType/model/baseURL/channelId/
videoCapabilitiesVersion/capability/protocol）。导入 modelcatalog_defaults 与 providerpreset。
"""
import copy

from .. import providerpreset
from .defaults import (
    DOCUMENTED_SEEDANCE_OUTPUT_MIN_SECONDS, DOCUMENTED_SEEDANCE_VIDEO_MIN_PIXELS,
    OFFICIAL_SEEDANCE_MIN_AUDIO_SECONDS, OFFICIAL_SEEDANCE_VIDEO_MIN_PIXELS,
    OFFICIAL_SEEDANCE_VIDEO_MAX_PIXELS, append_unique_string, contains_int,
    default_model_capability_config_for_model, is_seedance2_family, is_seedance25_model,
    is_volcengine_ark_video_protocol, overlay_official_seedance2_references,
)


def _clean_base(value: str) -> str:
    trimmed = value.strip()
    if trimmed.endswith("#") and "#" not in trimmed[:-1]:
        trimmed = trimmed[:-1]
    if "?" in trimmed or "#" in trimmed:
        return trimmed
    return trimmed.rstrip("/")


def has_server_video_capability(config) -> bool:
    version = config.get("videoCapabilitiesVersion")
    return version is not None and version.strip() != ""


def video_references_for_operation(profile, operation: str):
    refs = dict(profile["references"])
    limits = (profile.get("operationReferences") or {}).get(operation) or {}
    for key in ("minImages", "maxImages", "maxVideos", "maxAudios"):
        if limits.get(key) is not None:
            refs[key] = limits[key]
    return refs


def _tighten_seedance_output_duration(duration):
    minimum = DOCUMENTED_SEEDANCE_OUTPUT_MIN_SECONDS
    if duration is None:
        return
    if duration["selection"] == "enum":
        values = [s for s in (duration["values"] or []) if s == -1 or s >= minimum]
        duration["values"] = values
        if not values:
            return
        if (duration["default"] == -1 and contains_int(values, -1)) or contains_int(values, duration["default"]):
            return
        duration["default"] = values[0]
        if duration["default"] == -1 and len(values) > 1:
            duration["default"] = values[1]
        return
    if duration["continuous"] and 0 < duration["fractionalMin"] < minimum:
        duration["fractionalMin"] = float(minimum)
    if duration["min"] < minimum:
        duration["min"] = minimum
    if duration["default"] < minimum:
        duration["default"] = minimum


def _tighten_seedance_documented_route_limits(config, value):
    if value is None or not is_seedance2_family(config.get("interfaceType", ""), config.get("model", "")):
        return
    _tighten_seedance_output_duration(value["duration"])
    if value["references"]["minAudioDurationSeconds"] < OFFICIAL_SEEDANCE_MIN_AUDIO_SECONDS:
        value["references"]["minAudioDurationSeconds"] = OFFICIAL_SEEDANCE_MIN_AUDIO_SECONDS


def tightened_video_capability(config, profile):
    if has_server_video_capability(config):
        return profile
    if profile is None:
        return None
    value = copy.deepcopy(profile)
    if is_seedance2_family(config.get("interfaceType", ""), config.get("model", "")):
        defaults = overlay_official_seedance2_references(
            {k: 0 for k in value["references"]}, is_seedance25_model(config.get("model", "")))
        refs = value["references"]
        for key in ("minImageWidth", "maxImageWidth", "minImageHeight", "maxImageHeight",
                    "minImageAspect", "maxImageAspect", "minVideoWidth", "maxVideoWidth",
                    "minVideoHeight", "maxVideoHeight", "minVideoAspect", "maxVideoAspect",
                    "minVideoPixels", "maxVideoPixels", "minVideoDurationSeconds",
                    "maxVideoTotalDurationSeconds", "maxAudioTotalDurationSeconds"):
            if refs[key] <= 0:
                refs[key] = defaults[key]
        if is_seedance25_model(config.get("model", "")):
            value["taskTypeConstraints"] = True
    _tighten_seedance_documented_route_limits(config, value)
    return value


def apply_seedance_documented_video_pixel_floor(config, refs):
    if has_server_video_capability(config):
        return
    if refs is None or refs["minVideoPixels"] != OFFICIAL_SEEDANCE_VIDEO_MIN_PIXELS or \
            refs["maxVideoPixels"] != OFFICIAL_SEEDANCE_VIDEO_MAX_PIXELS:
        return
    if not is_seedance2_family(config.get("interfaceType", ""), config.get("model", "")):
        return
    if is_volcengine_ark_video_protocol(config.get("interfaceType", "")) or \
            providerpreset.is_opendesign_endpoint(config.get("baseURL", "")):
        refs["minVideoPixels"] = DOCUMENTED_SEEDANCE_VIDEO_MIN_PIXELS


def _is_local_opendesign_route(item) -> bool:
    return providerpreset.is_opendesign_endpoint(item.get("baseURL", ""))


def _repair_seedance_boolean_flags_and_draft_resolution(protocol, model_name, video):
    defaults = default_model_capability_config_for_model(protocol, model_name)
    if defaults is None or defaults["video"] is None or video is None:
        return
    dv = defaults["video"]
    if dv["draft"]["supported"] and not video["draft"]["supported"]:
        video["draft"] = dict(dv["draft"])
    if video["draft"]["supported"]:
        if "480p" in dv["resolutions"]:
            video["resolutions"] = append_unique_string(video["resolutions"], "480p")
        if "draft_to_final" in dv["operations"]:
            video["operations"] = append_unique_string(video["operations"], "draft_to_final")
    if dv["returnLastFrame"]["supported"] and not video["returnLastFrame"]["supported"]:
        video["returnLastFrame"] = dict(dv["returnLastFrame"])


def _repair_legacy_enterprise_seedance_video_profile(protocol, model_name, config):
    if config is None or config["video"] is None:
        return config
    refs = config["video"]["references"]
    if refs["maxVideos"] != 0 or refs["maxAudios"] != 0 or refs["maxVideoDurationSeconds"] != 0 or refs["maxAudioDurationSeconds"] != 0:
        result = copy.deepcopy(config)
        _repair_seedance_boolean_flags_and_draft_resolution(protocol, model_name, result["video"])
        return result
    defaults = default_model_capability_config_for_model(protocol, model_name)
    if defaults is None or defaults["video"] is None:
        return config
    result = copy.deepcopy(config)
    video = result["video"]
    dv = defaults["video"]
    dr = dv["references"]
    video["references"]["maxImages"] = max(refs["maxImages"], dr["maxImages"])
    for key in ("maxVideos", "maxAudios", "minVideoDurationSeconds", "maxVideoDurationSeconds",
                "minAudioDurationSeconds", "maxAudioDurationSeconds", "maxVideoTotalDurationSeconds",
                "maxAudioTotalDurationSeconds"):
        video["references"][key] = dr[key]
    video["generateAudio"] = dict(dv["generateAudio"])
    _repair_seedance_boolean_flags_and_draft_resolution(protocol, model_name, video)
    for op in dv["operations"]:
        video["operations"] = append_unique_string(video["operations"], op)
    video["taskTypeConstraints"] = dv["taskTypeConstraints"]
    return result


def apply_local_video_contract(item, config):
    if item.get("capability") != "video" or item.get("videoCapabilitiesVersion") is not None or \
            not _is_local_opendesign_route(item) or config is None or config["video"] is None:
        return config
    protocol, model_name = item.get("protocol", ""), item.get("model", "")
    if is_seedance2_family(protocol, model_name):
        config = _repair_legacy_enterprise_seedance_video_profile(protocol, model_name, config)
    contract, ok = providerpreset.opendesign_video_contract(model_name)
    if not ok:
        return config
    result = copy.deepcopy(config)
    video = result["video"]
    refs = video["references"]
    if contract.get("resolutions"):
        video["resolutions"] = list(contract["resolutions"])
        if video["defaultResolution"] not in video["resolutions"]:
            video["defaultResolution"] = video["resolutions"][0]
    if contract.get("ratios"):
        video["ratios"] = list(contract["ratios"])
        if video["defaultRatio"] not in video["ratios"]:
            video["defaultRatio"] = video["ratios"][0]
    if contract.get("duration"):
        d = contract["duration"]
        video["duration"]["selection"] = "range"
        video["duration"]["min"], video["duration"]["max"], video["duration"]["default"] = d["min"], d["max"], d["default"]
    if contract.get("generateAudio"):
        video["generateAudio"]["supported"] = True
    for kind, limit in contract.get("maxReferences", {}).items():
        if kind == "image":
            refs["maxImages"] = min(refs["maxImages"], limit)
        elif kind == "video":
            refs["maxVideos"] = min(refs["maxVideos"], limit)
        elif kind == "audio":
            refs["maxAudios"] = min(refs["maxAudios"], limit)
    if contract.get("operations"):
        video["operations"] = list(contract["operations"])
        if video["defaultOperation"] not in video["operations"]:
            video["defaultOperation"] = video["operations"][0]
    if contract.get("operationReferences") and video["operationReferences"] is None:
        op_refs = {}
        for op, counts in contract["operationReferences"].items():
            if op not in video["operations"]:
                continue
            entry = {}
            for key in ("minImages", "maxImages", "maxVideos", "maxAudios"):
                if key in counts:
                    entry[key] = counts[key]
            op_refs[op] = entry
        if op_refs:
            video["operationReferences"] = op_refs
    if contract.get("middleFrame") and video["middleFrame"] is None:
        video["middleFrame"] = True
    if is_seedance2_family(protocol, model_name):
        _repair_seedance_boolean_flags_and_draft_resolution(protocol, model_name, video)
    return result