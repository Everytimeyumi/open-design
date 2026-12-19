"""智能擦除（视频去字幕/去水印/隐私打码）选项规格与归一化。

擦除规格解析的标签映射 + 选项三分支校验 + 区域校验/clamp。
所有校验失败都抛 RuntimeError（不是 AppError），由路由统一按 500 系统处理失败上抛。
"""
import math

_SPECS = {
    "subtitle": {"eraseType": "subtitle", "managedOperation": "subtitle_erase",
                 "defaultModel": "video-subtitle-erase", "prompt": "视频去字幕", "activeStage": "正在消除视频字幕"},
    "watermark": {"eraseType": "watermark", "managedOperation": "watermark_erase",
                  "defaultModel": "video-watermark-erase", "prompt": "视频去水印", "activeStage": "正在消除视频水印"},
    "privacy": {"eraseType": "privacy", "managedOperation": "privacy_protect",
                "defaultModel": "video-privacy-protect", "prompt": "视频隐私打码", "activeStage": "正在进行隐私打码"},
}
_ERASE_TYPES = ("subtitle", "watermark", "privacy")
_ERASE_METHODS = ("auto", "custom")
_SUBTITLE_MODELS = ("standard", "area", "mega")
_WATERMARK_MODELS = ("advanced", "basic")
_PRIVACY_MODELS = ("blur", "mosaic")
_PRIVACY_TARGETS = ("face", "plate")
_SUBTITLE_LANGS = ("zh_en", "multi")
_SUBTITLE_FORMATS = ("srt", "vtt")
_TRANSLATE_LANGS = ("zh", "en", "ja", "ko", "fr", "es", "it", "de", "tr", "ru", "pt", "vi", "id", "ms", "th", "ar", "hi")
_MAX_COORD = 0.9999


def _trim_lower(value):
    return (value or "").strip().lower() if isinstance(value, str) else ""


def _non_empty(value):
    return isinstance(value, str) and value.strip() != ""


def resolve_smart_erase_spec(opts, model_name):
    if isinstance(opts, dict):
        spec = _SPECS.get(_trim_lower(opts.get("eraseType")))
        if spec is not None:
            return spec
    model = (model_name or "").strip()
    if model == "video-watermark-erase":
        return _SPECS["watermark"]
    if model == "video-privacy-protect":
        return _SPECS["privacy"]
    return _SPECS["subtitle"]


def _validate_region(region, required):
    if region is None:
        if required:
            raise RuntimeError("框选区域模式必须指定区域坐标")
        return
    x, y, w, h = region.get("x"), region.get("y"), region.get("width"), region.get("height")
    if x is None or y is None or w is None or h is None:
        raise RuntimeError("擦除区域坐标不完整")
    for v in (x, y, w, h):
        if not isinstance(v, (int, float)) or math.isnan(v) or math.isinf(v):
            raise RuntimeError("擦除区域坐标无效")
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x >= _MAX_COORD or y >= _MAX_COORD or x + w > 1.000001 or y + h > 1.000001:
        raise RuntimeError("擦除区域超出视频画面范围")


def _round_half_away(value):
    return math.floor(value + 0.5) if value >= 0 else math.ceil(value - 0.5)


def _clamp_region(region):
    if region is None:
        return None
    x, y, w, h = region.get("x"), region.get("y"), region.get("width"), region.get("height")
    if x is None or y is None or w is None or h is None:
        return None
    x = max(0, min(x, _MAX_COORD - 0.0001))
    y = max(0, min(y, _MAX_COORD - 0.0001))
    if x + w > _MAX_COORD:
        w = _round_half_away((_MAX_COORD - x) * 1_000_000) / 1_000_000
    if y + h > _MAX_COORD:
        h = _round_half_away((_MAX_COORD - y) * 1_000_000) / 1_000_000
    return {"x": x, "y": y, "width": w, "height": h}


