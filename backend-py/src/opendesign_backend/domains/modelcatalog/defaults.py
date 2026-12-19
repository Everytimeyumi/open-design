"""modelcatalog 默认能力配置。

内部用全字段 dict（键名即对外 JSON 字段名；None 表示未设置的可选值或空集合），
最终由 serialize 按字段可选性省略空值后输出。
"""
import re

from .. import providerpreset

MB = 1024 * 1024
DEFAULT_VIDEO_PROMPT_MAX_CHARS = 0
DOCUMENTED_SEEDANCE_OUTPUT_MIN_SECONDS = 4
OFFICIAL_SEEDANCE_IMAGE_MIN_EDGE = 300
OFFICIAL_SEEDANCE_IMAGE_MAX_EDGE = 6000
OFFICIAL_SEEDANCE_IMAGE_MIN_ASPECT = 0.4
OFFICIAL_SEEDANCE_IMAGE_MAX_ASPECT = 2.5
OFFICIAL_SEEDANCE_VIDEO_MIN_PIXELS = 409600
OFFICIAL_SEEDANCE_VIDEO_MAX_PIXELS = 8295044
OFFICIAL_SEEDANCE_MIN_AUDIO_SECONDS = 2
DOCUMENTED_SEEDANCE_VIDEO_MIN_PIXELS = 407696

_ARK_VIDEO = ("volcengine-ark-video", "volcengine-ark-agent-plan-video")
_DREAMINA_PATTERN = re.compile(r"^dreamina-seedance-2[.-](0|5)(-|$)")
_SEEDANCE25_PATTERN = re.compile(r"^(?:(?:doubao|dreamina)-)?seedance-2[.-]5(?:-|$)")
_SEEDANCE2_FAST_MINI_PATTERN = re.compile(r"^(?:(?:doubao|dreamina)-)?seedance-2[.-]0-(?:fast|mini)(?:-|$)")


def is_volcengine_ark_video_protocol(protocol: str) -> bool:
    return protocol in _ARK_VIDEO


def _base_name(model_name: str) -> str:
    return model_name.strip().lower().split("/")[-1]


def is_native_dreamina_seedance(protocol: str, model_name: str) -> bool:
    return is_volcengine_ark_video_protocol(protocol.strip()) and bool(_DREAMINA_PATTERN.match(_base_name(model_name)))


def is_seedance2_family(protocol: str, model_name: str) -> bool:
    p = protocol.strip()
    if p not in ("newapi-channel-1", "newapi-channel-2", "newapi", "openai", "openai-videos",
                 "video-generations-json", "seedance-videos-compatible", "full-video"):
        if not is_volcengine_ark_video_protocol(p):
            return False
    return "seedance-2" in model_name.strip().lower()


def is_seedance25_model(model_name: str) -> bool:
    return bool(_SEEDANCE25_PATTERN.match(_base_name(model_name)))


def is_seedance2_fast_or_mini_model(model_name: str) -> bool:
    return bool(_SEEDANCE2_FAST_MINI_PATTERN.match(_base_name(model_name)))


def normalize_capability(value: str) -> str:
    normalized = value.strip().lower()
    return normalized if normalized in ("text", "image", "video", "audio") else ""


def default_capability_for_protocol(protocol: str) -> str:
    n = protocol.strip().lower()
    if n.endswith("-image") or n in ("openai-image", "gemini-image", "grok-image"):
        return "image"
    if n.endswith("-audio") or n in ("openai-audio", "minimax-speech", "dashscope-token-plan-tts"):
        return "audio"
    if (n.endswith("-video") or "video" in n or n in
            ("newapi", "newapi-channel-1", "newapi-channel-2", "gemini-veo",
             "luma-dream-machine", "zhipu-cogvideox", "autodl-comfyui")):
        return "video"
    return "text"


def append_unique_string(values, value):
    if values is None:
        values = []
    if value in values:
        return values
    return values + [value]


def contains_capability_string(values, target) -> bool:
    if not values:
        return False
    t = (target or "").strip().lower()
    return any((v or "").strip().lower() == t for v in values)


