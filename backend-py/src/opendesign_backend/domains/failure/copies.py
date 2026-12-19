"""失败分类文案表与匹配器：类目、审核、参考素材、VOD 与中文兜底。"""
import html as html_lib
import json
import re
from datetime import datetime

from .base import (
    PROVIDER_CODE_CATEGORIES,
    CATEGORY_COPIES,
    REFERENCE_PREPARATION_COPIES,
    Failure,
    _ARK_POLICY_REJECTED,
    _ASPECT_RANGE,
    _AUDIO_DURATION_ERROR,
    _AUDIO_ISSUE_PERSISTED,
    _AUDIO_NUMBER_ERROR,
    _AUDIO_TOTAL_ERROR,
    _AUDIO_TOTAL_PERSISTED,
    _CREDENTIAL_HEADER,
    _DIAGNOSTIC_LOCAL_PATH,
    _DURATION_RANGE,
    _HAN,
    _HEIGHT_RANGE,
    _HTML_BODY,
    _HTTP_STATUS,
    _INFRASTRUCTURE_TEXT,
    _LOCAL_DATABASE_ERROR,
    _MALFORMED_TEXT,
    _MODERATION_CODE,
    _MODERATION_MESSAGE,
    _MODERATION_SUBJECT,
    _NETWORK_TEXT,
    _PIXEL_RANGE,
    _PROMPT_ECHO,
    _REQUEST_TOO_LARGE,
    _SECRET,
    _SIGNED_QUERY,
    _SINGLE_FILE_TOO_LARGE,
    _URL,
    _WIDTH_RANGE,
    _WRAPPED_HTTP_STATUS,
    _is_local_disk_full_message,
    _looks_like_user_facing_chinese,
    _normalize_code,
    _persisted_reference_ids,
    _sanitize_provider_code,
    _sanitize_provider_text,
    _strip_gateway_request_id_suffix,
)








_INPUT_REJECTED_CODES = {
    "content_policy_violation", "content_moderation", "moderation_input", "moderation_reference",
    "moderation_output", "sensitive_words_detected", "invalid_params", "context_too_long",
    "input_inaccessible", "input_too_large", "invalid_video_parameters", "invalid_reference_image",
    "invalid_reference_video", "invalid_reference_audio", "vod_image_invalid_params", "vod_image_invalid_media",
}


def _category_from_http_status(status):
    table = {401: "auth", 403: "permission", 402: "quota_unknown",
             404: "model_missing", 405: "model_missing", 501: "model_missing",
             408: "timeout", 504: "timeout", 524: "timeout",
             409: "invalid_params", 413: "input_too_large",
             422: "invalid_params", 400: "invalid_params", 429: "throttled",
             500: "provider_unavailable", 502: "provider_unavailable", 503: "provider_unavailable"}
    if status in table:
        return table[status], True
    if status >= 500:
        return "provider_unavailable", True
    return "unknown", status != 0


def _generic_provider_code(code):
    if _normalize_code(code) in ("", "unknown", "failed", "badrequest", "api_error", "upstream_error",
                                 "upstream_rejected", "invalid_request", "invalid_request_error",
                                 "invalid_parameter", "invalidparameter", "invalid_argument"):
        return True
    return bool(re.match(r"^\d{3}$", code or ""))


def _non_authoritative_invalid_params_code(code):
    if _normalize_code(code) in ("", "badrequest", "invalid_request_error", "invalid_parameter",
                                 "invalidparameter", "invalid_argument"):
        return True
    return bool(re.match(r"^\d{3}$", (code or "").strip()))


def _extract_explicit_http_status(raw):
    for pattern in (_HTTP_STATUS, _WRAPPED_HTTP_STATUS):
        match = pattern.search(raw or "")
        if not match:
            continue
        status = int(match.group(1))
        if 400 <= status <= 599:
            return status
    return 0


def _moderation_error_copy(code, message):
    match = _MODERATION_CODE.match((code or "").lower())
    direction, media, cause = "", "", ""
    if match:
        direction, media, cause = match.group(1), match.group(2), match.group(3) or ""
    else:
        message = (message or "").lower()
        if "prompt or reference " in message or "prompt or input " in message:
            return None, False
        if "output may contain sensitive information" in message:
            return Failure(category="moderation_output", reason="生成结果未通过内容安全审核",
                           action="请调整提示词或参考素材后重新生成"), True
        match = _MODERATION_SUBJECT.search(message)
        if not match or not _MODERATION_MESSAGE.search(message):
            return None, False
        direction, media = match.group(1), match.group(2)
        if direction == "reference":
            direction = "input"
        if "copyright restrictions" in message:
            cause = "policyviolation"
        elif "may contain real person" in message:
            cause = "privacyinformation"
        elif "counterfeit documents or credentials" in message:
            cause = "deepfake"
    labels = {"text": "输入文本", "image": "参考图片", "video": "参考视频", "audio": "参考音频"}
    category = "moderation_reference"
    if direction == "output":
        labels = {"text": "生成文字", "image": "生成图片", "video": "生成视频", "audio": "生成音频"}
        category = "moderation_output"
    elif media == "text":
        category = "moderation_input"
    label = labels.get(media, "")
    failure = Failure(category=category, reason=label + "未通过内容安全审核",
                      action="请检查并更换" + label + "后重新生成")
    if direction == "output":
        failure.action = "请调整提示词；如使用了参考素材，请检查并更换后重新生成"
    elif media == "text":
        failure.action = "请调整提示词后重新生成"
    if cause == "policyviolation":
        failure.reason = label + "未通过上游版权审核"
        if direction == "output" and media == "audio":
            failure.action = "请调整音乐或音频相关提示词；如使用了参考音频，请检查并更换后重新生成"
    elif cause == "privacyinformation":
        failure.reason = label + "未通过隐私审核"
        if direction == "input" and media in ("image", "video"):
            failure.reason = label + "疑似包含真人形象，该模型拒绝生成"
    elif cause == "deepfake":
        failure.reason = label + "未通过伪造内容审核"
    return failure, True


