"""网关 video_capabilities 归一化（视频能力路径）。

输入为已 json.loads 的 Python 对象（缺失传 None），返回 (normalized_dict|None, ok)。
仅覆盖目录视频能力归一化及其私有辅助。
"""
import math

_INT64_MIN, _INT64_MAX = -(2 ** 63), 2 ** 63 - 1
_MAX_INT32 = 2 ** 31 - 1

_REF_INT_BOUNDS = {
    "promptMaxChars": (0, 1000000), "promptMaxUtf16Units": (0, 1000000),
    "minImages": (0, 100), "maxImages": (0, 100), "maxVideos": (0, 100), "maxAudios": (0, 100),
    "maxVideoDurationSeconds": (0, _MAX_INT32), "minVideoDurationSeconds": (0, _MAX_INT32),
    "maxAudioDurationSeconds": (0, _MAX_INT32), "maxAudioTotalDurationSeconds": (0, _MAX_INT32),
    "maxVideoTotalDurationSeconds": (0, _MAX_INT32),
    "minImageWidth": (0, _MAX_INT32), "maxImageWidth": (0, _MAX_INT32),
    "minImageHeight": (0, _MAX_INT32), "maxImageHeight": (0, _MAX_INT32),
    "minVideoWidth": (0, _MAX_INT32), "maxVideoWidth": (0, _MAX_INT32),
    "minVideoHeight": (0, _MAX_INT32), "maxVideoHeight": (0, _MAX_INT32),
}
_REF_INT64 = ["maxImageBytes", "maxVideoBytes", "maxAudioBytes", "minImagePixels",
              "maxImagePixels", "minVideoPixels", "maxVideoPixels"]
_REF_FLOAT = ["minImageAspect", "maxImageAspect", "minVideoAspect", "maxVideoAspect",
              "minAudioDurationSeconds"]


def _finite_float(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0, False
    number = float(value)
    if math.isnan(number) or math.isinf(number):
        return 0.0, False
    return number, True


def _whole_int(value):
    number, ok = _finite_float(value)
    if not ok or number != math.trunc(number) or number < _INT64_MIN or number > _INT64_MAX:
        return 0, False
    return int(number), True


def _int_field(obj, key):
    if key not in obj:
        return 0, False, True
    value, ok = _whole_int(obj[key])
    return value, True, ok


def _int64_field(obj, key):
    if key not in obj:
        return 0, False, True
    value, ok = _whole_int(obj[key])
    return value, True, ok


def _float_field(obj, key):
    if key not in obj:
        return 0.0, False, True
    value, ok = _finite_float(obj[key])
    return value, True, ok


def _present_int(obj, key):
    value = obj.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return value, True
    return 0, False


def _present_float(obj, key):
    value = obj.get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value), True
    return 0.0, False


def _object(obj, key):
    child = obj.get(key)
    return child, isinstance(child, dict)


def _string(value):
    if isinstance(value, str):
        return value.strip(), True
    return "", False


def _string_list(value, allow_empty):
    if not isinstance(value, list):
        return None, False
    result, seen = [], set()
    for item in value:
        text, ok = _string(item)
        if not ok:
            return None, False
        if text == "" or text in seen:
            continue
        seen.add(text)
        result.append(text)
    if not allow_empty and not result:
        return None, False
    return result, True


def _boolean_config(obj, key):
    child, ok = _object(obj, key)
    if not ok:
        return None, False
    supported, default = child.get("supported"), child.get("default")
    if not isinstance(supported, bool) or not isinstance(default, bool):
        return None, False
    return {"supported": supported, "default": default}, True


def _numbers_finite(value):
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(_numbers_finite(child) for child in value.values())
    if isinstance(value, list):
        return all(_numbers_finite(child) for child in value)
    return True


def _normalize_references(source):
    refs = {}
    for key, (low, high) in _REF_INT_BOUNDS.items():
        value, present, ok = _int_field(source, key)
        if not ok:
            return None, False
        if not present:
            continue
        if value < low or value > high:
            return None, False
        refs[key] = value
    for key in _REF_INT64:
        value, present, ok = _int64_field(source, key)
        if not ok:
            return None, False
        if not present:
            continue
        if value < 0:
            return None, False
        refs[key] = value
    for key in _REF_FLOAT:
        value, present, ok = _float_field(source, key)
        if not ok:
            return None, False
        if not present:
            continue
        if value < 0:
            return None, False
        refs[key] = value
    min_images, has_min = _present_int(refs, "minImages")
    max_images, has_max = _present_int(refs, "maxImages")
    if has_min and has_max and min_images > max_images:
        return None, False
    min_video, has_min_video = _present_int(refs, "minVideoDurationSeconds")
    max_video, has_max_video = _present_int(refs, "maxVideoDurationSeconds")
    if has_min_video and has_max_video and max_video > 0 and min_video > max_video:
        return None, False
    min_audio, has_min_audio = _present_float(refs, "minAudioDurationSeconds")
    max_audio, has_max_audio = _present_int(refs, "maxAudioDurationSeconds")
    if has_min_audio and has_max_audio and max_audio > 0 and min_audio > float(max_audio):
        return None, False
    return refs, True