def contains_int(values, target) -> bool:
    return bool(values) and target in values


def _bool_config(supported=False, default=False):
    return {"supported": supported, "default": default}


def default_image_size_values():
    return [
        "auto", "1:1", "3:2", "2:3", "4:3", "3:4", "16:9", "21:9", "9:16",
        "1024x1024", "1360x1024", "1024x1360", "1536x1024", "1024x1536", "1024x1280", "1280x1024", "2048x880", "1824x1024", "1024x1824",
        "2048x2048", "2304x1728", "1728x2304", "2496x1664", "1664x2496", "1792x2240", "2240x1792", "3136x1344", "2752x1536", "1536x2752",
        "2880x2880", "3264x2448", "2448x3264", "3504x2336", "2336x3504", "2560x3200", "3200x2560", "3808x1632", "3840x2160", "2160x3840",
    ]


def legacy_image_size_values():
    return ["1:1", "3:2", "2:3", "4:3", "3:4", "16:9", "21:9", "9:16", "1024x1024", "1536x1024", "1024x1536"]


def _is_moss_image_model(model_name: str) -> bool:
    return _base_name(model_name).startswith("moss-image")


def is_extended_gpt_image_model(protocol: str, model_name: str) -> bool:
    name = model_name.strip().lower()
    if protocol != "openai-image" or not name.startswith("gpt-image-"):
        return False
    suffix = name[len("gpt-image-"):]
    return suffix in ("2.5", "2.5-flare", "2.5-sunburst", "2.6", "2.6-flare", "2.6-sunburst")


def _image_refs(prompt_max_chars=0, max_images=0, max_image_bytes=0, mask_supported=False):
    return {"promptMaxChars": prompt_max_chars, "maxImages": max_images,
            "maxImageBytes": max_image_bytes, "maskSupported": mask_supported}


def _image_size(parameter="", values=None, default="", allow_custom=False, presets=None):
    return {"parameter": parameter, "values": values, "default": default,
            "allowCustom": allow_custom, "presets": presets}


def _image_quality(supported=False, values=None, default=""):
    return {"supported": supported, "values": values, "default": default}


