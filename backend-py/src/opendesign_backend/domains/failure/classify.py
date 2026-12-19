"""失败分类主链路：provider 字段抽取 + ClassifyText/ClassifyHTTP + 持久化失败视图。"""
import html as html_lib
import json
import re
from datetime import datetime

from .base import (
    CONTENT_MODERATION_CODE,
    Failure,
    REQUEST_NOT_SENT,
    _ASPECT_RANGE,
    _DURATION_RANGE,
    _HEIGHT_RANGE,
    _HTML_BODY,
    _LOCAL_DATABASE_ERROR,
    _PERSISTED_REFERENCE_ITEM_PREFIX,
    _PIXEL_RANGE,
    _PROMPT_ECHO,
    _REQUEST_TOO_LARGE,
    _SINGLE_FILE_TOO_LARGE,
    _WIDTH_RANGE,
    _allowlisted_string,
    _first_non_empty,
    _is_local_disk_full_message,
    _looks_like_user_facing_chinese,
    _map_value,
    _merge_extracted,
    _normalize_code,
    _normalize_failure,
    _persisted_reference_ids,
    _request_id_from_message,
    _sanitize_debug_id,
    _sanitize_provider_code,
    _sanitize_provider_text,
    _strip_gateway_request_id_suffix,
)
from .copies import (
    CATEGORY_COPIES,
    PROVIDER_CODE_CATEGORIES,
    _category_from_http_status,
    _category_from_provider_message,
    _extract_explicit_http_status,
    _generic_provider_code,
    _is_actionable_parameter_copy,
    _is_cancelled_text,
    _is_download_text,
    _is_malformed_text,
    _is_network_text,
    _is_results_missing_text,
    _match_persisted_category,
    _moderation_category_from_message,
    _moderation_error_copy,
    _non_authoritative_invalid_params_code,
    _outbound_policy_copy,
    _persisted_moderation_copy,
    _persisted_reference_preparation_failure,
    _persisted_task_constraint_copy,
    _reference_audio_copy,
    _reference_duration_copy,
    _reference_media_constraint_copy,
    _task_constraint_copy,
    _trust_provider_message_status,
    _user_facing_chinese_copy,
    _vod_image_error_copy,
)


def _category_from_provider_code(*values):
    for value in values:
        normalized = _normalize_code(value)
        if normalized in ("", "0", "success", "succeeded", "ok"):
            continue
        if normalized in CATEGORY_COPIES:
            return normalized, True
        if normalized in PROVIDER_CODE_CATEGORIES:
            return PROVIDER_CODE_CATEGORIES[normalized], True
        failure, ok = _moderation_error_copy(normalized, "")
        if ok:
            return failure.category, True
        if normalized == "sensitivecontentdetected" or normalized.startswith("sensitivecontentdetected."):
            return "moderation_input", True
        if any(part in normalized for part in ("content_filter", "contentpolicy", "datainspection", "sensitive_words")):
            return "moderation_input", True
        if "insufficient" in normalized and ("quota" in normalized or "balance" in normalized):
            return "quota_unknown", True
        if "rate_limit" in normalized or "throttl" in normalized:
            return "throttled", True
        if "context_length" in normalized or "max_tokens" in normalized:
            return "context_too_long", True
        if "model_not" in normalized or "invalid_model" in normalized:
            return "model_missing", True
        if "auth" in normalized and ("invalid" in normalized or "fail" in normalized or "unauth" in normalized):
            return "auth", True
        if "permission" in normalized or "forbidden" in normalized:
            return "permission", True
    return "", False


