"""失败诊断信息的脱敏与 VOD 参数失败原因修正。"""
import html as html_lib
import json
import re
from datetime import datetime

from .base import (
    _diagnostic_summary,
    _diagnostic_token,
    _sanitize_debug_id,
    _sanitize_provider_code,
    _valid_rfc3339,
)
from .classify import (
    classify_http,
)


def _diagnostic_enum(value, allowed):
    return value if value in allowed else "unknown"


def sanitize_task_diagnostics(input_doc):
    if input_doc is None:
        return None
    d = dict(input_doc)
    d["version"] = _diagnostic_token(d.get("version", ""))
    d["platform"] = _diagnostic_token(d.get("platform", ""))
    if d.get("executionResult") not in ("completed", "failed", "pending"):
        d["executionResult"] = ""
    requests = list(d.get("requests") or [])
    omitted = d.get("omittedRequests", 0)
    if len(requests) > 8:
        omitted += len(requests) - 8
        requests = requests[-8:]
    cleaned_requests = []
    for item in requests:
        r = dict(item)
        clean = {
            "operation": _diagnostic_enum(r.get("operation", ""), (
                "image_edit", "image_generate", "query_or_download", "submit", "reference_create",
                "reference_put", "reference_complete", "reference_resume", "reference_abort", "other")),
            "method": _diagnostic_enum(r.get("method", ""), ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")),
            "dispatched": bool(r.get("dispatched")),
            "outcome": _diagnostic_enum(r.get("outcome", ""), (
                "response_received", "transport_error", "not_dispatched", "http_error", "cancelled",
                "timeout", "business_error", "response_limit")),
            "startedAt": r.get("startedAt", "") if _valid_rfc3339(r.get("startedAt", "")) else "",
            "durationMs": r.get("durationMs", 0) if isinstance(r.get("durationMs", 0), int) else 0,
        }
        clean["transportPhase"] = _diagnostic_enum(r.get("transportPhase", ""), (
            "dns", "connect", "tls", "request", "response_wait", "response"))
        clean["transportRoute"] = _diagnostic_enum(r.get("transportRoute", ""), ("direct", "proxy"))
        attempt = r.get("attempt", 0)
        if not isinstance(attempt, int) or attempt < 0 or attempt > 4:
            attempt = 0
        if attempt:
            clean["attempt"] = attempt
        status = r.get("httpStatus", 0)
        if not isinstance(status, int) or status < 100 or status > 599:
            status = 0
        if status:
            clean["httpStatus"] = status
        for key, sanitizer in (("requestId", _sanitize_debug_id), ("providerCode", _sanitize_provider_code),
                               ("summary", _diagnostic_summary)):
            value = sanitizer(r.get(key, ""))
            if value:
                clean[key] = value
        for key in ("requestBytes", "receivedBytes", "declaredResponseBytes", "responseLimitBytes"):
            value = r.get(key, 0)
            if isinstance(value, int) and value:
                clean[key] = value
        cleaned_requests.append(clean)
    if cleaned_requests:
        d["requests"] = cleaned_requests
    else:
        d.pop("requests", None)
    if omitted:
        d["omittedRequests"] = omitted
    else:
        d.pop("omittedRequests", None)
    if isinstance(d.get("input"), dict):
        raw_input = d["input"]
        v = {}
        for key in ("protocol", "model", "size", "quality", "count"):
            token = _diagnostic_token(raw_input.get(key, ""))
            if token:
                v[key] = token
        for key in ("promptChars", "imageCount", "videoCount", "audioCount", "maxImages"):
            value = raw_input.get(key, 0)
            v[key] = value if isinstance(value, int) and not isinstance(value, bool) else 0
        v["imageLimitsRecorded"] = bool(raw_input.get("imageLimitsRecorded"))
        max_image_bytes = raw_input.get("maxImageBytes", 0)
        v["maxImageBytes"] = max_image_bytes if isinstance(max_image_bytes, int) else 0
        images = []
        for item in list(raw_input.get("images") or [])[:16]:
            media = {}
            if isinstance(item, dict):
                for key in ("bytes", "width", "height"):
                    value = item.get(key, 0)
                    if isinstance(value, int) and not isinstance(value, bool) and value:
                        media[key] = value
            images.append(media)
        if images:
            v["images"] = images
        d["input"] = v
    if d.get("source") not in ("local_validation", "local_network", "upstream_http", "upstream_response",
                               "local_result", "local_response", "reference_upload"):
        d["source"] = "unknown"
    d["summary"] = _diagnostic_summary(d.get("summary", ""))
    d["stage"] = _diagnostic_summary(d.get("stage", ""))
    if d.get("failedOperation"):
        d["failedOperation"] = _diagnostic_enum(d["failedOperation"], (
            "reference_create", "reference_put", "reference_complete", "reference_resume", "reference_abort"))
    if d.get("transportPhase"):
        d["transportPhase"] = _diagnostic_enum(d["transportPhase"], (
            "dns", "connect", "tls", "request", "response_wait", "response"))
    d["providerCode"] = _sanitize_provider_code(d.get("providerCode", ""))
    if d.get("source") not in ("upstream_http", "upstream_response", "reference_upload"):
        d["providerCode"] = ""
    d["requestId"] = _sanitize_debug_id(d.get("requestId", ""))
    d["providerTaskId"] = _sanitize_debug_id(d.get("providerTaskId", ""))
    d["param"] = _sanitize_provider_code(d.get("param", ""))
    status = d.get("httpStatus", 0)
    if not isinstance(status, int) or status < 100 or status > 599:
        status = 0
    d["httpStatus"] = status
    if not _valid_rfc3339(d.get("capturedAt", "")):
        d["capturedAt"] = ""
    out = {"source": d.get("source", "unknown")}
    for key in ("version", "platform", "executionResult", "summary", "providerCode", "requestId",
                "providerTaskId", "param", "stage", "failedOperation", "transportPhase", "capturedAt"):
        if d.get(key):
            out[key] = d[key]
    if d.get("httpStatus"):
        out["httpStatus"] = d["httpStatus"]
    if d.get("omittedRequests"):
        out["omittedRequests"] = d["omittedRequests"]
    if cleaned_requests:
        out["requests"] = cleaned_requests
    if isinstance(d.get("input"), dict):
        out["input"] = d["input"]
    return out


def correct_persisted_vod_parameter_failure(task, diagnostics):
    """返回 (stage, error, error_code, diagnostics)；不满足修正条件时原样返回。"""
    stage = task.get("stage") or ""
    error = task.get("error") or ""
    error_code = task.get("error_code") or ""
    if task.get("type") != "canvas_image" or task.get("status") != "failed" \
            or stage != "submission_unknown" or diagnostics is None \
            or diagnostics.get("omittedRequests", 0) != 0 or len(diagnostics.get("requests") or []) != 1:
        return stage, error, error_code, diagnostics
    r = diagnostics["requests"][0]
    if not r.get("dispatched") or r.get("outcome") != "http_error" or r.get("httpStatus") != 400 \
            or r.get("providerCode") != diagnostics.get("providerCode") or diagnostics.get("httpStatus") != 400 \
            or r.get("providerCode") not in ("vod_image_invalid_params", "vod_image_invalid_media"):
        return stage, error, error_code, diagnostics
    raw = json.dumps({"error": {"code": r["providerCode"]}}, separators=(",", ":"))
    failure = classify_http(400, raw)
    sanitized = sanitize_task_diagnostics(diagnostics)
    sanitized["summary"] = failure.user_message()
    sanitized["stage"] = "生成失败"
    return "生成失败", failure.user_message(), failure.error_code(), sanitized