def default_image_capability_config(protocol: str, model_name: str):
    if _is_moss_image_model(model_name):
        return {
            "references": _image_refs(4000, 0, 0, False),
            "size": _image_size("size", ["1:1", "3:2", "2:3", "4:3", "3:4", "16:9", "9:16", "1024x1024", "1024x768", "768x1024", "1360x1024", "1024x1360", "1280x720", "720x1280", "1536x1024", "1024x1536", "1824x1024", "1024x1824", "2048x2048"], "1:1", True),
            "quality": _image_quality(False, [], "auto"),
            "transparentBackground": _bool_config(False, False),
            "sequentialGeneration": _bool_config(False, False),
            "responseFormat": {"supported": True, "value": "url"},
            "outputFormat": {"supported": False},
            "maxOutputs": 1, "generationOutputs": None, "fixedOutputs": 0,
        }
    family = providerpreset.seedream_family(model_name)
    if family:
        modern = family in ("5.5", "pro", "flash")
        sizes = ["2K", "4K"]
        refs = 14
        if modern:
            sizes = ["1K", "1.5K", "2K"]
            refs = 10
        elif family == "lite":
            sizes = ["2K", "3K", "4K"]
        elif family == "4.0":
            sizes = ["1K", "2K", "4K"]
        return {
            "references": _image_refs(32000, refs, 30 * MB),
            "size": _image_size("size", sizes, "2K", True),
            "quality": _image_quality(False, None, "auto"),
            "transparentBackground": _bool_config(modern, False),
            "sequentialGeneration": _bool_config(not modern, False),
            "responseFormat": {"supported": True, "value": ""},
            "outputFormat": {"supported": modern or family == "lite"},
            "maxOutputs": 15, "generationOutputs": None, "fixedOutputs": 0,
        }
    contract, ok = providerpreset.opendesign_image_contract(model_name)
    if ok and protocol == "openai-image":
        values = []
        for ratio, pixel in contract.get("sizes", {}).items():
            values.append(ratio)
            if contract.get("fixedOutputs", 0) > 0:
                values.append(pixel)
        values = sorted(values)
        presets = []
        for preset in contract.get("presets", []):
            values = append_unique_string(values, preset["ratio"])
            values = append_unique_string(values, preset["size"])
            presets.append({"tier": preset["tier"], "ratio": preset["ratio"], "size": preset["size"],
                            "width": preset["width"], "height": preset["height"]})
        fixed = contract.get("fixedOutputs", 0)
        return {
            "references": _image_refs(contract.get("promptMaxChars", 0), contract.get("maxImages", 0), contract.get("maxImageBytes", 0)),
            "size": _image_size("size", values, "1:1", contract.get("minSide") != contract.get("maxSide"), presets or None),
            "quality": _image_quality(False, None, "auto"),
            "transparentBackground": _bool_config(False, False),
            "sequentialGeneration": _bool_config(False, False),
            "responseFormat": {"supported": fixed > 0, "value": ""},
            "outputFormat": {"supported": False},
            "maxOutputs": max(1, fixed), "generationOutputs": contract.get("generationOutputs"), "fixedOutputs": fixed,
        }
    image = {
        "references": _image_refs(32000, 16, 30 * MB, True),
        "size": _image_size("size", default_image_size_values(), "1:1", True),
        "quality": _image_quality(True, ["auto", "low", "medium", "high"], "auto"),
        "transparentBackground": _bool_config(True, False),
        "sequentialGeneration": _bool_config(False, False),
        "responseFormat": {"supported": True, "value": ""},
        "outputFormat": {"supported": True},
        "maxOutputs": 15, "generationOutputs": None, "fixedOutputs": 0,
    }
    if is_extended_gpt_image_model(protocol, model_name):
        image["quality"]["values"] = ["auto", "low", "medium", "high", "xhigh", "max"]
    if protocol == "openai-image" and model_name.strip().lower() == "gpt-image-2":
        image["quality"] = _image_quality(True, ["low", "medium", "high"], "low")
    if protocol == "grok-image":
        image["references"]["maxImages"] = 1
        image["references"]["maskSupported"] = False
        image["size"] = _image_size("aspect_ratio", ["1:1", "3:4", "4:3", "9:16", "16:9", "2:3", "3:2"], "1:1", False)
        image["quality"] = _image_quality(True, ["1k", "2k"], "2k")
        image["transparentBackground"] = _bool_config(False, False)
        image["responseFormat"] = {"supported": True, "value": ""}
        image["outputFormat"] = {"supported": False}
        image["maxOutputs"] = 1
    elif protocol in ("volcengine-ark-image", "volcengine-ark-agent-plan-image"):
        image["references"]["maskSupported"] = False
        image["quality"]["supported"] = False
        image["transparentBackground"]["supported"] = False
        image["responseFormat"]["supported"] = False
        image["outputFormat"]["supported"] = False
    elif protocol == "volcengine-jimeng-image":
        image["references"]["maxImages"] = 14
        image["references"]["maskSupported"] = False
        image["quality"]["supported"] = False
        image["transparentBackground"]["supported"] = False
        image["responseFormat"]["supported"] = False
        image["outputFormat"]["supported"] = False
    elif protocol == "gemini-image":
        image["references"]["maskSupported"] = False
        image["size"] = _image_size("aspect_ratio", ["auto", "1:1", "2:3", "3:2", "3:4", "4:3", "9:16", "16:9", "21:9"], "1:1", False)
        image["transparentBackground"]["supported"] = False
        image["responseFormat"]["supported"] = False
        image["outputFormat"]["supported"] = False
        image["maxOutputs"] = 4
    elif protocol == "agnes-image":
        pro = model_name.strip().lower() == "agnes-image-2.5-pro"
        values = ["auto", "1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9"]
        max_images = 14
        if pro:
            values = ["auto", "1:1", "4:3", "3:4", "16:9", "9:16", "2:3", "3:2", "21:9", "9:21", "4:5", "5:4", "1:4", "4:1", "1:8", "8:1"]
            max_images = 9
        image["references"]["maxImages"] = max_images
        image["references"]["maskSupported"] = False
        image["size"] = _image_size("aspect_ratio", values, "auto", False)
        image["quality"] = _image_quality(False, ["auto"], "auto")
        image["transparentBackground"] = _bool_config(False, False)
        image["responseFormat"] = {"supported": False, "value": ""}
        image["outputFormat"] = {"supported": False}
        image["maxOutputs"] = 4
    elif protocol == "modelscope-image":
        # ModelScope 异步生图只有 model/prompt/size/negative_prompt/seed/steps/guidance/image_url/loras，
        # 没有质量档、透明底与蒙版参数；按这些能力关闭，避免 UI 给出上游会忽略的选项。
        # maxImages=1 为实测结论（MiniMax H3 Image 接受一张 base64 参考图并沿用主体构图）。
        image["references"]["maxImages"] = 1
        image["references"]["promptMaxChars"] = 2000
        image["references"]["maskSupported"] = False
        image["quality"]["supported"] = False
        image["transparentBackground"] = _bool_config(False, False)
        image["responseFormat"] = {"supported": False, "value": ""}
        image["outputFormat"] = {"supported": False}
        image["maxOutputs"] = 1
    if protocol != "grok-image" and model_name.strip().lower().startswith("grok-imagine-image"):
        image["references"]["maxImages"] = 0
        image["references"]["maskSupported"] = False
        image["size"] = _image_size("aspect_ratio", ["1:1", "3:4", "4:3", "9:16", "16:9", "2:3", "3:2"], "1:1", False)
        image["quality"] = _image_quality(True, ["1k", "2k"], "2k")
        image["transparentBackground"] = _bool_config(False, False)
        image["responseFormat"] = {"supported": True, "value": ""}
        image["outputFormat"] = {"supported": False}
        image["maxOutputs"] = 1
    return image


