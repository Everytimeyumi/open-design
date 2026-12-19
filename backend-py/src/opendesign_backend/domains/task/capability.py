"""任务时能力门（gate15，覆盖已配置任务校验 + 图片任务校验 +
生成能力校验入口）。区别于规格匹配引擎（B2b 路由维度）：
本门校验任务参数（参考素材数/字节、蒙版、尺寸/质量/预设、count）against 渠道模型能力 profile。

复用 modelcatalog_defaults（default_image_capability_config/apply_model_specific_image_capability/
contains_capability_string）+ modelcatalog_serialize.parse_config + providerpreset。
OpenDesign 端点图片参数约定（PixelSize/GenerationPrompt）与 seedream 尺寸解析、video 任务校验、portrait 报价
随 B3-video/B4 补齐；本批先系统渠道 image 核心 + 入口模式守卫。
"""
import math
import re

from ...kernel.errors import AppError
from ..modelcatalog import contract
from ..modelcatalog import defaults
from .. import providerpreset
from ..modelcatalog.defaults import is_native_dreamina_seedance, is_seedance25_model
from ..modelcatalog.serialize import parse_config


def _bad(message):
    return AppError(400, message)


def _first_non_empty(*values):
    for value in values:
        if (value or "").strip():
            return value
    return ""

# 会真正把参考图发给上游的图片协议。其余图片协议（同步 OpenAI /images/generations、Token Plan 图片）
# 没有参考图字段，提交了也只会被静默丢弃 → 在准入阶段就拒绝，避免生成出与参考无关的结果。
_IMAGE_REFERENCE_PROTOCOLS = ("modelscope-image",)


def _reject_unsupported_image_references(input_, config):
    """图片任务带参考图时，协议必须真的会把参考图发给上游，否则拒绝并说明原因。

    协议放行还不够：同为 `modelscope-image`，文生图模型（如 MOSS-Image-SFT）收到 image_url
    只会「提交成功、生成失败」，白烧一次额度，所以再按模型声明的上限拦一次。
    """
    if (input_.get("mode") or "") != "image":
        return
    if not (input_.get("referenceImages") or []):
        return
    protocol = _first_non_empty(config.get("interfaceType"), config.get("protocol")).strip()
    if protocol not in _IMAGE_REFERENCE_PROTOCOLS:
        raise _bad("当前渠道的图片接口不支持参考图，请切换支持参考图的渠道或去掉参考图后重新生成")
    image_config = (config.get("capabilityConfig") or {}).get("image") if isinstance(config.get("capabilityConfig"), dict) else None
    if isinstance(image_config, dict):
        refs = image_config.get("references")
        max_images = (refs or {}).get("maxImages")
        if max_images is not None and int(max_images) < 1:
            raise _bad("当前图片模型不支持参考图，请切换支持参考图的模型（如 Qwen-Image-2.1-Turbo）或去掉参考图后重新生成")


def _composed_prompt(system_prompt, prompt):
    system_prompt = (system_prompt or "").strip()
    if system_prompt == "":
        return prompt
    return system_prompt + "\n\n" + prompt


def _image_quality_value_allowed(values, quality):
    if defaults.contains_capability_string(values, quality):
        return True
    return {"1k": "low", "2k": "medium", "4k": "high"}.get(quality.strip().lower()) is not None and \
        defaults.contains_capability_string(values, {"1k": "low", "2k": "medium", "4k": "high"}[quality.strip().lower()])


def _image_resolution_tier(quality):
    return {"1k": "1k", "low": "1k", "2k": "2k", "medium": "2k", "4k": "4k", "high": "4k"}.get(
        (quality or "").strip().lower(), "")


def _validate_image_preset_selection(profile, quality, ratio):
    size = profile.get("size") or {}
    if size.get("parameter") != "aspect_ratio" or size.get("allowCustom") or not size.get("presets") or ratio == "auto":
        return
    tier = _image_resolution_tier(quality)
    if tier == "":
        return
    for preset in size["presets"]:
        if preset.get("tier") == tier and preset.get("ratio") == ratio:
            return
    raise _bad("当前分辨率不支持所选图片宽高比")


def _quality_for_image_validation(quality, fallback):
    if (quality or "").strip().lower() in ("auto", "any"):
        return fallback
    return _first_non_empty(quality, fallback)


def _validate_gpt_image2_custom_size(value):
    value = (value or "").strip().lower().replace("×", "x")
    if value == "" or value == "auto":
        return
    parts = value.split("x")
    if len(parts) != 2:
        raise _bad("自定义图片尺寸请使用宽x高，例如 3840x1920")
    try:
        width, height = int(parts[0]), int(parts[1])
    except ValueError:
        raise _bad("图片尺寸必须是正整数")
    if width <= 0 or height <= 0:
        raise _bad("图片尺寸必须是正整数")
    if width % 16 != 0 or height % 16 != 0:
        raise _bad("图片尺寸宽高必须是 16 的倍数")
    if max(width, height) > 3840:
        raise _bad("图片尺寸最长边不能超过 3840px")
    if max(width, height) > min(width, height) * 3:
        raise _bad("图片宽高比不能超过 3:1")
    pixels = width * height
    if pixels < 655360 or pixels > 8294400:
        raise _bad("图片总像素需在 655360 到 8294400 之间")


