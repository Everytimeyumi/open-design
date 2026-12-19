"""任务取消状态机：取消与重试取消共用同一套状态判定。

queued/running → cancelled（条件更新保证并发/重复取消只有一个取得发送权）；
已 cancelled 幂等回详情；succeeded → 暂停取回（delivery_paused，已取回则拒绝）；
其余状态拒绝。上游取消（providerRequestId 存在时发取消请求）待生成管线批补齐。
"""
from ...kernel.errors import AppError
from .reads import (_full_task_row, _hydrate_provider_request_ids, _outcome_facts,
                         _output_json, _present_detail, _stored_outputs, inspect_result_json,
                         project_with_facts, raw_task_json)
from ..failure.classify import persisted_failure_blocks_retry
from ...runtime.dbutil import _db_now
from ..uploads import INTERNAL_MSG

_TERMINAL_MATERIALIZE = ("resource_foreign", "asset_foreign", "unsupported_result_shape")


def _output_settled(output):
    return (bool((output.get("materializedAssetId") or "").strip())
            or output.get("materializationErrorCode") in _TERMINAL_MATERIALIZE)


def _delivery_complete(result_json, stored, task_type):
    expected, unusable = inspect_result_json(result_json, task_type)
    if unusable:
        return any(o.get("materializationErrorCode") == "unsupported_result_shape" for o in stored)
    if not expected:
        return True
    by_index = {o["outputIndex"]: o for o in stored}
    for output in expected:
        got = by_index.get(output["outputIndex"])
        if got is None or not _output_settled(got):
            return False
    return True


def _pause_generation_download(conn, user_id, task):
    stored, _errs = _stored_outputs(conn, [task["id"]])
    outputs = stored.get(task["id"], [])
    result_json = task.get("result_json") or ""
    task_type = task.get("type") or ""
    if _delivery_complete(result_json, outputs, task_type):
        raise AppError(400, "生成结果已取回", reason="invalid_argument")
    stage = "delivery_paused"
    cur = conn.execute("UPDATE tasks SET stage = ? WHERE id = ? AND user_id = ? AND status = 'succeeded'",
                       (stage, task["id"], user_id))
    conn.commit()
    if cur.rowcount != 1:
        raise AppError(500, INTERNAL_MSG, reason="internal")
    stored, _errs = _stored_outputs(conn, [task["id"]])
    if _delivery_complete(result_json, stored.get(task["id"], []), task_type):
        stage = "生成完成"
        conn.execute("UPDATE tasks SET stage = ? WHERE id = ? AND user_id = ? AND status = 'succeeded'",
                     (stage, task["id"], user_id))
        conn.commit()
    task["stage"] = stage
    # 暂停取回返回原始任务 + 投递附件，不经输出脱敏。
    detail = raw_task_json(task)
    facts = _outcome_facts(conn, [task])
    stored, errs = _stored_outputs(conn, [task["id"]])
    blocked = persisted_failure_blocks_retry(task.get("error"), task.get("stage"), task.get("error_code"))
    outputs, state, outcome, proj_stage = project_with_facts(
        task, stored.get(task["id"], []), errs.get(task["id"]), blocked, facts[task["id"]])
    detail["outcome"] = outcome
    if outputs:
        detail["outputs"] = [_output_json(output) for output in outputs]
    if state:
        detail["resultState"] = state
    detail["stage"] = proj_stage
    return detail


def cancel_task(conn, user_id, task_id):
    task = _full_task_row(conn, user_id, task_id)
    if task is None:
        # 查不到任务报 400，message 保持原文不改写。
        raise AppError(400, "record not found", reason="invalid_argument")
    if task["status"] == "succeeded":
        return _pause_generation_download(conn, user_id, task)
    if task["status"] not in ("queued", "running"):
        if task["status"] == "cancelled":
            return _present_detail(conn, task)
        raise AppError(400, f"任务当前状态为 {task['status']}，无法取消", reason="invalid_argument")
    _hydrate_provider_request_ids(conn, [task])
    now = _db_now()
    cur = conn.execute(
        "UPDATE tasks SET status = 'cancelled', stage = '任务已取消', error = '任务已取消', "
        "completed_at = ?, lease_owner = '', lease_expires_at = NULL, updated_at = ? "
        "WHERE id = ? AND user_id = ? AND status = ?",
        (now, now, task_id, user_id, task["status"]))
    conn.commit()
    if cur.rowcount != 1:
        latest = _full_task_row(conn, user_id, task_id)
        if latest is not None and latest["status"] == "cancelled":
            return _present_detail(conn, latest)
        raise AppError(400, "任务状态已变化，请刷新后重试", reason="invalid_argument")
    task["status"] = "cancelled"
    task["stage"] = "任务已取消"
    task["error"] = "任务已取消"
    task["completed_at"] = now
    from .. import textreplay
    textreplay._finalize(conn, task_id, "cancelled")
    return _present_detail(conn, task)