def apply_model_specific_image_capability(profile, protocol: str, model_name: str):
    if providerpreset.seedream_family(model_name) or _is_moss_image_model(model_name):
        return default_image_capability_config(protocol, model_name)
    name = model_name.strip().lower()
    if profile is None or protocol != "openai-image" or (name != "gpt-image-2" and not is_extended_gpt_image_model(protocol, name)):
        return profile
    import copy
    result = copy.deepcopy(profile)
    q = profile["quality"]
    if (q["supported"] and q["default"] == "auto" and q["values"] is not None and len(q["values"]) == 4
            and contains_capability_string(q["values"], "auto") and contains_capability_string(q["values"], "low")
            and contains_capability_string(q["values"], "medium") and contains_capability_string(q["values"], "high")):
        result["quality"] = default_image_capability_config(protocol, name)["quality"]
    result["size"]["values"] = list(profile["size"]["values"] or [])
    result["size"]["values"] = ["2048x880" if s == "2048x878" else s for s in result["size"]["values"]]
    if result["size"]["default"] == "2048x878":
        result["size"]["default"] = "2048x880"
    presets = profile["size"]["presets"]
    result["size"]["presets"] = None if presets is None else [dict(p) for p in presets]
    if result["size"]["presets"]:
        for preset in result["size"]["presets"]:
            if preset["size"] == "2048x878":
                preset["size"] = "2048x880"
                preset["height"] = 880
    return result