def _persisted_moderation_copy(text):
    for direction in ("input", "output"):
        for media in ("text", "image", "video", "audio"):
            for suffix in ("", ".PolicyViolation", ".PrivacyInformation", ".DeepFake"):
                failure, _ = _moderation_error_copy(direction + media + "SensitiveContentDetected" + suffix, "")
                if (text or "").startswith(failure.reason + "。" + failure.action + "。"):
                    return failure, True
    return None, False


def _reference_audio_copy(text, invalid_audio):
    text = _sanitize_provider_text(text)
    match = _AUDIO_DURATION_ERROR.match(text)
    if match:
        return (f"第 {match.group(1)} 段参考音频时长为 {match.group(2)} 秒",
                f"需要 {match.group(3)}–{match.group(4)} 秒；请裁剪或更换这段素材后再提交"), True
    match = _AUDIO_TOTAL_ERROR.match(text) or _AUDIO_TOTAL_PERSISTED.match(text)
    if match:
        return (f"参考音频总时长为 {match.group(1)} 秒",
                f"该模型最多支持 {match.group(2)} 秒参考音频；请裁剪或减少参考音频后再提交"), True
    label, issue = "参考音频", ""
    numbered = _AUDIO_NUMBER_ERROR.match(text)
    if numbered:
        label = "第 " + numbered.group(1) + " 段参考音频"
    persisted = _AUDIO_ISSUE_PERSISTED.match(text)
    if persisted:
        label, issue = persisted.group(1), persisted.group(2)
    elif invalid_audio or numbered:
        lower = text.lower()
        if "15 mib" in lower or "byte limit" in lower:
            issue = "文件过大"
        elif any(part in lower for part in ("duration could not be measured", "invalid", "unsupported", "readable audio track")):
            issue = "的格式或时长无法读取"
        elif any(part in lower for part in ("download", "https url", "url", "redirect")):
            issue = "无法下载"
        else:
            issue = "不符合模型要求"
    actions = {
        "无法下载": "请重新上传音频，确认素材链接可公开访问后再提交",
        "的格式或时长无法读取": "请将音频重新导出为 MP3 或 WAV，确认文件完整且含有音轨后再上传",
        "文件过大": "请压缩或更换音频，确保文件不超过模型的大小限制后再提交",
        "不符合模型要求": "请检查参考音频的时长、格式和大小，调整后再提交",
    }
    if not issue:
        return ("", ""), False
    return label + issue, actions[issue], True


def _reference_duration_copy(text):
    copy, ok = _reference_audio_copy(text, False)
    if ok:
        return copy, True
    match = re.match(r"^((?:第 \d+ 段)?(?:参考)?(?:音频|视频)(?:「[^」]*」)?)时长为 (\d+(?:\.\d+)?) 秒[，。]需要改到 ([^；;]+)[；;](.+?)。?$", text)
    if match:
        return (f"{match.group(1)}时长为 {match.group(2)} 秒",
                f"需要改到 {match.group(3)}；{match.group(4)}"), True
    match = re.match(r"^输出时长为 ([\d.]+) 秒[，。]当前模型只支持 ([^；;]+)[；;](.+?)。?$", text)
    if match:
        return (f"输出时长为 {match.group(1)} 秒",
                f"当前模型只支持 {match.group(2)}；{match.group(3)}"), True
    match = re.match(r"^第 (\d+) 段参考(音频|视频)时长为 (\d+(?:\.\d+)?) 秒[，。]需要 (\d+(?:\.\d+)?)–(\d+(?:\.\d+)?) 秒", text)
    if match:
        return (f"第 {match.group(1)} 段参考{match.group(2)}时长为 {match.group(3)} 秒",
                f"需要 {match.group(4)}–{match.group(5)} 秒；请裁剪或更换这段素材后再提交"), True
    match = re.match(r"^第 (\d+) 段参考(音频|视频)的时长无法读取", text)
    if match:
        return (f"第 {match.group(1)} 段参考{match.group(2)}的时长无法读取", "请重新导入素材后再提交"), True
    match = re.match(r"^参考素材时长不符合模型要求。请检查每段参考音频和视频，将不符合要求的素材调整为 (\d+(?:\.\d+)?)–(\d+(?:\.\d+)?) 秒", text)
    if match:
        return ("参考素材时长不符合模型要求",
                f"请检查每段参考音频和视频，将不符合要求的素材调整为 {match.group(1)}–{match.group(2)} 秒后重新提交"), True
    return ("", ""), False