def _validate_moss_image_custom_size(value):
    value = (value or "").strip().lower().replace("×", "x")
    if value == "" or value == "auto":
        return
    parts = value.split("x")
    if len(parts) != 2:
        raise _bad("自定义图片尺寸请使用宽x高，例如 1024x1024")
    try:
        width, height = int(parts[0]), int(parts[1])
    except ValueError:
        raise _bad("图片尺寸宽高需在 256 到 2048px 之间")
    if width < 256 or height < 256 or width > 2048 or height > 2048:
        raise _bad("图片尺寸宽高需在 256 到 2048px 之间")
    if width % 8 != 0 or height % 8 != 0:
        raise _bad("图片尺寸宽高必须是 8 的倍数")


def _is_moss_image_model(model_name):
    name = (model_name or "").strip().lower()
    idx = name.rfind("/")
    if idx >= 0:
        name = name[idx + 1:]
    return name.startswith("moss-image")


def validate_image_task(profile, input_):
    config = input_.get("config") or {}
    metadata = input_.get("metadata") or {}
    sourced = bool((config.get("imageCapabilitiesVersion") or "").strip())
    interface_type = config.get("interfaceType") or ""
    model = config.get("model") or ""
    if not sourced:
        profile = defaults.apply_model_specific_image_capability(profile, interface_type, model)
    if not sourced and providerpreset.is_opendesign_endpoint(config.get("baseUrl") or ""):
        opendesign_contract, ok = providerpreset.opendesign_image_contract(model)
        if ok:
            profile = defaults.default_image_capability_config(opendesign_contract.get("protocol") or "", model)
            try:
                providerpreset.contract_pixel_size(opendesign_contract, config.get("size") or "")
                providerpreset.contract_generation_prompt(
                    opendesign_contract, _composed_prompt(config.get("systemPrompt"), input_.get("prompt") or ""),
                    config.get("size") or "")
            except ValueError as e:
                raise _bad(str(e))
            q = (config.get("quality") or "").strip().lower()
            if q != "" and q not in ("auto", "any"):
                raise _bad("当前图片模型不支持质量选项，请选择自动")
    if profile is None:
        return
    family = providerpreset.seedream_family(model)
    if family != "":
        layers = (metadata.get("seedreamMode") or "").strip().lower() == "layers"
        try:
            providerpreset.resolve_seedream_size(family, config.get("size") or "", layers)
        except ValueError as e:
            raise _bad(str(e))
    model_name = model.strip().lower()
    if model_name.startswith("models/"):
        model_name = model_name[len("models/"):]
    refs = profile.get("references") or {}
    reference_images = input_.get("referenceImages") or []
    if len(reference_images) > (refs.get("maxImages") or 0):
        raise _bad(f"当前图片模型最多支持 {refs.get('maxImages') or 0} 张参考图")
    for media in reference_images:
        if (refs.get("maxImageBytes") or 0) > 0 and (media.get("bytes") or 0) > refs["maxImageBytes"]:
            raise _bad("参考图片文件超过当前模型大小限制")
    if input_.get("mask") is not None and not refs.get("maskSupported"):
        raise _bad("当前图片模型不支持蒙版编辑")
    size = profile.get("size") or {}
    size_value = (config.get("size") or "").strip()
    if size.get("parameter") != "none" and not size.get("allowCustom") and size_value != "" \
            and not defaults.contains_capability_string(size.get("values") or [], size_value):
        raise _bad("图片尺寸不在当前模型支持范围内")
    if not sourced and size.get("parameter") == "size" and size.get("allowCustom") \
            and model_name.startswith("gpt-image-2") and not defaults.contains_capability_string(size.get("values") or [], size_value):
        _validate_gpt_image2_custom_size(size_value)
    if not sourced and size.get("parameter") == "size" and size.get("allowCustom") \
            and _is_moss_image_model(model_name) and not defaults.contains_capability_string(size.get("values") or [], size_value):
        _validate_moss_image_custom_size(size_value)
    quality_cfg = profile.get("quality") or {}
    quality = (config.get("quality") or "").strip()
    if quality_cfg.get("supported") and quality != "" and quality.lower() not in ("auto", "any") \
            and not _image_quality_value_allowed(quality_cfg.get("values") or [], quality):
        raise _bad("图片质量不在当前模型支持范围内")
    _validate_image_preset_selection(profile, _quality_for_image_validation(quality, quality_cfg.get("default") or ""),
                                     _first_non_empty(size_value, size.get("default") or ""))
    count_raw = (config.get("count") or "").strip()
    try:
        count = int(count_raw)
        count_ok = True
    except ValueError:
        count, count_ok = 0, False
    if (profile.get("fixedOutputs") or 0) > 0 and (not count_ok or count != profile["fixedOutputs"]):
        raise _bad(f"当前图片模型每次固定生成 {profile['fixedOutputs']} 张")
    if count_ok and count > (profile.get("maxOutputs") or 0):
        raise _bad(f"当前图片模型单次最多生成 {profile.get('maxOutputs') or 0} 张")

# ---- 超分/去字幕能力分支 + portrait 报价（B4b，能力门包装） ----

_UPSCALE_OWNED_SOURCE = re.compile(r"^resource:[A-Za-z0-9_-]{1,128}$")


def _processing_operations(config):
    """模型所属协议声明的处理类操作（upscale / subtitleErase）。

    处理类模型由协议插件自己声明，不再靠硬编码的官方模型名判断。
    """
    from ..media import processing
    protocol = (config.get("protocol") or config.get("interfaceType") or "").strip()
    return processing.protocol_operations(protocol)


