"""视频去字幕：按「渠道 + 模型」执行（不再绑定官方算力）。

去字幕模型来自用户自己的渠道：协议声明了 operations=["subtitleErase"] 的模型才会
出现在去字幕入口（见 domains/media/processing.py）。上游只能读公开视频链接，
所以本地素材必须由用户先提供可公开访问的地址。
"""
from ..kernel.errors import AppError
from .media import processing

SUBTITLE_ERASE_OPERATION = "media.video.subtitle_erase"   # 任务操作名：前端按它识别去字幕任务
SUBTITLE_ERASE_PROTOCOL_OPERATION = "subtitleErase"         # 协议声明的处理操作


def _resource(conn, user_id, req):
    from . import resources
    resource_id = (req.get("resourceId") or "").strip()
    row = resources._resource_for_user(conn, user_id, resource_id) if resource_id else None
    if row is None:
        raise AppError(400, "输入视频不存在或未就绪", reason="invalid_argument")
    res = resources._resource_json(row)
    if res["status"] != "ready":
        raise AppError(400, "输入视频不存在或未就绪", reason="invalid_argument")
    kind = (res.get("kind") or "").lower()
    mime = (res.get("mimeType") or "").lower()
    if kind != "video" and not mime.startswith("video/"):
        raise AppError(400, "视频智能擦除仅支持视频素材", reason="invalid_argument")
    return res


def _source_url(req):
    url = (req.get("sourceUrl") or "").strip()
    if not url.startswith("https://"):
        raise AppError(400, "当前处理渠道需要可公开访问的视频链接，请先为该视频提供在线链接",
                       reason="source_media_requires_url")
    return url


def _options(req):
    from . import smart_erase
    opts = smart_erase.normalize_smart_erase_options(req.get("options") or req)
    erase_type = (opts.get("eraseType") or "subtitle").strip().lower()
    if erase_type != "subtitle":
        raise AppError(400, "当前渠道只支持视频去字幕", reason="invalid_argument")
    opts["eraseType"] = "subtitle"
    version = (req.get("modelVersion") or opts.get("modelVersion") or "").strip()
    if version != "":
        opts["modelVersion"] = version
    return opts


def _media_entry(res):
    return {"storageKey": "resource:" + res["id"], "mimeType": res["mimeType"],
            "width": res["width"], "height": res["height"], "durationMs": res["durationMs"]}


async def estimate(conn, user_id, req, data_dir, client=None, allow_http_test=False, uploader=None):
    """去字幕参数预览：只报素材尺寸，不做费用预估（用户自己的渠道自行计费）。"""
    resolved = processing.resolve_processing_model(
        data_dir, req.get("channelId"), req.get("model"), SUBTITLE_ERASE_PROTOCOL_OPERATION)
    res = _resource(conn, user_id, req)
    return {"mediaType": "video",
            "source": {"width": res["width"], "height": res["height"], "durationMs": res["durationMs"]},
            "cloudProcessing": True}


async def create(conn, user_id, req, data_dir, client=None, allow_http_test=False, uploader=None):
    from .task import admission as task_admission
    if not (req.get("clientOperationId") or "").strip():
        raise AppError(400, "缺少本次确认的操作 ID", reason="invalid_argument")
    resolved = processing.resolve_processing_model(
        data_dir, req.get("channelId"), req.get("model"), SUBTITLE_ERASE_PROTOCOL_OPERATION)
    opts = _options(req)
    res = _resource(conn, user_id, req)
    source = _source_url(req)
    payload = {"mode": "video", "prompt": "视频去字幕",
               "config": {"model": resolved["model"],
                          "baseUrl": resolved["baseUrl"], "apiKey": resolved["apiKey"],
                          "protocol": resolved["protocol"], "interfaceType": resolved["protocol"]},
               "subtitleErase": opts, "sourceURL": source, "mediaType": "video",
               "referenceVideos": [_media_entry(res)],
               "metadata": {"clientOperationId": req.get("clientOperationId"), "nodeId": req.get("nodeId") or "",
                            "source": "canvas", "operation": SUBTITLE_ERASE_OPERATION,
                            "channelId": resolved["channelId"], "channelName": resolved["channelName"]}}
    return task_admission.admit(conn, user_id, {
        "type": "canvas_video", "operation": SUBTITLE_ERASE_OPERATION, "prompt": "视频去字幕",
        "model": resolved["model"], "provider": resolved["channelId"], "input": payload,
        "projectId": req.get("projectId") or ""}, data_dir)


async def recover(conn, user_id, task_id, data_dir):
    """去字幕任务的人工恢复：按上游回执查一次状态，成功就补回结果。"""
    from .task import processing_worker
    from .task import reads as task_reads
    task = task_reads._full_task_row(conn, user_id, task_id)
    if task is None:
        raise AppError(404, "任务不存在", reason="not_found")
    if not is_subtitle_erase(task):
        raise AppError(400, "此任务不是视频处理任务", reason="invalid_argument")
    return await processing_worker.recover_processing_task(conn, user_id, task_id, data_dir)


def is_subtitle_erase(task):
    return (task.get("operation") or "").strip() == SUBTITLE_ERASE_OPERATION
