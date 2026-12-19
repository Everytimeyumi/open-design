"""B4c-3 任务只读投影：列表/摘要/outcome/失败视图（无运行时副作用）。

失败分类当前覆盖：已存 errorCode 的结论路径 + 规范持久化文案的类目匹配 +
纯中文自定义文案兜底；原始 provider JSON/HTML/URL 文案的全量 ClassifyText、
failureDiagnostics 脱敏、Seedream 输出绑定随 B4c-4/P4 补齐（切流前置项）。
"""
import json
import re

from ...kernel.errors import AppError
from ...kernel.timestamps import format_ts, parse_ts

from ..failure.classify import (  # noqa: F401
    REQUEST_NOT_SENT, Failure, classify_text, is_content_moderation_failure,
    persisted_failure_blocks_retry, persisted_failure_view,
)
from ..failure.copies import is_input_rejected_code
from ..failure.diagnostics import correct_persisted_vod_parameter_failure, sanitize_task_diagnostics


def _truncate_runes(value, limit):
    if len(value) <= limit:
        return value
    return value[:limit] + "..."


def client_context_from_input(raw):
    try:
        input_doc = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if input_doc is None:
        input_doc = {}
    if not isinstance(input_doc, dict):
        return None
    metadata = input_doc.get("metadata")
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, dict):
        return None
    string_keys = ("source", "sceneId", "nodeId", "conversationId", "messageId", "domainProjectId",
                   "chapterId", "operation", "shotId", "workflowStepId", "artifactType")
    for key in string_keys:
        if key in metadata and not isinstance(metadata[key], str):
            return None
    for key in ("batchIndex", "batchCount"):
        if key in metadata and (isinstance(metadata[key], bool) or not isinstance(metadata[key], int)):
            return None

    def text(key):
        return metadata.get(key) or ""

    def integer(key):
        return metadata.get(key) or 0

    ctx = {"nodeId": text("nodeId")}
    source = text("source")
    if source == "director-panorama" and text("sceneId"):
        ctx["source"] = source
        ctx["sceneId"] = text("sceneId")
        return {k: v for k, v in ctx.items() if v}
    if source == "create-page" and text("conversationId") and text("messageId"):
        ctx["conversationId"] = text("conversationId")
        ctx["messageId"] = text("messageId")
        if integer("batchIndex"):
            ctx["batchIndex"] = integer("batchIndex")
        if integer("batchCount"):
            ctx["batchCount"] = integer("batchCount")
        return {k: v for k, v in ctx.items() if v}
    if text("shotId") and text("workflowStepId"):
        for key in ("domainProjectId", "shotId", "workflowStepId", "artifactType"):
            if text(key):
                ctx[key] = text(key)
        return {k: v for k, v in ctx.items() if v}
    chapter_operation = ""
    if text("operation") == "chapter_character_breakdown":
        chapter_operation = "characters"
    elif source == "short-drama-chapter-storyboard":
        chapter_operation = "storyboard"
    if not chapter_operation or not text("domainProjectId") or not text("chapterId"):
        return {k: v for k, v in ctx.items() if v} or None
    ctx["domainProjectId"] = text("domainProjectId")
    ctx["chapterId"] = text("chapterId")
    ctx["chapterOperation"] = chapter_operation
    return {k: v for k, v in ctx.items() if v}


def _id_from_file_url(value):
    prefix = "/api/resources/"
    value = (value or "").strip()
    index = value.find(prefix)
    if index < 0:
        return ""
    remainder = value[index + len(prefix):]
    if not remainder:
        return ""
    for separator in "/?#":
        end = remainder.find(separator)
        if end >= 0:
            remainder = remainder[:end]
    return remainder


def _valid_id(value):
    value = (value or "").strip()
    if not value or len(value) > 80:
        return ""
    for char in value:
        if not (char.isascii() and (char.isalnum() or char in "-_")):
            return ""
    return value


def _resource_id(value):
    value = (value or "").strip()
    if value.startswith("resource:"):
        return _valid_id(value[len("resource:"):])
    return _valid_id(_id_from_file_url(value))


def _find_media_preview(value, hint):
    if isinstance(value, str):
        text = value.strip()
        if not _id_from_file_url(text) and not text.startswith(("http://", "https://")):
            return "", ""
        kind = hint
        lower = text.lower()
        if ".mp4" in lower or ".webm" in lower or ".mov" in lower:
            kind = "video"
        elif kind != "video":
            kind = "image"
        return text, kind
    if isinstance(value, list):
        for child in value:
            url, kind = _find_media_preview(child, hint)
            if url:
                return url, kind
        return "", ""
    if isinstance(value, dict):
        for key in ("images", "image", "videos", "video", "audios", "audio", "dataUrl", "url", "resultUrl", "outputUrl"):
            if key not in value:
                continue
            child_hint = hint
            if key in ("videos", "video"):
                child_hint = "video"
            elif key in ("images", "image"):
                child_hint = "image"
            url, kind = _find_media_preview(value[key], child_hint)
            if url:
                return url, kind
    return "", ""