def validate_upscale_input(input_):
    # 校验失败抛普通异常（非 AppError）→ 上层按系统处理失败回 500。
    config = input_.get("config") or {}
    kind = input_.get("mode")
    upscale = input_.get("upscale")
    if kind not in ("image", "video") or not (config.get("model") or "") or upscale is None:
        raise RuntimeError("超分模型、素材类型或参数无效")
    factor = upscale.get("factor")
    if not isinstance(factor, int) or isinstance(factor, bool) or factor < 1 or factor > 4:
        raise RuntimeError("放大倍数须为 1 至 4 的整数")
    images = input_.get("referenceImages") or []
    videos = input_.get("referenceVideos") or []
    audios = input_.get("referenceAudios") or []
    if (kind == "image" and (len(images) != 1 or len(videos) != 0)) or \
            (kind == "video" and (len(videos) != 1 or len(images) != 0)) or len(audios) != 0 or input_.get("mask") is not None:
        raise RuntimeError("每个超分任务需要一个同类型素材")
    source = images if kind == "image" else videos
    media = source[0]
    if not _UPSCALE_OWNED_SOURCE.match(media.get("storageKey") or "") or (media.get("url") or "") != "" \
            or (media.get("dataUrl") or "") != "":
        raise RuntimeError("超分只能使用当前素材库中的图片或视频")
    output_format = upscale.get("outputFormat") or ""
    if output_format != "" and output_format not in ("png", "jpeg"):
        raise RuntimeError("图片输出格式须为 PNG 或 JPEG")


def validate_catalog_capability(conn, input_, data_dir=None):
    """超分/去字幕分支→校验超分输入/校验去字幕输入；
    否则 validate_configured_task + portrait 报价。超分的普通异常上抛由 handler 回 500。"""
    config = input_.get("config") if isinstance(input_.get("config"), dict) else {}
    processing_ops = _processing_operations(config)
    if input_.get("upscale") is not None:
        validate_upscale_input(input_)
        return input_
    if input_.get("subtitleErase") is not None:
        validate_subtitle_erase_input(input_)
        return input_
    if processing_ops:
        # 处理类模型（超分/去字幕）不能当生成模型用，只能走素材节点的对应入口。
        raise _bad("该模型是处理类模型，请从素材节点的 AI 超分或视频去字幕入口使用")
    input_ = validate_configured_task(conn, input_)
    # image/video/audio 校验后恒回写 config.vquality
    # （image/audio 为空串，video 为定分辨率）。POST /tasks 公开响应剥 config 故此前未暴露；创作 executionFor 暴露。
    mode = input_.get("mode")
    if mode in ("image", "video", "audio"):
        config = input_.get("config")
        if isinstance(config, dict):
            config["vquality"] = config.get("vquality") or ""
    validate_portrait_task_quote(input_, data_dir)
    return input_


_AUDIO_PROTOCOLS = ("openai-audio", "async-audio", "dashscope-token-plan-tts", "modelscope-audio")


def _validate_audio_task(conn, input_, config, modelcatalog_admission):
    """音频任务校验：接口格式、模型与配音文本必须齐备。

    未知的音频接口格式直接拒绝，不放宽到图片/视频通道；
    BYOK 渠道宽松一些，但至少要有可执行的上游地址与模型。
    """
    protocol = (config.get("protocol") or config.get("interfaceType") or "").strip()
    if protocol and protocol not in _AUDIO_PROTOCOLS:
        raise _bad("当前音频模型的接口类型不受支持，请重新选择音频模型")
    model = _first_non_empty(config.get("channelModelKey"), config.get("model") or "").strip()
    if model.startswith("models/"):
        model = model[len("models/"):]
    if not model:
        raise _bad("还没有设置音频模型")
    metadata = input_.get("metadata") or {}
    prompt = (input_.get("prompt") or "").strip()
    instructions = str(metadata.get("audioInstructions") or "").strip()
    if not prompt and not instructions:
        raise _bad("音频生成缺少配音文本")
    channel_id = (config.get("channelId") or "").strip()
    if channel_id == "":
        channel_id = modelcatalog_admission.system_channel_id_from_base_url(config.get("baseUrl") or "")
    if channel_id == "":
        if not (config.get("baseUrl") or "").strip():
            raise _bad("当前音频渠道缺少上游地址，请先配置渠道")
        return input_
    row = conn.execute(
        "SELECT * FROM channel_models WHERE channel_id = ? AND model_key = ? AND enabled = 1 AND deleted_at IS NULL LIMIT 1",
        (channel_id, model)).fetchone()
    if row is None:
        raise _bad("当前系统渠道模型未配置或已停用")
    columns = [d[0] for d in conn.execute("SELECT * FROM channel_models LIMIT 0").description]
    item = dict(zip(columns, row))
    item_protocol = (item.get("protocol") or "").strip()
    if item_protocol and item_protocol not in _AUDIO_PROTOCOLS:
        raise _bad("当前音频模型的接口类型不受支持，请重新选择音频模型")
    return input_