def _walk_provider_fields(payload, depth):
    fields = {}
    if payload is None or depth > 5:
        return fields
    fields["code"] = _allowlisted_string(payload.get("code"))
    fields["type"] = _allowlisted_string(payload.get("type"))
    fields["status"] = _allowlisted_string(payload.get("status"))
    fields["message"] = _first_non_empty(_allowlisted_string(payload.get("message")),
                                         _allowlisted_string(payload.get("msg")),
                                         _allowlisted_string(payload.get("detail")))
    fields["param"] = _first_non_empty(_allowlisted_string(payload.get("param")),
                                       _allowlisted_string(payload.get("parameter")))
    fields["request_id"] = _first_non_empty(_allowlisted_string(payload.get("request_id")),
                                            _allowlisted_string(payload.get("requestId")),
                                            _allowlisted_string(payload.get("request-id")))
    fields["task_id"] = _first_non_empty(_allowlisted_string(payload.get("task_id")),
                                         _allowlisted_string(payload.get("taskId")))
    for key in ("error", "data", "output"):
        nested = _map_value(payload.get(key))
        if nested is not None:
            fields = _merge_extracted(_walk_provider_fields(nested, depth + 1), fields)
    nested = _map_value(payload.get("promptFeedback"))
    if nested is not None:
        reason = _allowlisted_string(nested.get("blockReason"))
        if reason:
            fields["code"] = _first_non_empty(fields.get("code", ""), reason)
            fields["message"] = _first_non_empty(fields.get("message", ""), "blocked by content safety policy")
    outer_category, outer_known = _category_from_provider_code(fields.get("code", ""), fields.get("type", ""),
                                                               fields.get("status", ""))
    if not outer_known:
        for value in (fields.get("code", ""), fields.get("status", "")):
            try:
                status = int(value)
            except (ValueError, TypeError):
                continue
            category, ok = _category_from_http_status(status)
            if ok:
                outer_category, outer_known = category, True
                break
    if _generic_provider_code(fields.get("code", "")) and \
            (not outer_known or outer_category in ("invalid_params", "unknown")) and \
            fields.get("message", "").strip().startswith("{"):
        try:
            nested = json.loads(fields["message"])
        except ValueError:
            nested = None
        if isinstance(nested, dict):
            child = _walk_provider_fields(nested, depth + 1)
            if child.get("code") or child.get("message"):
                child["request_id"] = _first_non_empty(fields.get("request_id", ""), child.get("request_id", ""))
                child["task_id"] = _first_non_empty(fields.get("task_id", ""), child.get("task_id", ""))
                fields = _merge_extracted(child, fields)
    return fields


def _fields_from_json(raw):
    raw = raw.strip()
    if not raw or not raw.startswith("{"):
        return None
    try:
        payload = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    fields = _walk_provider_fields(payload, 0)
    fields["parsed_json"] = True
    return fields


def _extract_provider_fields(raw):
    raw = (raw or "").strip()
    if not raw or len(raw.encode("utf-8")) > 16 << 10:
        return {}
    raw, request_id = _strip_gateway_request_id_suffix(raw)
    fields = _fields_from_json(raw)
    if fields is None:
        start = 0
        while start < len(raw):
            index = raw.find("{", start)
            if index < 0:
                break
            fields = _fields_from_json(raw[index:])
            if fields is not None:
                break
            start = index + 1
    if fields is None:
        return {}
    if not fields.get("request_id"):
        fields["request_id"] = request_id
    if not fields.get("request_id"):
        fields["request_id"] = _request_id_from_message(fields.get("message", ""))
    return fields


def _has_structured(fields):
    return bool(fields.get("parsed_json") or fields.get("code") or fields.get("type")
                or fields.get("message") or fields.get("status") or fields.get("request_id")
                or fields.get("task_id"))


def _has_authoritative_provider_code(fields):
    for key in ("code", "status", "type"):
        _, ok = _category_from_provider_code(fields.get(key, ""))
        if ok and not _generic_provider_code(fields.get(key, "")):
            return True
    return False