def _find_media_poster(value):
    if isinstance(value, list):
        for child in value:
            poster = _find_media_poster(child)
            if poster:
                return poster
        return ""
    if isinstance(value, dict):
        for key in ("posterUrl", "posterURL", "thumbnailUrl", "thumbnailURL", "coverUrl",
                    "coverURL", "poster", "thumbnail", "cover"):
            if key not in value:
                continue
            url, kind = _find_media_preview(value[key], "image")
            if url and kind == "image":
                return url
        for child in value.values():
            poster = _find_media_poster(child)
            if poster:
                return poster
    return ""


def media_preview_with_poster(raw, task_type):
    if not (raw or "").strip():
        return "", "", ""
    try:
        payload = json.loads(raw)
    except ValueError:
        return "", "", ""
    default_kind = "video" if "video" in (task_type or "").lower() else "image"
    preview_url, preview_kind = _find_media_preview(payload, default_kind)
    poster_url = _find_media_poster(payload)
    if preview_kind == "image" and not poster_url:
        poster_url = preview_url
    return preview_url, preview_kind, poster_url


def _output_from_value(value, media_type, index):
    output = {"outputIndex": index, "mediaType": media_type}
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        rid = _resource_id(text)
        if rid:
            output["resourceId"] = rid
            output["providerArtifactRef"] = "resource:" + rid
            return output
        output["providerArtifactRef"] = text
        return output
    if isinstance(value, dict):
        rid = value.get("resourceId")
        rid = rid.strip() if isinstance(rid, str) else ""
        valid = _valid_id(rid)
        if valid:
            output["resourceId"] = valid
        for key in ("storageKey", "url", "dataUrl", "resultUrl", "outputUrl"):
            item = value.get(key)
            text = item.strip() if isinstance(item, str) else ""
            if not text:
                continue
            rid = _resource_id(text)
            if rid:
                output.setdefault("resourceId", rid)
                output.setdefault("providerArtifactRef", "resource:" + rid)
                continue
            output.setdefault("providerArtifactRef", text)
        if not output.get("resourceId") and not output.get("providerArtifactRef"):
            return None
        if not output.get("providerArtifactRef") and output.get("resourceId"):
            output["providerArtifactRef"] = "resource:" + output["resourceId"]
        return output
    return None


def canonical_outputs(result_json, task_type):
    if not (result_json or "").strip():
        return []
    try:
        payload = json.loads(result_json)
    except ValueError:
        return []
    if not isinstance(payload, dict):
        return []
    if task_type == "depth_capture":
        output = _output_from_value(payload.get("video"), "video", 0)
        return [output] if output and output.get("resourceId") else []
    for key, media in (("images", "image"), ("videos", "video"), ("audios", "audio")):
        items = payload.get(key)
        if isinstance(items, list) and items:
            outputs = []
            for index, item in enumerate(items):
                output = _output_from_value(item, media, index)
                if output:
                    outputs.append(output)
            if outputs:
                return outputs
    for key, media in (("image", "image"), ("video", "video"), ("audio", "audio")):
        if key in payload:
            output = _output_from_value(payload[key], media, 0)
            if output:
                return [output]
    return []


def expects_media_output(task_type):
    task_type = (task_type or "").strip()
    if task_type.startswith(("canvas_image", "canvas_video", "canvas_audio", "video_")):
        return True
    return task_type in ("upscale", "timeline_render", "depth_capture", "canvas_media_transform")


def inspect_result_json(result_json, task_type):
    outputs = canonical_outputs(result_json, task_type)
    if outputs:
        return outputs, ""
    if not (result_json or "").strip():
        return [], ""
    try:
        payload = json.loads(result_json)
    except ValueError:
        return [], "invalid_result_json"
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        return [], "invalid_result_json"
    for key in ("images", "image", "videos", "video", "audios", "audio"):
        if key in payload:
            return [], "unusable_" + key
    if expects_media_output(task_type):
        return [], "missing_media_outputs"
    return [], ""


def result_state(status, outputs, failed_retry_blocked):
    if status == "succeeded":
        if not outputs:
            return "READY"
        ready, retryable, permanent = True, False, False
        for output in outputs:
            if output.get("materializedAssetId"):
                continue
            ready = False
            code = output.get("materializationErrorCode", "")
            if code in ("resource_foreign", "asset_foreign", "unsupported_result_shape"):
                permanent = True
            elif code in ("resource_not_ready", "resource_missing", "persist_failed", "delivery_unreadable"):
                retryable = True
            elif code:
                retryable = True
        if ready:
            return "READY"
        if permanent and not retryable:
            return "FAILED_PERMANENT"
        if retryable or permanent:
            return "FAILED_RETRYABLE"
        return "PENDING_MATERIALIZATION"
    if status == "failed":
        return "FAILED_PERMANENT" if failed_retry_blocked else "FAILED_RETRYABLE"
    return "NOT_AVAILABLE"