def _task_constraint_copy(message):
    m = (message or "").lower()
    if "video_first_frame_ratio_unreadable" in m:
        return ("无法读取首帧图片的尺寸", "请重新上传 PNG、JPEG 或 WebP 图片后再生成"), True
    if "video_first_frame_ratio_unsupported" in m:
        return ("当前渠道无法保持这张首帧图的比例", "请将首帧调整为 1:1、4:3、3:4、9:16、16:9 或 21:9，或更换模型"), True
    if "video_first_frame_ratio_mismatch" in m:
        return ("输出比例需要与首帧一致", "请使用随首帧比例，或先调整首帧图片的尺寸"), True
    if "视频画幅仅支持" in m and "当前传入 adaptive" in m:
        return ("当前渠道暂不支持自适应画幅", "首帧生成请更换模型；文生视频请指定固定比例后再提交"), True
    if "tasktypeconstraint" not in m:
        return ("", ""), False
    if "ratio" in m and ("first-frame" in m or "first_frame" in m):
        return ("首尾帧模式的画面比例需跟随首帧", "请选择自适应比例后重新生成；如需指定比例，请改用参考生成模式"), True
    if "duration" in m:
        return ("当前任务模式不支持指定的视频时长", "编辑视频时请使用跟随原视频的时长；如需生成指定时长，请改用参考生成模式"), True
    if "ratio" in m:
        return ("当前任务模式的画面比例需跟随输入素材", "请选择自适应比例后重新生成；如需指定比例，请改用参考生成模式"), True
    return ("生成参数与当前任务模式不兼容", "请检查所选模式；首尾帧和延长需跟随素材比例，编辑还需跟随原视频时长"), True


def _persisted_task_constraint_copy(message):
    for input_text in ("video_first_frame_ratio_unreadable", "video_first_frame_ratio_unsupported",
                       "video_first_frame_ratio_mismatch", "视频画幅仅支持 当前传入 adaptive",
                       "TaskTypeConstraint ratio first-frame", "TaskTypeConstraint duration",
                       "TaskTypeConstraint ratio", "TaskTypeConstraint"):
        copy, _ = _task_constraint_copy(input_text)
        if (message or "").strip().startswith(copy[0] + "。" + copy[1]):
            return copy, True
    return ("", ""), False