def _specialize_moderation(failure, fields):
    refinable_code = not _has_authoritative_provider_code(fields)
    persisted, ok = _persisted_moderation_copy(fields.get("message", ""))
    if ok and (failure.category == persisted.category or
               (refinable_code and failure.category in ("unknown", "invalid_params"))):
        failure.category, failure.reason, failure.action = persisted.category, persisted.reason, persisted.action
        request_id, task_id = _persisted_reference_ids(fields.get("message", ""))
        failure.request_id = _first_non_empty(failure.request_id, request_id)
        failure.task_id = _first_non_empty(failure.task_id, task_id)
        return
    if not failure.request_id:
        failure.request_id = _request_id_from_message(fields.get("message", ""))
    if failure.is_moderation() or (failure.category in ("unknown", "invalid_params") and refinable_code):
        copy, ok = _moderation_error_copy(fields.get("code", ""), _sanitize_provider_text(fields.get("message", "")))
        if ok:
            failure.category, failure.reason, failure.action = copy.category, copy.reason, copy.action
            return
    if not failure.is_moderation():
        return
    for code in (fields.get("code", ""), fields.get("type", ""), fields.get("status", "")):
        if _normalize_code(code) in CATEGORY_COPIES:
            return
    normalized = (fields.get("message", "") + " " + fields.get("code", "")).lower()
    if ("prompt" in normalized or "提示词" in normalized) and \
            any(part in normalized for part in ("reference image", "input image", "参考")):
        failure.category = "moderation_input"
        failure.reason = "提示词或参考素材未通过内容安全审核"
        failure.action = "请调整提示词或参考素材后重新生成"
        return
    failure.category = _moderation_category_from_message(normalized)


def _refine_invalid_params(failure, fields):
    if not _has_authoritative_provider_code(fields) and failure.category in ("unknown", "invalid_params"):
        category, ok = _category_from_provider_message(fields.get("message", ""))
        if ok:
            failure.category = category
    if failure.category != "invalid_params":
        return
    category, ok = _category_from_provider_message(fields.get("message", ""))
    if ok and category in ("context_too_long", "input_inaccessible", "input_too_large", "model_missing"):
        failure.category = category


def _specialize_thinking_tool_choice(failure, fields):
    if failure.category != "invalid_params":
        return
    normalized = (fields.get("message", "") + " " + fields.get("code", "")).lower()
    if (("thinking" in normalized or "reasoning" in normalized) and "tool_choice" in normalized) \
            or ("tool_choice" in normalized and ("not support" in normalized or "unsupported" in normalized)):
        failure.category = "invalid_params"
        failure.reason = "当前模型为思考或推理模式，不支持强制工具调用"
        failure.action = "请改用自动工具选择或更换非思考模式模型"


def _specialize_duration_range(failure, fields):
    if failure.category != "invalid_params":
        return
    message = _PROMPT_ECHO.sub("", fields.get("message", ""))
    match = _DURATION_RANGE.search(message)
    if not match:
        return
    minimum = _first_non_empty(match.group(1) or "", match.group(3) or "")
    maximum = _first_non_empty(match.group(2) or "", match.group(4) or "")
    try:
        min_value, max_value = float(minimum), float(maximum)
    except ValueError:
        return
    if min_value < 0 or min_value >= max_value or max_value > 86400:
        return
    failure.reason = "视频时长不符合模型要求"
    failure.action = f"请将时长调整为 {minimum}–{maximum} 秒后重试"
    if "素材" in message or "reference" in message.lower() or "audio" in message.lower():
        failure.reason = "参考素材时长不符合模型要求"
        failure.action = f"请检查每段参考音频和视频，将不符合要求的素材调整为 {minimum}–{maximum} 秒后重新提交"


