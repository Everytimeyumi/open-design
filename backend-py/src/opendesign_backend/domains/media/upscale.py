"""AI 超分：按「渠道 + 模型」执行（不再绑定官方算力）。

超分模型来自用户自己的渠道：协议声明了 operations=["upscale"] 的模型才会出现在
超分入口（见 domains/media/processing.py）。素材必须是素材库里的素材；公开链接
可以直接用，本地图片会转成内联 data URI 交给上游，本地视频需要可公开访问的链接。
"""
import math

from ...kernel.errors import AppError
from . import processing

UPSCALE_OPERATION = "media.upscale"        # 任务操作名：前端按它识别超分任务
UPSCALE_PROTOCOL_OPERATION = "upscale"     # 协议声明的处理操作


def _scale_value(req):
    scale = req.get("scale")
    try:
        scale = float(scale)
    except (TypeError, ValueError):
        scale = float("nan")
    if math.isnan(scale) or math.isinf(scale) or scale < 1 or scale > 4 or scale != math.trunc(scale):
        raise AppError(400, "请选择 1–4 倍整数倍率", reason="invalid_argument")
    return int(scale)


def _resource(conn, user_id, req):
    from .. import resources
    resource_id = (req.get("resourceId") or "").strip()
    row = resources._resource_for_user(conn, user_id, resource_id) if resource_id else None
    if row is None:
        raise AppError(400, "输入素材不存在或未就绪", reason="invalid_argument")
    res = resources._resource_json(row)
    if res["status"] != "ready":
        raise AppError(400, "输入素材不存在或未就绪", reason="invalid_argument")
    return res


def _kind_of_resource(res):
    kind = (res.get("kind") or "").strip().lower()
    mime = (res.get("mimeType") or "").strip().lower()
    if kind == "video" or mime.startswith("video/"):
        return "video"
    return "image"


def _source_url(req, kind):
    """超分素材的公开链接：提交时只带公开链接；本地图片在执行时读回字节内联。

    本地视频体量太大，内联不现实，必须由用户提供可公开访问的链接。
    """
    url = (req.get("sourceUrl") or "").strip()
    if url.startswith("https://"):
        return url
    if kind == "image":
        return ""
    raise AppError(400, "当前处理渠道需要可公开访问的视频链接，请先为该视频提供在线链接",
                   reason="source_media_requires_url")


def _media_entry(res):
    return {"storageKey": "resource:" + res["id"], "mimeType": res["mimeType"],
            "width": res["width"], "height": res["height"], "durationMs": res["durationMs"]}


async def estimate(conn, user_id, req, data_dir, client=None, allow_http_test=False, uploader=None):
    """超分参数预览：只算输出分辨率，不做费用预估（用户自己的渠道自行计费）。"""
    resolved = processing.resolve_processing_model(
        data_dir, req.get("channelId"), req.get("model"), UPSCALE_PROTOCOL_OPERATION)
    kind = resolved["mediaType"]
    scale = _scale_value(req)
    res = _resource(conn, user_id, req)
    return {"mediaType": kind,
            "source": {"width": res["width"], "height": res["height"], "durationMs": res["durationMs"]},
            "output": {"width": int(round(res["width"] * scale)), "height": int(round(res["height"] * scale)),
                       "durationMs": res["durationMs"]},
            "cloudProcessing": True}


async def create(conn, user_id, req, data_dir, client=None, allow_http_test=False, uploader=None):
    from ..task import admission as task_admission
    if not (req.get("clientOperationId") or "").strip():
        raise AppError(400, "缺少本次确认的操作 ID", reason="invalid_argument")
    resolved = processing.resolve_processing_model(
        data_dir, req.get("channelId"), req.get("model"), UPSCALE_PROTOCOL_OPERATION)
    kind = resolved["mediaType"]
    scale = _scale_value(req)
    res = _resource(conn, user_id, req)
    source = _source_url(req, kind)
    payload = {"mode": kind,
               "config": {"model": resolved["model"],
                          "baseUrl": resolved["baseUrl"], "apiKey": resolved["apiKey"],
                          "protocol": resolved["protocol"], "interfaceType": resolved["protocol"]},
               "upscale": {"factor": scale, "outputFormat": (req.get("outputFormat") or "").strip()},
               "sourceURL": source, "mediaType": kind,
               "metadata": {"clientOperationId": req.get("clientOperationId"), "nodeId": req.get("nodeId") or "",
                            "source": "canvas", "operation": UPSCALE_OPERATION,
                            "channelId": resolved["channelId"], "channelName": resolved["channelName"]}}
    media = [_media_entry(res)]
    if kind == "image":
        payload["referenceImages"] = media
    else:
        payload["referenceVideos"] = media
    return task_admission.admit(conn, user_id, {
        "type": "canvas_" + kind, "operation": UPSCALE_OPERATION, "prompt": "AI 超分",
        "model": resolved["model"], "provider": resolved["channelId"], "input": payload,
        "projectId": req.get("projectId") or ""}, data_dir)


async def recover(conn, user_id, task_id, data_dir):
    """超分任务的人工恢复：按上游回执查一次状态，成功就补回结果。"""
    from ..task import processing_worker
    from ..task import reads as task_reads
    task = task_reads._full_task_row(conn, user_id, task_id)
    if task is None:
        raise AppError(404, "任务不存在", reason="not_found")
    if not is_upscale(task):
        raise AppError(400, "此任务不是超分任务", reason="invalid_argument")
    return await processing_worker.recover_processing_task(conn, user_id, task_id, data_dir)


def is_upscale(task):
    return (task.get("operation") or "").strip() == UPSCALE_OPERATION