_VIDEO_REF_ZERO = {
    "promptMaxChars": 0, "promptMaxUtf16Units": 0, "minImages": 0, "maxImages": 0, "maxImageBytes": 0,
    "minImageWidth": 0, "maxImageWidth": 0, "minImageHeight": 0, "maxImageHeight": 0,
    "minImageAspect": 0.0, "maxImageAspect": 0.0, "minImagePixels": 0, "maxImagePixels": 0,
    "maxVideos": 0, "maxVideoBytes": 0, "maxVideoDurationSeconds": 0, "minVideoDurationSeconds": 0,
    "maxVideoTotalDurationSeconds": 0, "minVideoWidth": 0, "maxVideoWidth": 0, "minVideoHeight": 0,
    "maxVideoHeight": 0, "minVideoAspect": 0.0, "maxVideoAspect": 0.0, "minVideoPixels": 0,
    "maxVideoPixels": 0, "maxAudios": 0, "maxAudioBytes": 0, "maxAudioDurationSeconds": 0,
    "minAudioDurationSeconds": 0.0, "maxAudioTotalDurationSeconds": 0,
}


def video_refs(**kw):
    refs = dict(_VIDEO_REF_ZERO)
    refs.update(kw)
    return refs


def video_duration(selection="range", min=0, max=0, step=0, fractional_min=0.0,
                   continuous=False, values=None, default=0):
    return {"selection": selection, "min": min, "max": max, "step": step,
            "fractionalMin": fractional_min, "continuous": continuous, "values": values, "default": default}


def _video_config(**kw):
    base = {
        "references": video_refs(), "operationReferences": None, "duration": video_duration(),
        "durationSupported": None, "ratios": None, "defaultRatio": "", "resolutions": None,
        "defaultResolution": "", "generateAudio": _bool_config(), "watermark": _bool_config(),
        "draft": _bool_config(), "returnLastFrame": _bool_config(), "operations": None,
        "defaultOperation": "", "taskTypeConstraints": False, "middleFrame": None,
    }
    base.update(kw)
    return base


def apply_model_specific_video_capability(profile, protocol: str, model_name: str):
    if profile is None:
        return profile
    p = protocol.strip()
    name = model_name.strip().lower()
    if p != "agnes-video":
        return profile
    if name not in ("agnes-video-2.5", "agnes-video-2.5-flash"):
        return profile
    import copy
    value = copy.deepcopy(profile)
    flash = name == "agnes-video-2.5-flash"
    refs = value["references"]
    refs["maxImages"] = 9
    refs["maxVideos"] = 3
    refs["maxAudios"] = 3
    refs["maxVideoBytes"] = 200 * MB
    refs["maxVideoDurationSeconds"] = 15
    refs["maxAudioBytes"] = 15 * MB
    refs["maxAudioDurationSeconds"] = 15
    if flash:
        refs["maxImages"] = 5
        refs["maxVideos"] = 0
        refs["maxVideoBytes"] = 0
        refs["maxVideoDurationSeconds"] = 0
    value["duration"] = video_duration("range", 4, 12, 1, default=5)
    value["ratios"] = ["21:9", "16:9", "4:3", "1:1", "3:4", "9:16"]
    value["defaultRatio"] = "16:9"
    value["resolutions"] = ["720P", "960P", "2K"]
    if flash:
        value["resolutions"] = ["720P"]
    value["defaultResolution"] = "720P"
    value["generateAudio"] = _bool_config(False, False)
    value["watermark"] = _bool_config(False, False)
    value["operations"] = ["text_to_video", "image_to_video", "reference_to_video", "audio_to_video"]
    value["defaultOperation"] = "text_to_video"
    return value