def normalize_smart_erase_options(raw):
    raw = raw if isinstance(raw, dict) else {}
    erase_type = _trim_lower(raw.get("eraseType"))
    if erase_type != "" and erase_type not in _ERASE_TYPES:
        raise RuntimeError("智能擦除类型仅支持去字幕、去水印或隐私打码")
    region = raw.get("region")
    if erase_type == "watermark":
        if _non_empty(raw.get("subtitleModel")) or raw.get("ocrExtract") or raw.get("translate") \
                or _non_empty(raw.get("privacyModel")) or (raw.get("privacyTargets") or []):
            raise RuntimeError("去水印模式不支持字幕或隐私打码参数")
        method = _trim_lower(raw.get("eraseMethod")) or "auto"
        if method not in _ERASE_METHODS:
            raise RuntimeError("去水印方式仅支持自动识别或框选区域")
        wm_model = _trim_lower(raw.get("watermarkModel")) or "advanced"
        if wm_model not in _WATERMARK_MODELS:
            raise RuntimeError("去水印模型仅支持高级版或基础版")
        _validate_region(region, method == "custom")
        return {"eraseType": "watermark", "eraseMethod": method, "watermarkModel": wm_model,
                "region": _clamp_region(region) if method == "custom" else None}
    if erase_type == "privacy":
        if _non_empty(raw.get("eraseMethod")) or region is not None or _non_empty(raw.get("subtitleModel")) \
                or _non_empty(raw.get("watermarkModel")) or raw.get("ocrExtract") or raw.get("translate"):
            raise RuntimeError("隐私打码模式仅支持全画面自动识别，不支持手绘框选或字幕参数")
        priv_model = _trim_lower(raw.get("privacyModel")) or "blur"
        if priv_model not in _PRIVACY_MODELS:
            raise RuntimeError("隐私打码样式仅支持高斯模糊或马赛克")
        targets, seen = [], set()
        for item in raw.get("privacyTargets") or []:
            norm = _trim_lower(item)
            if norm == "license_plate":
                norm = "plate"
            if norm not in _PRIVACY_TARGETS:
                raise RuntimeError("隐私保护目标仅支持人脸或车牌")
            if norm not in seen:
                seen.add(norm)
                targets.append(norm)
        if not targets:
            targets = list(_PRIVACY_TARGETS)
        return {"eraseType": "privacy", "privacyModel": priv_model, "privacyTargets": targets}
    # default / subtitle
    if _non_empty(raw.get("watermarkModel")) or _non_empty(raw.get("privacyModel")) or (raw.get("privacyTargets") or []):
        raise RuntimeError("去字幕模式不支持水印或隐私打码参数")
    sm = _trim_lower(raw.get("subtitleModel")) or "standard"
    if sm not in _SUBTITLE_MODELS:
        raise RuntimeError("字幕样式仅支持标准无痕、花字增强或大模型精擦")
    m = _trim_lower(raw.get("eraseMethod")) or "auto"
    if m not in _ERASE_METHODS:
        raise RuntimeError("去字幕方式仅支持自动识别或框选区域")
    if sm == "mega":
        if m != "auto" or region is not None or raw.get("ocrExtract") or raw.get("translate") \
                or _non_empty(raw.get("subtitleLang")) or _non_empty(raw.get("subtitleFormat")) \
                or _non_empty(raw.get("translateDstLang")) or raw.get("subtitleEmbedId") is not None:
            raise RuntimeError("大模型精擦仅支持全画面自动识别，暂不支持框选区域或字幕提取翻译")
        return {"eraseType": erase_type, "eraseMethod": "auto", "subtitleModel": "mega"}
    _validate_region(region, m == "custom")
    ocr = bool(raw.get("ocrExtract")) or bool(raw.get("translate"))
    if ocr and m != "auto":
        raise RuntimeError("字幕提取与翻译仅在自动识别模式下可用")
    out = {"eraseType": erase_type, "eraseMethod": m, "subtitleModel": sm,
           "region": _clamp_region(region) if m == "custom" else None}
    if not ocr:
        if _non_empty(raw.get("subtitleLang")) or _non_empty(raw.get("subtitleFormat")) \
                or _non_empty(raw.get("translateDstLang")) or raw.get("subtitleEmbedId") is not None \
                or raw.get("useOriginalPos") is not None or raw.get("useOriginalSize") is not None:
            raise RuntimeError("请先开启字幕提取或翻译选项")
        return out
    sub_lang = _trim_lower(raw.get("subtitleLang")) or "zh_en"
    if sub_lang not in _SUBTITLE_LANGS:
        raise RuntimeError("源字幕语种仅支持中英混合或多语种自动识别")
    sub_fmt = _trim_lower(raw.get("subtitleFormat")) or "srt"
    if sub_fmt not in _SUBTITLE_FORMATS:
        raise RuntimeError("字幕导出格式仅支持 SRT 或 VTT")
    out["ocrExtract"] = True
    out["subtitleLang"] = sub_lang
    out["subtitleFormat"] = sub_fmt
    if not raw.get("translate"):
        if _non_empty(raw.get("translateDstLang")) or raw.get("subtitleEmbedId") is not None \
                or raw.get("useOriginalPos") is not None or raw.get("useOriginalSize") is not None:
            raise RuntimeError("目标翻译语种与压制模板需要先开启字幕翻译")
        return out
    dst_lang = _trim_lower(raw.get("translateDstLang")) or "en"
    if dst_lang not in _TRANSLATE_LANGS:
        raise RuntimeError("不支持该目标翻译语种")
    out["translate"] = True
    out["translateDstLang"] = dst_lang
    if raw.get("subtitleEmbedId") is not None:
        if raw["subtitleEmbedId"] <= 0:
            raise RuntimeError("字幕压制模板 ID 必须为正整数")
        out["subtitleEmbedId"] = raw["subtitleEmbedId"]
    if (raw.get("useOriginalPos") is not None or raw.get("useOriginalSize") is not None) and out.get("subtitleEmbedId") is None:
        raise RuntimeError("保留原字幕位置或字号需要先填写字幕压制模板 ID")
    out["useOriginalPos"] = raw.get("useOriginalPos")
    out["useOriginalSize"] = raw.get("useOriginalSize")
    return out