def validate_configured_task(conn, input_):
    """系统渠道 image/video/audio 任务校验。返回 input（vquality 可能被定分辨率改写）。"""
    from ..modelcatalog import admission as modelcatalog_admission
    mode = input_.get("mode")
    if mode not in ("image", "video", "audio"):
        return input_
    config = input_.get("config") or {}
    _reject_unsupported_image_references(input_, config)
    if mode == "audio":
        return _validate_audio_task(conn, input_, config, modelcatalog_admission)
    channel_id = (config.get("channelId") or "").strip()
    if channel_id == "":
        channel_id = modelcatalog_admission.system_channel_id_from_base_url(config.get("baseUrl") or "")
    if channel_id == "":
        # BYOK/直连：video 定分辨率（上游校验）；image 上游校验。
        if mode == "video":
            _byok_fixed_video_resolution(input_)
        return input_
    model_key = _first_non_empty(config.get("channelModelKey"), config.get("model") or "").strip()
    if model_key.startswith("models/"):
        model_key = model_key[len("models/"):]
    row = conn.execute(
        "SELECT * FROM channel_models WHERE channel_id = ? AND model_key = ? AND enabled = 1 AND deleted_at IS NULL LIMIT 1",
        (channel_id, model_key)).fetchone()
    if row is None:
        raise _bad("当前系统渠道模型未配置或已停用")
    columns = [d[0] for d in conn.execute("SELECT * FROM channel_models LIMIT 0").description]
    item = dict(zip(columns, row))
    raw = (item.get("capability_config_json") or "").strip()
    profile = None
    decode_err = False
    if raw:
        try:
            profile = parse_config(__import__("json").loads(raw))
        except ValueError:
            decode_err = True
    protocol = item.get("protocol") or ""
    model_name = _first_non_empty(item.get("provider_model_key"), item.get("model_key"))
    if mode == "image":
        if decode_err:
            raise _bad("当前图片模型能力参数无效")
        image_profile = defaults.default_image_capability_config(protocol, model_name)
        if profile is not None and profile.get("image") is not None:
            image_profile = profile["image"]
        image_profile = defaults.apply_model_specific_image_capability(image_profile, protocol, model_name)
        validate_image_task(image_profile, input_)
        return input_
    # video
    if decode_err or profile is None or profile.get("video") is None:
        raise _bad("当前视频模型尚未配置能力参数")
    from .. import modelcatalog
    try:
        normalized = modelcatalog.normalize_model_capability_config_for_model("video", protocol, model_name, profile)
    except modelcatalog.CapabilityError:
        raise _bad("当前视频模型能力参数无效")
    if normalized is None or normalized.get("video") is None:
        raise _bad("当前视频模型能力参数无效")
    video_profile = normalized["video"]
    _apply_fixed_video_resolution(input_, video_profile)
    validate_video_task(video_profile, input_)
    return input_

# ---- video 任务时校验 ----

_OPAQUE_ASSET = re.compile(r"^asset://[A-Za-z0-9_-]+$")


def _metadata_string(metadata, key):
    value = (metadata or {}).get(key)
    return value if isinstance(value, str) else ""


def _normalize_video_resolution(value):
    value = (value or "").strip()
    if value in ("", "auto", "medium", "high"):
        return "720p"
    if value == "low":
        return "480p"
    if value.lower() == "4k":
        return "2160p"
    if value.lower() == "2k":
        return "1440p"
    if value.endswith("p"):
        return value
    return value + "p"


def _is_automatic_video_resolution(value):
    return (value or "").strip().lower() in ("", "auto", "default", "medium", "high")


def _video_resolution_name_request(profile, value):
    requested = (value or "").strip().lower()
    if requested in ("", "auto", "default", "medium", "high"):
        return ""
    if profile is None:
        return ""
    resolutions = profile.get("resolutions") or []
    if not resolutions:
        return ""
    candidates = [requested, _normalize_video_resolution(requested).lower()]
    if requested == "4k":
        candidates.append("2160p")
    if requested in ("2160", "2160p"):
        candidates.append("4k")
    if requested in ("1440", "1440p"):
        candidates.append("2k")
    for supported in resolutions:
        for candidate in candidates:
            if (supported or "").strip().lower() == candidate:
                return (supported or "").strip()
    return ""


def _apply_fixed_video_resolution(input_, profile):
    resolutions = (profile or {}).get("resolutions") or []
    if profile is None or len(resolutions) != 1:
        return
    resolution = _video_resolution_name_request(profile, resolutions[0])
    if resolution != "":
        input_.setdefault("config", {})["vquality"] = resolution


def _byok_fixed_video_resolution(input_):
    config = input_.get("config") or {}
    capability_config = config.get("capabilityConfig")
    if not isinstance(capability_config, dict) or capability_config.get("video") is None:
        return
    from .. import modelcatalog
    try:
        normalized = modelcatalog.normalize_model_capability_config_for_model(
            "video", config.get("interfaceType") or "", config.get("model") or "", capability_config)
        video = normalized.get("video") if normalized else None
    except modelcatalog.CapabilityError:
        video = None
    _apply_fixed_video_resolution(input_, video if video is not None else capability_config.get("video"))


def _format_duration_bound(value):
    if value == int(value):
        return str(int(value))
    return f"{value:.1f}"


def _duration_limit_ms(seconds):
    # 这里要 half-away-from-zero 舍入（正数 floor(x+0.5)），不能用 round() 的银行家舍入。
    return int(math.floor(seconds * 1000 + 0.5))