def _reference_media_constraint_copy(text):
    text = (text or "").strip().split("。排查编号：", 1)[0]
    text, _ = _strip_gateway_request_id_suffix(text)
    if text.startswith("当前渠道需要在线素材链接："):
        reason, _, action = text.partition("。")
        return (reason, action), True
    if "当前模型协议要求公网素材地址" in text or "当前 JSON 视频协议的参考素材不能使用内嵌数据" in text:
        return ("当前渠道暂不支持直接使用本地素材", "请使用可访问的 HTTPS 素材链接，或选择支持本地素材的渠道"), True
    if text.startswith("当前渠道暂不支持直接使用本地素材"):
        return ("当前渠道暂不支持直接使用本地素材", "请使用可访问的 HTTPS 素材链接，或选择支持本地素材的渠道"), True
    match = re.match(r"^(当前模型(?:暂不支持参考(?:图片|图|视频|音频)|(?:最多支持|至少需要) \d+ (?:张|个|段)?参考(?:图片|图|视频|音频)|不支持仅使用参考音频))[，。](请[^\n]+?)[。.]?$", text)
    if match:
        return (match.group(1), match.group(2)), True
    match = re.match(r"^(第 \d+ 个参考视频帧率无法读取)", text)
    if match:
        return (match.group(1), "请重新导出 MP4/MOV 视频后上传，确保文件完整且包含有效的视频轨"), True
    match = re.match(r"^(第 \d+ 个参考视频平均帧率为 \d+(?:\.\d+)? FPS)[，。](?:需要 |请将参考视频重新导出为 )(\d+)–(\d+) FPS", text)
    if match:
        return (match.group(1), f"请将参考视频重新导出为 {match.group(2)}–{match.group(3)} FPS 后再提交"), True
    match = re.match(r"(?i)^(?:素材转换失败:\s*)?(?:frame rate|framerate|fps) must be between (\d+(?:\.\d+)?)\s*(?:fps)? and (\d+(?:\.\d+)?)[.\s]*$", text)
    if match:
        return ("参考视频帧率不符合要求", f"请将参考视频重新导出为 {match.group(1)}–{match.group(2)} FPS 后再提交"), True
    if text.startswith("参考视频帧率不符合要求。请将参考视频重新导出为 "):
        parts = text.split("。", 1)
        return (parts[0], parts[1]), True
    if re.match(r"(?i)^(?:(?:素材转换失败:\s*)?(?:unsupported (?:video |audio )?codec|(?:video |audio )?codec (?:is )?not supported)[.\s]*$|参考素材编码不受当前模型支持。)", text):
        return ("参考素材编码不受当前模型支持", "请将视频重新导出为常见的 H.264 MP4，音频重新导出为 MP3 或 WAV 后替换素材；只修改文件后缀无效"), True
    if re.match(r"(?i)^(?:asset (?:is )?(?:not ready|still processing)[.\s]*$|参考素材仍在处理中。)", text):
        return ("参考素材仍在处理中", "请在素材库确认处理完成后再生成，不要重复上传或反复提交"), True
    if re.match(r"(?i)^(?:asset (?:access denied|permission denied|forbidden)[.\s]*$|无权访问参考素材。)", text):
        return ("无权访问参考素材", "请使用上传该素材的账号与渠道，或重新上传原文件；检查素材权限，无需修改提示词"), True
    match = re.match(r"^(参考素材像素总量不符合模型要求)。((?:请将参考素材的宽×高调整到) \d+–\d+ 像素[^{}]*)$", text)
    if match:
        return (match.group(1), match.group(2)), True
    match = re.match(r"^(第 \d+ 个参考视频(?:无法读取|格式或地址不支持|文件过大|尺寸为 \d+×\d+|时长为 \d+(?:\.\d+)? 秒|像素总量为 \d+（\d+×\d+）))[。]([^{}]+)$", text)
    if match:
        return (match.group(1), match.group(2)), True
    match = re.match(r"^参考素材(宽度|高度|宽高比)不符合模型要求。请将(?:宽度|高度|宽高比)调整为 (\d+(?:\.\d+)?)–(\d+(?:\.\d+)?)( 像素| )后重新提交", text)
    if match:
        return (f"参考素材{match.group(1)}不符合模型要求",
                f"请将{match.group(1)}调整为 {match.group(2)}–{match.group(3)}{match.group(4)}后重新提交"), True
    match = re.match(r"^(第 \d+ 个参考视频时长为 \d+(?:\.\d+)? 秒)，需要 (\d+)–(\d+) 秒", text)
    if match:
        return (match.group(1), f"请将这段参考视频裁剪或更换为 {match.group(2)}–{match.group(3)} 秒"), True
    match = re.match(r"^第 (\d+) 个参考视频[：:]?(?:参考视频)?(?:尺寸|时长)?(?:下载失败|无法读取|无法完整读取|数据无法读取|分段读取失败|在读取期间发生变化|时长无法读取|尺寸无法读取)", text)
    if match:
        return (f"第 {match.group(1)} 个参考视频无法读取", "请检查素材链接，或重新导出 MP4/MOV 文件后导入"), True
    match = re.match(r"^第 (\d+) 个参考视频[：:]?(?:参考视频)?需使用", text)
    if match:
        return (f"第 {match.group(1)} 个参考视频格式或地址不支持", "请导入 MP4/MOV 文件，或使用可公开访问的 HTTP/HTTPS 视频链接"), True
    match = re.match(r"^第 (\d+) 个参考视频[：:]?(?:参考视频)?文件不能超过 (\d+)MB", text)
    if match:
        return (f"第 {match.group(1)} 个参考视频文件过大", f"请压缩至 {match.group(2)}MB 以内或更换素材"), True
    match = re.match(r"^(第 \d+ 个参考视频尺寸为 \d+×\d+)，需要宽高均在 (\d+)–(\d+) 像素之间", text)
    if match:
        return (match.group(1), f"请将这段参考视频的宽和高均调整到 {match.group(2)}–{match.group(3)} 像素"), True
    match = re.match(r"^(第 \d+ (?:张|个|段)参考(?:图|视频|音频)(?:宽度|高度|宽高比|时长)为 \d+(?:\.\d+)?(?: 像素| 秒)?)[，。]需要 ((?:至少|不超过) \d+(?:\.\d+)?(?: 像素| 秒)?)", text)
    if match:
        action = "请调整尺寸或更换后再提交"
        if "时长" in match.group(1):
            action = "请裁剪或更换这段素材后再提交"
        return (match.group(1), f"需要 {match.group(2)}；{action}"), True
    match = re.match(r"^第 (\d+) (张|个|段)参考(图|视频|音频)(宽度|高度)为 (\d+) 像素[，。]需要 (\d+)–(\d+) 像素", text)
    if match:
        return (f"第 {match.group(1)} {match.group(2)}参考{match.group(3)}{match.group(4)}为 {match.group(5)} 像素",
                f"需要 {match.group(6)}–{match.group(7)} 像素；请调整尺寸或更换后再提交"), True
    match = re.match(r"^第 (\d+) (张|个|段)参考(图|视频|音频)宽高比为 (\d+(?:\.\d+)?)[，。]需要 (\d+(?:\.\d+)?)–(\d+(?:\.\d+)?)", text)
    if match:
        return (f"第 {match.group(1)} {match.group(2)}参考{match.group(3)}宽高比为 {match.group(4)}",
                f"需要 {match.group(5)}–{match.group(6)}；请调整尺寸或更换后再提交"), True
    match = re.match(r"^(第 \d+ (?:张|个|段)参考(?:图|视频|音频)像素总量为 \d+（\d+×\d+）)，需要 ([^；]+) 像素", text)
    if match:
        return (match.group(1), f"需要 {match.group(2)} 像素；请调整这份素材的尺寸或更换原文件，修改生成分辨率不会改变参考素材"), True
    match = re.match(r"^(第 \d+ 个参考视频尺寸无法读取)", text)
    if match:
        return (match.group(1), "请重新导出 MP4/MOV 后导入"), True
    match = re.match(r"^第 (\d+) (张|个|段)参考(图|视频|音频)像素总量", text)
    if match:
        return (f"第 {match.group(1)} {match.group(2)}参考{match.group(3)}像素总量不符合当前模型要求", "请调整尺寸或更换后再提交"), True
    match = re.match(r"^第 (\d+) (张|个|段)参考(图|视频|音频)文件过大[，。]当前模型单文件上限为 ([^；;]+)", text)
    if match:
        return (f"第 {match.group(1)} {match.group(2)}参考{match.group(3)}文件过大",
                f"当前模型单文件上限为 {match.group(4)}；请压缩或更换后再提交"), True
    if text.startswith("整次请求的参考素材合计过大"):
        return ("整次请求的参考素材合计过大", "请减少素材后再提交"), True
    return ("", ""), False


