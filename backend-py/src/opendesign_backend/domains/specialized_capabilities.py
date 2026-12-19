"""专用创作能力目录（AI 超分 / 视频去字幕）。

这两个能力不再绑定官方算力：可用模型来自用户自己的渠道——协议声明了对应处理
操作（operations）的模型才会出现在入口里。这里只把渠道模型整理成界面要的形状，
具体解析见 domains/media/processing.py。
"""

_SUBTITLE_ERASE_OPTIONS = {
    "eraseTypes": ["subtitle"],
    "eraseMethods": ["auto", "custom"],
    "subtitleModels": ["standard"],
    "subtitleLangs": ["zh_en", "multi"],
    "subtitleFormats": ["srt", "vtt"],
    "translateDstLangs": [],
    "watermarkModels": [],
    "privacyModels": [],
    "privacyTargets": [],
    "maxVideoDurationMs": 600000,
    "cloudProcessing": True,
}


def _processing_models(data_dir, operation):
    if not data_dir:
        return []
    from .media import processing
    try:
        entries = processing.list_processing_models(data_dir, operation)
    except Exception:
        return []
    models = []
    for entry in entries:
        item = dict(entry)
        item["available"] = bool(entry.get("hasKey"))
        item.pop("hasKey", None)
        models.append(item)
    return models


def media_upscale_capabilities(data_dir=None):
    return {"modes": [], "models": _processing_models(data_dir, "upscale"),
            "cloudProcessing": True, "maxVideoDurationMs": 300000}


def video_subtitle_erase_capabilities(data_dir=None):
    models = _processing_models(data_dir, "subtitleErase")
    return {**_SUBTITLE_ERASE_OPTIONS, "models": models, "available": bool(models)}
