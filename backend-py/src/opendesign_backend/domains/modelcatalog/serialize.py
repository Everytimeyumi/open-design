"""modelcatalog 能力配置解析/投影：用户 JSON↔全字段内部 dict↔省略空值的输出。

内部 dict 用 None 表示未设置的可选值、[] 表示空集合、0 表示零值；序列化时按各字段的
可选性省略空值（投影规则勿随意改动）；比对以解析后的字典相等为准，与键顺序无关。
"""
from .defaults import _VIDEO_REF_ZERO, video_refs

_REF_ALWAYS = ("promptMaxChars", "promptMaxUtf16Units", "minImages", "maxImages", "maxImageBytes",
               "maxVideos", "maxVideoBytes", "maxVideoDurationSeconds", "maxAudios", "maxAudioBytes",
               "maxAudioDurationSeconds")
_REF_OMIT = ("minImageWidth", "maxImageWidth", "minImageHeight", "maxImageHeight", "minImageAspect",
             "maxImageAspect", "minImagePixels", "maxImagePixels", "minVideoDurationSeconds",
             "maxVideoTotalDurationSeconds", "minVideoWidth", "maxVideoWidth", "minVideoHeight",
             "maxVideoHeight", "minVideoAspect", "maxVideoAspect", "minVideoPixels", "maxVideoPixels",
             "minAudioDurationSeconds", "maxAudioTotalDurationSeconds")


def _slice(value):
    return None if value is None else list(value)


def parse_text_refs(raw):
    raw = raw or {}
    return {k: raw.get(k, 0) for k in ("promptMaxChars", "maxImages", "maxImageBytes", "maxVideos", "maxVideoBytes")}


def parse_text(raw):
    if raw is None:
        return None
    return {"streaming": raw.get("streaming"), "thinking": raw.get("thinking"),
            "references": parse_text_refs(raw.get("references"))}


def parse_bool(raw):
    raw = raw or {}
    return {"supported": raw.get("supported", False), "default": raw.get("default", False)}


def parse_image_size(raw):
    raw = raw or {}
    presets = raw.get("presets")
    return {"parameter": raw.get("parameter", ""), "values": raw.get("values"),
            "default": raw.get("default", ""), "allowCustom": raw.get("allowCustom", False),
            "presets": None if presets is None else [dict(p) for p in presets]}


def parse_image(raw):
    if raw is None:
        return None
    return {
        "references": {k: (raw.get("references") or {}).get(k, 0 if k != "maskSupported" else False)
                       for k in ("promptMaxChars", "maxImages", "maxImageBytes", "maskSupported")},
        "size": parse_image_size(raw.get("size")),
        "quality": {"supported": (raw.get("quality") or {}).get("supported", False),
                    "values": (raw.get("quality") or {}).get("values"),
                    "default": (raw.get("quality") or {}).get("default", "")},
        "transparentBackground": parse_bool(raw.get("transparentBackground")),
        "sequentialGeneration": parse_bool(raw.get("sequentialGeneration")),
        "responseFormat": {"supported": (raw.get("responseFormat") or {}).get("supported", False),
                           "value": (raw.get("responseFormat") or {}).get("value", "")},
        "outputFormat": {"supported": (raw.get("outputFormat") or {}).get("supported", False)},
        "maxOutputs": raw.get("maxOutputs", 0),
        "generationOutputs": raw.get("generationOutputs"),
        "fixedOutputs": raw.get("fixedOutputs", 0),
    }


def parse_video_refs(raw):
    raw = raw or {}
    refs = dict(_VIDEO_REF_ZERO)
    for k in refs:
        if k in raw:
            refs[k] = raw[k]
    return refs


def parse_video_duration(raw):
    raw = raw or {}
    return {"selection": raw.get("selection", ""), "min": raw.get("min", 0), "max": raw.get("max", 0),
            "step": raw.get("step", 0), "fractionalMin": raw.get("fractionalMin", 0.0),
            "continuous": raw.get("continuous", False), "values": raw.get("values"), "default": raw.get("default", 0)}


def parse_op_refs(raw):
    if raw is None:
        return None
    out = {}
    for op, counts in raw.items():
        counts = counts or {}
        out[op] = {k: counts.get(k) for k in ("minImages", "maxImages", "maxVideos", "maxAudios")}
    return out