def _outbound_policy_copy(message):
    message = (message or "").strip().split("。", 1)[0]
    if message == "不允许访问链路本地、未指定或组播地址":
        return ("模型服务地址被出站安全策略拦截",
                "该地址属于链路本地或云主机元数据网段，允许列表也不能放行。请改用回环或局域网地址"), True
    if message in ("不允许访问本机或内网地址", "不允许访问本机、内网或链路本地地址", "不允许访问保留地址或特殊用途地址"):
        return ("模型服务地址被出站安全策略拦截",
                "请检查渠道的服务地址；如需连接可信的本地或内网服务，请联系管理员仅将该主机加入允许列表后重启服务"), True
    if message == "外部服务域名解析失败":
        return ("模型服务域名解析失败",
                "请检查渠道服务地址中的域名是否正确，并确认运行 OpenDesign 的设备能够正常联网和解析该域名"), True
    return ("", ""), False


VOD_IMAGE_COPIES = {
    "capacity": ("concurrency", "图片服务当前繁忙", "请稍后再试", False),
    "rate": ("throttled", "图片服务请求过于频繁", "请稍后再试", False),
    "channel_auth": ("permission", "当前图片服务未通过授权", "请联系支持检查渠道权限后再试", False),
    "channel_config": ("permission", "当前图片服务配置有误", "请联系支持检查服务配置后再试", False),
    "input_missing": ("input_inaccessible", "参考素材不存在或已无法访问", "请检查并更换参考素材后重新生成", False),
    "invalid_params": ("invalid_params", "图片生成参数不符合要求", "请检查模型、尺寸、格式和数量后再试", False),
    "invalid_media": ("invalid_params", "参考素材格式不受当前模型支持", "请转换图片格式后更换参考素材", False),
    "duplicate": ("submission_uncertain", "检测到已有相同的图片任务", "请先查看原任务结果，不要重复提交", True),
    "create_unknown": ("submission_uncertain", "尚未确认图片任务是否创建成功", "请联系支持核对原任务，不要重复提交", True),
    "task_internal": ("async_failed", "图片任务因模型服务内部错误而失败", "请保留排查信息并联系支持核对结果，再决定是否重新生成", False),
    "task_failed": ("async_failed", "模型未能完成这次图片生成", "请保留排查信息并联系支持核对原因，再决定是否重新生成", False),
    "task_timeout": ("timeout", "图片任务执行超时", "请联系支持查询原任务结果，不要立即重新生成", True),
    "cancelled": ("cancelled", "图片任务已取消", "如仍需生成，请确认后重新提交", False),
    "query_failed": ("submission_uncertain", "暂时无法查询图片任务结果", "请稍后查看原任务，不要重复提交", True),
    "query_rejected": ("submission_uncertain", "原图片任务查询被服务拒绝", "请联系支持修复查询，不要重复提交", True),
    "query_missing": ("submission_uncertain", "暂时无法找到原图片任务", "请联系支持核对任务记录，不要重复提交", True),
    "query_auth": ("submission_uncertain", "图片服务暂时无权查询原任务", "请联系支持检查渠道权限并恢复查询，不要重复提交", True),
    "unknown": ("submission_uncertain", "图片任务结果尚未确认", "请先查看原任务或联系支持核对，不要重复提交", True),
    "partial": ("partial_success", "部分图片已生成，任务未全部完成", "请联系支持取回图片，再决定是否补做", True),
    "results_missing": ("results_missing", "图片任务已结束，但未返回可用图片", "请联系支持核对原任务，不要重复提交", True),
    "download_failed": ("download_failed", "图片已生成，但下载失败", "请联系支持取回原图片，不要重新生成", True),
    "request_large": ("input_too_large", "图片请求的数据量超过服务上限", "请减少参考素材或压缩图片后再试", False),
    "unsupported": ("model_missing", "当前图片服务不支持这次请求", "请联系支持检查模型、接口和地域设置", False),
    "response_large": ("submission_uncertain", "图片服务返回的数据超过接口上限", "请联系支持取回结果，不要重复提交", True),
    "source_busy": ("input_inaccessible", "图片任务所需资源正在被占用", "请确认参考素材可用后再试", False),
    "dry_run": ("invalid_params", "本次为服务检查，未执行图片生成", "请联系支持检查渠道配置后再试", False),
    "moderation": ("moderation_input", "提示词或参考素材未通过内容安全审核", "请调整提示词或参考素材后重新生成", False),
}


