"""时间线渲染/转写任务创建。

入站校验与任务准入复用 task 层（输入归一化 + 客户端操作幂等）；本地 executor（无 provider 扣费）；
响应=queued 任务投影。
"""
from ..kernel.errors import AppError
from .task import persist as task_persist, reads as task_reads
from .operations import encode_struct
from .task.admission import admit_existing, client_operation_hash, client_operation_id, normalize_input
from .timeline_render_plan import compile_plan
from ..runtime.dbutil import _db_now, _new_id

_RENDER_KIND = {"type": "timeline_render", "prompt": "时间线渲染", "provider": "local", "model": "ffmpeg",
                "stage": "等待队列调度", "progress": 5}
_TS_KIND = {"type": "timeline_transcription", "prompt": "字幕转写", "provider": "local", "model": "whisper.cpp",
            "stage": "等待队列调度", "progress": 5}


def _options_input(o):
    o = o or {}
    return {"width": o.get("width") or 0, "height": o.get("height") or 0, "fps": o.get("fps") or 0,
            "sampleRate": o.get("sampleRate") or 0, "burnSubtitles": o.get("burnSubtitles")}


def _direct_media_input(dm):
    if not isinstance(dm, dict):
        return None
    out = {"id": dm.get("id") or "", "kind": dm.get("kind") or "", "storageKey": dm.get("storageKey") or ""}
    if dm.get("assetId"):
        out["assetId"] = dm["assetId"]
    return out


def _clip_input(c):
    volume = c.get("volume")
    out = {"id": c.get("id") or "", "kind": c.get("kind") or "", "nodeId": c.get("nodeId") or "",
           "trackId": c.get("trackId") or "", "startMs": c.get("startMs") or 0,
           "durationMs": c.get("durationMs") or 0, "sourceStartMs": c.get("sourceStartMs") or 0,
           "sourceDurationMs": c.get("sourceDurationMs") or 0, "volume": 1 if volume is None else volume,
           "fadeInMs": c.get("fadeInMs") or 0, "fadeOutMs": c.get("fadeOutMs") or 0,
           "text": c.get("text") or "", "directMedia": _direct_media_input(c.get("directMedia"))}
    if c.get("title"):
        out["title"] = c["title"]
    if c.get("subtitleEntryIndex") is not None:
        out["subtitleEntryIndex"] = c["subtitleEntryIndex"]
    return out


def _track_input(t):
    out = {"id": t.get("id") or "", "kind": t.get("kind") or "", "visible": t.get("visible"),
           "muted": bool(t.get("muted"))}
    if t.get("label"):
        out["label"] = t["label"]
    if t.get("order") is not None:
        out["order"] = t["order"]
    if t.get("locked"):
        out["locked"] = True
    return out


def _project_input(p):
    p = p or {}
    tracks, clips = p.get("tracks"), p.get("clips")
    out = {"version": p.get("version") or 0,
           "tracks": None if tracks is None else [_track_input(t) for t in tracks],
           "clips": None if clips is None else [_clip_input(c) for c in clips],
           "durationMs": p.get("durationMs") or 0}
    if p.get("output") is not None:
        out["output"] = _options_input(p["output"])
    if p.get("updatedAt"):
        out["updatedAt"] = p["updatedAt"]
    return out


def _with_client_operation(input_, client_operation_id_):
    cid = (client_operation_id_ or "").strip()
    if not cid:
        return input_
    copied = dict(input_ or {})
    metadata = copied.get("metadata")
    if not isinstance(metadata, dict):
        copied["metadata"] = {"clientOperationId": cid}
        return copied
    if "clientOperationId" in metadata:
        return copied
    next_meta = dict(metadata)
    next_meta["clientOperationId"] = cid
    copied["metadata"] = next_meta
    return copied


def _admit_specialized(conn, user_id, kind, project_id, input_, trace_id, request_id):
    normalized = normalize_input(input_)
    op_key = client_operation_id(normalized)
    fingerprint = {"projectId": project_id, "type": kind["type"], "prompt": kind["prompt"],
                   "provider": kind["provider"], "model": kind["model"], "input": normalized}
    if op_key:
        operation_hash = client_operation_hash(fingerprint)
        existing = task_persist._task_by_client_op(conn, user_id, op_key)
        if existing is not None:
            return admit_existing(conn, existing, fingerprint)
    limit = task_persist.ACTIVE_TASK_LIMIT
    if task_persist.active_task_count(conn, user_id) >= limit:
        raise AppError(400, task_persist.active_limit_message(limit))
    task = {"id": _new_id(), "user_id": user_id, "trace_id": trace_id, "request_id": request_id,
            "project_id": project_id, "type": kind["type"], "status": "queued", "stage": kind["stage"],
            "progress": kind["progress"], "prompt": kind["prompt"], "provider": kind["provider"],
            "model": kind["model"]}
    if op_key:
        task["client_operation_id"] = op_key
        task["client_operation_hash"] = operation_hash
    task_persist.require_task_scope_active(conn, user_id, project_id)
    task["input_json"] = encode_struct(normalized)
    replay = task_persist.create_admitted(conn, user_id, task, limit)
    if replay is not None:
        return admit_existing(conn, replay, fingerprint)
    return task_reads._present_detail(conn, task)


def create_render_task(conn, user_id, req, trace_id="", request_id=""):
    compile_plan(req.get("timeline"), None, req.get("options"))
    input_ = {"projectId": (req.get("projectId") or "").strip(),
              "timeline": _project_input(req.get("timeline")),
              "options": _options_input(req.get("options"))}
    target = (req.get("targetNodeId") or "").strip()
    if target:
        metadata = input_.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        metadata["source"] = "canvas"
        metadata["canvasId"] = (req.get("projectId") or "").strip()
        metadata["nodeId"] = target
        input_["metadata"] = metadata
    return _admit_specialized(conn, user_id, _RENDER_KIND, (req.get("projectId") or "").strip(),
                              _with_client_operation(input_, req.get("clientOperationId")), trace_id, request_id)


def create_transcription_task(conn, user_id, req, trace_id="", request_id=""):
    resource_id = (req.get("resourceId") or "").strip()
    if not resource_id:
        raise AppError(400, "必须指定待转写媒体", reason="invalid_argument")
    cur = conn.execute("SELECT mime_type, status FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                       (resource_id, user_id))
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    if not rows or rows[0]["status"] != "ready":
        raise AppError(400, "无法读取待转写媒体，可能已被删除", reason="invalid_argument")
    mime = rows[0]["mime_type"] or ""
    if not (mime.startswith("video/") or mime.startswith("audio/")):
        raise AppError(400, "仅支持音视频文件转写", reason="invalid_argument")
    model = (req.get("model") or "").strip()
    if model:
        raise AppError(400, "云端转写暂不可用", reason="invalid_argument")
    input_ = {"resourceId": resource_id, "language": (req.get("language") or "").strip()}
    kind = dict(_TS_KIND)
    return _admit_specialized(conn, user_id, kind, (req.get("projectId") or "").strip(),
                              _with_client_operation(input_, req.get("clientOperationId")), trace_id, request_id)