def _specialize_media_constraints(failure, fields):
    if failure.category not in ("unknown", "invalid_params", "input_too_large", "input_inaccessible"):
        return
    message = _PROMPT_ECHO.sub("", fields.get("message", ""))
    code = fields.get("code", "")
    if code.lower() == "reference_unavailable":
        failure.category = "input_inaccessible"
        failure.reason = _first_non_empty(_sanitize_provider_text(message), "参考素材暂时无法读取")
        failure.action = "请稍后重试，或重新上传参考素材后再试"
        return
    if code.lower() == "invalid_upscale_source":
        lower = message.lower()
        if "video" in lower:
            failure.category = "invalid_params"
            failure.reason = "超分视频素材不符合要求"
            failure.action = "请使用 5 分钟以内、200MB 以内的有效 MP4/MOV 视频后重试"
            return
        if "image" in lower:
            failure.category = "invalid_params"
            failure.reason = "超分图片素材不符合要求"
            failure.action = "请使用 30MB 以内、像素不超过 3200 万的 JPEG/PNG/WebP 图片后重试"
            return
    if failure.category in ("invalid_params", "unknown"):
        copy, ok = _persisted_task_constraint_copy(message)
        if ok:
            failure.category, failure.reason, failure.action = "invalid_params", copy[0], copy[1]
            request_id, task_id = _persisted_reference_ids(message)
            if not failure.request_id:
                failure.request_id = request_id
            if not failure.task_id:
                failure.task_id = task_id
            return
        copy, ok = _task_constraint_copy(code + " " + message)
        if ok:
            failure.category, failure.reason, failure.action = "invalid_params", copy[0], copy[1]
            return
    copy, ok = _reference_media_constraint_copy(message)
    if ok:
        failure.category = "input_too_large" if "过大" in copy[0] else "invalid_params"
        failure.reason, failure.action = copy
        return
    match = _HEIGHT_RANGE.search(message)
    if match:
        failure.category = "invalid_params"
        failure.reason = "参考素材高度不符合模型要求"
        failure.action = f"请将高度调整为 {match.group(1)}–{match.group(2)} 像素后重新提交"
        return
    match = _WIDTH_RANGE.search(message)
    if match:
        failure.category = "invalid_params"
        failure.reason = "参考素材宽度不符合模型要求"
        failure.action = f"请将宽度调整为 {match.group(1)}–{match.group(2)} 像素后重新提交"
        return
    match = _ASPECT_RANGE.search(message)
    if match:
        failure.category = "invalid_params"
        failure.reason = "参考素材宽高比不符合模型要求"
        failure.action = f"请将宽高比调整为 {match.group(1)}–{match.group(2)} 后重新提交"
        return
    match = _PIXEL_RANGE.search(message)
    if match:
        failure.category = "invalid_params"
        failure.reason = "参考素材像素总量不符合模型要求"
        failure.action = f"请将参考素材的宽×高调整到 {match.group(1)}–{match.group(2)} 像素；修改生成分辨率不会改变参考素材"
        return
    if _REQUEST_TOO_LARGE.search(message) or code.lower() == "video_request_body_too_large" \
            or message.startswith("整次请求的数据量超过接口上限"):
        failure.category = "input_too_large"
        failure.reason = "整次请求的数据量超过接口上限"
        failure.action = "请减少参考素材，或改用可公开访问的素材链接后再提交"
        return
    if _SINGLE_FILE_TOO_LARGE.search(message):
        failure.category = "input_too_large"
        failure.reason = "单个参考文件过大"
        failure.action = "请压缩或更换该素材后再提交"


def _apply_terminal_message_category(failure, message):
    if _is_network_text(message):
        failure.category = "network"
        return True
    if _is_download_text(message):
        failure.category = "download_failed"
        failure.uncertain = True
        return True
    if _is_cancelled_text(message):
        failure.category = "cancelled"
        return True
    if _is_results_missing_text(message):
        failure.category = "results_missing"
        return True
    return False


def classify_http(status, body):
    body = body or ""
    fields = _extract_provider_fields(body)
    _, persisted = _persisted_reference_preparation_failure(_first_non_empty(fields.get("message", ""), body))
    if persisted:
        return _normalize_failure(Failure(category="submission_uncertain", http_status=status,
                                          provider_code=_sanitize_provider_code(fields.get("code", ""))))
    failure = classify_text(body)
    if failure.category in ("local_disk_full", "local_credential"):
        failure = Failure(category="unknown")
    failure.http_status = status
    if status == 402 and failure.provider_code == "video_reservation_failed" \
            and failure.provider_message.startswith("insufficient balance for this video request"):
        failure.category = "quota_user"
        failure.from_code = True
        failure.reason, failure.action = "", ""
    if failure.category != "unknown" and not failure.from_code and \
            ((status != 0 and not _trust_provider_message_status(status))
             or (_HTML_BODY.match(body.strip()) and status >= 400)):
        failure.category = "unknown"
        failure.reason = ""
        failure.action = ""
    if not failure.from_code and failure.category == "invalid_params" and status >= 400 \
            and status not in (400, 409, 422):
        failure.category = "unknown"
        failure.reason = ""
        failure.action = ""
    if failure.category == "unknown" and not failure.from_code:
        category, ok = _category_from_http_status(status)
        if ok:
            failure.category = category
            failure.reason = ""
            failure.action = ""
    if status == 413 and failure.category == "input_too_large" and not _SINGLE_FILE_TOO_LARGE.search(body) \
            and failure.reason in ("", "参考素材过大"):
        failure.reason = "整次请求的数据量超过接口上限"
        failure.action = "请减少参考素材，或改用可公开访问的素材链接后再提交"
    if status == 524 and failure.category in ("unknown", "timeout", "provider_unavailable", "malformed_response"):
        failure.category = "timeout"
        failure.uncertain = True
        failure.reason = "模型服务响应超时，请求可能仍在服务端执行"
        failure.action = "请先查询原任务或到供应商核对状态，不要立即重新提交"
    return _normalize_failure(failure)