def default_video_capability_config(protocol: str, model_name: str):
    video = _video_config(
        references=video_refs(promptMaxChars=DEFAULT_VIDEO_PROMPT_MAX_CHARS, minImages=0, maxImages=9,
                              maxImageBytes=30 * MB, maxVideos=0, maxVideoBytes=0, maxVideoDurationSeconds=0,
                              maxAudios=0, maxAudioBytes=0, maxAudioDurationSeconds=0),
        duration=video_duration("range", 1, 15, 1, default=6),
        ratios=["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"], defaultRatio="16:9",
        resolutions=["480p", "720p", "1080p", "1440p", "2160p"], defaultResolution="720p",
        generateAudio=_bool_config(False, False), watermark=_bool_config(False, False),
        operations=["text_to_video", "image_to_video"], defaultOperation="text_to_video",
    )
    refs = video["references"]
    if protocol == "volcengine-jimeng-video":
        video["duration"] = video_duration("enum", values=[5, 10], default=5)
        video["resolutions"] = ["720p"]
    elif protocol == "gemini-veo":
        video["duration"] = video_duration("enum", values=[4, 6, 8], default=6)
        video["resolutions"] = ["720p", "1080p"]
    elif protocol in _ARK_VIDEO:
        video["operations"] = video["operations"] + ["reference_to_video"]
        refs["maxVideos"], refs["maxAudios"] = 3, 3
        refs["maxVideoBytes"], refs["maxAudioBytes"] = 200 * MB, 15 * MB
        refs["maxVideoDurationSeconds"], refs["maxAudioDurationSeconds"] = 15, 15
        refs["minVideoDurationSeconds"], refs["minAudioDurationSeconds"] = 2, 2
        video["generateAudio"] = _bool_config(True, True)
        video["watermark"] = _bool_config(True, False)
        video["resolutions"] = ["480p", "720p", "1080p"]
        name = _base_name(model_name)
        if name in ("dreamina-seedance-2-0-fast", "dreamina-seedance-2-0-mini") or \
                name.startswith("dreamina-seedance-2-0-fast-") or name.startswith("dreamina-seedance-2-0-mini-"):
            video["resolutions"] = ["480p", "720p"]
    elif protocol in ("newapi-channel-1", "newapi-channel-2", "video-generations-json"):
        refs["maxVideos"], refs["maxAudios"] = 3, 3
        refs["maxVideoBytes"], refs["maxAudioBytes"] = 200 * MB, 15 * MB
        refs["maxVideoDurationSeconds"], refs["maxAudioDurationSeconds"] = 15, 15
        video["generateAudio"] = _bool_config(True, True)
        if protocol == "newapi-channel-1":
            video["resolutions"] = ["480p", "720p", "1080p"]
    elif protocol in ("newapi", "xai-video"):
        video["generateAudio"] = _bool_config(False, False)
    elif protocol == "novita-video":
        refs["maxImages"], refs["maxImageBytes"] = 1, 10 * MB
        video["duration"] = video_duration("enum", values=[5, 10], default=5)
        video["ratios"] = ["16:9", "9:16", "1:1"]
        video["resolutions"] = ["1080p"]
        video["defaultResolution"] = "1080p"
    elif protocol == "modelscope-video":
        # ModelScope 视频接口只接受一张参考图（图生视频），MiniMax 系列时长限定 3/5/10（文档 §8）。
        refs["maxImages"], refs["maxImageBytes"] = 1, 0
        refs["maxVideos"], refs["maxAudios"] = 0, 0
        video["duration"] = video_duration("enum", values=[3, 5, 10], default=5)
        video["ratios"] = ["16:9", "9:16", "1:1", "4:3", "3:4"]
        video["defaultRatio"] = "16:9"
        video["resolutions"] = ["480p", "720p", "1080p"]
        video["defaultResolution"] = "720p"
    elif protocol == "minimax-video":
        video["operations"] = video["operations"] + ["reference_to_video"]
        refs["maxImages"] = 9
        refs["maxImageBytes"] = 30 * MB
        refs["maxVideos"] = 3
        refs["maxVideoBytes"] = 50 * MB
        refs["maxVideoDurationSeconds"] = 15
        refs["maxAudios"] = 3
        refs["maxAudioBytes"] = 15 * MB
        refs["maxAudioDurationSeconds"] = 15
        video["duration"] = video_duration("enum", values=[4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], default=5)
        video["ratios"] = ["adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"]
        video["defaultRatio"] = "16:9"
        video["resolutions"] = ["768P", "2K"]
        video["defaultResolution"] = "768P"
        video["watermark"] = _bool_config(True, False)
    elif protocol == "agnes-video":
        video = apply_model_specific_video_capability(video, protocol, model_name)
    elif protocol == "full-video":
        is25 = model_name.strip().lower().endswith("2.5")
        refs["maxImages"] = 9
        refs["maxVideos"] = 3
        refs["maxAudios"] = 3
        refs["maxVideoDurationSeconds"] = 15
        refs["maxAudioDurationSeconds"] = 15
        video["duration"] = video_duration("range", 4, 15, 1, default=5)
        video["resolutions"] = ["480p", "720p", "1080p"]
        if is25:
            refs["maxImages"] = 30
            refs["maxVideos"] = 10
            refs["maxAudios"] = 10
            refs["maxVideoDurationSeconds"] = 30
            refs["maxAudioDurationSeconds"] = 30
            video["duration"]["max"] = 30
            video["resolutions"] = ["480p", "720p"]
        refs["maxVideoBytes"] = 100_000_000
        refs["maxAudioBytes"] = 100_000_000
        refs["minVideoDurationSeconds"] = 2
        refs["minAudioDurationSeconds"] = 2
        video["defaultResolution"] = "480p"
        video["operations"] = ["text_to_video", "image_to_video", "reference_to_video"]
    elif protocol in ("comfyui", "runninghub"):
        refs["maxVideos"] = 3
        refs["maxVideoBytes"] = 200 * MB
        refs["maxVideoDurationSeconds"] = 15
        refs["maxAudios"] = 3
        refs["maxAudioBytes"] = 15 * MB
        refs["maxAudioDurationSeconds"] = 15
        video["operations"] = ["text_to_video", "image_to_video", "reference_to_video"]
    if protocol == "video-generations-json":
        video["duration"]["default"] = 5
        if is_seedance25_model(model_name):
            video["resolutions"] = ["480p", "720p", "1080p"]
        else:
            video["resolutions"] = ["720p", "1080p"]
        video["watermark"] = _bool_config(True, False)
        video["operations"] = append_unique_string(video["operations"], "reference_to_video")
    if protocol == "newapi-channel-2":
        video["watermark"] = _bool_config(True, False)
        contract, ok = providerpreset.opendesign_video_contract(model_name)
        if ok and contract.get("protocol") == protocol and contract.get("requiresHTTPReferences") and contract.get("operations"):
            video["operations"] = list(contract["operations"])
            for kind, limit in contract.get("maxReferences", {}).items():
                if kind == "image":
                    refs["maxImages"] = limit
                elif kind == "video":
                    refs["maxVideos"] = limit
                elif kind == "audio":
                    refs["maxAudios"] = limit
        else:
            video["operations"] = append_unique_string(video["operations"], "reference_to_video")
    if is_seedance2_family(protocol, model_name):
        if protocol == "newapi":
            video["generateAudio"] = _bool_config(True, True)
        video["references"] = overlay_official_seedance2_references(video["references"], is_seedance25_model(model_name))
        refs = video["references"]
        dur = video["duration"]
        if dur["selection"] == "range" and dur["min"] < DOCUMENTED_SEEDANCE_OUTPUT_MIN_SECONDS:
            dur["min"] = DOCUMENTED_SEEDANCE_OUTPUT_MIN_SECONDS
            if dur["default"] < DOCUMENTED_SEEDANCE_OUTPUT_MIN_SECONDS:
                dur["default"] = DOCUMENTED_SEEDANCE_OUTPUT_MIN_SECONDS
        video["operations"] = append_unique_string(video["operations"], "reference_to_video")
        video["returnLastFrame"] = _bool_config(True, False)
        if is_seedance2_fast_or_mini_model(model_name):
            filtered = [v for v in video["resolutions"] if v.strip().lower() in ("480p", "720p")]
            if not filtered:
                filtered = ["480p", "720p"]
            video["resolutions"] = filtered
            if not contains_capability_string(video["resolutions"], video["defaultResolution"]):
                video["defaultResolution"] = "720p" if contains_capability_string(video["resolutions"], "720p") else video["resolutions"][0]
        if is_seedance25_model(model_name):
            video["taskTypeConstraints"] = True
            if contains_capability_string(video["resolutions"], "480p"):
                video["draft"] = _bool_config(True, False)
                video["operations"] = append_unique_string(video["operations"], "draft_to_final")
            video["operations"] = append_unique_string(video["operations"], "audio_to_video")
            video["operations"] = append_unique_string(append_unique_string(video["operations"], "inpaint"), "extend")
            video["ratios"] = append_unique_string(video["ratios"], "adaptive")
            if dur["selection"] == "range" and dur["max"] < 30:
                dur["max"] = 30
    if is_native_dreamina_seedance(protocol, model_name) or (is_volcengine_ark_video_protocol(protocol) and is_seedance25_model(model_name)):
        dur = video["duration"]
        dur["selection"] = "enum"
        dur["min"] = 4
        dur["values"] = [-1] + list(range(4, dur["max"] + 1))
        video["ratios"] = append_unique_string(video["ratios"], "adaptive")
        if is_seedance25_model(model_name):
            video["operations"] = append_unique_string(append_unique_string(video["operations"], "inpaint"), "extend")
    return video