VOD_IMAGE_STAGE_CODES = {
    "create": {
        "FailedOperation": "create_unknown", "FailedOperation.InvalidVodUser": "channel_config",
        "InternalError": "create_unknown", "InvalidParameter": "invalid_params",
        "InvalidParameterValue.FileId": "input_missing",
        "InvalidParameterValue.SessionContextTooLong": "channel_config",
        "InvalidParameterValue.SessionId": "duplicate",
        "InvalidParameterValue.SessionIdTooLong": "channel_config",
        "InvalidParameterValue.SubAppId": "channel_config",
        "LimitExceeded.Quota": "capacity", "UnauthorizedOperation": "channel_auth",
        "ActionOffline": "unsupported", "AuthFailure": "channel_auth",
        "AuthFailure.InvalidAuthorization": "channel_auth", "AuthFailure.InvalidSecretId": "channel_auth",
        "AuthFailure.MFAFailure": "channel_auth", "AuthFailure.SecretIdNotFound": "channel_auth",
        "AuthFailure.SignatureExpire": "channel_auth", "AuthFailure.SignatureFailure": "channel_auth",
        "AuthFailure.TokenFailure": "channel_auth", "AuthFailure.UnauthorizedOperation": "channel_auth",
        "DryRunOperation": "dry_run", "InvalidAction": "unsupported",
        "InvalidParameterValue": "invalid_params", "InvalidRequest": "invalid_params",
        "IpInBlacklist": "channel_auth", "IpNotInWhitelist": "channel_auth",
        "LimitExceeded": "capacity", "MissingParameter": "invalid_params",
        "NoSuchProduct": "unsupported", "NoSuchVersion": "unsupported",
        "RequestLimitExceeded": "rate",
        "RequestLimitExceeded.GlobalRegionUinLimitExceeded": "rate",
        "RequestLimitExceeded.IPLimitExceeded": "rate",
        "RequestLimitExceeded.UinLimitExceeded": "rate",
        "RequestSizeLimitExceeded": "request_large", "ResourceInUse": "source_busy",
        "ResourceInsufficient": "capacity", "ResourceNotFound": "input_missing",
        "ResourceUnavailable": "capacity", "ResponseSizeLimitExceeded": "response_large",
        "ServiceUnavailable": "capacity", "UnknownParameter": "invalid_params",
        "UnsupportedOperation": "unsupported", "UnsupportedProtocol": "unsupported",
        "UnsupportedRegion": "unsupported",
        "InvalidParameter.VoilationContent": "moderation",
        "InvalidParameter.ViolationContent": "moderation",
        "ContentModerationFailed": "moderation",
    },
    "task": {
        "RequestLimitExceeded": "capacity",
        "InvalidParameter.VoilationContent": "moderation",
        "InvalidParameter.ViolationContent": "moderation",
        "InvalidParameterValue": "invalid_params", "FailedOperation": "capacity",
        "InternalError": "task_internal", "InvalidParameter": "invalid_params",
        "InvalidParameter.MediaFormat": "invalid_media", "ContentModerationFailed": "moderation",
        "ResourceInsufficient": "capacity", "ModelGenerateFailed": "task_failed",
        "ResourceNotFound": "input_missing", "OperationCanceled": "cancelled",
        "TaskTimeout": "task_timeout",
    },
}


def _generic_vod_code(code):
    code = _normalize_code(code)
    return _generic_provider_code(code) or code in ("bad_response", "bad_response_body")


def _vod_image_error_copy(code, text):
    code = code or ""
    text = text or ""
    if code == "access_denied" and text.startswith("你的请求触发了上游内容安全策略，类别：内容安全"):
        copy = VOD_IMAGE_COPIES["moderation"]
        return Failure(category=copy[0], reason=copy[1], action=copy[2], uncertain=copy[3], from_code=True), True
    key = ""
    if code.startswith("vod_image_"):
        key = code[len("vod_image_"):]
    provider_code = code
    if key not in VOD_IMAGE_COPIES:
        key = ""
        for candidate, copy in VOD_IMAGE_COPIES.items():
            if text.startswith(copy[1] + "。" + copy[2] + "。") and \
                    (_generic_vod_code(code) or code == copy[0] or (code == "image_result_unknown" and copy[3])):
                key = candidate
                break
    if not key:
        if not _generic_vod_code(code):
            return None, False
        stage = "create"
        rest = text.strip()
        if rest.startswith("VOD image task failed ["):
            stage = "task"
            rest = rest[len("VOD image task failed ["):]
            value, sep, _ = rest.partition("]:")
            if not sep:
                return None, False
            provider_code = value
        elif rest.startswith("VOD "):
            value, sep, _ = rest[len("VOD "):].partition(":")
            if not sep or any(ch in value for ch in " []"):
                return None, False
            provider_code = value
        else:
            return None, False
        key = VOD_IMAGE_STAGE_CODES[stage].get(provider_code, "")
        if stage == "task" and provider_code in ("", "ModelGenerateFailed") and \
                any(part in text.lower() for part in ("rejected by the safety system",
                                                      "rejected as a result of our safety system",
                                                      "rejected as a result of the safety system")):
            key = "moderation"
        if not key:
            key = "task_failed" if stage == "task" else "create_unknown"
    copy = VOD_IMAGE_COPIES.get(key)
    if not copy:
        return None, False
    return Failure(category=copy[0], reason=copy[1], action=copy[2], uncertain=copy[3],
                   provider_code=_sanitize_provider_code(provider_code), structured=True, from_code=True), True