# ---- 任务重试 ----

_RETRY_ONLY_FAILED = "only failed or cancelled tasks can be retried"
_CREATION_RETRY_CONFLICT = "智能创作重做需要新的报价批准，请回到创作会话继续"
_RETIRED_AGENT = "Agent 能力已下线，请在画布中手动创建节点并生成"
_CANCEL_PENDING_RETRY = "上一次取消请求仍在确认中，请稍后重试"
_MODERATION_RETRY = "内容未通过安全审核，请修改提示词或参考图后重新生成；原任务不能直接重试"
_SUBMISSION_UNCERTAIN_RETRY = "提交结果尚未确认，请先查询原任务，不要立即重新提交"
_DOWNLOAD_FAILURE_RETRY = "生成结果下载失败，请先重新加载或查询原任务，不要立即重新提交"
_NOT_RETRYABLE = "任务已被其他请求重新入队，请勿重复重试"


def _retired_agent_task(task):
    op = (task.get("operation") or "").strip()
    if op.startswith("cloud_agent") or op == "agent_memory_compact":
        return True
    input_json = (task.get("input_json") or "").strip()
    if not input_json:
        return False
    import json
    try:
        probe = json.loads(input_json)
    except ValueError:
        return False
    return isinstance(probe, dict) and probe.get("cloudAgent") is not None


def _delivery_projection(conn, task):
    detail = raw_task_json(task)
    facts = _outcome_facts(conn, [task])
    stored, errs = _stored_outputs(conn, [task["id"]])
    blocked = persisted_failure_blocks_retry(task.get("error"), task.get("stage"), task.get("error_code"))
    outputs, state, outcome, proj_stage = project_with_facts(
        task, stored.get(task["id"], []), errs.get(task["id"]), blocked, facts[task["id"]])
    detail["outcome"] = outcome
    if outputs:
        detail["outputs"] = [_output_json(output) for output in outputs]
    if state:
        detail["resultState"] = state
    detail["stage"] = proj_stage
    return detail


def _resume_generation_download(conn, user_id, task):
    # succeeded+delivery_paused/timed_out → 置为「正在取回结果」。
    cur = conn.execute("UPDATE tasks SET stage='正在取回结果' WHERE id=? AND user_id=? AND status='succeeded'",
                       (task["id"], user_id))
    conn.commit()
    if cur.rowcount != 1:
        raise RuntimeError("task state changed concurrently")
    task["stage"] = "正在取回结果"
    return _delivery_projection(conn, task)


_IMAGE_RECOVERY_MSG = "图片结果尚未确认，已停止自动重发；请保留任务记录并联系支持查询结果"