def classify_text(raw):
    failure, ok = _persisted_reference_preparation_failure(raw)
    if ok:
        return failure
    copy, ok = _persisted_task_constraint_copy(raw)
    if ok:
        request_id, task_id = _persisted_reference_ids(raw)
        return _normalize_failure(Failure(category="invalid_params", reason=copy[0], action=copy[1],
                                          request_id=request_id, task_id=task_id, from_code=True))
    failure = Failure(category="unknown")
    text = (raw or "").strip()
    if not text:
        return _normalize_failure(failure)
    persisted, ok = _persisted_moderation_copy(text)
    if ok:
        persisted.request_id, persisted.task_id = _persisted_reference_ids(text)
        return _normalize_failure(persisted)
    copy, ok = _reference_duration_copy(text)
    if ok:
        request_id, task_id = _persisted_reference_ids(text)
        return _normalize_failure(Failure(category="invalid_params", reason=copy[0], action=copy[1],
                                          request_id=request_id, task_id=task_id, from_code=True))
    copy, ok = _reference_media_constraint_copy(text)
    if ok:
        request_id, task_id = _persisted_reference_ids(text)
        category = "invalid_params"
        if copy[1] and ("过大" in copy[0] or "压缩" in copy[1]):
            category = "input_too_large"
        return _normalize_failure(Failure(category=category, reason=copy[0], action=copy[1],
                                          request_id=request_id, task_id=task_id, from_code=True))
    if _HTML_BODY.match(text):
        status = _extract_explicit_http_status(text)
        if status:
            return classify_http(status, "")
        return _normalize_failure(Failure(category="malformed_response"))
    fields = _extract_provider_fields(text)
    vod_text = text
    if _has_structured(fields) or text.startswith("{") or text.startswith("["):
        vod_text = fields.get("message", "")
    copy, ok = _vod_image_error_copy(fields.get("code", ""), vod_text)
    if ok:
        copy.request_id = _sanitize_debug_id(fields.get("request_id", ""))
        copy.task_id = _sanitize_debug_id(fields.get("task_id", ""))
        return _normalize_failure(copy)
    database_message = text
    if _has_structured(fields) or text.startswith("{") or text.startswith("["):
        database_message = fields.get("message", "")
    if _LOCAL_DATABASE_ERROR.search(database_message):
        return _normalize_failure(Failure(category="local_storage", from_code=True,
                                          request_id=_sanitize_debug_id(fields.get("request_id", "")),
                                          task_id=_sanitize_debug_id(fields.get("task_id", ""))))
    if _is_local_disk_full_message(database_message):
        return _normalize_failure(Failure(category="local_disk_full", from_code=True))
    if _has_structured(fields):
        message = fields.get("message", "")
        if "暂无可用渠道" in message or "无可用渠道" in message:
            return _normalize_failure(Failure(category="provider_unavailable", structured=True,
                                              provider_code=_sanitize_provider_code(fields.get("code", "")),
                                              provider_message=_sanitize_provider_text(message),
                                              request_id=fields.get("request_id", "")))
        if fields.get("code", "").lower() == "invalid_reference_audio":
            copy, _ = _reference_audio_copy(message, True)
            return _normalize_failure(Failure(category="invalid_params", reason=copy[0], action=copy[1],
                                              request_id=fields.get("request_id", ""), task_id=fields.get("task_id", ""),
                                              provider_code=fields.get("code", ""), structured=True, from_code=True))
        copy, ok = _reference_duration_copy(message)
        if ok:
            return _normalize_failure(Failure(category="invalid_params", reason=copy[0], action=copy[1],
                                              request_id=fields.get("request_id", ""), task_id=fields.get("task_id", ""),
                                              provider_code=_sanitize_provider_code(fields.get("code", "")),
                                              structured=True, from_code=True))
        failure.structured = True
        failure.provider_code = _sanitize_provider_code(fields.get("code", ""))
        failure.provider_message = _sanitize_provider_text(message)
        failure.param = _sanitize_provider_code(fields.get("param", ""))
        failure.request_id = _sanitize_debug_id(fields.get("request_id", ""))
        failure.task_id = _sanitize_debug_id(fields.get("task_id", ""))
        category, ok = _category_from_provider_code(fields.get("code", ""), fields.get("type", ""), fields.get("status", ""))
        if ok:
            failure.category = category
            _, code_known = _category_from_provider_code(fields.get("code", ""))
            _, status_known = _category_from_provider_code(fields.get("status", ""))
            code_or_status_authoritative = (code_known and not _non_authoritative_invalid_params_code(fields.get("code", ""))) or \
                (status_known and not _non_authoritative_invalid_params_code(fields.get("status", "")))
            failure.from_code = code_or_status_authoritative or not _generic_provider_code(fields.get("type", ""))
            _refine_invalid_params(failure, fields)
            _specialize_moderation(failure, fields)
            _specialize_thinking_tool_choice(failure, fields)
            _specialize_duration_range(failure, fields)
            _specialize_media_constraints(failure, fields)
            if failure.category != "invalid_params" or failure.reason:
                failure.from_code = True
            elif not failure.from_code and _apply_terminal_message_category(failure, message):
                pass
            else:
                copy, ok = _user_facing_chinese_copy(message)
                if ok:
                    failure.reason, failure.action = copy
            return _normalize_failure(failure)
        category, ok = _category_from_provider_message(message + " " + fields.get("type", "") + " " + fields.get("status", ""))
        if ok:
            failure.category = category
            _specialize_moderation(failure, fields)
            _specialize_thinking_tool_choice(failure, fields)
            _specialize_duration_range(failure, fields)
            _specialize_media_constraints(failure, fields)
            if failure.reason:
                failure.from_code = True
            elif failure.category == "invalid_params":
                copy, ok = _user_facing_chinese_copy(message)
                if ok:
                    failure.reason, failure.action = copy
            return _normalize_failure(failure)
        if not _apply_terminal_message_category(failure, message):
            copy, ok = _user_facing_chinese_copy(message)
            if ok and _is_actionable_parameter_copy(copy):
                failure.category = "invalid_params"
                failure.reason, failure.action = copy
        return _normalize_failure(failure)
    if text.startswith("{") or text.startswith("["):
        failure.structured = True
        return _normalize_failure(failure)
    copy, ok = _outbound_policy_copy(text)
    if ok:
        request_id, task_id = _persisted_reference_ids(text)
        return _normalize_failure(Failure(category="network", reason=copy[0], action=copy[1],
                                          structured=True, request_id=request_id, task_id=task_id,
                                          http_status=_extract_explicit_http_status(text)))
    matched = _match_persisted_category(text)
    if matched != "unknown":
        failure.category = matched
        failure.from_code = True
        failure.request_id, failure.task_id = _persisted_reference_ids(text)
        if matched in ("timeout", "download_failed", "submission_uncertain"):
            failure.uncertain = True
        return _normalize_failure(failure)
    if _is_malformed_text(text):
        failure.category = "malformed_response"
        return _normalize_failure(failure)
    category, ok = _category_from_provider_message(text)
    if ok:
        failure.category = category
        failure.structured = True
        copy, ok = _task_constraint_copy(text)
        if ok:
            failure.reason, failure.action = copy
        text_fields = {"message": text}
        _specialize_moderation(failure, text_fields)
        _specialize_thinking_tool_choice(failure, text_fields)
        _specialize_duration_range(failure, text_fields)
        _specialize_media_constraints(failure, text_fields)
        if failure.reason:
            failure.from_code = True
        status = _extract_explicit_http_status(text)
        if status:
            failure.http_status = status
        return _normalize_failure(failure)
    if _is_network_text(text):
        failure.category = "network"
        return _normalize_failure(failure)
    if _is_download_text(text):
        failure.category = "download_failed"
        failure.uncertain = True
        return _normalize_failure(failure)
    if _is_cancelled_text(text):
        failure.category = "cancelled"
        return _normalize_failure(failure)
    if _is_results_missing_text(text):
        failure.category = "results_missing"
        return _normalize_failure(failure)
    status = _extract_explicit_http_status(text)
    if status:
        return classify_http(status, "")
    if _looks_like_user_facing_chinese(text):
        request_id, task_id = _persisted_reference_ids(text)
        failure.request_id = _first_non_empty(failure.request_id, request_id)
        failure.task_id = _first_non_empty(failure.task_id, task_id)
        body_without_debug = text.split("。排查编号：", 1)[0]
        if _PERSISTED_REFERENCE_ITEM_PREFIX.match(body_without_debug):
            failure.category = "invalid_params"
            failure.from_code = True
        copy, ok = _user_facing_chinese_copy(body_without_debug)
        if ok:
            failure.reason, failure.action = copy
            if failure.category == "unknown" and _is_actionable_parameter_copy(copy):
                failure.category = "invalid_params"
        else:
            failure.reason = _sanitize_provider_text(body_without_debug)
            failure.action = ""
    return _normalize_failure(failure)