def _normalize_duration(source):
    selection, ok = _string(source.get("selection"))
    if not ok or selection not in ("range", "enum"):
        return None, False
    default, present, ok = _int_field(source, "default")
    if not ok or not present:
        return None, False
    duration = {"selection": selection, "default": default}
    continuous = False
    if "continuous" in source:
        raw = source["continuous"]
        if not isinstance(raw, bool):
            return None, False
        continuous = raw
        duration["continuous"] = continuous
    if selection == "range":
        minimum, has_min, ok = _int_field(source, "min")
        if not ok or not has_min:
            return None, False
        maximum, has_max, ok = _int_field(source, "max")
        if not ok or not has_max:
            return None, False
        step, has_step, ok = _int_field(source, "step")
        if not ok or not has_step:
            return None, False
        if (minimum < 1 or maximum < minimum or maximum > 3600 or step < 1
                or default < minimum or default > maximum
                or (not continuous and (default - minimum) % step != 0)):
            return None, False
        duration["min"], duration["max"], duration["step"] = minimum, maximum, step
        if "fractionalMin" in source:
            fractional, ok = _float_field(source, "fractionalMin")
            if not ok or not continuous or fractional <= 0 or fractional > float(minimum):
                return None, False
            duration["fractionalMin"] = fractional
    else:
        raw_values = source.get("values")
        if not isinstance(raw_values, list) or not (1 <= len(raw_values) <= 100):
            return None, False
        values, seen = [], set()
        for raw in raw_values:
            value, ok = _whole_int(raw)
            if not ok or (value < 1 and value != -1) or value > 3600 or value in seen:
                return None, False
            seen.add(value)
            values.append(value)
        if default not in seen:
            return None, False
        duration["values"] = values
    return duration, True


def normalize_catalog_video_capability(raw):
    if not isinstance(raw, dict) or not _numbers_finite(raw):
        return None, False
    references, ok = _object(raw, "references")
    if not ok:
        return None, False
    duration, ok = _object(raw, "duration")
    if not ok:
        return None, False
    generate_audio, ok = _boolean_config(raw, "generateAudio")
    if not ok:
        return None, False
    watermark, ok = _boolean_config(raw, "watermark")
    if not ok:
        return None, False
    ratios, ok = _string_list(raw.get("ratios"), True)
    if not ok:
        return None, False
    resolutions, ok = _string_list(raw.get("resolutions"), True)
    if not ok:
        return None, False
    operations, ok = _string_list(raw.get("operations"), False)
    if not ok or not operations:
        return None, False
    default_ratio, ok = _string(raw.get("defaultRatio"))
    if not ok:
        return None, False
    default_resolution, ok = _string(raw.get("defaultResolution"))
    if not ok:
        return None, False
    default_operation, ok = _string(raw.get("defaultOperation"))
    if not ok or default_operation == "" or default_operation not in operations:
        return None, False
    if not ratios:
        if default_ratio != "":
            return None, False
    elif default_ratio == "" or default_ratio not in ratios:
        return None, False
    if not resolutions:
        if default_resolution != "":
            return None, False
    elif default_resolution == "" or default_resolution not in resolutions:
        return None, False
    normalized_duration, ok = _normalize_duration(duration)
    if not ok:
        return None, False
    normalized_refs, ok = _normalize_references(references)
    if not ok:
        return None, False
    video = {
        "references": normalized_refs, "duration": normalized_duration,
        "ratios": ratios, "defaultRatio": default_ratio,
        "resolutions": resolutions, "defaultResolution": default_resolution,
        "generateAudio": generate_audio, "watermark": watermark,
        "operations": operations, "defaultOperation": default_operation,
    }
    if "operationReferences" in raw:
        by_operation = raw["operationReferences"]
        if not isinstance(by_operation, dict):
            return None, False
        normalized = {}
        for operation, limits in by_operation.items():
            if not isinstance(limits, dict) or operation not in operations:
                return None, False
            counts = {}
            for key in ("minImages", "maxImages", "maxVideos", "maxAudios"):
                count, present, valid = _int_field(limits, key)
                if not valid or (present and (count < 0 or count > 100)):
                    return None, False
                if present:
                    counts[key] = count
            minimum, _ = _present_int(normalized_refs, "minImages")
            maximum, _ = _present_int(normalized_refs, "maxImages")
            if "minImages" in counts:
                minimum = counts["minImages"]
            if "maxImages" in counts:
                maximum = counts["maxImages"]
            if minimum > maximum:
                return None, False
            normalized[operation] = counts
        video["operationReferences"] = normalized
    for key in ("durationSupported", "taskTypeConstraints", "middleFrame"):
        if key in raw:
            enabled = raw[key]
            if not isinstance(enabled, bool):
                return None, False
            video[key] = enabled
    if "draft" in raw:
        draft, ok = _boolean_config(raw, "draft")
        if not ok:
            return None, False
        video["draft"] = draft
        if draft["supported"] is True and "draft_to_final" not in operations:
            operations.append("draft_to_final")
            video["operations"] = operations
    if "returnLastFrame" in raw:
        return_last_frame, ok = _boolean_config(raw, "returnLastFrame")
        if not ok:
            return None, False
        video["returnLastFrame"] = return_last_frame
    return video, True