def _video_duration_allowed(duration, seconds):
    if seconds == -1:
        return -1 in (duration.get("values") or [])
    if duration.get("selection") == "enum":
        return seconds in (duration.get("values") or [])
    from ..modelcatalog.spec import _duration_minimum
    return (float(seconds) >= _duration_minimum(duration) and seconds <= (duration.get("max") or 0)
            and (duration.get("continuous") or ((duration.get("step") or 0) > 0
                 and (seconds - (duration.get("min") or 0)) % duration["step"] == 0)))


def _video_duration_requirement(duration):
    if duration.get("selection") == "enum":
        parts, manual = [], []
        for seconds in duration.get("values") or []:
            if seconds == -1:
                parts.append("自动")
            else:
                manual.append(str(seconds))
        if manual:
            parts.append("、".join(manual) + " 秒")
        return " 或 ".join(parts) if parts else ""
    from ..modelcatalog.spec import _duration_minimum
    minimum = _duration_minimum(duration)
    maximum = float(duration.get("max") or 0)
    if maximum > 0:
        return _format_duration_bound(minimum) + "–" + _format_duration_bound(maximum) + " 秒"
    return _format_duration_bound(minimum) + " 秒以上"


def _ratio_value(value):
    parts = (value or "").strip().split(":")
    if len(parts) != 2:
        return 0
    try:
        width, height = float(parts[0]), float(parts[1])
    except ValueError:
        return 0
    if width <= 0 or height <= 0:
        return 0
    return width / height


def _video_ratio_allowed(options, value):
    value = (value or "").strip().lower().replace("×", "x")
    if defaults.contains_capability_string(options, value):
        return True
    parts = value.split("x")
    if len(parts) != 2:
        return False
    try:
        width, height = float(parts[0]), float(parts[1])
    except ValueError:
        return False
    if width <= 0 or height <= 0:
        return False
    actual = width / height
    for option in options:
        candidate = _ratio_value(option)
        if candidate > 0 and abs(candidate - actual) / candidate < 0.01:
            return True
    return False


def _video_task_operation(profile, input_):
    metadata = input_.get("metadata") or {}
    if _metadata_string(metadata, "videoDraftTaskId") != "":
        return "draft_to_final"
    operation = _metadata_string(metadata, "videoEditOperation")
    if operation != "":
        return operation
    if len(input_.get("referenceImages") or []) > 0:
        return "image_to_video"
    return profile.get("defaultOperation") or ""


def _validate_video_reference_counts(refs, input_):
    images = len(input_.get("referenceImages") or [])
    videos = len(input_.get("referenceVideos") or [])
    audios = len(input_.get("referenceAudios") or [])
    if images > (refs.get("maxImages") or 0):
        raise _bad(f"当前生成模式最多支持 {refs.get('maxImages') or 0} 张参考图")
    if videos > (refs.get("maxVideos") or 0):
        raise _bad(f"当前生成模式最多支持 {refs.get('maxVideos') or 0} 个参考视频")
    if audios > (refs.get("maxAudios") or 0):
        raise _bad(f"当前生成模式最多支持 {refs.get('maxAudios') or 0} 段参考音频")
    if images < (refs.get("minImages") or 0):
        raise _bad(f"当前生成模式至少需要 {refs.get('minImages') or 0} 张参考图")


def _format_media_byte_limit(bytes_):
    if bytes_ % (1024 * 1024) == 0:
        return f"{bytes_ // (1024 * 1024)}MB"
    return f"{bytes_} 字节"


def _validate_reference_file_bytes(kind, index, bytes_, maximum):
    if maximum <= 0 or bytes_ <= 0 or bytes_ <= maximum:
        return
    unit = "张" if kind == "图" else ("段" if kind == "音频" else "个")
    raise _bad(f"第 {index + 1} {unit}参考{kind}文件过大，当前模型单文件上限为 {_format_media_byte_limit(maximum)}；请压缩或更换后再提交")


def _reference_bound(minimum, maximum):
    if minimum <= 0:
        return "不超过 " + _format_duration_bound(maximum)
    if maximum <= 0:
        return "至少 " + _format_duration_bound(minimum)
    return _format_duration_bound(minimum) + "–" + _format_duration_bound(maximum)


def _validate_reference_geometry(kind, index, width, height, min_width, max_width, min_height, max_height,
                                 min_aspect, max_aspect, min_pixels, max_pixels):
    if width <= 0 or height <= 0:
        return
    unit = "张" if kind == "图" else "个"
    label = f"第 {index + 1} {unit}参考{kind}"
    if (min_width > 0 and width < min_width) or (max_width > 0 and width > max_width):
        raise _bad(f"{label}宽度为 {width} 像素，需要 {_reference_bound(min_width, max_width)} 像素；请调整尺寸或更换后再提交")
    if (min_height > 0 and height < min_height) or (max_height > 0 and height > max_height):
        raise _bad(f"{label}高度为 {height} 像素，需要 {_reference_bound(min_height, max_height)} 像素；请调整尺寸或更换后再提交")
    aspect = width / height
    if (min_aspect > 0 and aspect < min_aspect) or (max_aspect > 0 and aspect > max_aspect):
        raise _bad(f"{label}宽高比为 {aspect:.2f}，需要 {_reference_bound(min_aspect, max_aspect)}；请调整尺寸或更换后再提交")
    pixels = width * height
    if (min_pixels > 0 and pixels < min_pixels) or (max_pixels > 0 and pixels > max_pixels):
        raise _bad(f"{label}像素总量为 {pixels}（{width}×{height}），需要 {_reference_bound(min_pixels, max_pixels)} 像素；请调整这份素材的尺寸或更换原文件，修改生成分辨率不会改变参考素材")