def _target_binding_from_input(input_json):
    if not (input_json or "").strip():
        return {}
    try:
        doc = json.loads(input_json)
    except ValueError:
        return {}
    metadata = doc.get("metadata") if isinstance(doc, dict) else None
    if not isinstance(metadata, dict):
        metadata = {}
    binding = {}
    for key in ("nodeId", "messageId", "conversationId", "source"):
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            binding[key] = value.strip()
    return binding


def _bind_output(output, task_id, binding):
    output = dict(output)
    output["effectKey"] = "materialize:" + task_id.strip() + ":" + str(output["outputIndex"])
    if not output.get("providerArtifactRef") and output.get("resourceId"):
        output["providerArtifactRef"] = "resource:" + output["resourceId"]
    if binding:
        output["targetBinding"] = dict(binding)
    return output


def _output_json(output):
    out = {"outputIndex": output["outputIndex"], "mediaType": output["mediaType"]}
    for key in ("providerArtifactRef", "materializedAssetId", "materializationErrorCode",
                "resourceId", "effectKey"):
        if output.get(key):
            out[key] = output[key]
    if output.get("targetBinding"):
        out["targetBinding"] = output["targetBinding"]
    return out


def _seedream_family(model):
    normalized = (model or "").strip().lower()
    for prefix in ("doubao-", "dola-"):
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix):]
            break
    if not normalized.startswith("seedream-"):
        return ""
    suffix = normalized[len("seedream-"):]
    for prefix, family in (("5-5-", "5.5"), ("5.5", "5.5"), ("5-0-pro-", "pro"),
                           ("5-0-flash-", "flash"), ("5-0-", "lite"), ("4-5-", "4.5"), ("4-0-", "4.0")):
        if suffix.startswith(prefix):
            return family
    return ""


def _seedream_output_root(task):
    if task.get("type") != "canvas_image":
        return ""
    name = task.get("model") or ""
    if "::" in name:
        name = name.rsplit("::", 1)[1]
    if not _seedream_family(name):
        return ""
    try:
        doc = json.loads(task.get("input_json") or "")
    except ValueError:
        return ""
    metadata = doc.get("metadata") if isinstance(doc, dict) else None
    if not isinstance(metadata, dict):
        metadata = {}
    output_node_ids = metadata.get("outputNodeIds")
    if not isinstance(output_node_ids, list):
        output_node_ids = []
    if len(output_node_ids) > 1:
        return ""
    if len(output_node_ids) == 1:
        value = output_node_ids[0]
        return value.strip() if isinstance(value, str) else ""
    node_id = metadata.get("nodeId")
    return node_id.strip() if isinstance(node_id, str) else ""


def _seedream_output_node_id(task, index):
    root = _seedream_output_root(task)
    if not root or index < 0 or index > 99:
        return ""
    if index == 0:
        return root
    return "image-output-" + task["id"] + "-" + str(index)


def _output_binding(task, index):
    binding = _target_binding_from_input(task.get("input_json") or "")
    if _seedream_output_root(task):
        binding["nodeId"] = _seedream_output_node_id(task, index)
    return binding


def project_with_facts(task, stored, load_err, failed_retry_blocked, facts):
    parsed, unusable = inspect_result_json(task.get("result_json") or "", task.get("type") or "")
    if load_err:
        outputs = parsed or [{"outputIndex": 0, "mediaType": "image"}]
        outputs = [dict(output, materializedAssetId="",
                        materializationErrorCode="delivery_unreadable") for output in outputs]
        outputs = [_bind_output(output, task["id"], _output_binding(task, output["outputIndex"]))
                   for output in outputs]
        state, stage = "FAILED_RETRYABLE", task.get("stage") or ""
    else:
        if not parsed:
            parsed = stored
        by_index = {output["outputIndex"]: output for output in stored}
        merged = []
        for output in parsed:
            output = by_index.get(output["outputIndex"], output)
            if not output.get("materializedAssetId") and task.get("stage") in ("delivery_paused", "delivery_timed_out"):
                output = dict(output, materializationErrorCode=task["stage"])
            merged.append(_bind_output(output, task["id"], _output_binding(task, output["outputIndex"])))
        state = result_state(task.get("status"), merged, failed_retry_blocked)
        if unusable and not merged and task.get("status") == "succeeded":
            state = "FAILED_PERMANENT"
        stage = task.get("stage") or ""
        if task.get("status") == "succeeded" and state == "READY" and merged:
            if stage in ("正在取回结果", "delivery_paused", "delivery_timed_out"):
                stage = "生成完成"
        outputs = merged
    facts = dict(facts)
    if load_err:
        facts["unreadable"] = True
    outcome = compute_outcome(task, state, facts)
    return outputs, state, outcome, stage