def overlay_official_seedance2_references(base, is25: bool):
    refs = dict(base)
    if is25:
        refs.update(maxImages=30, maxVideos=10, maxAudios=10, maxVideoDurationSeconds=30,
                    maxAudioDurationSeconds=30, maxAudioTotalDurationSeconds=30, maxVideoTotalDurationSeconds=30)
    else:
        refs.update(maxImages=9, maxVideos=3, maxAudios=3, maxVideoDurationSeconds=15,
                    maxAudioDurationSeconds=15, maxAudioTotalDurationSeconds=15, maxVideoTotalDurationSeconds=15)
    refs["minVideoDurationSeconds"] = 2
    refs["minAudioDurationSeconds"] = OFFICIAL_SEEDANCE_MIN_AUDIO_SECONDS
    if refs["maxImageBytes"] <= 0:
        refs["maxImageBytes"] = 30 * MB
    refs["maxVideoBytes"] = 200 * MB
    refs["maxAudioBytes"] = 15 * MB
    refs["minImageWidth"], refs["maxImageWidth"] = OFFICIAL_SEEDANCE_IMAGE_MIN_EDGE, OFFICIAL_SEEDANCE_IMAGE_MAX_EDGE
    refs["minImageHeight"], refs["maxImageHeight"] = OFFICIAL_SEEDANCE_IMAGE_MIN_EDGE, OFFICIAL_SEEDANCE_IMAGE_MAX_EDGE
    refs["minImageAspect"], refs["maxImageAspect"] = OFFICIAL_SEEDANCE_IMAGE_MIN_ASPECT, OFFICIAL_SEEDANCE_IMAGE_MAX_ASPECT
    refs["minVideoWidth"], refs["maxVideoWidth"] = OFFICIAL_SEEDANCE_IMAGE_MIN_EDGE, OFFICIAL_SEEDANCE_IMAGE_MAX_EDGE
    refs["minVideoHeight"], refs["maxVideoHeight"] = OFFICIAL_SEEDANCE_IMAGE_MIN_EDGE, OFFICIAL_SEEDANCE_IMAGE_MAX_EDGE
    refs["minVideoAspect"], refs["maxVideoAspect"] = OFFICIAL_SEEDANCE_IMAGE_MIN_ASPECT, OFFICIAL_SEEDANCE_IMAGE_MAX_ASPECT
    refs["minVideoPixels"], refs["maxVideoPixels"] = OFFICIAL_SEEDANCE_VIDEO_MIN_PIXELS, OFFICIAL_SEEDANCE_VIDEO_MAX_PIXELS
    return refs


def default_model_capability_config_for_model(protocol: str, model_name: str):
    streaming = True
    thinking = protocol.strip().lower() == "openai-response"
    text = {"streaming": streaming, "thinking": thinking,
            "references": {"promptMaxChars": 32000, "maxImages": 0, "maxImageBytes": 0, "maxVideos": 0, "maxVideoBytes": 0}}
    return {"version": 1, "text": text,
            "image": default_image_capability_config(protocol, model_name),
            "video": default_video_capability_config(protocol, model_name)}