def _duration_requirement(minimum, maximum):
    if minimum <= 0:
        return _format_duration_bound(maximum) + " 秒以内"
    if maximum <= 0:
        return _format_duration_bound(minimum) + " 秒以上"
    return _format_duration_bound(minimum) + "–" + _format_duration_bound(maximum) + " 秒"


def _validate_reference_duration(kind, index, duration_ms, minimum, maximum):
    if minimum <= 0 and maximum <= 0:
        return
    if duration_ms <= 0:
        raise _bad(f"第 {index + 1} 段参考{kind}的时长无法读取，请重新导入素材后再提交")
    too_short = duration_ms < _duration_limit_ms(minimum)
    if too_short or (maximum > 0 and duration_ms > _duration_limit_ms(maximum)):
        action = ("请换一段更长的" if too_short else "请裁剪或换一段更短的") + kind + "后再提交"
        raise _bad(f"第 {index + 1} 段参考{kind}时长为 {duration_ms / 1000:.2f} 秒，需要改到 {_duration_requirement(minimum, maximum)}；{action}")


def _reference_duration_is_opaque_asset(media):
    return (media.get("durationMs") or 0) == 0 and not (media.get("storageKey") or "").startswith("resource:") \
        and _OPAQUE_ASSET.match((media.get("url") or "").strip()) is not None


def _validate_reference_duration_unless_opaque(kind, index, media, minimum, maximum):
    if _reference_duration_is_opaque_asset(media):
        return
    _validate_reference_duration(kind, index, media.get("durationMs") or 0, minimum, maximum)


def _validate_video_reference_image(refs, index, media):
    _validate_reference_file_bytes("图", index, media.get("bytes") or 0, refs.get("maxImageBytes") or 0)
    _validate_reference_geometry("图", index, media.get("width") or 0, media.get("height") or 0,
                                 refs.get("minImageWidth") or 0, refs.get("maxImageWidth") or 0,
                                 refs.get("minImageHeight") or 0, refs.get("maxImageHeight") or 0,
                                 refs.get("minImageAspect") or 0, refs.get("maxImageAspect") or 0,
                                 refs.get("minImagePixels") or 0, refs.get("maxImagePixels") or 0)


def _validate_video_reference_video(refs, index, media):
    _validate_reference_duration_unless_opaque("视频", index, media,
                                               float(refs.get("minVideoDurationSeconds") or 0),
                                               float(refs.get("maxVideoDurationSeconds") or 0))
    _validate_reference_file_bytes("视频", index, media.get("bytes") or 0, refs.get("maxVideoBytes") or 0)
    if (refs.get("minVideoPixels") or 0) > 0 and ((media.get("width") or 0) <= 0 or (media.get("height") or 0) <= 0) \
            and _OPAQUE_ASSET.match((media.get("url") or "").strip()) is None:
        raise _bad(f"第 {index + 1} 个参考视频尺寸无法读取，请重新导入素材后再提交")
    _validate_reference_geometry("视频", index, media.get("width") or 0, media.get("height") or 0,
                                 refs.get("minVideoWidth") or 0, refs.get("maxVideoWidth") or 0,
                                 refs.get("minVideoHeight") or 0, refs.get("maxVideoHeight") or 0,
                                 refs.get("minVideoAspect") or 0, refs.get("maxVideoAspect") or 0,
                                 refs.get("minVideoPixels") or 0, refs.get("maxVideoPixels") or 0)


def _validate_video_reference_media(profile, input_):
    if profile is None:
        raise _bad("当前视频模型能力参数无效")
    config = input_.get("config") or {}
    metadata = input_.get("metadata") or {}
    if _video_task_operation(profile, input_) == "draft_to_final":
        if _metadata_string(metadata, "videoDraftTaskId") == "":
            raise _bad("高清成片需要关联已完成的有声样片任务 ID")
        if (input_.get("referenceImages") or input_.get("referenceVideos") or input_.get("referenceAudios")):
            raise _bad("样片转高清成片直接复用原样片设定，不能再附加参考图片、视频或音频")
        return
    profile = contract.tightened_video_capability(config, profile)
    refs = contract.video_references_for_operation(profile, _metadata_string(metadata, "videoEditOperation"))
    contract.apply_seedance_documented_video_pixel_floor(config, refs)
    if not contract.has_server_video_capability(config) and is_native_dreamina_seedance(
            config.get("interfaceType") or "", config.get("model") or "") and is_seedance25_model(config.get("model") or "") \
            and _metadata_string(metadata, "videoEditOperation") == "inpaint" and (refs.get("minVideoDurationSeconds") or 0) < 4:
        refs["minVideoDurationSeconds"] = 4
    _validate_video_reference_counts(refs, input_)
    allows_audio_only = defaults.contains_capability_string(profile.get("operations") or [], "audio_to_video")
    if not allows_audio_only and (input_.get("referenceAudios") or []) and not (input_.get("referenceImages") or []) \
            and not (input_.get("referenceVideos") or []):
        raise _bad("当前视频模型不支持只用音频生成视频，请同时添加参考图片或参考视频")
    for index, media in enumerate(input_.get("referenceImages") or []):
        _validate_video_reference_image(refs, index, media)
    total_video_ms = 0
    for index, media in enumerate(input_.get("referenceVideos") or []):
        total_video_ms += media.get("durationMs") or 0
        _validate_video_reference_video(refs, index, media)
    maximum = refs.get("maxVideoTotalDurationSeconds") or 0
    if maximum > 0 and total_video_ms > maximum * 1000:
        raise _bad(f"参考视频总时长为 {total_video_ms / 1000:.2f} 秒，当前模型最多支持 {maximum} 秒；请裁剪或减少参考视频后再提交")
    total_audio_ms = 0
    for index, media in enumerate(input_.get("referenceAudios") or []):
        _validate_reference_duration_unless_opaque("音频", index, media,
                                                   float(refs.get("minAudioDurationSeconds") or 0),
                                                   float(refs.get("maxAudioDurationSeconds") or 0))
        _validate_reference_file_bytes("音频", index, media.get("bytes") or 0, refs.get("maxAudioBytes") or 0)
        total_audio_ms += media.get("durationMs") or 0
    maximum = refs.get("maxAudioTotalDurationSeconds") or 0
    if maximum > 0 and total_audio_ms > maximum * 1000:
        raise _bad(f"参考音频总时长为 {total_audio_ms / 1000:.2f} 秒，当前模型最多支持 {maximum} 秒；请裁剪或减少参考音频后再提交")


