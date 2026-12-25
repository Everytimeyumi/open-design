"""media.review：
检查授权、版本与区间。模型通道未接通前拒绝审片，不生成临时副本。
"""
import hashlib
import json
import subprocess

from ..operations.errors import invalid_arg, precondition_failed, unsupported


def _decode(params):
    try:
        args = json.loads(params) if params else {}
    except ValueError:
        raise invalid_arg("invalid_params", "参数必须是 JSON 对象")
    if not isinstance(args, dict):
        raise invalid_arg("invalid_params", "参数必须是 JSON 对象")
    allowed = {"canvasId", "nodeId", "assetId", "resourceId", "expectedVersion", "startMs", "endMs",
               "mode", "question"}
    for key in args:
        if key not in allowed:
            err = invalid_arg("unknown_field", "参数包含未知字段: " + str(key))
            err.details = {"field": key}
            raise err
    return args


def _ffprobe_duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=noprint_wrappers=1:nokey=1", path],
                         capture_output=True, text=True, timeout=30)
    try:
        return int(float(out.stdout.strip()) * 1000)
    except ValueError:
        return 0


def op_media_review(ctx, params, snapshot_getter):
    from ..assistant_engine.assistant_admission import resolve_media_resource
    from .projects import _rows
    from .. import resources
    args = _decode(params)
    question = args.get("question") or ""
    start = args.get("startMs")
    end = args.get("endMs")
    version = (args.get("expectedVersion") or "").strip()
    mode = (args.get("mode") or "").strip() or "video"
    if not question.strip() or len(question) > 4000 or not isinstance(start, int) \
            or not isinstance(end, int) or start < 0 or end <= start or end - start > 15000 or not version:
        raise invalid_arg("invalid_media_review", "请提供素材版本、明确的15秒以内区间和审查问题")
    if mode not in ("video", "audio"):
        raise invalid_arg("invalid_media_mode", "mode 必须是 video 或 audio")
    canvas_id = (args.get("canvasId") or "").strip()
    rid = resolve_media_resource(conn_of(ctx), ctx.user_id, canvas_id,
                                 args.get("nodeId"), args.get("assetId"), args.get("resourceId"))
    rows = _rows(conn_of(ctx), "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                 (rid, ctx.user_id))
    if not rows or rows[0]["status"] != "ready":
        raise precondition_failed("resource_not_ready", "任务资源未就绪", None)
    resource = rows[0]
    path = resources._blob_path(ctx_data_dir(ctx), resource["object_key"])
    with open(path, "rb") as fh:
        current_version = hashlib.sha256(fh.read()).hexdigest()
    if version != current_version:
        from ..operations.errors import conflict
        raise conflict("stale_media_version", "素材内容已变化，请重新读取 overview",
                       {"currentVersion": current_version})
    mime = (resource["mime_type"] or "").lower()
    want = "video/mp4" if mode == "video" else "audio/wav"
    if mime != want:
        if mode == "audio":
            raise invalid_arg("media_review_requires_audio", "审片工具需要音频素材")
        raise invalid_arg("media_review_requires_video", "审片工具需要视频素材")
    path = resources._blob_path(ctx_data_dir(ctx), resource["object_key"])
    duration = _ffprobe_duration(str(path))
    if end > duration:
        raise invalid_arg("invalid_media_interval", "片段区间必须位于素材时长内")
    # 模型设置只表示选择意向，没有真实请求或观察回执时不得标成审片成功。
    raise unsupported("media_review_unavailable", "尚未接通审片模型，未分析指定片段")


def conn_of(ctx):
    return ctx.domain.conn


def ctx_data_dir(ctx):
    return getattr(ctx.domain, "data_dir", None) or getattr(ctx, "data_dir", None)


def register_media_review_op(registry, snapshot_getter, data_dir=None):
    from ..operations.registry import Op

    def handler(ctx, params):
        ctx.domain.data_dir = data_dir
        return op_media_review(ctx, params, snapshot_getter)

    registry.register(Op(id="media.review", summary="检查指定区间的审片可用性（尚无模型观察结果）",
                         scope="canvas", assistant_canvas=True, read_only=True, replay_unsafe=True,
                         params=b'{"type":"object","additionalProperties":false,"properties":{"canvasId":{"type":"string"},"nodeId":{"type":"string"},"assetId":{"type":"string"},"resourceId":{"type":"string"},"expectedVersion":{"type":"string"},"startMs":{"type":"integer"},"endMs":{"type":"integer"},"mode":{"type":"string","enum":["video","audio"]},"question":{"type":"string"}},"required":["canvasId","expectedVersion","startMs","endMs","question"]}',
                         handler=handler))