def _media_state_in(state, values):
    return (state or "").strip().lower() in values


def _is_upscale(task):
    if (task.get("operation") or "").startswith("media.upscale."):
        return True
    input_json = task.get("input_json") or ""
    if '"upscale"' not in input_json:
        return False
    try:
        doc = json.loads(input_json)
    except ValueError:
        return False
    return isinstance(doc, dict) and isinstance(doc.get("upscale"), dict)


def _provider_refunded_failure_reason(task, diagnostics):
    if diagnostics and is_input_rejected_code(diagnostics.get("providerCode")):
        return "input_rejected"
    recovery = task.get("recovery_outcome")
    if recovery == "no_result":
        return "no_result"
    if recovery == "unrecoverable":
        return "result_unrecoverable"
    return "task_failed"


def compute_outcome(task, result_state_value, facts):
    def out(phase, regenerate, reason, deadline=""):
        outcome = {"phase": phase, "regenerate": regenerate, "reason": reason}
        if deadline:
            outcome["reconcileDeadline"] = deadline
        return outcome

    status = task.get("status")
    if status in ("queued", "running"):
        return out("running", "blocked", "task_running")
    if status == "succeeded":
        if result_state_value == "READY":
            return out("ready", "allowed", "result_ready")
        if result_state_value == "FAILED_PERMANENT":
            return out("failed", "confirm", "result_unrecoverable")
        if result_state_value in ("PENDING_MATERIALIZATION", "MATERIALIZING"):
            return out("fetching", "blocked", "result_fetching")
        return out("retrievable", "blocked", "delivery_pending")
    if facts.get("unreadable"):
        return out("retrievable", "blocked", "evidence_unavailable")
    usage = task.get("opendesign_usage_state")
    billing = task.get("opendesign_billing_state")
    deadline = (task.get("opendesign_reconcile_deadline") or "").strip()
    recovery = task.get("recovery_outcome")
    terminal_recovery = recovery in ("no_result", "unrecoverable")
    diagnostics = task.get("_diagnostics")
    settlement_pending = (usage is not None and _media_state_in(usage, ("pending", "reserved"))) or \
        (billing is not None and _media_state_in(billing, ("", "reserved", "precharged")))
    if settlement_pending:
        return out("failed", "blocked", "settlement_pending", deadline)
    usage_state = (usage or "").strip().lower()
    if usage_state == "completed":
        if terminal_recovery:
            return out("failed", "confirm", "charged_result_unrecoverable")
        return out("retrievable", "blocked", "provider_result_pending")
    if usage_state == "failed":
        return out("failed", "allowed", _provider_refunded_failure_reason(task, diagnostics))
    billing_state = (billing or "").strip().lower()
    if billing_state == "settled":
        if terminal_recovery:
            return out("failed", "confirm", "charged_result_unrecoverable")
        return out("retrievable", "blocked", "image_recovery_pending")
    if billing_state == "refunded":
        return out("failed", "allowed", _provider_refunded_failure_reason(task, diagnostics))
    regenerate = "confirm"
    provably_not_submitted = False
    if not facts.get("image_response_accepted") and not task.get("provider_request_id"):
        dispatch = facts.get("dispatch_state")
        if dispatch in ("not_sent", "rejected_no_job"):
            provably_not_submitted = True
        elif dispatch not in ("accepted", "submission_unknown"):
            provably_not_submitted = bool(facts.get("request_not_sent"))
    explicit_upstream_rejection = False
    if diagnostics and diagnostics.get("source") == "upstream_http" and diagnostics.get("stage") == "提交请求":
        status = diagnostics.get("httpStatus")
        if isinstance(status, int) and 400 <= status <= 599:
            explicit_upstream_rejection = True
    if not explicit_upstream_rejection and re.search(r"(?<!查询)接口返回\s*[45]\d\d\b", task.get("error") or ""):
        explicit_upstream_rejection = True
    if task.get("type") == "depth_capture" or provably_not_submitted or explicit_upstream_rejection:
        regenerate = "allowed"
    if diagnostics and is_input_rejected_code(diagnostics.get("providerCode")):
        return out("failed", "confirm", "input_rejected")
    if recovery == "unrecoverable":
        return out("failed", "confirm", "result_unrecoverable")
    if recovery == "no_result":
        return out("failed", regenerate, "no_result")
    dispatch = facts.get("dispatch_state")
    pending_image_receipt = facts.get("has_image_receipt") and dispatch not in ("rejected_no_job", "not_sent")
    if task.get("type") == "canvas_image" and not _is_upscale(task) and (
            pending_image_receipt or facts.get("image_response_accepted") or facts.get("safe_image_replay")
            or dispatch in ("accepted", "submission_unknown") or task.get("stage") == "submission_unknown"):
        return out("retrievable", "blocked", "image_recovery_pending")
    if task.get("provider_request_id") or (
            (task.get("type") in ("canvas_video", "canvas_audio")
             or (task.get("type") or "").startswith("video_") or _is_upscale(task))
            and (dispatch == "submission_unknown" or task.get("stage") == "submission_unknown")):
        return out("retrievable", "blocked", "provider_result_pending")
    return out("failed", regenerate, "task_failed")


