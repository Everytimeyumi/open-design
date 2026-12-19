"""诊断脱敏。

marker 扫描、分隔符与值定界符都按字节处理，截断按 Unicode 码点计数。
redact_text 先 trim → 13 个 marker 脱敏 → redact_urls 去 query/fragment → 按码点截断。
"""
from urllib.parse import urlsplit, urlunsplit

MAX_EVENT_TEXT = 4000
MAX_DESCRIPTION = 1000

_MARKERS = (
    "authorization", "cookie", "set-cookie", "x-goog-api-key", "x-canvas-upstream-headers",
    "api_key", "api-key", "apikey", "access_key", "access-key", "secret_key", "secret-key",
    "password", "token=",
)
_SEPARATORS = b" \t:="
_VALUE_DELIMITERS = b" \t\r\n,;\"'<>}]"
_URL_DELIMITERS = b" \t\r\n\"'<>"


def truncate_runes(value, limit):
    runes = list(value)
    if len(runes) <= limit:
        return value
    return "".join(runes[:limit]) + "..."


def bounded_int(value, low, high):
    if not isinstance(value, int):
        value = 0
    if value < low:
        return low
    if value > high:
        return high
    return value


def sanitize_identifier(value):
    value = (value or "").strip()
    if value == "" or len(value.encode("utf-8")) > 96:
        return ""
    for char in value:
        if ("a" <= char <= "z") or ("A" <= char <= "Z") or ("0" <= char <= "9") or char in "._:-":
            continue
        return ""
    return value


def sanitize_operation_id(value):
    value = value or ""
    if len(value.encode("utf-8")) > 128:
        return ""
    for char in value:
        if ("a" <= char <= "z") or ("A" <= char <= "Z") or ("0" <= char <= "9") or char in ":_-":
            continue
        return ""
    return value


def sanitize_path(value):
    value = (value or "").strip()
    if value == "":
        return ""
    for sep in "?#":
        index = value.find(sep)
        if index >= 0:
            value = value[:index]
            break
    return redact_text(value, 300)


def _redact_marker(data, marker):
    marker_b = marker.lower().encode("ascii")
    search_from = 0
    while search_from < len(data):
        lower = data.lower()
        index = lower.find(marker_b, search_from)
        if index < 0:
            break
        end = index + len(marker_b)
        while end < len(data) and data[end] in _SEPARATORS:
            end += 1
        value_end = end
        while value_end < len(data) and data[value_end] not in _VALUE_DELIMITERS:
            value_end += 1
        if value_end == end:
            search_from = end
            continue
        data = data[:end] + b"[REDACTED]" + data[value_end:]
        search_from = end + len(b"[REDACTED]")
    return data


def _redact_urls(data):
    search_from = 0
    while search_from < len(data):
        start_http = data.find(b"http://", search_from)
        start_https = data.find(b"https://", search_from)
        start = -1
        if start_http >= 0:
            start = start_http
        if start_https >= 0 and (start < 0 or start_https < start):
            start = start_https
        if start < 0:
            break
        end = start
        while end < len(data) and data[end] not in _URL_DELIMITERS:
            end += 1
        raw = data[start:end].decode("utf-8", "replace")
        try:
            parts = urlsplit(raw)
            safe = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        except ValueError:
            search_from = end
            continue
        safe_b = safe.encode("utf-8")
        data = data[:start] + safe_b + data[end:]
        search_from = start + len(safe_b)
    return data


def redact_text(value, limit):
    value = (value or "").strip()
    if value == "":
        return ""
    data = value.encode("utf-8")
    for marker in _MARKERS:
        data = _redact_marker(data, marker)
    data = _redact_urls(data)
    return truncate_runes(data.decode("utf-8", "replace"), limit)


def _is_empty(value):
    if value is None or value is False:
        return True
    if isinstance(value, (list, dict, str)):
        return len(value) == 0
    if isinstance(value, int):
        return value == 0
    return False


def record(fields):
    """按固定字段顺序构造 dict；值为空的可选字段直接省略。"""
    out = {}
    for key, value, omitempty in fields:
        if omitempty and _is_empty(value):
            continue
        out[key] = value
    return out


def task_node_ids(input_json):
    import json
    try:
        doc = json.loads(input_json) if input_json else {}
    except (ValueError, TypeError):
        return []
    metadata = doc.get("metadata") or {}
    ids = metadata.get("outputNodeIds") or []
    if not ids:
        node_id = metadata.get("nodeId", "")
        if not node_id:
            return []
        ids = [node_id]
    ids = ids[:32]
    return [sanitize_identifier(i) for i in ids]