def _recover_accepted_image(conn, user_id, task):
    # 仅 failed canvas_image；从 api_call_logs 的创建回执恢复。
    # 返回 (detail, handled)；无回执/非 2xx → (None, False) 落回核心 retry。
    import json
    rows = conn.execute(
        "SELECT status_code, status, api_format, path, response_body FROM api_call_logs "
        "WHERE user_id=? AND task_id=? AND capability='image' AND request_kind='create' AND method='POST' "
        "ORDER BY created_at DESC", (user_id, task["id"])).fetchall()
    if len(rows) > 1:
        uncertain = sum(1 for r in rows if r[0] is None or r[0] == 0 or 200 <= r[0] < 300)
        if uncertain > 0:
            raise RuntimeError(_IMAGE_RECOVERY_MSG)
        return None, False
    if len(rows) != 1:
        return None, False
    status_code, status, api_format, path, response_body = rows[0]
    sc = status_code or 0
    if sc < 200 or (200 <= sc < 300 and (sc != 200 or status != "succeeded" or api_format != "openai"
                                          or not (path or "").endswith(("/images/generations", "/images/edits")))):
        raise RuntimeError(_IMAGE_RECOVERY_MSG)
    if sc < 200 or sc >= 300:
        return None, False
    try:
        payload = json.loads(response_body or "")
    except ValueError:
        raise RuntimeError(_IMAGE_RECOVERY_MSG)
    body_data = payload.get("data") if isinstance(payload, dict) else None
    body_error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(body_data, list) or not body_data or (body_error is not None):
        raise RuntimeError(_IMAGE_RECOVERY_MSG)
    images = [{"url": item.get("url")} for item in body_data if isinstance(item, dict)]
    result_json = json.dumps({"mode": "image", "images": images}, ensure_ascii=False, separators=(",", ":"))
    cur = conn.execute(
        "UPDATE tasks SET status='succeeded', stage='生成完成', progress=100, error='', error_code='', "
        "failure_diagnostics=NULL, result_json=?, completed_at=?, updated_at=? "
        "WHERE id=? AND user_id=? AND status='failed'",
        (result_json, _db_now(), _db_now(), task["id"], user_id))
    conn.commit()
    if cur.rowcount != 1:
        raise RuntimeError("task state changed concurrently")
    updated = _full_task_row(conn, user_id, task["id"])
    return _present_detail(conn, updated), True


def retry_task(conn, user_id, task_id, data_dir=None):
    import json
    from .. import localcrypto

    from ..failure import classify as failure_classify

    from ..media import preflight as media_preflight

    from ..task import admission as task_admission

    from ..task import capability as task_capability

    from ..task import persist as task_persist
    from ...runtime.dbutil import _tx
    task = _full_task_row(conn, user_id, task_id)
    if task is None:
        # 查不到任务抛 RuntimeError，而非 AppError：由调用方区分处理。
        raise RuntimeError("record not found")
    # app 层 RetryTask 特例：succeeded+交付暂停 → 恢复取回；failed canvas_image → 回执恢复。
    if task["status"] == "succeeded" and task.get("stage") in ("delivery_paused", "delivery_timed_out"):
        return _resume_generation_download(conn, user_id, task)
    if task["type"] == "canvas_image" and task["status"] == "failed":
        restored, handled = _recover_accepted_image(conn, user_id, task)
        if handled:
            return restored
    if (task.get("creation_submission_id") or "").strip():
        raise AppError(409, _CREATION_RETRY_CONFLICT, reason="conflict")
    if _retired_agent_task(task):
        raise AppError(400, _RETIRED_AGENT)
    if task["status"] not in ("failed", "cancelled"):
        raise AppError(400, _RETRY_ONLY_FAILED)
    task_admission._validate_image_retry(conn, task)
    if task.get("provider_cancel_status") == "requested":
        raise AppError(400, _CANCEL_PENDING_RETRY)
    error = task.get("error") or ""
    error_code = task.get("error_code") or ""
    moderation = failure_classify.is_content_moderation_failure(error)
    if error_code.strip():
        moderation = failure_classify._persisted_failure(error, error_code).is_moderation()
    if moderation:
        raise AppError(400, _MODERATION_RETRY)
    effective_stage, effective_code = task.get("stage") or "", error_code
    if task.get("recovery_outcome") == "no_result" and effective_stage == "submission_unknown":
        effective_stage, effective_code = "", ""
    if failure_classify.persisted_failure_blocks_retry(error, effective_stage, effective_code):
        category = failure_classify.persisted_task_category(error, effective_stage, effective_code)
        if effective_stage == "submission_unknown" or category == "submission_uncertain":
            raise AppError(400, _SUBMISSION_UNCERTAIN_RETRY)
        if category == "download_failed":
            raise AppError(400, _DOWNLOAD_FAILURE_RETRY)
        message = failure_classify.classify_text(error).user_message()
        if error_code:
            message, _ = failure_classify.persisted_failure_view(error, effective_stage, effective_code)
        raise AppError(400, message)
    decrypted = localcrypto.decrypt_input_json(task.get("input_json") or "", data_dir)
    task_input = json.loads(decrypted) if decrypted.strip() else {}
    # PrepareRetry：logical model 路由延后（此处拿不到 logical model）；portrait 报价校验。
    task_capability.validate_portrait_task_quote(task_input, data_dir)
    if not (task.get("provider_request_id") or ""):
        media_preflight.validate_media_transport(task_input)
    limit = task_persist.ACTIVE_TASK_LIMIT
    now = _db_now()
    with _tx(conn):
        task_persist.require_task_scope_active(conn, user_id, task.get("project_id") or "")
        ids = task_persist._task_input_resource_ids(task.get("input_json") or "")
        task_persist._require_ready_owned_resources(conn, user_id, ids)
        if task_persist.active_task_count(conn, user_id) >= limit:
            raise AppError(400, task_persist.active_limit_message(limit))
        cur = conn.execute(
            "UPDATE tasks SET status='queued', stage='等待队列调度', progress=5, error='', error_code='', "
            "failure_diagnostics=NULL, recovery_outcome=NULL, opendesign_usage_state=NULL, opendesign_billing_state=NULL, "
            "opendesign_reconcile_deadline=NULL, image_job_id='', result_json='', text_draft='', started_at=NULL, "
            "completed_at=NULL, provider_request_id='', poll_stage='', next_poll_at=NULL, provider_cancel_status='', "
            "provider_cancel_error='', provider_cancel_attempts=0, provider_cancel_requested_at=NULL, "
            "provider_cancelled_at=NULL, provider_cancel_next_check_at=NULL, route_run=route_run+1, "
            "lease_owner='', lease_expires_at=NULL, updated_at=? "
            "WHERE id=? AND user_id=? AND status IN ('failed','cancelled')",
            (now, task_id, user_id))
        if cur.rowcount != 1:
            raise AppError(400, _NOT_RETRYABLE)
        conn.execute("DELETE FROM task_text_delta WHERE user_id=? AND task_id=?", (user_id, task_id))
    updated = _full_task_row(conn, user_id, task_id)
    return _present_detail(conn, updated)

