"""创作执行项提交管线。

prepare：constrainTask（config 白名单/类型模式提示词一致/count=1/蒙版拒绝/活参考/素材水合）→
ValidateSubmissionScope → quoteTask（PrepareOnly 报价 + matchResolvedSpec + SystemChannel + 文本图片理解能力）→
CreationConfigSignature（渠道模型快照，channel 匿名结构体大写键）+ executionFor（ConfigHash=Hash([signature,options])）→
requestHash=Hash(TaskRequest 结构体序) → itemKey 幂等 + 配额 + 保存。approve/execute 另接。
"""
import hashlib
import json

from ...kernel.errors import AppError
from ...kernel.timestamps import format_ts, parse_ts
from .. import library

from ..task import admission as task_admission
from ..modelcatalog import admission as modelcatalog_admission
from .runs import (MSG_NOT_FOUND, MSG_STATE_CHANGED, _hash, _rows, _run_row,
                            _string_value, _validate_guard, _validate_json, _validate_run_quota,
                            _parse_document, _document_objects, _fmt)
from ..operations import Struct, encode_struct
from ...runtime.dbutil import _db_now, _new_id, _tx

ALLOWED_CONFIG_KEYS = (
    "channelId", "channelModelKey", "model", "variantId", "apiFormat", "interfaceType",
    "size", "quality", "transparentBackground", "count", "videoSeconds",
    "vquality", "videoGenerateAudio", "videoWatermark", "videoDraft", "videoReturnLastFrame",
    "videoArkPrivateAssetUpload", "systemPrompt",
)
_REQUEST_FIELDS = ("projectId", "type", "operation", "prompt", "provider", "model", "logicalModelId")
_EXPECTED_MODE = {"text": "text", "canvas_text": "text", "canvas_image": "image", "canvas_video": "video"}


def _request_struct(req):
    pairs = [(field, req.get(field) or "") for field in _REQUEST_FIELDS]
    pairs.append(("input", req.get("input") if req.get("input") is not None else {}))
    return Struct(pairs)


def _validate_live_image_references(conn, user_id, req):
    canvas = _rows(conn, "SELECT payload_json FROM canvas_projects WHERE id = ? AND user_id = ? LIMIT 1",
                   (req.get("projectId") or "", user_id))
    if not canvas:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    doc = _parse_document(canvas[0]["payload_json"] or "")
    nodes = _document_objects(doc.get("nodes"))
    refs = req.get("input", {}).get("referenceImages")
    if not isinstance(refs, list):
        return
    for raw in refs:
        ref = raw if isinstance(raw, dict) else {}
        node = nodes.get(_string_value(ref.get("id")))
        meta = node.get("metadata") if node and isinstance(node.get("metadata"), dict) else {}
        if (node is None or node.get("type") != "image" or meta.get("status") != "success"
                or _string_value(ref.get("storageKey")) != _string_value(meta.get("storageKey"))):
            raise AppError(409, "参考素材已变化或尚未就绪", reason="conflict")