def sanitize_client_event(event):
    return record([
        ("launchId", sanitize_identifier(event.get("launchId", "")), True),
        ("sessionId", sanitize_identifier(event.get("sessionId", "")), True),
        ("spanId", sanitize_identifier(event.get("spanId", "")), True),
        ("clientOperationId", sanitize_operation_id(event.get("clientOperationId", "")), True),
        ("nodeId", sanitize_identifier(event.get("nodeId", "")), True),
        ("assistantSessionId", sanitize_identifier(event.get("assistantSessionId", "")), True),
        ("assistantTurnId", sanitize_identifier(event.get("assistantTurnId", "")), True),
        ("media", sanitize_media(event.get("media")), True),
        ("canvasBinding", sanitize_canvas_binding(event.get("canvasBinding")), True),
        ("reason", sanitize_identifier(event.get("reason", "")), True),
        ("id", sanitize_identifier(event.get("id", "")), True),
        ("timestamp", redact_text(event.get("timestamp", ""), 80), True),
        ("level", redact_text(event.get("level", ""), 24), True),
        ("category", redact_text(event.get("category", ""), 32), True),
        ("code", redact_text(event.get("code", ""), 120), True),
        ("message", redact_text(event.get("message", ""), MAX_EVENT_TEXT), True),
        ("route", sanitize_path(event.get("route", "")), True),
        ("durationMs", bounded_int(event.get("durationMs", 0), 0, 86_400_000), True),
        ("httpStatus", bounded_int(event.get("httpStatus", 0), 0, 599), True),
        ("requestId", sanitize_identifier(event.get("requestId", "")), True),
        ("traceId", sanitize_identifier(event.get("traceId", "")), True),
        ("taskId", sanitize_identifier(event.get("taskId", "")), True),
        ("projectId", sanitize_identifier(event.get("projectId", "")), True),
        ("canvasId", sanitize_identifier(event.get("canvasId", "")), True),
        ("stack", redact_text(event.get("stack", ""), MAX_EVENT_TEXT), True),
    ])


def sanitize_task(task):
    from ..failure import diagnostics as failure_diagnostics
    output_node_ids = task_node_ids(task.get("input_json") or task.get("inputJson") or "")
    fd = task.get("failure_diagnostics") or task.get("failureDiagnostics")
    if isinstance(fd, str):
        import json
        try:
            fd = json.loads(fd) if fd else None
        except (ValueError, TypeError):
            fd = None
    fields = [
        ("clientOperationId", sanitize_operation_id(task.get("client_operation_id") or task.get("clientOperationId") or ""), True),
        ("nodeId", output_node_ids[0] if len(output_node_ids) == 1 else "", True),
        ("outputNodeIds", output_node_ids, True),
        ("failureDiagnostics", failure_diagnostics.sanitize_task_diagnostics(fd), True),
        ("id", task.get("id", ""), False),
        ("traceId", sanitize_identifier(task.get("trace_id") or task.get("traceId") or ""), True),
        ("requestId", sanitize_identifier(task.get("request_id") or task.get("requestId") or ""), True),
        ("projectId", sanitize_identifier(task.get("project_id") or task.get("projectId") or ""), True),
        ("type", redact_text(task.get("type", ""), 80), True),
        ("status", redact_text(task.get("status", ""), 32), True),
        ("stage", redact_text(task.get("stage", ""), 160), True),
        ("progress", bounded_int(task.get("progress", 0), 0, 100), True),
        ("operation", redact_text(task.get("operation", ""), 120), True),
        ("provider", redact_text(task.get("provider", ""), 120), True),
        ("model", redact_text(task.get("model", ""), 160), True),
        ("logicalModelId", sanitize_identifier(task.get("logical_model_id") or task.get("logicalModelId") or ""), True),
        ("providerRequestId", sanitize_identifier(task.get("provider_request_id") or task.get("providerRequestId") or ""), True),
        ("error", redact_text(task.get("error", ""), MAX_EVENT_TEXT), True),
        ("attempts", bounded_int(task.get("attempts", 0), 0, 100), True),
        ("startedAt", task.get("started_at") or task.get("startedAt"), True),
        ("completedAt", task.get("completed_at") or task.get("completedAt"), True),
        ("createdAt", task.get("created_at") or task.get("createdAt"), False),
        ("updatedAt", task.get("updated_at") or task.get("updatedAt"), False),
    ]
    return record(fields)


