"""深度动作捕捉任务创建与输入准备。

本地 executor；组件下载在 worker 异步（create 响应=queued 任务投影）。复用 timeline_tasks._admit_specialized。
"""
from ..kernel.errors import AppError
from .timeline_tasks import _admit_specialized, _with_client_operation

_KIND = {"type": "depth_capture", "prompt": "深度动作捕捉", "provider": "local",
         "model": "video-depth-anything-small", "stage": "检查深度处理组件", "progress": 0}
_PROFILE = "vda-small-mps-standard-v1"


def create_depth_capture_task(conn, user_id, req, trace_id="", request_id=""):
    resource_id = (req.get("resourceId") or "").strip()
    if not resource_id:
        raise AppError(400, "必须指定待处理视频", reason="invalid_argument")
    cur = conn.execute("SELECT mime_type FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                       (resource_id, user_id))
    row = cur.fetchone()
    if row is None:
        raise AppError(400, "无法读取待处理视频，可能已被删除", reason="invalid_argument")
    if not (row[0] or "").startswith("video/"):
        raise AppError(400, "深度动作捕捉仅支持视频资源", reason="invalid_argument")
    input_ = {"resourceId": resource_id, "profile": _PROFILE}
    node_id = (req.get("nodeId") or "").strip()
    project_id = (req.get("projectId") or "").strip()
    if node_id:
        if not project_id:
            raise AppError(400, "指定深度结果节点时必须提供画布 ID", reason="invalid_argument")
        input_["metadata"] = {"nodeId": node_id, "source": "canvas"}
    return _admit_specialized(conn, user_id, _KIND, project_id,
                              _with_client_operation(input_, req.get("clientOperationId")), trace_id, request_id)