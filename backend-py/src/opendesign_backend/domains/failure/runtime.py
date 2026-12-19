"""任务执行失败记录：统一产出 error / errorCode / failureDiagnostics。"""
import json
from datetime import datetime, timezone

from .classify import classify_http, classify_text
from .diagnostics import sanitize_task_diagnostics

_DIAGNOSTIC_SOURCES = {
    "upstream_http", "upstream_response", "local_validation", "local_network",
    "local_result", "local_response", "reference_upload",
}


def _captured_at():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def failure_record(error, stage="生成失败"):
    details = getattr(error, "details", None)
    if not isinstance(details, dict):
        details = {}
    message = str(error or "")
    http_status = details.get("httpStatus")
    if isinstance(http_status, bool) or not isinstance(http_status, int) or not (100 <= http_status <= 599):
        http_status = 0
    upstream_message = details.get("upstreamMessage")
    upstream_message = upstream_message.strip() if isinstance(upstream_message, str) else ""
    failure = classify_http(http_status, upstream_message or message) if http_status else classify_text(message)
    source = details.get("source")
    if source not in _DIAGNOSTIC_SOURCES:
        source = "upstream_http" if http_status else "local_result"
    diagnostics = {
        "source": source,
        "summary": message,
        "stage": details.get("stage") or stage,
        "executionResult": "failed",
        "capturedAt": _captured_at(),
    }
    if http_status:
        diagnostics["httpStatus"] = http_status
    for key in ("providerCode", "requestId", "providerTaskId", "param"):
        if details.get(key):
            diagnostics[key] = details[key]
    diagnostics = sanitize_task_diagnostics(diagnostics)
    error_code = failure.error_code()
    if error_code == "unknown":
        error_code = ""
    return message, error_code, diagnostics


def failure_columns(error, stage="生成失败"):
    message, error_code, diagnostics = failure_record(error, stage)
    return message, error_code, json.dumps(diagnostics, ensure_ascii=False) if diagnostics else None