def sanitize_task_log(task_log):
    return record([
        ("id", task_log.get("id", ""), False),
        ("taskId", sanitize_identifier(task_log.get("task_id") or task_log.get("taskId") or ""), True),
        ("traceId", sanitize_identifier(task_log.get("trace_id") or task_log.get("traceId") or ""), True),
        ("requestId", sanitize_identifier(task_log.get("request_id") or task_log.get("requestId") or ""), True),
        ("level", redact_text(task_log.get("level", ""), 24), True),
        ("message", redact_text(task_log.get("message", ""), MAX_EVENT_TEXT), True),
        ("payload", redact_text(task_log.get("payload", ""), MAX_EVENT_TEXT), True),
        ("createdAt", task_log.get("created_at") or task_log.get("createdAt"), False),
    ])


def sanitize_api_call(log):
    return record([
        ("id", log.get("id", ""), False),
        ("traceId", sanitize_identifier(log.get("trace_id") or log.get("traceId") or ""), True),
        ("requestId", sanitize_identifier(log.get("request_id") or log.get("requestId") or ""), True),
        ("channelId", sanitize_identifier(log.get("channel_id") or log.get("channelId") or ""), True),
        ("taskId", sanitize_identifier(log.get("task_id") or log.get("taskId") or ""), True),
        ("source", redact_text(log.get("source", ""), 80), True),
        ("capability", redact_text(log.get("capability", ""), 48), True),
        ("operation", redact_text(log.get("operation", ""), 120), True),
        ("requestKind", redact_text(log.get("request_kind") or log.get("requestKind") or "", 48), True),
        ("apiFormat", redact_text(log.get("api_format") or log.get("apiFormat") or "", 48), True),
        ("method", redact_text(log.get("method", ""), 16), True),
        ("path", sanitize_path(log.get("path", "")), True),
        ("model", redact_text(log.get("model", ""), 160), True),
        ("status", redact_text(log.get("status", ""), 32), True),
        ("statusCode", bounded_int(log.get("status_code") or log.get("statusCode") or 0, 0, 599), True),
        ("durationMs", bounded_int(log.get("duration_ms") or log.get("durationMs") or 0, 0, 86_400_000), True),
        ("pollCount", bounded_int(log.get("poll_count") or log.get("pollCount") or 0, 0, 10000), True),
        ("providerStatus", redact_text(log.get("provider_status") or log.get("providerStatus") or "", 80), True),
        ("providerRequestId", sanitize_identifier(log.get("provider_request_id") or log.get("providerRequestId") or ""), True),
        ("errorCode", redact_text(log.get("error_code") or log.get("errorCode") or "", 120), True),
        ("error", redact_text(log.get("error", ""), MAX_EVENT_TEXT), True),
        ("startedAt", log.get("started_at") or log.get("startedAt"), False),
        ("createdAt", log.get("created_at") or log.get("createdAt"), False),
    ])


def sanitize_media(input_doc):
    if input_doc is None:
        return None
    result = {"phase": sanitize_identifier(input_doc.get("phase", ""))}

    def bounded(value, high):
        if value is None:
            return None
        return bounded_int(value, 0, high)

    for key, high in (("readyState", 4), ("networkState", 3), ("errorCode", 4), ("width", 65535), ("height", 65535)):
        val = bounded(input_doc.get(key), high)
        if val is not None:
            result[key] = val
    return result


def sanitize_canvas_binding(input_doc):
    if input_doc is None or input_doc.get("source") not in ("client", "server"):
        return None
    result = {
        "source": input_doc["source"],
        "nodeId": sanitize_identifier(input_doc.get("nodeId", "")),
        "nodeTaskId": sanitize_identifier(input_doc.get("nodeTaskId", "")),
        "clientOperationId": sanitize_operation_id(input_doc.get("clientOperationId", "")),
        "nodeClientOperationId": sanitize_operation_id(input_doc.get("nodeClientOperationId", "")),
        "nodeType": sanitize_identifier(input_doc.get("nodeType", "")),
        "nodeStatus": sanitize_identifier(input_doc.get("nodeStatus", "")),
        "revision": bounded_int(input_doc.get("revision", 0), 0, (1 << 53) - 1),
    }
    if input_doc.get("outputIndex") is not None:
        result["outputIndex"] = bounded_int(input_doc["outputIndex"], 0, 999)
    if input_doc.get("nodePresent") is not None:
        result["nodePresent"] = bool(input_doc["nodePresent"])
    if input_doc.get("nodeHasMedia") is not None:
        result["nodeHasMedia"] = bool(input_doc["nodeHasMedia"])
    return result