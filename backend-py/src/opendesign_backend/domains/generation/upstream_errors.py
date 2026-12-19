"""上游 HTTP 错误响应解析：状态码、业务码、原始消息供任务记录与诊断使用。"""
from ..failure.base import _sanitize_debug_id, _sanitize_provider_code, _sanitize_provider_text
from ..failure.classify import _extract_provider_fields
from ..operations.errors import internal_error


def _errors_message(payload):
    if not isinstance(payload, dict):
        return ""
    errors = payload.get("errors")
    if isinstance(errors, dict):
        for key in ("message", "msg", "detail", "reason"):
            value = errors.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for value in errors.values():
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""
    if isinstance(errors, list):
        for item in errors:
            if isinstance(item, str) and item.strip():
                return item.strip()
            if isinstance(item, dict):
                for key in ("message", "msg", "detail", "reason"):
                    value = item.get(key)
                    if isinstance(value, str) and value.strip():
                        return value.strip()
        return ""
    if isinstance(errors, str):
        return errors.strip()
    return ""


def upstream_error_details(resp, stage="提交请求"):
    status = getattr(resp, "status_code", 0) or 0
    try:
        text = resp.text or ""
    except Exception:
        text = ""
    fields = _extract_provider_fields(text) if text else {}
    payload = None
    try:
        payload = resp.json()
    except Exception:
        payload = None
    message = fields.get("message") or ""
    code = fields.get("code") or ""
    request_id = fields.get("request_id") or ""
    param = fields.get("param") or ""
    if isinstance(payload, dict):
        message = message or _errors_message(payload)
        if not code and isinstance(payload.get("code"), (str, int)):
            code = str(payload.get("code"))
        for key in ("request_id", "requestId"):
            if not request_id and isinstance(payload.get(key), str):
                request_id = payload[key]
        if not param and isinstance(payload.get("param"), str):
            param = payload["param"]
    details = {"source": "upstream_http", "httpStatus": status, "stage": stage}
    message = _sanitize_provider_text(message)
    if message:
        details["upstreamMessage"] = message
    code = _sanitize_provider_code(code)
    if code:
        details["providerCode"] = code
    request_id = _sanitize_debug_id(request_id)
    if request_id:
        details["requestId"] = request_id
    param = _sanitize_provider_code(param)
    if param:
        details["param"] = param
    return details


def upstream_error(resp, message, stage="提交请求"):
    details = upstream_error_details(resp, stage)
    reason = details.get("upstreamMessage") or ""
    if reason and reason not in message:
        message = message + "：" + reason
    return internal_error("upstream_error", message, details=details)

def upstream_response_error(message, stage="查询任务"):
    return internal_error("upstream_error", message, details={
        "source": "upstream_response", "upstreamMessage": message, "stage": stage})