def _hydrate_resource_stats(conn, user_id, input_):
    for name in ("referenceImages", "referenceVideos", "referenceAudios"):
        list_ = input_.get(name)
        if not isinstance(list_, list):
            continue
        for raw in list_:
            if not isinstance(raw, dict):
                raise AppError(400, "素材引用格式无效", reason="invalid_argument")
            key = _string_value(raw.get("storageKey"))
            if not key.startswith("resource:"):
                raise AppError(400, "请先将参考素材保存到当前账号资源库", reason="invalid_argument")
            res = _rows(conn, "SELECT status, size, duration_ms FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                        (key[len("resource:"):], user_id))
            if not res:
                raise AppError(404, MSG_NOT_FOUND, reason="not_found")
            if res[0]["status"] != "ready":
                raise AppError(400, "参考素材尚未就绪", reason="invalid_argument")
            raw.pop("url", None)
            raw.pop("dataUrl", None)
            raw["bytes"] = res[0]["size"]
            raw["durationMs"] = res[0]["duration_ms"]


def _constrain_task(conn, user_id, req):
    input_ = req.get("input") if isinstance(req.get("input"), dict) else {}
    config = input_.get("config") if isinstance(input_.get("config"), dict) else {}
    if not (req.get("logicalModelId") or "") and not _string_value(config.get("channelId")):
        raise AppError(400, "智能创作目前仅支持后端受管模型，请在原入口使用其他渠道", reason="invalid_argument")
    if task_admission.is_text_replay(input_):
        raise AppError(400, "智能创作不支持本机或文本回放任务", reason="invalid_argument")
    safe_config = {key: config[key] for key in ALLOWED_CONFIG_KEYS if key in config}
    input_["config"] = safe_config
    req["input"] = input_
    _validate_json(req)
    task_type = req.get("type") or ""
    if task_type not in _EXPECTED_MODE:
        raise AppError(400, "智能创作任务类型不受支持", reason="invalid_argument")
    expected_mode = _EXPECTED_MODE[task_type]
    if (_string_value(input_.get("mode")) != expected_mode
            or _string_value(input_.get("prompt")) != (req.get("prompt") or "").strip()):
        raise AppError(400, "任务类型、模式和实际提示词必须一致", reason="invalid_argument")
    if expected_mode != "text" and input_.get("agentRequests") is not None:
        raise AppError(400, "媒体任务不允许携带独立模型协议请求", reason="invalid_argument")
    count = _string_value(safe_config.get("count"))
    if count != "" and count != "1":
        raise AppError(400, "每个获批执行项只能生成一个产物", reason="invalid_argument")
    if input_.get("mask") is not None:
        raise AppError(400, "本期智能创作暂不支持蒙版任务", reason="invalid_argument")
    if expected_mode != "text":
        _validate_live_image_references(conn, user_id, req)
    _hydrate_resource_stats(conn, user_id, input_)


def _validate_submission_scope(run, version, req):
    if run["status"] in ("paused", "cancelled", "completed"):
        raise AppError(409, "请先恢复创作任务", reason="conflict")
    task_type = req.get("type") or ""
    project_id = req.get("projectId") or ""
    if task_type in ("canvas_text", "text"):
        if project_id != "" and project_id != run["canvas_id"]:
            raise AppError(409, "规划任务的画布关联不匹配", reason="conflict")
        return
    if run["canvas_id"] == "" or project_id != run["canvas_id"]:
        raise AppError(409, "媒体任务必须提交到当前创作画布", reason="conflict")
    if run["approved_at"] is None or version != (run["approved_proposal_version"] or 0) or not run["approved_proposal_hash"]:
        raise AppError(409, "请先确认当前方案", reason="conflict")
    ops = json.loads(run["approved_operations_json"] or "[]")
    input_ = req.get("input") if isinstance(req.get("input"), dict) else {}
    node_id = _string_value(input_.get("nodeId"))
    metadata = input_.get("metadata") if isinstance(input_.get("metadata"), dict) else {}
    if node_id == "":
        node_id = _string_value(metadata.get("nodeId"))
    for op in ops:
        if (op.get("id") or "") != node_id or node_id == "":
            continue
        if op.get("type") not in ("add_node", "update_node"):
            continue
        meta = op.get("metadata") if isinstance(op.get("metadata"), dict) else {}
        patch = op.get("patch") if isinstance(op.get("patch"), dict) else {}
        nested = patch.get("metadata")
        if isinstance(nested, dict):
            meta = {**nested, **meta}
        prompt = _string_value(meta.get("prompt"))
        if prompt == "":
            prompt = _string_value(meta.get("text"))
        if (req.get("prompt") or "").strip() != prompt.strip() or prompt == "":
            raise AppError(409, "任务提示词已超出获批方案", reason="conflict")
        if _string_value(meta.get("model")) == "" or _string_value(meta.get("model")) != (req.get("model") or ""):
            raise AppError(409, "模型与已批准方案不同", reason="conflict")
        config = input_.get("config") if isinstance(input_.get("config"), dict) else {}
        for key in ("size", "videoSeconds", "vquality", "quality"):
            metadata_key = "seconds" if key == "videoSeconds" else key
            approved = _string_value(meta.get(metadata_key)).strip()
            candidate = _string_value(config.get(key)).strip()
            if metadata_key == "quality":
                an, cn = approved.lower(), candidate.lower()
                if an in ("auto", "any", "") and cn in ("auto", "any", ""):
                    continue
                if an == cn:
                    continue
            if approved != "" and approved != candidate:
                raise AppError(409, "生成规格与已批准方案不同", reason="conflict")
        refs = meta.get("referenceNodeIds") if isinstance(meta.get("referenceNodeIds"), list) else []
        images = input_.get("referenceImages") if isinstance(input_.get("referenceImages"), list) else []
        if len(refs) != len(images):
            raise AppError(409, "参考素材数量与已批准方案不同", reason="conflict")
        for index, ref in enumerate(refs):
            image = images[index] if isinstance(images[index], dict) else {}
            if _string_value(ref) != _string_value(image.get("id")):
                raise AppError(409, "参考素材与已批准方案不同", reason="conflict")
        for kind in ("referenceVideos", "referenceAudios"):
            values = input_.get(kind)
            if isinstance(values, list) and len(values) > 0:
                raise AppError(409, "本期方案尚未授权视频或音频参考输入", reason="conflict")
        return
    raise AppError(409, "任务节点不在已批准方案范围内", reason="conflict")


def _config_signature(conn, task, channel_id, model_key):
    cm_rows = _rows(conn, "SELECT * FROM channel_models WHERE channel_id = ? AND model_key = ? AND deleted_at IS NULL LIMIT 1",
                    (channel_id, model_key))
    if not cm_rows:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    cm = cm_rows[0]
    ch_rows = _rows(conn, "SELECT id, enabled, updated_at FROM model_channels WHERE id = ? AND deleted_at IS NULL LIMIT 1",
                    (cm["channel_id"],))
    if not ch_rows:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    ch = ch_rows[0]
    values = {
        "channelModel": {
            "id": cm["id"], "channelId": cm["channel_id"], "modelKey": cm["model_key"],
            "providerModelKey": cm["provider_model_key"] or "", "capability": cm["capability"] or "",
            "protocol": cm["protocol"] or "", "capabilityConfig": cm["capability_config_json"] or "",
            "capabilityVersion": cm["capability_version"] or 0, "enabled": bool(cm["enabled"]),
            "updatedAt": format_ts(parse_ts(cm["updated_at"])),
        },
        # 渠道三元组 {ID,Enabled,UpdatedAt} 按声明顺序输出（不是字典键排序）。
        "channel": Struct([("ID", ch["id"]), ("Enabled", bool(ch["enabled"])),
                           ("UpdatedAt", format_ts(parse_ts(ch["updated_at"])))]),
    }
    return encode_struct(values)


def _execution_for(task, signature):
    input_ = json.loads(task["input_json"]) if task.get("input_json") else {}
    config = input_.get("config") if isinstance(input_.get("config"), dict) else {}
    options = {}
    for key in ("size", "videoSeconds", "vquality", "quality", "maxTokens"):
        if key in config:
            options[key] = config[key]
    execution = {"model": task.get("model") or "", "configHash": _hash([signature, options])}
    if options:
        execution["options"] = options
    return execution


def _match_resolved_spec(requested, resolved):
    requested = requested if isinstance(requested, dict) else {}
    resolved = resolved if isinstance(resolved, dict) else {}
    for key in ("size", "videoSeconds", "vquality", "quality"):
        want = _string_value(requested.get(key))
        if want != "" and want.lower() != _string_value(resolved.get(key)).lower():
            raise AppError(409, "模型解析后的生成规格与请求不同，请调整方案后重新确认", reason="conflict")


def _prepared_image_count(input_json):
    try:
        probe = json.loads(input_json) if input_json else {}
    except ValueError:
        return 0
    refs = probe.get("referenceImages") if isinstance(probe, dict) else None
    return len(refs) if isinstance(refs, list) else 0


def _assert_text_reference_capacity(conn, task, channel_id, model_key, image_count):
    if image_count == 0:
        return
    row = modelcatalog_admission._channel_model_by_key(conn, channel_id, model_key)
    if row is None:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    cm = modelcatalog_admission._row_dict(conn, "channel_models", row)
    from ..modelcatalog import serialize as modelcatalog_serialize
    try:
        profile = modelcatalog_serialize.parse_config(json.loads(cm["capability_config_json"] or "{}"))
    except (ValueError, KeyError, TypeError):
        profile = None
    text = profile.get("text") if isinstance(profile, dict) else None
    refs = text.get("references") if isinstance(text, dict) else None
    max_images = refs.get("maxImages") if isinstance(refs, dict) else None
    if not isinstance(max_images, int) or max_images < image_count:
        raise AppError(400, "当前文本模型未配置足够的图片理解能力", reason="invalid_argument")


def _quote_task(conn, user_id, req, data_dir):
    _constrain_task(conn, user_id, req)
    requested = req.get("input", {}).get("config")
    quote = dict(req)
    quote["prepareOnly"] = True
    task = task_admission.admit(conn, user_id, quote, data_dir)
    if not isinstance(task, dict) or not task.get("id"):
        raise AppError(500, "任务准备未返回可执行描述", reason="internal")
    input_ = json.loads(task["input_json"]) if task.get("input_json") else {}
    config = input_.get("config") if isinstance(input_.get("config"), dict) else {}
    _match_resolved_spec(requested, config)
    channel_id = _string_value(config.get("channelId"))
    if modelcatalog_admission._system_channel(conn, channel_id) is None:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    if _EXPECTED_MODE.get(req.get("type") or "") == "text":
        _assert_text_reference_capacity(conn, task, channel_id, _string_value(config.get("model")),
                                        _prepared_image_count(task.get("input_json")))
    return {"task": task, "input": input_, "config": config}


def _build_submission(conn, user_id, run, item_key, version, req, data_dir):
    normalized = json.loads(encode_struct(_request_struct(req)))
    prepared = _quote_task(conn, user_id, normalized, data_dir)
    task = prepared["task"]
    signature = _config_signature(conn, task, _string_value(prepared["config"].get("channelId")),
                                  _string_value(prepared["config"].get("model")))
    execution = _execution_for(task, signature)
    exec_pairs = [("model", execution["model"]), ("configHash", execution["configHash"])]
    if execution.get("options"):
        exec_pairs.append(("options", execution["options"]))
    request_json = encode_struct(_request_struct(normalized))
    request_hash = hashlib.sha256(request_json.encode("utf-8")).hexdigest()
    item = {"id": _new_id(), "user_id": user_id, "run_id": run["id"], "item_key": item_key,
            "proposal_version": version, "proposal_hash": run["approved_proposal_hash"] or "",
            "request_json": request_json, "request_hash": request_hash,
            "execution_json": encode_struct(Struct(exec_pairs)), "config_signature": signature,
            "approved_at": None, "revoked_at": None, "task_id": None,
            "created_at": _db_now(), "updated_at": _db_now()}
    return item, normalized


def _submission_view(item):
    from .runs import _submission_view as view
    return view(item)


def prepare_submission(conn, user_id, run_id, cmd, data_dir):
    item_key = cmd.get("itemKey") or ""
    if item_key == "" or len(item_key.encode("utf-8")) > 160:
        raise AppError(400, "缺少稳定执行项键", reason="invalid_argument")
    run = _run_row(conn, user_id, run_id)
    if run is None:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    from datetime import datetime
    now_dt = datetime.now().astimezone()
    _validate_guard(run, cmd, now_dt)
    version = cmd.get("proposalVersion") or 0
    request = cmd.get("request") if isinstance(cmd.get("request"), dict) else {}
    _validate_submission_scope(run, version, request)
    item, original = _build_submission(conn, user_id, run, item_key, version, request, data_dir)
    with _tx(conn):
        cur = conn.execute("UPDATE creation_runs SET revision = revision WHERE id = ? AND user_id = ?",
                           (run_id, user_id))
        if cur.rowcount != 1:
            raise AppError(404, MSG_NOT_FOUND, reason="not_found")
        current = _run_row(conn, user_id, run_id)
        _validate_guard(current, cmd, datetime.now().astimezone())
        _validate_submission_scope(current, version, original)
        items = _rows(conn, "SELECT * FROM creation_submissions WHERE user_id = ? AND run_id = ? ORDER BY created_at",
                      (user_id, run_id))
        for old in items:
            if old["item_key"] == item_key:
                if old["request_hash"] != item["request_hash"] or old["proposal_version"] != item["proposal_version"]:
                    raise AppError(409, MSG_STATE_CHANGED, reason="conflict")
                item = old
                return _submission_view(item)
        delta = len(item["request_json"]) + len(item["execution_json"]) + len(item["config_signature"])
        _validate_run_quota(conn, user_id, False, delta)
        _save_submission(conn, item)
    return _submission_view(item)


_SUB_COLUMNS = ("id", "user_id", "run_id", "item_key", "proposal_version", "proposal_hash",
                "request_json", "request_hash", "execution_json", "config_signature",
                "approved_at", "revoked_at", "task_id", "created_at", "updated_at")


def _submission_row(conn, user_id, run_id, submission_id):
    rows = _rows(conn, "SELECT * FROM creation_submissions WHERE id = ? AND user_id = ? AND run_id = ? LIMIT 1",
                 (submission_id, user_id, run_id))
    return rows[0] if rows else None


def _check_config_signature(conn, task, want):
    input_ = json.loads(task["input_json"]) if task.get("input_json") else {}
    config = input_.get("config") if isinstance(input_.get("config"), dict) else {}
    got = _config_signature(conn, task, _string_value(config.get("channelId")), _string_value(config.get("model")))
    if got != want:
        raise AppError(409, "模型执行配置已更新，请重新确认", reason="conflict")


def approve_submissions(conn, user_id, run_id, cmd, data_dir):
    from datetime import datetime
    submission_ids = cmd.get("submissionIds")
    if not isinstance(submission_ids, list) or len(submission_ids) == 0 or len(submission_ids) > 20:
        raise AppError(400, "请选择 1 到 20 项生成任务", reason="invalid_argument")
    prepared, signatures = {}, {}
    for sid in submission_ids:
        item = _submission_row(conn, user_id, run_id, sid)
        if item is None:
            raise AppError(404, MSG_NOT_FOUND, reason="not_found")
        request = json.loads(item["request_json"]) if item["request_json"] else {}
        quoted = _quote_task(conn, user_id, request, data_dir)
        sig = _config_signature(conn, quoted["task"], _string_value(quoted["config"].get("channelId")),
                                _string_value(quoted["config"].get("model")))
        if _execution_for(quoted["task"], sig)["configHash"] != _submission_view(item)["execution"]["configHash"]:
            raise AppError(409, "执行配置已变化，请重新准备并确认", reason="conflict")
        prepared[sid] = quoted["task"]
        signatures[sid] = sig
    out = []
    now_dt = datetime.now().astimezone()
    now = _fmt(now_dt)
    with _tx(conn):
        cur = conn.execute("UPDATE creation_runs SET revision = revision WHERE id = ? AND user_id = ?",
                           (run_id, user_id))
        if cur.rowcount != 1:
            raise AppError(404, MSG_NOT_FOUND, reason="not_found")
        run = _run_row(conn, user_id, run_id)
        _validate_guard(run, cmd, datetime.now().astimezone())
        for sid in submission_ids:
            item = _submission_row(conn, user_id, run_id, sid)
            if item is None:
                raise AppError(404, MSG_NOT_FOUND, reason="not_found")
            if item["revoked_at"] is not None:
                raise AppError(409, "执行项已撤销", reason="conflict")
            request = json.loads(item["request_json"]) if item["request_json"] else {}
            _validate_submission_scope(run, item["proposal_version"] or 0, request)
            if (item["proposal_version"] or 0) > 0 and item["proposal_hash"] != run["approved_proposal_hash"]:
                raise AppError(409, MSG_STATE_CHANGED, reason="conflict")
            _check_config_signature(conn, prepared[sid], signatures[sid])
            if item["approved_at"] is None:
                item["approved_at"] = now
                item["updated_at"] = now
                _save_submission(conn, item)
            out.append(_submission_view(item))
    return {"submissions": out}


def _save_submission(conn, item):
    existing = _rows(conn, "SELECT id FROM creation_submissions WHERE id = ? LIMIT 1", (item["id"],))
    if existing:
        sets = ",".join(f"{col} = ?" for col in _SUB_COLUMNS if col != "id")
        conn.execute(f"UPDATE creation_submissions SET {sets} WHERE id = ?",
                     [item[col] for col in _SUB_COLUMNS if col != "id"] + [item["id"]])
    else:
        columns = ",".join(_SUB_COLUMNS)
        marks = ",".join("?" for _ in _SUB_COLUMNS)
        conn.execute(f"INSERT INTO creation_submissions ({columns}) VALUES ({marks})",
                     [item[col] for col in _SUB_COLUMNS])

# ---- execute ----

MSG_ACTIVE_TASK_LIMIT = "同时排队或运行的任务已达到上限"


def _task_for_output(task):
    # 输出前加工：VOD 修正 + 诊断脱敏 + 输入脱敏 + 失败视图 + 清路由内部键（无 delivery 附件）。
    from ..failure import classify as failure_classify
    from ..failure.diagnostics import correct_persisted_vod_parameter_failure, sanitize_task_diagnostics
    from ..task.reads import public_task_input_json, _nullable_ts, _ts
    diagnostics = None
    raw_diag = task.get("failure_diagnostics")
    if raw_diag:
        try:
            parsed = json.loads(raw_diag)
            diagnostics = parsed if isinstance(parsed, dict) else None
        except ValueError:
            diagnostics = None
    corr_stage, corr_error, corr_code, corr_diag = correct_persisted_vod_parameter_failure(task, diagnostics)
    error_text, error_code = failure_classify.persisted_failure_view(corr_error, corr_stage, corr_code)
    detail = {"id": task["id"], "userId": task.get("user_id") or "",
              "projectId": task.get("project_id") or "",
              "type": task.get("type") or "", "status": task.get("status") or "",
              "stage": corr_stage, "progress": task.get("progress") or 0,
              "prompt": task.get("prompt") or "", "operation": task.get("operation") or "",
              "provider": task.get("provider") or "", "model": task.get("model") or "",
              "inputJson": public_task_input_json(task.get("input_json") or ""),
              "resultJson": task.get("result_json") or "",
              "error": error_text, "attempts": task.get("attempts") or 0,
              "startedAt": _nullable_ts(task.get("started_at")),
              "completedAt": _nullable_ts(task.get("completed_at")),
              "createdAt": _ts(task.get("created_at")), "updatedAt": _ts(task.get("updated_at"))}
    for key, col in (("creationSubmissionId", "creation_submission_id"),
                     ("clientOperationId", "client_operation_id"),
                     ("logicalModelId", "logical_model_id"),
                     ("providerRequestId", "provider_request_id"),
                     ("providerCancelStatus", "provider_cancel_status"),
                     ("providerCancelError", "provider_cancel_error"),
                     ("pollStage", "poll_stage"), ("textDraft", "text_draft")):
        value = task.get(col)
        if value:
            detail[key] = value
    if error_code:
        detail["errorCode"] = error_code
    if task.get("provider_cancel_attempts"):
        detail["providerCancelAttempts"] = task["provider_cancel_attempts"]
    for key, col in (("providerCancelRequestedAt", "provider_cancel_requested_at"),
                     ("providerCancelledAt", "provider_cancelled_at"),
                     ("providerCancelNextCheckAt", "provider_cancel_next_check_at"),
                     ("nextPollAt", "next_poll_at")):
        if task.get(col):
            detail[key] = _ts(task[col])
    if corr_diag is not None:
        detail["failureDiagnostics"] = sanitize_task_diagnostics(corr_diag)
    return detail


def _admit_creation_task(conn, user_id, task):
    # CreateTaskWithStorageQuota：任务配额 → scope/素材/活跃限额 → INSERT（运行态 tx 内，不再开嵌套 tx）。
    from ..task import persist as task_persist
    task_persist._check_storage_quota(conn, user_id, task)
    task_persist.require_task_scope_active(conn, user_id, task.get("project_id") or "")
    ids = task_persist._task_input_resource_ids(task.get("input_json") or "")
    task_persist._require_ready_owned_resources(conn, user_id, ids)
    limit = task_persist.ACTIVE_TASK_LIMIT
    if task_persist.active_task_count(conn, user_id) >= limit:
        raise AppError(400, MSG_ACTIVE_TASK_LIMIT, reason="invalid_argument")
    columns = task_persist._INSERT_COLUMNS + ("creation_submission_id",)
    marks = ",".join("?" for _ in columns)
    conn.execute(f"INSERT INTO tasks ({','.join(columns)}) VALUES ({marks})",
                 [task.get(col) for col in columns])


def execute_submission(conn, user_id, run_id, cmd, data_dir):
    from datetime import datetime
    from ..task import admission as task_admission

    from ..task import persist as task_persist
    from ..task.reads import _full_task_row
    run = _run_row(conn, user_id, run_id)
    if run is None:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    _validate_guard(run, cmd, datetime.now().astimezone())
    item = _submission_row(conn, user_id, run_id, cmd.get("submissionId") or "")
    if item is None:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    if item["task_id"] is not None:
        existing = _full_task_row(conn, user_id, item["task_id"])
        if existing is None:
            raise AppError(404, MSG_NOT_FOUND, reason="not_found")
        return _task_for_output(existing)
    request = json.loads(item["request_json"]) if item["request_json"] else {}
    _validate_submission_scope(run, item["proposal_version"] or 0, request)
    quoted = _quote_task(conn, user_id, request, data_dir)
    task = quoted["task"]
    signature = _config_signature(conn, task, _string_value(quoted["config"].get("channelId")),
                                  _string_value(quoted["config"].get("model")))
    if _execution_for(task, signature)["configHash"] != _submission_view(item)["execution"]["configHash"]:
        raise AppError(409, "执行配置已变化，请重新确认", reason="conflict")
    input_ = quoted["input"]
    task_admission.protect_secrets(input_, data_dir)
    task["input_json"] = encode_struct(input_)
    task["creation_submission_id"] = item["id"]
    admitted = {}
    with _tx(conn):
        cur = conn.execute("UPDATE creation_runs SET revision = revision WHERE id = ? AND user_id = ?",
                           (run_id, user_id))
        if cur.rowcount != 1:
            raise AppError(404, MSG_NOT_FOUND, reason="not_found")
        current = _run_row(conn, user_id, run_id)
        _validate_guard(current, cmd, datetime.now().astimezone())
        fresh = _submission_row(conn, user_id, run_id, item["id"])
        if fresh is None:
            raise AppError(404, MSG_NOT_FOUND, reason="not_found")
        if fresh["task_id"] is not None:
            existing = _full_task_row(conn, user_id, fresh["task_id"])
            if existing is None:
                raise AppError(404, MSG_NOT_FOUND, reason="not_found")
            admitted["task"] = existing
            return _task_for_output(existing)
        if fresh["approved_at"] is None or fresh["revoked_at"] is not None:
            raise AppError(409, "任务尚未批准或执行项已撤销", reason="conflict")
        _validate_submission_scope(current, fresh["proposal_version"] or 0, request)
        if (fresh["proposal_version"] or 0) > 0 and fresh["proposal_hash"] != current["approved_proposal_hash"]:
            raise AppError(409, MSG_STATE_CHANGED, reason="conflict")
        _check_config_signature(conn, task, signature)
        _admit_creation_task(conn, user_id, task)
        fresh["task_id"] = task["id"]
        fresh["updated_at"] = _db_now()
        _save_submission(conn, fresh)
        admitted["task"] = task
    return _task_for_output(admitted["task"])