_TASK_SELECT = ("SELECT id, user_id, route_run, recovery_outcome, opendesign_usage_state, opendesign_billing_state, "
                "opendesign_reconcile_deadline, image_job_id, project_id, type, status, stage, progress, prompt, "
                "operation, provider, model, input_json, result_json, error, error_code, failure_diagnostics, "
                "provider_request_id, provider_cancel_status, provider_cancel_error, provider_cancel_attempts, "
                "provider_cancel_requested_at, provider_cancelled_at, provider_cancel_next_check_at, attempts, "
                "started_at, completed_at, created_at, updated_at FROM tasks")
_ACTIVE_FILTER = (" AND (status NOT IN ('failed','cancelled') OR recovery_outcome IS NULL "
                  "OR recovery_outcome NOT IN ('no_result','unrecoverable')) "
                  "AND (status <> 'succeeded' OR type NOT IN ('text','canvas_text'))")


def _rows(conn, sql, params=()):
    cursor = conn.execute(sql, params)
    columns = [d[0] for d in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _needs_outcome_provider_request_id(task):
    if task.get("provider_request_id"):
        return False
    if task.get("status") not in ("failed", "cancelled"):
        return False
    return task.get("recovery_outcome") not in ("no_result", "unrecoverable")


def _hydrate_provider_request_ids(conn, tasks):
    missing = [task["id"] for task in tasks if _needs_outcome_provider_request_id(task)]
    if not missing:
        return
    placeholders = ",".join("?" * len(missing))
    rows = _rows(conn, "SELECT task_id, provider_request_id, created_at FROM api_call_logs "
                       f"WHERE task_id IN ({placeholders}) AND provider_request_id <> '' "
                       "AND (status <> 'failed' OR (request_kind IS NOT NULL AND request_kind <> '' "
                       "AND request_kind <> 'create')) ORDER BY created_at DESC", missing)
    latest = {}
    for row in rows:
        if row["task_id"] in latest:
            continue
        trimmed = (row["provider_request_id"] or "").strip()
        if trimmed:
            latest[row["task_id"]] = trimmed
    for task in tasks:
        if _needs_outcome_provider_request_id(task):
            task["provider_request_id"] = latest.get(task["id"], "")


def _outcome_facts(conn, tasks):
    ids = [task["id"] for task in tasks if task.get("status") not in ("queued", "running", "succeeded")]
    evidence = {}
    if ids:
        placeholders = ",".join("?" * len(ids))
        attempts = _rows(conn, "SELECT id, task_id, route_run, channel_id, dispatch_state, started_at "
                               f"FROM route_attempts WHERE task_id IN ({placeholders}) AND id = "
                               "(SELECT ra.id FROM route_attempts ra WHERE ra.task_id = route_attempts.task_id "
                               "ORDER BY ra.route_run DESC, ra.attempt_number DESC, ra.id ASC LIMIT 1)", ids)
        attempt_ids = [a["id"] for a in attempts]
        for attempt in attempts:
            evidence[attempt["task_id"]] = {"attempt": attempt, "submission": None}
        if attempt_ids:
            ph = ",".join("?" * len(attempt_ids))
            submissions = _rows(conn, "SELECT attempt_id, task_id, user_id, response_accepted "
                                      f"FROM image_submissions WHERE attempt_id IN ({ph}) "
                                      f"AND task_id IN ({placeholders})", attempt_ids + ids)
            for row in submissions:
                entry = evidence.get(row["task_id"])
                if entry and entry["attempt"]["id"] == row["attempt_id"]:
                    entry["submission"] = row
    facts = {}
    for task in tasks:
        fact = {"unreadable": False, "request_not_sent": task.get("stage") == REQUEST_NOT_SENT,
                "has_image_receipt": False, "dispatch_state": "", "image_response_accepted": False,
                "safe_image_replay": False}
        entry = evidence.get(task["id"])
        if entry:
            fact["has_image_receipt"] = True
            attempt = entry["attempt"]
            if attempt["route_run"] == task.get("route_run"):
                fact["dispatch_state"] = attempt["dispatch_state"] or ""
                submission = entry["submission"]
                if submission and submission["user_id"] == task["user_id"]:
                    fact["image_response_accepted"] = bool(submission["response_accepted"])
        facts[task["id"]] = fact
    return facts


def _stored_outputs(conn, task_ids):
    if not task_ids:
        return {}, {}
    placeholders = ",".join("?" * len(task_ids))
    rows = _rows(conn, "SELECT id, task_id, payload FROM results "
                       f"WHERE task_id IN ({placeholders}) AND kind = 'generation_output' "
                       "ORDER BY task_id ASC, id ASC", task_ids)
    by_task, errs = {}, {}
    grouped = {}
    for row in rows:
        grouped.setdefault(row["task_id"], []).append(row)
    for task_id, items in grouped.items():
        outputs = []
        failed = False
        for item in items:
            raw = (item["payload"] or "").strip()
            if not raw:
                outputs.append({"outputIndex": 0, "mediaType": ""})
                continue
            try:
                output = json.loads(raw)
            except ValueError:
                failed = True
                break
            if output is None:
                outputs.append({"outputIndex": 0, "mediaType": ""})
                continue
            if not isinstance(output, dict):
                failed = True
                break
            outputs.append(output)
        if failed:
            errs[task_id] = True
        else:
            by_task[task_id] = outputs
    return by_task, errs


def _ts(raw):
    return format_ts(parse_ts(raw))


def _nullable_ts(raw):
    if raw is None or raw == "":
        return None
    return format_ts(parse_ts(raw))


def public_task_input_json(raw):
    """公开任务输入：白名单键 + videoParameters，
    按字典键排序并做 HTML 转义。剥掉 baseUrl/apiKey/参考素材明文。"""
    from ...kernel.json_wire import canonical_json
    if not (raw or "").strip():
        return ""
    try:
        input_ = json.loads(raw)
    except ValueError:
        return ""
    if not isinstance(input_, dict):
        return ""
    public = {}
    if input_.get("mode") == "video":
        config = input_.get("config")
        config = config if isinstance(config, dict) else {}

        def count(key):
            items = input_.get(key)
            return len(items) if isinstance(items, list) else 0

        parameters = {"imageCount": count("referenceImages"), "videoCount": count("referenceVideos"),
                      "audioCount": count("referenceAudios")}
        for key in ("model", "size"):
            if isinstance(config.get(key), str):
                parameters[key] = config[key]
        parameters["affectedChannel"] = (config.get("credentialRef") == "opendesign"
                                         or config.get("channelId") == "opendesign")
        public["videoParameters"] = parameters
    for key in ("mode", "metadata", "workflowStepId", "domainProjectId", "assetVersionId",
                "resourceId", "mediaType", "role"):
        if key in input_:
            public[key] = input_[key]
    if not public:
        return ""
    return canonical_json(public)


def _task_detail_json(task, facts, stored, load_err):
    """完整任务 JSON（GET /tasks/:id、创建/重试/继续取回响应共用）。

    输出前加工（VOD 修正/诊断脱敏/输入脱敏/失败视图/清路由内部键）
    + 投递附件（outcome/outputs/resultState/stage）。delivery/referenceProgress
    是进程内在途视图，已结算任务为空时省略键。
    """
    diagnostics = None
    raw_diagnostics = task.get("failure_diagnostics")
    if raw_diagnostics:
        try:
            parsed = json.loads(raw_diagnostics)
            diagnostics = parsed if isinstance(parsed, dict) else None
        except ValueError:
            diagnostics = None
    corr_stage, corr_error, corr_code, corr_diag = correct_persisted_vod_parameter_failure(task, diagnostics)
    error_text, error_code = persisted_failure_view(corr_error, corr_stage, corr_code)
    task = dict(task, _diagnostics=diagnostics)
    blocked = persisted_failure_blocks_retry(task.get("error"), task.get("stage"), task.get("error_code"))
    outputs, state, outcome, stage = project_with_facts(task, stored, load_err, blocked, facts)
    detail = {"id": task["id"], "userId": task.get("user_id") or "",
              "projectId": task.get("project_id") or "",
              "type": task.get("type") or "", "status": task.get("status") or "",
              "stage": stage, "progress": task.get("progress") or 0,
              "prompt": task.get("prompt") or "", "operation": task.get("operation") or "",
              "provider": task.get("provider") or "", "model": task.get("model") or "",
              "inputJson": public_task_input_json(task.get("input_json") or ""),
              "resultJson": task.get("result_json") or "",
              "error": error_text, "attempts": task.get("attempts") or 0,
              "startedAt": _nullable_ts(task.get("started_at")),
              "completedAt": _nullable_ts(task.get("completed_at")),
              "createdAt": _ts(task.get("created_at")), "updatedAt": _ts(task.get("updated_at")),
              "outcome": outcome}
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
    if outputs:
        detail["outputs"] = [_output_json(output) for output in outputs]
    if state:
        detail["resultState"] = state
    return detail


def _full_task_row(conn, user_id, task_id):
    row = conn.execute("SELECT * FROM tasks WHERE id = ? AND user_id = ? LIMIT 1",
                       (task_id, user_id)).fetchone()
    if row is None:
        return None
    columns = [d[0] for d in conn.execute("SELECT * FROM tasks LIMIT 0").description]
    return dict(zip(columns, row))


def _present_detail(conn, task):
    _hydrate_provider_request_ids(conn, [task])
    facts = _outcome_facts(conn, [task])
    by_task, errs = _stored_outputs(conn, [task["id"]])
    return _task_detail_json(task, facts[task["id"]], by_task.get(task["id"], []), errs.get(task["id"]))


def raw_task_json(task):
    """原始任务 JSON（text-replay-complete 等直接回存储原值，不经输出投影）：
    inputJson/error/failureDiagnostics 保持持久化原值，outcome/outputs/resultState 为空时省略。"""
    detail = {"id": task["id"], "userId": task.get("user_id") or "",
              "projectId": task.get("project_id") or "",
              "type": task.get("type") or "", "status": task.get("status") or "",
              "stage": task.get("stage") or "", "progress": task.get("progress") or 0,
              "prompt": task.get("prompt") or "", "operation": task.get("operation") or "",
              "provider": task.get("provider") or "", "model": task.get("model") or "",
              "inputJson": task.get("input_json") or "", "resultJson": task.get("result_json") or "",
              "error": task.get("error") or "", "attempts": task.get("attempts") or 0,
              "startedAt": _nullable_ts(task.get("started_at")),
              "completedAt": _nullable_ts(task.get("completed_at")),
              "createdAt": _ts(task.get("created_at")), "updatedAt": _ts(task.get("updated_at"))}
    for key, col in (("creationSubmissionId", "creation_submission_id"),
                     ("clientOperationId", "client_operation_id"),
                     ("logicalModelId", "logical_model_id"),
                     ("logicalModelRevisionId", "logical_model_revision_id"),
                     ("routeId", "route_id"), ("channelModelId", "channel_model_id"),
                     ("providerRequestId", "provider_request_id"),
                     ("providerCancelStatus", "provider_cancel_status"),
                     ("providerCancelError", "provider_cancel_error"),
                     ("pollStage", "poll_stage"), ("textDraft", "text_draft"),
                     ("errorCode", "error_code")):
        value = task.get(col)
        if value:
            detail[key] = value
    if task.get("provider_cancel_attempts"):
        detail["providerCancelAttempts"] = task["provider_cancel_attempts"]
    for key, col in (("providerCancelRequestedAt", "provider_cancel_requested_at"),
                     ("providerCancelledAt", "provider_cancelled_at"),
                     ("providerCancelNextCheckAt", "provider_cancel_next_check_at"),
                     ("nextPollAt", "next_poll_at")):
        if task.get(col):
            detail[key] = _ts(task[col])
    raw_diag = task.get("failure_diagnostics")
    if raw_diag:
        try:
            parsed = json.loads(raw_diag)
            if isinstance(parsed, dict):
                detail["failureDiagnostics"] = parsed
        except ValueError:
            pass
    return detail


def task_detail(conn, user_id, task_id):
    """GET /tasks/:id：陌生任务按 404 返回原文 record not found，文案不改写。"""
    task = _full_task_row(conn, user_id, task_id)
    if task is None:
        raise AppError(404, "record not found", reason="not_found")
    return _present_detail(conn, task)


def task_by_operation(conn, user_id, project_id, operation_id):
    """GET /tasks/by-operation/:operationId：按客户端操作号定位任务。"""
    from .admission import client_operation_id, _task_by_client_operation
    key = client_operation_id({"metadata": {"clientOperationId": operation_id}})
    project_id = (project_id or "").strip()
    if not project_id or not key:
        raise AppError(400, "查询生成任务需要画布和提交标识")
    task = _task_by_client_operation(conn, user_id, key)
    if task is None or (task.get("project_id") or "") != project_id:
        raise AppError(404, "尚未找到这次提交的任务")
    return _present_detail(conn, task)


def _task_summary(task, facts, stored, load_err):
    diagnostics = None
    raw_diagnostics = task.get("failure_diagnostics")
    if raw_diagnostics:
        try:
            parsed = json.loads(raw_diagnostics)
            diagnostics = parsed if isinstance(parsed, dict) else None
        except ValueError:
            diagnostics = None
    corr_stage, corr_error, corr_code, corr_diag = correct_persisted_vod_parameter_failure(task, diagnostics)
    error_text, error_code = persisted_failure_view(corr_error, corr_stage, corr_code)
    preview_url, preview_kind, poster_url = media_preview_with_poster(task.get("result_json"), task.get("type"))
    task = dict(task, _diagnostics=diagnostics)
    summary = {"id": task["id"], "type": task.get("type") or "", "status": task.get("status") or "",
               "stage": task.get("stage") or "", "progress": task.get("progress") or 0,
               "prompt": _truncate_runes(task.get("prompt") or "", 500),
               "attempts": task.get("attempts") or 0,
               "startedAt": _nullable_ts(task.get("started_at")),
               "completedAt": _nullable_ts(task.get("completed_at")),
               "createdAt": _ts(task.get("created_at")), "updatedAt": _ts(task.get("updated_at"))}
    optional_str = {"projectId": task.get("project_id"), "operation": task.get("operation"),
                    "provider": task.get("provider"), "model": task.get("model"),
                    "providerRequestId": task.get("provider_request_id"),
                    "providerCancelStatus": task.get("provider_cancel_status"),
                    "providerCancelError": task.get("provider_cancel_error"),
                    "error": error_text, "errorCode": error_code,
                    "previewUrl": preview_url, "previewKind": preview_kind,
                    "previewPosterUrl": poster_url}
    for key, value in optional_str.items():
        if value:
            summary[key] = value
    if task.get("provider_cancel_attempts"):
        summary["providerCancelAttempts"] = task["provider_cancel_attempts"]
    if task.get("provider_cancel_requested_at"):
        summary["providerCancelRequestedAt"] = _ts(task["provider_cancel_requested_at"])
    if task.get("provider_cancelled_at"):
        summary["providerCancelledAt"] = _ts(task["provider_cancelled_at"])
    if corr_diag is not None:
        summary["failureDiagnostics"] = sanitize_task_diagnostics(corr_diag)
    context = client_context_from_input(task.get("input_json") or "")
    if context:
        summary["clientContext"] = context
    blocked = persisted_failure_blocks_retry(task.get("error"), task.get("stage"), task.get("error_code"))
    outputs, state, outcome, stage = project_with_facts(task, stored, load_err, blocked, facts)
    summary["outcome"] = outcome
    if outputs:
        summary["outputs"] = [_output_json(output) for output in outputs]
    if state:
        summary["resultState"] = state
    summary["stage"] = stage
    return summary


def _is_active_summary(summary):
    outcome = summary.get("outcome")
    if outcome:
        return (outcome.get("phase") or "").strip().lower() in ("running", "fetching", "retrievable")
    return summary.get("status") in ("queued", "running")


def _project_batch(conn, user_id, project_id, active_only, limit, before=None):
    where = " WHERE user_id = ?"
    params = [user_id]
    if project_id:
        where += " AND project_id = ?"
        params.append(project_id)
    if active_only:
        where += _ACTIVE_FILTER
    if before is not None:
        where += " AND (created_at < ? OR (created_at = ? AND id < ?))"
        params.extend([before[0], before[0], before[1]])
    tasks = _rows(conn, _TASK_SELECT + where + " ORDER BY created_at DESC, id DESC LIMIT ?",
                  params + [limit])
    _hydrate_provider_request_ids(conn, tasks)
    facts = _outcome_facts(conn, tasks)
    by_task, errs = _stored_outputs(conn, [task["id"] for task in tasks])
    summaries = [_task_summary(task, facts[task["id"]], by_task.get(task["id"], []),
                               errs.get(task["id"])) for task in tasks]
    return tasks, summaries


def tasks_with_options(conn, user_id, limit, project_id="", active_only=False):
    if limit <= 0 or limit > 100:
        limit = 50
    project_id = (project_id or "").strip()
    if not active_only:
        _, summaries = _project_batch(conn, user_id, project_id, False, limit)
        return summaries
    want = limit
    if want <= 0 or want > 100:
        want = 50
    collected = []
    before = None
    while len(collected) < want:
        batch, summaries = _project_batch(conn, user_id, project_id, True, 100, before)
        if not batch:
            break
        for summary in summaries:
            if _is_active_summary(summary):
                collected.append(summary)
                if len(collected) >= want:
                    break
        if len(batch) < 100:
            break
        last = batch[-1]
        before = (last["created_at"], last["id"])
    return collected


def task_logs(conn, user_id, task_id):
    from ..failure.base import _sanitize_provider_text
    from ..failure.classify import classify_text
    rows = _rows(conn, "SELECT id, user_id, task_id, level, message, payload, created_at "
                       "FROM task_logs WHERE user_id = ? AND task_id = ? ORDER BY created_at ASC",
                 (user_id, task_id))
    result = []
    for r in rows:
        message = r["message"] or ""
        payload = r["payload"] or ""
        summary = "" if message.strip().startswith("[") else _sanitize_provider_text(message)
        if r["level"] == "error" and payload:
            summary += "：" + classify_text(payload).user_message()
        log = {"id": r["id"], "userId": r["user_id"], "taskId": r["task_id"],
               "level": r["level"], "message": "", "payload": "", "createdAt": r["created_at"]}
        if summary:
            log["summary"] = summary
        result.append(log)
    return result