# ---- 任务人工恢复 ----
#
# 绝不新建任务；manual 标志才允许按原 key 补交冻结请求（上游去重，至多扣费一次）。

_RECOVER_UNSUPPORTED_TYPE = "该任务类型不支持人工恢复，请根据任务结论重新生成"
_RECOVER_UNSUPPORTED_STATUS = "任务当前状态不支持人工恢复"
_DRAIN_RECOVER = "服务正在维护，请稍后再试"


def _reset_recovery_backoff(conn, user_id, task_id):
    conn.execute("UPDATE tasks SET next_poll_at=NULL, recovery_outcome=NULL WHERE id=? AND user_id=?",
                 (task_id, user_id))
    conn.commit()


def _record_missing_receipt(conn, task, user_id):
    conn.execute("UPDATE tasks SET recovery_outcome='no_result', stage='submission_unknown' "
                 "WHERE id=? AND user_id=?", (task["id"], user_id))
    conn.commit()


async def recover_task(conn, user_id, task_id, data_dir=None, manual=True, client=None, allow_http_test=False):
    task = _full_task_row(conn, user_id, task_id)
    if task is None:
        raise RuntimeError("record not found")
    if _retired_agent_task(task):
        raise AppError(400, _RETIRED_AGENT)
    _hydrate_provider_request_ids(conn, [task])
    status = task["status"]
    if status in ("queued", "running"):
        return _present_detail(conn, task)
    if status == "succeeded":
        return _resume_generation_download(conn, user_id, task)
    if status == "failed":
        _reset_recovery_backoff(conn, user_id, task_id)
        ttype = task.get("type") or ""
        op = (task.get("operation") or "").strip()
        is_processing = op in ("media.upscale", "media.upscale.topaz", "media.video.subtitle_erase",
                                "subtitle_erase", "watermark_erase", "privacy_protect")
        if ttype == "canvas_image" and not is_processing:
            restored, handled = _recover_accepted_image(conn, user_id, task)
            if handled:
                return restored
            raise AppError(400, _RECOVER_UNSUPPORTED_TYPE)
        if ttype == "canvas_audio":
            # 音频有自己的恢复路径：不能按视频/超分的托管媒体语义去查上游。
            return await _recover_audio_task(conn, user_id, task, data_dir)
        if is_processing:
            # 处理类任务（超分/去字幕）按用户自己的处理协议恢复。
            from . import processing_worker as task_processing_worker
            return await task_processing_worker.recover_processing_task(conn, user_id, task_id, data_dir)
        if ttype in ("canvas_video",) or ttype.startswith("video_"):
            raise AppError(400, "该任务的视频协议恢复在本地版尚未适配，请根据任务结论重新生成")
        raise AppError(400, _RECOVER_UNSUPPORTED_TYPE)
    raise AppError(400, _RECOVER_UNSUPPORTED_STATUS)