def validate_video_task(profile, input_):
    if profile is None:
        raise _bad("当前视频模型能力参数无效")
    _validate_video_reference_media(profile, input_)
    _validate_video_task_parameters(profile, input_)


def _validate_video_task_parameters(profile, input_):
    if profile is None:
        raise _bad("当前视频模型能力参数无效")
    config = input_.get("config") or {}
    metadata = input_.get("metadata") or {}
    profile = contract.tightened_video_capability(config, profile)
    operation = _video_task_operation(profile, input_)
    if operation == "draft_to_final":
        if not defaults.contains_capability_string(profile.get("operations") or [], "draft_to_final") \
                and not (profile.get("draft") or {}).get("supported"):
            raise _bad("当前视频模型不支持样片转高清成片")
        if _metadata_string(metadata, "videoDraftTaskId") == "":
            raise _bad("高清成片需要关联已完成的有声样片任务 ID")
        res = _normalize_video_resolution(config.get("vquality"))
        if res not in ("720p", "1080p"):
            raise _bad("样片转高清成片仅支持 720p 或 1080p 分辨率")
        if (profile.get("resolutions") or []) and _video_resolution_name_request(profile, config.get("vquality")) == "":
            raise _bad("输出分辨率不在当前模型支持范围内")
        return
    duration = profile.get("duration") or {}
    from ..modelcatalog.spec import _fmt_sprint
    seconds_raw = _fmt_sprint(config.get("videoSeconds")).strip()
    if seconds_raw == "<nil>":
        seconds_raw = ""
    allowed = False
    try:
        seconds = float(seconds_raw)
        if not math.isnan(seconds) and not math.isinf(seconds):
            if duration.get("continuous"):
                from ..modelcatalog.spec import _duration_minimum
                allowed = _duration_minimum(duration) <= seconds <= float(duration.get("max") or 0)
            elif seconds == math.trunc(seconds):
                allowed = _video_duration_allowed(duration, int(seconds))
    except ValueError:
        pass
    from ..modelcatalog.spec import _video_duration_supported
    if not allowed and _video_duration_supported(profile):
        requirement = _video_duration_requirement(duration)
        if requirement == "":
            raise _bad("当前模型没有可用的输出时长，请先在模型能力里设置至少 4 秒的时长后再提交")
        raise _bad(f"输出时长为 {seconds_raw} 秒，当前模型只支持 {requirement}；请改成 {requirement} 后再提交")
    size = config.get("size") or ""
    if size != "" and not (contract.has_server_video_capability(config) and not (profile.get("ratios") or [])) \
            and not _video_ratio_allowed(profile.get("ratios") or [], size):
        raise _bad("画面比例不在当前模型支持范围内")
    if (profile.get("resolutions") or []) and not _is_automatic_video_resolution(config.get("vquality")) \
            and _video_resolution_name_request(profile, config.get("vquality")) == "":
        raise _bad("输出分辨率不在当前模型支持范围内")
    if not defaults.contains_capability_string(profile.get("operations") or [], operation):
        raise _bad("当前视频模型不支持该生成模式")
    if profile.get("operationReferences"):
        _validate_video_reference_counts(
            contract.video_references_for_operation(profile, _metadata_string(metadata, "videoEditOperation")), input_)

# ---- 去字幕（smart-erase）与 portrait 报价（B4b，待 agent 映射补齐规格/报价细节） ----

def _portrait_model(model):
    return model in ("seedance-2.0-portrait", "seedance-2.5-portrait")


def validate_subtitle_erase_input(input_):
    # 校验失败抛普通异常 → 500。
    from .. import smart_erase
    config = input_.get("config") or {}
    subtitle_erase = input_.get("subtitleErase")
    label = smart_erase.resolve_smart_erase_spec(subtitle_erase, config.get("model") or "")["prompt"]
    if input_.get("mode") != "video" or not (config.get("model") or "").strip() or subtitle_erase is None:
        raise RuntimeError(f"{label}任务参数无效")
    videos = input_.get("referenceVideos") or []
    if len(videos) != 1 or (input_.get("referenceImages") or []) or (input_.get("referenceAudios") or []) \
            or input_.get("mask") is not None:
        raise RuntimeError(f"{label}需要且仅需要一个源视频")
    source = videos[0]
    if not _UPSCALE_OWNED_SOURCE.match(source.get("storageKey") or "") or (source.get("url") or "") != "" \
            or (source.get("dataUrl") or "") != "":
        raise RuntimeError(f"{label}只能使用当前素材库中的视频")
    smart_erase.normalize_smart_erase_options(subtitle_erase)