def parse_video(raw):
    if raw is None:
        return None
    return {
        "references": parse_video_refs(raw.get("references")),
        "operationReferences": parse_op_refs(raw.get("operationReferences")),
        "duration": parse_video_duration(raw.get("duration")),
        "durationSupported": raw.get("durationSupported"),
        "ratios": raw.get("ratios"), "defaultRatio": raw.get("defaultRatio", ""),
        "resolutions": raw.get("resolutions"), "defaultResolution": raw.get("defaultResolution", ""),
        "generateAudio": parse_bool(raw.get("generateAudio")), "watermark": parse_bool(raw.get("watermark")),
        "draft": parse_bool(raw.get("draft")), "returnLastFrame": parse_bool(raw.get("returnLastFrame")),
        "operations": raw.get("operations"), "defaultOperation": raw.get("defaultOperation", ""),
        "taskTypeConstraints": raw.get("taskTypeConstraints", False), "middleFrame": raw.get("middleFrame"),
    }


def parse_config(raw):
    if raw is None:
        return None
    return {"version": raw.get("version", 0), "text": parse_text(raw.get("text")),
            "image": parse_image(raw.get("image")), "video": parse_video(raw.get("video"))}


def m_text(t):
    out = {"references": dict(t["references"])}
    if t["streaming"] is not None:
        out["streaming"] = t["streaming"]
    if t["thinking"] is not None:
        out["thinking"] = t["thinking"]
    return out


def m_image_size(s):
    out = {"parameter": s["parameter"], "values": _slice(s["values"]), "default": s["default"],
           "allowCustom": s["allowCustom"]}
    if s["presets"]:
        out["presets"] = [{"tier": p["tier"], "ratio": p["ratio"], "size": p["size"],
                           "width": p["width"], "height": p["height"]} for p in s["presets"]]
    return out


def m_image(i):
    out = {
        "references": dict(i["references"]), "size": m_image_size(i["size"]),
        "quality": {"supported": i["quality"]["supported"], "values": _slice(i["quality"]["values"]),
                    "default": i["quality"]["default"]},
        "transparentBackground": dict(i["transparentBackground"]),
        "sequentialGeneration": dict(i["sequentialGeneration"]),
        "responseFormat": {"supported": i["responseFormat"]["supported"]},
        "outputFormat": dict(i["outputFormat"]), "maxOutputs": i["maxOutputs"],
    }
    if i["responseFormat"]["value"]:
        out["responseFormat"]["value"] = i["responseFormat"]["value"]
    if i["generationOutputs"]:
        out["generationOutputs"] = list(i["generationOutputs"])
    if i["fixedOutputs"]:
        out["fixedOutputs"] = i["fixedOutputs"]
    return out


def m_video_refs(r):
    out = {k: r[k] for k in _REF_ALWAYS}
    for k in _REF_OMIT:
        if r[k]:
            out[k] = r[k]
    return out


def m_video_duration(d):
    out = {"selection": d["selection"], "default": d["default"]}
    for k in ("min", "max", "step", "fractionalMin"):
        if d[k]:
            out[k] = d[k]
    if d["continuous"]:
        out["continuous"] = True
    if d["values"]:
        out["values"] = list(d["values"])
    return out


def m_video(v):
    out = {
        "references": m_video_refs(v["references"]), "duration": m_video_duration(v["duration"]),
        "ratios": _slice(v["ratios"]), "defaultRatio": v["defaultRatio"],
        "resolutions": _slice(v["resolutions"]), "defaultResolution": v["defaultResolution"],
        "generateAudio": dict(v["generateAudio"]), "watermark": dict(v["watermark"]),
        "draft": dict(v["draft"]), "returnLastFrame": dict(v["returnLastFrame"]),
        "operations": _slice(v["operations"]), "defaultOperation": v["defaultOperation"],
    }
    if v["operationReferences"]:
        out["operationReferences"] = {op: {k: val for k, val in entry.items() if val is not None}
                                      for op, entry in v["operationReferences"].items()}
    if v["durationSupported"] is not None:
        out["durationSupported"] = v["durationSupported"]
    if v["taskTypeConstraints"]:
        out["taskTypeConstraints"] = True
    if v["middleFrame"] is not None:
        out["middleFrame"] = v["middleFrame"]
    return out


def m_config(c):
    out = {"version": c["version"]}
    if c["text"] is not None:
        out["text"] = m_text(c["text"])
    if c["image"] is not None:
        out["image"] = m_image(c["image"])
    if c["video"] is not None:
        out["video"] = m_video(c["video"])
    return out