def _contains_content_safety(normalized):
    if any(part in normalized for part in (
            "rejected by the safety system", "rejected as a result of our safety system",
            "rejected as a result of the safety system", "contentmoderationfailed",
            "invalidparameter.voilationcontent", "invalidparameter.violationcontent", "上游内容安全策略")):
        return True
    if any(part in normalized for part in (
            "sensitive_words_detected", "content policy", "content safety", "safety policy",
            "data inspection", "prohibited_content", "内容安全审核", "内容审核未通过")):
        return True
    if "moderation" in normalized or ("blocked by" in normalized and any(
            part in normalized for part in ("safety", "policy", "content"))):
        return True
    if "safety" in normalized and any(part in normalized for part in ("blocked", "violat", "filter")):
        return True
    return False


def _moderation_category_from_message(normalized):
    if ("output" in normalized and any(part in normalized for part in ("image", "video", "result"))) \
            or "生成结果" in normalized:
        return "moderation_output"
    if any(part in normalized for part in ("reference image", "input image", "参考图", "参考图片")):
        return "moderation_reference"
    return "moderation_input"


def _category_from_provider_message(raw):
    normalized = _PROMPT_ECHO.sub("", (raw or "").strip()).lower()
    _, ok = _task_constraint_copy(normalized)
    if ok:
        return "invalid_params", True
    if not normalized:
        return "", False
    failure, ok = _moderation_error_copy("", normalized)
    if ok:
        return failure.category, True
    if any(pattern.search(normalized) for pattern in
           (_DURATION_RANGE, _WIDTH_RANGE, _HEIGHT_RANGE, _ASPECT_RANGE, _PIXEL_RANGE)):
        return "invalid_params", True
    if _REQUEST_TOO_LARGE.search(normalized) or _SINGLE_FILE_TOO_LARGE.search(normalized) \
            or normalized.startswith("整次请求的数据量超过接口上限"):
        return "input_too_large", True
    if ("thinking" in normalized and "tool_choice" in normalized) \
            or ("reasoning" in normalized and "tool_choice" in normalized) \
            or ("tool_choice" in normalized and ("not support" in normalized or "unsupported" in normalized)):
        return "invalid_params", True
    if _contains_content_safety(normalized):
        return _moderation_category_from_message(normalized), True
    if "insufficient_quota" in normalized or ((any(part in normalized for part in ("quota", "balance", "额度", "余额", "欠费")))
                                              and "rate" not in normalized):
        if any(part in normalized for part in ("arrearage", "billing_hard_limit", "供应商")):
            return "quota_upstream", True
        return "quota_unknown", True
    if any(part in normalized for part in ("rate limit", "too many requests", "throttl", "频繁")):
        return "throttled", True
    if any(part in normalized for part in ("context length", "maximum context", "too many tokens", "max_tokens")) \
            or ("长度" in normalized and ("最大" in normalized or "超出" in normalized)):
        return "context_too_long", True
    if any(part in normalized for part in ("model_not_found", "model not found", "模型不存在", "模型或模型接口不存在",
                                           "405 method not allowed", "method not allowed", "http 405", "status 405")) \
            or ("does not exist" in normalized and "model" in normalized):
        return "model_missing", True
    if any(part in normalized for part in ("invalid api key", "incorrect api key", "authentication", "unauthorized", "鉴权失败")):
        return "auth", True
    if "permission" in normalized and any(part in normalized for part in ("denied", "model", "access")):
        return "permission", True
    if any(part in normalized for part in ("url error", "failed to download", "cannot fetch", "invalid image url", "无法读取")):
        return "input_inaccessible", True
    if any(part in normalized for part in ("too large", "payload too large", "file size", "过大")):
        return "input_too_large", True
    if any(part in normalized for part in ("invalid", "parameter", "argument", "请检查模型和参数")):
        return "invalid_params", True
    return "", False


def _is_network_text(value):
    return bool(_NETWORK_TEXT.search(value or ""))


def _is_download_text(value):
    value = value or ""
    return "视频结果下载失败" in value or ("下载失败" in value and "结果" in value)


def _is_cancelled_text(value):
    value = value or ""
    return "任务已取消" in value or "请求已取消" in value or "context canceled" in value.lower()


def _is_results_missing_text(value):
    value = value or ""
    return any(part in value for part in ("没有返回图片", "没有返回视频", "没有可用结果", "接口没有返回"))