def validate_portrait_task_quote(input_, data_dir):
    # 非 portrait 模型 → no-op；portrait 报价校验待补齐。
    config = input_.get("config") or {}
    model_id = (config.get("model") or "").strip()
    model_key = (config.get("channelModelKey") or "").strip()
    if not _portrait_model(model_id) and not _portrait_model(model_key):
        return
    _validate_portrait_quote(config, data_dir)


def _validate_portrait_quote(config, data_dir):
    # 恰好一个凭据匹配的启用渠道 + tokens 报价含归一化分辨率。
    from ..assistant import provider as assistant_provider
    unavailable = AppError(400, "真人素材版当前模型或所选分辨率报价不可用，请刷新模型列表后重新选择")
    model_id = (config.get("model") or "").strip()
    model_key = (config.get("channelModelKey") or "").strip()
    if not _portrait_model(model_id) or (model_key != "" and model_key != model_id):
        raise unavailable
    try:
        snapshot = assistant_provider.assistant_config(data_dir)
    except Exception:
        raise unavailable
    resolution = (config.get("vquality") or "").strip().lower()
    if resolution != "":
        resolution = _normalize_video_resolution(resolution)
    if resolution == "2160p":
        resolution = "4k"
    matches, quoted = 0, False
    for channel in snapshot.get("channels") or []:
        if not channel.get("enabled"):
            continue
        base, key = channel.get("baseUrl") or "", channel.get("apiKey") or ""
        if (key or "").strip() == "" \
                or (base or "").strip().rstrip("/") != (config.get("baseUrl") or "").strip().rstrip("/") \
                or key != (config.get("apiKey") or "") \
                or (channel.get("secretKey") or "") != (config.get("secretKey") or "") \
                or not _portrait_headers_equal(channel.get("headers") or [], config.get("headers") or []):
            continue
        matches += 1
        if model_id not in (channel.get("models") or []):
            continue
        for profile in channel.get("modelProfiles") or []:
            if profile.get("model") != model_id:
                continue
            pricing, valid = _normalize_catalog_video_pricing(profile.get("videoPricing"))
            if valid and pricing["mode"] == "tokens":
                quoted = resolution in pricing["rates"]
            break
    if matches != 1 or not quoted:
        raise unavailable


def _portrait_headers_equal(left, right):
    from .. import outbound
    try:
        a = outbound.normalize_outbound_headers(left)
        b = outbound.normalize_outbound_headers(right)
    except AppError:
        return False
    values = lambda headers: {h.get("name"): h.get("value") for h in headers}
    return values(a) == values(b)


def _normalize_catalog_video_pricing(raw):
    # 视频报价归一化：CNY + tokens/seconds + 分辨率 rates 校验。
    import json as _json
    if isinstance(raw, str):
        try:
            raw = _json.loads(raw)
        except ValueError:
            return None, False
    if not isinstance(raw, dict):
        return None, False
    currency, mode = raw.get("currency"), raw.get("mode")
    rates_raw = raw.get("rates")
    if currency != "CNY" or mode not in ("tokens", "seconds") or not isinstance(rates_raw, dict) or not rates_raw:
        return None, False
    rates = {}
    for resolution, rate in rates_raw.items():
        if resolution not in ("480p", "720p", "768p", "1080p", "2k", "4k") or not isinstance(rate, dict):
            return None, False
        output, ref_video = rate.get("output"), rate.get("reference_video")
        if not isinstance(output, (int, float)) or not isinstance(ref_video, (int, float)):
            return None, False
        if output <= 0 or (mode == "tokens" and ref_video <= 0) or (mode == "seconds" and ref_video != 0) \
                or math.isnan(output) or math.isinf(output) or math.isnan(ref_video) or math.isinf(ref_video):
            return None, False
        rates[resolution] = {"output": output, "reference_video": ref_video}
    result = {"currency": "CNY", "mode": mode, "rates": rates}
    invoice = raw.get("reference_invoice")
    if invoice is not None:
        if not isinstance(invoice, dict) or mode != "seconds":
            return None, False
        usd_cny, reserve = invoice.get("usd_cny"), invoice.get("reserve_usd")
        if not isinstance(usd_cny, (int, float)) or not isinstance(reserve, (int, float)) \
                or usd_cny < 5 or usd_cny > 10 or reserve <= 0 or reserve > 100 \
                or math.isnan(usd_cny) or math.isinf(usd_cny) or math.isnan(reserve) or math.isinf(reserve):
            return None, False
        result["reference_invoice"] = {"usd_cny": usd_cny, "reserve_usd": reserve}
    ref_image, free_ref = raw.get("reference_image"), raw.get("free_reference_images")
    if ref_image is not None or free_ref is not None:
        if mode != "seconds" or ref_image is None or free_ref is None \
                or not isinstance(ref_image, (int, float)) or not isinstance(free_ref, int) \
                or ref_image < 0 or math.isnan(ref_image) or math.isinf(ref_image) or free_ref < 0 or free_ref > 12:
            return None, False
        result["reference_image"], result["free_reference_images"] = ref_image, free_ref
    return result, True
