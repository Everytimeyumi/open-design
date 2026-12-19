"""task 准入核心。

闸门顺序固定：幂等 clientOperationId → retired-agent 边界 → drain → 提示词（allowsEmptyPrompt）→
ValidateType → NormalizeInput → retryOf（含图片付费重试守卫）→ [Secrets.ResolveManaged/Catalog.Select/
能力/素材传输 随 B2–B4 上游切片补齐，B1 config 直通] → video 可执行配置 → 自定义渠道特性门 →
内嵌媒体拒绝 → textReplay → 全局活跃限额 → 建任务 → EnsureActive → PrepareOnly → Secrets.Protect →
persist（配额/事务/重放/scope/素材/活跃复计）→ activity/log → 详情投影。

幂等：input.metadata.clientOperationId → TaskByClientOperation 回读原任务（admitExisting rehash，不重复扣费）。
B1 不切流 POST /tasks：协作者 11/12/15/17 未补齐前 config 直通，仅验证拒绝矩阵+自定义渠道/text-replay 成功。
"""
import hashlib
import re
import secrets

from ...kernel.errors import AppError
from .. import library

from ..task import persist as task_persist
from ..modelcatalog import admission as modelcatalog_admission
from ..operations import Struct, encode_struct
from .reads import _present_detail
from ...runtime.dbutil import _db_now

_VALID_TYPES = {"text", "canvas_text", "canvas_image", "canvas_video", "canvas_audio"}
_OP_ID_CHARS = re.compile(r"^[a-zA-Z0-9:_-]+$")

RETIRED_AGENT_MSG = "Agent 能力已下线，请在画布中手动创建节点并生成"
DRAIN_CREATE_MSG = "服务正在维护，暂不接受新的生成任务"
PROMPT_REQUIRED_MSG = "请填写提示词"
CLIENT_OPERATION_CONFLICT_MSG = "同一生成确认已用于不同内容，没有新建任务"
INLINE_MEDIA_MSG = "任务输入不能包含内嵌媒体，请先上传到资源存储"
VIDEO_MODE_REQUIRED_MSG = "视频任务必须使用 video 模式"
VIDEO_CONFIG_REQUIRED_MSG = "视频任务缺少可执行的模型配置"
IMAGE_RETRY_PAID_MSG = "图片请求可能已经生成，请保留任务记录并联系支持查询结果，不要重复提交"


def client_operation_id(input_):
    metadata = (input_ or {}).get("metadata")
    if not isinstance(metadata, dict):
        return ""
    raw = metadata.get("clientOperationId")
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise AppError(400, "clientOperationId 必须是字符串")
    value = raw.strip()
    if not value:
        return ""
    if len(value) < 8 or len(value) > 128 or not _OP_ID_CHARS.match(value):
        raise AppError(400, "clientOperationId 格式无效")
    return value


def client_operation_hash(req):
    payload = Struct([
        ("projectId", (req.get("projectId") or "").strip()),
        ("type", (req.get("type") or "").strip()),
        ("operation", req.get("operation") or ""),
        ("prompt", (req.get("prompt") or "").strip()),
        ("provider", req.get("provider") or ""),
        ("model", req.get("model") or ""),
        ("logicalModelId", req.get("logicalModelId") or ""),
        ("input", req.get("input") or {}),
    ])
    return hashlib.sha256(encode_struct(payload).encode("utf-8")).hexdigest()


def _compact_persisted_value(value):
    if isinstance(value, dict):
        out = {}
        for key, child in value.items():
            if isinstance(child, str) and child.startswith("data:"):
                out[key] = ""
            else:
                out[key] = _compact_persisted_value(child)
        return out
    if isinstance(value, list):
        return [_compact_persisted_value(item) for item in value]
    return value


def normalize_input(input_):
    if input_ is None:
        return {}
    import json
    normalized = json.loads(encode_struct(input_))
    if "canvasSnapshot" in normalized:
        normalized["canvasSnapshot"] = _compact_persisted_value(normalized["canvasSnapshot"])
    return normalized


def validate_type(task_type):
    if task_type in _VALID_TYPES:
        return
    if task_type.startswith("video_") and task_type[len("video_"):]:
        return
    if not task_type:
        raise AppError(400, "task type is required")
    raise AppError(400, f"不支持的任务类型：{task_type}")


def is_retired_agent_task_input(operation, input_):
    op = (operation or "").strip()
    if op.startswith("cloud_agent") or op == "agent_memory_compact":
        return True
    return isinstance(input_, dict) and input_.get("cloudAgent") is not None


def allows_empty_prompt(task_type, input_):
    if task_type != "canvas_video" and not task_type.startswith("video_"):
        return False
    metadata = (input_ or {}).get("metadata")
    if not isinstance(metadata, dict):
        return False
    draft_id = metadata.get("videoDraftTaskId")
    return isinstance(draft_id, str) and draft_id.strip() != ""


