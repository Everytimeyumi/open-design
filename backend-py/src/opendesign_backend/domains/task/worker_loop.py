"""task worker 循环核心。

process_next_task：claim_next_task 领取→按类型 dispatch（canvas_image→
execute_image_task）→完成。config_resolver(task)→上游配置。并发槽位/续租循环/
恢复/视频轮询调度随 B8 worker 层完整化。
"""
from ..task import runtime as task_runtime
from ..task import worker as task_worker
from ..task import processing_worker as task_processing_worker
from ..projects import _tx
from ..protocol.builtin import (MODELSCOPE_AUDIO_PROTOCOL, MODELSCOPE_IMAGE_PROTOCOL,
                                MODELSCOPE_VIDEO_PROTOCOL, TOKEN_PLAN_IMAGE_PROTOCOL,
                                TOKEN_PLAN_VIDEO_PROTOCOL, apply_token_plan_protocol,
                                processing_adapter)
from ...runtime.dbutil import _db_now

_RETIRED_MANAGED_MSG = "官方算力通道已下线，请改用你自己的模型渠道"
_PROCESSING_OPERATIONS = ("media.upscale", "media.upscale.topaz", "media.video.subtitle_erase",
                          "subtitle_erase", "watermark_erase", "privacy_protect")


def _fail_task(conn, task, message, stage, reason):
    from ..failure.runtime import failure_columns
    from ..operations.errors import internal_error
    message, error_code, diagnostics = failure_columns(internal_error(reason, message), stage)
    with _tx(conn):
        conn.execute("UPDATE tasks SET status = 'failed', stage = ?, progress = 100, "
                     "error = ?, error_code = ?, failure_diagnostics = ?, completed_at = ?, "
                     "lease_owner = '', lease_expires_at = NULL, updated_at = ? "
                     "WHERE id = ? AND user_id = ? AND status = 'running'",
                     (stage, message, error_code, diagnostics, _db_now(), _db_now(), task["id"], task["user_id"]))
    return {"taskId": task["id"], "failed": True, "reason": reason}


def _task_media_capability(task_type):
    if task_type in ("canvas_image", "image"):
        return "image"
    if task_type == "canvas_video" or task_type.startswith("video_"):
        return "video"
    if task_type == "canvas_audio":
        return "audio"
    return ""


async def process_next_task(conn, data_dir, owner, config_resolver, lease_seconds=45):
    task = task_runtime.claim_next_task(conn, owner, lease_seconds)
    if task is None:
        return None
    task_type = task["type"]
    config = apply_token_plan_protocol(config_resolver(task), _task_media_capability(task_type))
    operation = (task.get("operation") or "").strip()
    protocol = (config.get("protocol") or config.get("interfaceType") or "").strip()
    processing_task = operation in _PROCESSING_OPERATIONS
    if processing_adapter(protocol) is not None:
        # 处理类协议（超分/去字幕）走自己的执行链路：请求体与产物字段由协议适配器决定。
        result = await task_processing_worker.execute_processing_task(
            conn, task["user_id"], task["id"], config, data_dir)
    elif processing_task:
        # 历史任务：官方算力通道已下线，处理类任务只走用户自己的处理协议。
        return _fail_task(conn, task, _RETIRED_MANAGED_MSG, "官方算力通道已下线", "managed_channel_retired")
    elif task_type == "canvas_audio":
        # 音频有自己的执行链路，不能落进超分/去字幕的托管媒体分支。
        if protocol == MODELSCOPE_AUDIO_PROTOCOL:
            result = await task_worker.execute_modelscope_audio_task(conn, task["user_id"], task["id"], config, data_dir)
        else:
            result = await task_worker.execute_audio_task(conn, task["user_id"], task["id"], config, data_dir)
    elif task_type == "canvas_video" and protocol == TOKEN_PLAN_VIDEO_PROTOCOL:
        # 阿里云 Token Plan 视频走用户渠道的原生异步协议，不进托管媒体分支。
        result = await task_worker.execute_token_plan_video_task(conn, task["user_id"], task["id"], config, data_dir)
    elif task_type == "canvas_video" and protocol == MODELSCOPE_VIDEO_PROTOCOL:
        # ModelScope 视频同样是渠道原生异步任务，落进托管媒体分支会被当成超分任务。
        result = await task_worker.execute_modelscope_video_task(conn, task["user_id"], task["id"], config, data_dir)
    elif task_type == "canvas_video" or task_type.startswith("video_"):
        # 官方托管媒体服务已下线，通用视频协议执行器尚未在本地版落地：明确报错而不是静默回落。
        return _fail_task(conn, task, "当前渠道的视频协议在本地版尚未适配，请改用已支持的渠道",
                          "视频协议未适配", "protocol_not_adapted")
    elif task_type in ("canvas_image", "image"):
        if protocol == MODELSCOPE_IMAGE_PROTOCOL:
            result = await task_worker.execute_async_image_task(conn, task["user_id"], task["id"], config, data_dir)
        elif protocol == TOKEN_PLAN_IMAGE_PROTOCOL:
            result = await task_worker.execute_token_plan_image_task(conn, task["user_id"], task["id"], config, data_dir)
        else:
            result = await task_worker.execute_image_task(conn, task["user_id"], task["id"], config, data_dir)
    elif task_type in ("canvas_text", "text"):
        result = await task_worker.execute_text_task(conn, task["user_id"], task["id"], data_dir)
    else:
        message = f"不支持的任务类型：{task_type}"
        with _tx(conn):
            from ..failure.runtime import failure_columns
            message, error_code, diagnostics = failure_columns(
                Exception(message), "任务类型不支持")
            conn.execute("UPDATE tasks SET status = 'failed', stage = '任务类型不支持', progress = 100, "
                         "error = ?, error_code = ?, failure_diagnostics = ?, completed_at = ?, "
                         "lease_owner = '', lease_expires_at = NULL, updated_at = ? "
                         "WHERE id = ? AND user_id = ? AND status = 'running'",
                         (message, error_code, diagnostics, _db_now(), _db_now(), task["id"], task["user_id"]))
        return {"taskId": task["id"], "failed": True, "reason": "unsupported_type"}
    return {"taskId": task["id"], "result": result}


async def run_worker_loop(conn, data_dir, owner, config_resolver, lease_seconds=45, max_iterations=None):
    iterations = 0
    while max_iterations is None or iterations < max_iterations:
        outcome = await process_next_task(conn, data_dir, owner, config_resolver, lease_seconds)
        iterations += 1
        if outcome is None:
            break
    return iterations