def _is_malformed_text(value):
    return bool(_MALFORMED_TEXT.search(value or ""))


def _match_persisted_category(text):
    if text.startswith("当前账号额度不足"):
        return "quota_user"
    if text.startswith("提示词或参考素材未通过内容安全审核"):
        return "moderation_input"
    if text.startswith("视频时长不符合模型要求"):
        return "invalid_params"
    for category, (reason, _) in CATEGORY_COPIES.items():
        if category != "unknown" and text.startswith(reason):
            return category
    if "真人形象" in text:
        return "moderation_reference"
    if "不支持强制工具调用" in text:
        return "invalid_params"
    if "可能仍在服务端执行" in text or "请勿立即重试" in text:
        return "timeout"
    return "unknown"


def _user_facing_chinese_copy(raw):
    trimmed = (raw or "").strip()
    if not trimmed or _HTML_BODY.match(trimmed) or any(ch in trimmed for ch in "{}<>"):
        return ("", ""), False
    if any(pattern.search(trimmed) for pattern in
           (_URL, _SIGNED_QUERY, _CREDENTIAL_HEADER, _SECRET, _PROMPT_ECHO, _DIAGNOSTIC_LOCAL_PATH)):
        return ("", ""), False
    if _LOCAL_DATABASE_ERROR.search(trimmed) or _is_local_disk_full_message(trimmed) \
            or _INFRASTRUCTURE_TEXT.search(trimmed):
        return ("", ""), False
    _, policy = _outbound_policy_copy(trimmed)
    if policy:
        return ("", ""), False
    trimmed = trimmed.split("。排查编号：", 1)[0]
    trimmed, _ = _strip_gateway_request_id_suffix(trimmed)
    clean = _sanitize_provider_text(trimmed)
    if not clean or "[已隐藏]" in clean or "[路径已隐藏]" in clean or not _looks_like_user_facing_chinese(clean):
        return ("", ""), False
    clean = clean.rstrip("。").strip()
    if clean in ("", "请求失败", "操作失败", "生成失败", "任务失败", "已停止", "调用失败", "未知错误",
                 "参数错误", "请求参数错误", "参数无效", "无效参数", "模型服务请求失败"):
        return ("", ""), False
    unknown_reason, unknown_action = CATEGORY_COPIES["unknown"]
    if clean == unknown_reason + "。" + unknown_action:
        return ("", ""), False
    if _is_network_text(clean) or _is_download_text(clean) or _is_cancelled_text(clean) or _is_results_missing_text(clean):
        return ("", ""), False
    han_count = len(_HAN.findall(clean))
    if han_count < 6 and not any(ch in clean for ch in "。，；："):
        return ("", ""), False
    reason, sep, action = clean.partition("。")
    if sep and action.strip():
        return (reason.strip(), action.strip()), True
    for separator in ("，请", "；请"):
        left, sep, right = clean.partition(separator)
        if sep and left.strip():
            return (left.strip(), "请" + right.strip()), True
    return (clean, ""), True


def _is_actionable_parameter_copy(copy):
    reason, action = copy[0].strip(), copy[1].strip()
    for prefix in ("请稍后", "请查看", "请先查询", "请联系支持", "请重试", "点击「"):
        if action.startswith(prefix):
            return False
    for generic in ("生成失败", "请求失败", "操作失败", "任务失败", "调用失败", "模型服务请求失败",
                    "暂时不可用", "服务繁忙", "系统繁忙", "频率", "频繁", "限流", "并发"):
        if generic in reason:
            return False
    if not any(subject in reason for subject in (
            "模型", "参考", "素材", "图片", "视频", "音频", "首帧", "尾帧", "首尾帧", "文件",
            "参数", "尺寸", "分辨率", "比例", "时长", "帧率", "编码", "格式", "提示词", "无法识别")):
        return False
    for verb in ("调整", "减少", "更换", "裁剪", "重新导出", "上传", "移除", "修改", "缩短", "压缩",
                 "图片用", "视频用", "音频用"):
        if verb in action:
            return True
    if not action:
        for keyword in ("不支持", "仅支持", "只支持", "最多支持", "至少需要", "无法识别文件"):
            if keyword in reason:
                return True
    return False


def _persisted_reference_preparation_failure(raw):
    text = (raw or "").strip()
    request_id, task_id = _persisted_reference_ids(text)
    for code, (reason, action) in REFERENCE_PREPARATION_COPIES.items():
        failure = Failure(category="provider_unavailable", provider_code=code, reason=reason,
                          action=action, request_id=request_id, task_id=task_id, from_code=True)
        message = failure.user_message()
        if text == message or text == message.rstrip("。"):
            return failure, True
    return None, False


def _trust_provider_message_status(status):
    if 200 <= status < 300:
        return True
    return status in (400, 402, 409, 413, 422, 429, 451)


def is_input_rejected_code(code):
    code = (code or "").strip()
    if not code:
        return False
    if code.startswith("SAFETY.INPUT."):
        return True
    lower = code.lower()
    return lower in _INPUT_REJECTED_CODES or bool(_ARK_POLICY_REJECTED.match(lower))