async def _recover_audio_task(conn, user_id, task, data_dir=None):
    """音频任务的人工恢复：只认音频自己的上游回执，不按视频/超分语义查询。

    同步协议没有上游任务 ID，无法取回；异步协议凭 provider_request_id 回上游取结果。
    """
    import json
    from .. import localcrypto
    from ..generation import executor as generation_executor

    _hydrate_provider_request_ids(conn, [task])
    req_id = (task.get("provider_request_id") or "").strip()
    if not req_id:
        _record_missing_receipt(conn, task, user_id)
        raise AppError(400, "该音频任务没有可恢复的上游回执，请根据任务结论重新生成")
    decrypted = localcrypto.decrypt_input_json(task.get("input_json") or "", data_dir)
    try:
        input_ = json.loads(decrypted) if decrypted.strip() else {}
    except ValueError:
        input_ = {}
    config = dict(input_.get("config") or {})
    config.setdefault("model", task.get("model") or "")
    config["protocol"] = (config.get("interfaceType") or config.get("protocol") or "").strip()
    try:
        result = await generation_executor.recover_async_audio_task(config, req_id)
    except Exception as err:
        raise AppError(400, str(err))
    audio = dict(result.get("audio") or {})
    resource_id = ""
    if data_dir:
        from ..media import materialize as media_materialize
        stored = await media_materialize.materialize_audio_resource(audio, conn, data_dir, user_id, config)
        resource_id = stored.get("resourceId") or ""
        audio = {**stored, "url": "/api/resources/" + resource_id + "/file",
                 "storageKey": "resource:" + resource_id}
    result["audio"] = audio
    result["outputs"] = ([{"outputIndex": 0, "mediaType": "audio", "resourceId": resource_id,
                            "providerArtifactRef": "resource:" + resource_id}] if resource_id else [])
    conn.execute("UPDATE tasks SET status='succeeded', stage='已完成', progress=100, result_json=?, "
                 "error='', completed_at=?, updated_at=? WHERE id=? AND user_id=?",
                 (json.dumps(result, ensure_ascii=False), _db_now(), _db_now(), task["id"], user_id))
    conn.commit()
    return _present_detail(conn, _full_task_row(conn, user_id, task["id"]))


async def query_failed_video_task(conn, user_id, task_id, data_dir=None, manual=True,
                                  client=None, allow_http_test=False):
    """人工查询上游状态。

    处理类任务（AI 超分 / 视频去字幕）按用户自己的处理协议查询上游回执；
    官方托管媒体服务已下线，通用视频协议的上游查询在本地版尚未适配。
    """
    from . import processing_worker as task_processing_worker
    task = _full_task_row(conn, user_id, task_id)
    if task is None or not task["id"]:
        raise AppError(400, "任务不存在")
    if task["status"] != "failed":
        raise AppError(400, "只能人工查询状态为失败的任务")
    op = (task.get("operation") or "").strip()
    if op in ("media.upscale", "media.upscale.topaz", "media.video.subtitle_erase",
              "subtitle_erase", "watermark_erase", "privacy_protect"):
        result = await task_processing_worker.recover_processing_task(conn, user_id, task_id, data_dir)
        return {"task": result, "providerStatus": "completed", "recovered": True}
    raise AppError(400, "该任务的视频协议查询在本地版尚未适配，请根据任务结论重新生成")