def _validate_image_retry(conn, parent):
    if parent["type"] != "canvas_image":
        return
    attempt = conn.execute(
        "SELECT * FROM route_attempts WHERE task_id = ? ORDER BY route_run DESC, attempt_number DESC LIMIT 1",
        (parent["id"],)).fetchone()
    if attempt is None:
        return
    columns = [d[0] for d in conn.execute("SELECT * FROM route_attempts LIMIT 0").description]
    attempt = dict(zip(columns, attempt))
    row = conn.execute(
        "SELECT response_accepted, dispatch_state FROM image_submissions WHERE attempt_id = ? AND task_id = ? AND user_id = ? LIMIT 1",
        (attempt["id"], parent["id"], parent["user_id"])).fetchone()
    if row is None:
        if attempt["dispatch_state"] in ("accepted", "submission_unknown"):
            raise AppError(400, IMAGE_RETRY_PAID_MSG)
        return
    if attempt["dispatch_state"] == "rejected_no_job" and not row[0]:
        return
    raise AppError(400, IMAGE_RETRY_PAID_MSG)


def validate_retry_type(conn, user_id, task_type, input_):
    metadata = (input_ or {}).get("metadata")
    if not isinstance(metadata, dict):
        return
    raw = metadata.get("retryOf")
    if raw is None:
        return
    if not isinstance(raw, str):
        raise AppError(400, "retryOf 必须是字符串")
    retry_of = raw.strip()
    if not retry_of:
        return
    row = conn.execute("SELECT * FROM tasks WHERE id = ? AND user_id = ? LIMIT 1",
                       (retry_of, user_id)).fetchone()
    if row is None:
        raise AppError(400, "找不到原始重试任务")
    columns = [d[0] for d in conn.execute("SELECT * FROM tasks LIMIT 0").description]
    parent = dict(zip(columns, row))
    if parent["type"] != task_type:
        raise AppError(400, f"重试任务类型不一致：原任务为 {parent['type']}，新任务为 {task_type}")
    _validate_image_retry(conn, parent)


def has_executable_video_config(input_):
    if input_.get("mode") != "video":
        return False
    config = input_.get("config")
    if not isinstance(config, dict) or not (config.get("model") or ""):
        return False
    return bool((config.get("channelId") or "")
                or ((config.get("baseUrl") or "") and (config.get("apiKey") or "")))


def is_text_replay(input_):
    replay = (input_ or {}).get("replay")
    if isinstance(replay, bool):
        return replay
    if isinstance(replay, str):
        return replay.strip().lower() == "true"
    return False


def protect_secrets(value, data_dir):
    # 递归加密 apiKey/secretKey（跳过 ""/"system"/已加密前缀）
    # 与 headers[].value。PrepareOnly 不调用；密文非确定，投影脱敏后比对。
    from .. import localcrypto
    if data_dir is None:
        return
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "headers":
                if isinstance(child, list):
                    for header in child:
                        if isinstance(header, dict):
                            text = header.get("value")
                            if isinstance(text, str) and text != "" and not text.startswith(localcrypto.PREFIX):
                                header["value"] = localcrypto.encrypt(data_dir, text)
                continue
            if key in ("apiKey", "secretKey"):
                if isinstance(child, str) and child != "" and child != "system" and not child.startswith(localcrypto.PREFIX):
                    value[key] = localcrypto.encrypt(data_dir, child)
                continue
            protect_secrets(child, data_dir)
    elif isinstance(value, list):
        for child in value:
            protect_secrets(child, data_dir)


def _task_by_client_operation(conn, user_id, operation_key):
    return task_persist._task_by_client_op(conn, user_id, operation_key)


def admit_existing(conn, existing, req):
    fingerprint = client_operation_hash(req)
    if not existing.get("client_operation_hash") or existing["client_operation_hash"] != fingerprint:
        raise AppError(409, CLIENT_OPERATION_CONFLICT_MSG, reason="conflict")
    return _present_detail(conn, existing)