def is_content_moderation_failure(value):
    if CONTENT_MODERATION_CODE in (value or "").lower():
        return True
    return classify_text(value).is_moderation()


def _persisted_failure(message, error_code):
    code = (error_code or "").strip()
    if code and (message or "").strip():
        return _normalize_failure(Failure(category=code))
    return classify_text(message)


def _persisted_failure_error_code(message, stage):
    if stage == REQUEST_NOT_SENT:
        return "request_not_sent"
    failure = classify_text(message)
    if stage == "submission_unknown":
        return "submission_uncertain"
    return failure.error_code()


def safe_persisted_failure_message(message, stage):
    if not (message or "").strip():
        return ""
    if stage == "submission_unknown":
        return _normalize_failure(Failure(category="submission_uncertain")).user_message()
    failure = classify_text(message)
    if failure.structured or failure.http_status or re.search(r"接口(?:提交|查询)?返回|接口(?:结果)?下载失败", message):
        cleaned = _sanitize_provider_text(message)
        if cleaned:
            return cleaned
    return failure.user_message()


def persisted_failure_view(message, stage, error_code):
    message = message or ""
    error_code = error_code or ""
    if error_code.strip() and message.strip() and stage not in ("submission_unknown", REQUEST_NOT_SENT):
        category = _persisted_failure(message, error_code).category
        if category != "unknown":
            return message, category
        return message, ""
    code = _persisted_failure_error_code(message, stage)
    if code == "unknown" and not is_content_moderation_failure(message):
        code = ""
    if is_content_moderation_failure(message) and code == "":
        code = CONTENT_MODERATION_CODE
    return safe_persisted_failure_message(message, stage), code


def persisted_failure_blocks_retry(message, stage, error_code):
    if stage == REQUEST_NOT_SENT:
        return False
    if stage == "submission_unknown":
        return True
    return _persisted_failure(message, error_code).blocks_manual_retry()


def persisted_task_category(message, stage, error_code):
    # submission_unknown 阶段事实优先，其余按存码/文本分类。
    if stage == "submission_unknown":
        return "submission_uncertain"
    if (error_code or "").strip():
        return _persisted_failure(message, error_code).category
    return classify_text(message).category