def admit(conn, user_id, req, data_dir=None):
    input_ = req.get("input") or {}
    operation_key = client_operation_id(input_)
    operation_hash = client_operation_hash(req) if operation_key else ""
    if operation_key:
        existing = _task_by_client_operation(conn, user_id, operation_key)
        if existing is not None:
            return admit_existing(conn, existing, req)
    admission_id = (req.get("admissionId") or "").strip()
    if not admission_id and is_retired_agent_task_input(req.get("operation") or "", input_):
        raise AppError(400, RETIRED_AGENT_MSG)
    # requireAdmitCollaborators：Python 进程内协作者恒在（no-op）。
    # drain：sidecar 服务态非维护（no-op）；drainError 503 reason 空随维护态接入。
    prompt = (req.get("prompt") or "").strip()
    task_type = (req.get("type") or "").strip()
    if not prompt and not allows_empty_prompt(task_type, input_):
        raise AppError(400, PROMPT_REQUIRED_MSG)
    validate_type(task_type)
    normalized = normalize_input(input_)
    validate_retry_type(conn, user_id, task_type, normalized)
    # 闸门 11 Secrets.ResolveManaged：官方算力通道已下线，不再注入托管密钥。
    # 历史任务里仍带 credentialRef=opendesign 的请求直接拒绝，并给出可执行的下一步。
    config = normalized.get("config") if isinstance(normalized.get("config"), dict) else {}
    if (config.get("credentialRef") or "").strip() == "opendesign":
        raise AppError(400, "官方算力通道已下线，请改用你自己的模型渠道",
                       reason="managed_channel_retired")
    # 闸门 12 Catalog.Select：早期闸门+自定义直通+系统渠道 config 重建（B2b-engine）+Topaz/超分/去字幕守卫（B4）。
    normalized, _binding = modelcatalog_admission.select_task_model(
        conn, normalized, req.get("logicalModelId") or "", task_type, req.get("operation") or "",
        model=req.get("model") or "", data_dir=data_dir)
    if task_type.startswith("video_") and not has_executable_video_config(normalized):
        raise AppError(400, VIDEO_MODE_REQUIRED_MSG if normalized.get("mode") != "video" else VIDEO_CONFIG_REQUIRED_MSG)
    # 闸门 14 RequireCustomChannels：local/self-use FeatureCustomChannels 恒开 → 不拒。
    # 闸门 15 ValidateCapability：超分/去字幕分支 + 系统渠道 image/video 任务校验 + portrait 报价（B3/B4b）。
    from ..task import capability as task_capability
    normalized = task_capability.validate_catalog_capability(conn, normalized, data_dir)
    if library._contains_inline_media(normalized):
        raise AppError(400, INLINE_MEDIA_MSG)
    # 闸门 17 Media.ValidateTransport：素材传输预检（B3）。
    from ..media import preflight as media_preflight
    media_preflight.validate_task_media_transport(conn, user_id, normalized)
    text_replay = is_text_replay(normalized)
    limit = task_persist.ACTIVE_TASK_LIMIT
    if not text_replay and task_persist.active_task_count(conn, user_id) >= limit:
        raise AppError(400, task_persist.active_limit_message(limit))
    now = _db_now()
    task_id = admission_id or secrets.token_hex(16)
    task = {"id": task_id, "user_id": user_id, "project_id": (req.get("projectId") or "").strip(),
            "client_operation_id": operation_key or None, "client_operation_hash": operation_hash,
            "type": task_type, "status": "queued", "stage": "等待队列调度", "progress": 5,
            "prompt": prompt, "operation": req.get("operation") or "",
            "provider": req.get("provider") or "", "model": req.get("model") or "",
            "trace_id": req.get("traceId") or "", "request_id": req.get("requestId") or "",
            "attempts": 0, "created_at": now, "updated_at": now}
    if text_replay:
        task["status"] = "text_replay"
        task["stage"] = "文本持久化（前端自管）"
        task["model"] = (req.get("model") or "").strip()
    # 显式渠道绑定为空（B1）：logical_model_id/revision/route_id/channel_model_id 留 NULL，route_run 默认。
    task_persist.require_task_scope_active(conn, user_id, req.get("projectId") or "")
    if req.get("prepareOnly"):
        task["input_json"] = encode_struct(normalized)
        return task
    protect_secrets(normalized, data_dir)
    task["input_json"] = encode_struct(normalized)
    replay = task_persist.create_admitted(conn, user_id, task, limit)
    if replay is not None:
        return admit_existing(conn, replay, req)
    _record_activity(conn, user_id, task, text_replay)
    return _present_detail(conn, task)


def _record_activity(conn, user_id, task, text_replay):
    # 活动记录在本层是空实现。
    # 任务日志：新生成 ID + 带上任务 trace/request；写日志失败不影响任务。
    message = "文本持久化任务已创建（前端自管）" if text_replay else "任务已进入队列"
    owns_transaction = not conn.in_transaction
    try:
        conn.execute("INSERT INTO task_logs (id, user_id, task_id, trace_id, request_id, level, message, payload, created_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?)",
                     (secrets.token_hex(16), user_id, task["id"], task.get("trace_id") or "",
                      task.get("request_id") or "", "info", message, "", _db_now()))
        if owns_transaction:
            conn.commit()
    except Exception:
        if owns_transaction:
            conn.rollback()