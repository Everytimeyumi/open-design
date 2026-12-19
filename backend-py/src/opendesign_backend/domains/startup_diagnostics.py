"""未初始化工作区的启动诊断包，复用 Schema v3 导出、限额与脱敏管线。"""
import json
import os
from datetime import datetime, timedelta, timezone

from ..kernel.errors import AppError
from .diagnostics import environment as diagnostics_environment

from .diagnostics import export as diagnostics_export
from .diagnostics.collect import (
    MAX_BOOT_LOG_ENTRIES,
    _collect_client_coverage,
    _coverage,
    _parse_rfc3339,
    _sanitize_boot_log_entry,
    _unavailable,
    _unknown_build,
)
from .diagnostics.redaction import (
    MAX_DESCRIPTION,
    bounded_int,
    redact_text,
    sanitize_identifier,
    sanitize_operation_id,
    sanitize_client_event,
)

MAX_CLIENT_PAYLOAD_BYTES = 1 << 20
_INVALID_PAYLOAD = "启动诊断客户端数据无效"


def _reject_constant(_value):
    raise ValueError("non-finite JSON number")


def _parse_payload(client_payload):
    try:
        if isinstance(client_payload, dict):
            raw = json.dumps(client_payload, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode("utf-8")
        elif isinstance(client_payload, str):
            raw = client_payload.encode("utf-8")
        else:
            raise ValueError("payload must be an object or JSON string")
        if len(raw) > MAX_CLIENT_PAYLOAD_BYTES:
            raise AppError(413, "启动诊断客户端数据超过 1 MB 限制")
        value = json.loads(raw, parse_constant=_reject_constant) if raw.strip() else {}
        if not isinstance(value, dict):
            raise ValueError("payload must be an object")
        return value
    except AppError:
        raise
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise AppError(400, _INVALID_PAYLOAD)


def _events(value):
    value = value if value is not None else []
    if not isinstance(value, list) or any(not isinstance(event, dict) for event in value):
        raise AppError(400, _INVALID_PAYLOAD)
    return value


def _check_types(event, strings=(), integers=(), objects=()):
    for key in strings:
        if key in event and not isinstance(event[key], str):
            raise AppError(400, _INVALID_PAYLOAD)
    for key in integers:
        if key in event and (not isinstance(event[key], int) or isinstance(event[key], bool)):
            raise AppError(400, _INVALID_PAYLOAD)
    for key in objects:
        if key in event and not isinstance(event[key], dict):
            raise AppError(400, _INVALID_PAYLOAD)


def _client_events(raw):
    string_fields = (
        "launchId", "sessionId", "spanId", "clientOperationId", "nodeId", "assistantSessionId",
        "assistantTurnId", "reason", "id", "timestamp", "level", "category", "code", "message",
        "route", "requestId", "traceId", "taskId", "projectId", "canvasId", "stack",
    )
    result = []
    for event in raw:
        _check_types(event, string_fields, ("durationMs", "httpStatus"), ("media", "canvasBinding"))
        result.append(sanitize_client_event(event))
    return result


def _backend_event(event):
    identifiers = (
        "id", "traceId", "spanId", "parentSpanId", "requestId", "taskId", "canvasId", "nodeId",
        "sessionId", "turnId", "name", "phase", "launchId", "status", "reason",
    )
    _check_types(event, identifiers + ("timestamp", "clientOperationId"), ("durationMs",))
    result = {}
    for key in identifiers:
        value = sanitize_identifier(event.get(key, ""))
        if value:
            result[key] = value
    operation = event.get("clientOperationId")
    if isinstance(operation, str) and sanitize_operation_id(operation):
        result["clientOperationId"] = sanitize_operation_id(operation)
    duration = bounded_int(event.get("durationMs", 0), 0, 86_400_000)
    if duration:
        result["durationMs"] = duration
    stamp = event.get("timestamp")
    if isinstance(stamp, datetime):
        result["timestamp"] = stamp
    elif isinstance(stamp, str) and _parse_rfc3339(stamp.strip()) is not None:
        result["timestamp"] = stamp.strip()
    return result


def _runtime(raw):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise AppError(400, _INVALID_PAYLOAD)
    fields = (("appVersion", 120), ("buildCommit", 120), ("browser", 240), ("os", 120), ("timezone", 80))
    _check_types(raw, tuple(key for key, _limit in fields))
    result = {key: redact_text(raw.get(key, ""), limit) for key, limit in fields}
    capabilities = raw.get("capabilities") or []
    if not isinstance(capabilities, list) or any(not isinstance(item, str) for item in capabilities):
        raise AppError(400, _INVALID_PAYLOAD)
    if capabilities:
        result["capabilities"] = [redact_text(item, 80) for item in capabilities[:64]]
    if _unknown_build(result["appVersion"]):
        result["appVersion"] = (os.environ.get("OPENDESIGN_BUILD_VERSION") or "dev").strip() or "dev"
    if _unknown_build(result["buildCommit"]):
        result["buildCommit"] = "unknown"
    return result


def _client_coverage(raw):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise AppError(400, _INVALID_PAYLOAD)
    integers = ("sessionCount", "retainedCount", "droppedCount", "expiredCount", "writeErrorCount",
                "readErrorCount", "maxAgeHours", "maxEvents", "maxBytes")
    _check_types(raw, ("status", "launchId", "oldestAt", "newestAt"), integers, ())
    result = {"status": raw.get("status", "partial"), "launchId": sanitize_identifier(raw.get("launchId", "")),
              "persisted": raw.get("persisted") is True}
    for key in integers:
        result[key] = bounded_int(raw.get(key, 0), 0, (1 << 53) - 1)
    for key in ("oldestAt", "newestAt"):
        value = raw.get(key, "")
        result[key] = value if _parse_rfc3339(value) is not None else None
    return result


def _boot_events(raw, window):
    result = []
    for event in _events(raw):
        strings = ("id", "timestamp", "state", "phase", "launchId", "reason", "errorKind")
        _check_types(event, strings, ("durationMs",))
        clean = _sanitize_boot_log_entry(event)
        if clean is None:
            continue
        stamp = _parse_rfc3339(clean["timestamp"])
        if window["From"] <= stamp <= window["To"]:
            result.append(clean)
    truncated = len(result) > MAX_BOOT_LOG_ENTRIES
    return result[-MAX_BOOT_LOG_ENTRIES:], truncated


def _startup_window(now, raw):
    window = {"From": now - timedelta(days=7), "To": now}
    from_dt = _parse_rfc3339(raw.get("from", "").strip())
    to_dt = _parse_rfc3339(raw.get("to", "").strip())
    if from_dt is not None:
        window["From"] = from_dt.astimezone(timezone.utc)
    if to_dt is not None:
        window["To"] = min(to_dt.astimezone(timezone.utc), now)
    if window["To"] <= window["From"] or window["To"] - window["From"] > timedelta(days=7):
        window = {"From": now - timedelta(days=7), "To": now}
    return window


def build_startup_bundle(client_payload, runtime, boot_events, backend_events=None, now=None, new_id=None):
    """返回 Schema v3 诊断 ZIP 字节；无需数据库、工作区属主或网络。"""
    payload = _parse_payload(client_payload)
    _check_types(payload, ("description", "from", "to"))
    now = now or (lambda: datetime.now(timezone.utc))
    new_id = new_id or (lambda: __import__("secrets").token_hex(16))
    generated = now()
    if generated.tzinfo is None:
        generated = generated.replace(tzinfo=timezone.utc)
    generated = generated.astimezone(timezone.utc)
    window = _startup_window(generated, payload)
    supplied_events = _events(payload.get("clientEvents"))
    client_events = _client_events(supplied_events[-diagnostics_export.MAX_CLIENT_EVENTS:])
    if "runtime" in payload:
        _runtime(payload["runtime"])
    boot, boot_truncated = _boot_events(boot_events, window)
    all_backend = _events(backend_events)
    backend = [_backend_event(event) for event in all_backend[-diagnostics_export.MAX_CLIENT_EVENTS:]]
    c = {
        "Window": window,
        "Collectors": {},
        "Description": redact_text(payload.get("description", ""), MAX_DESCRIPTION),
        "TaskID": "", "ProjectID": "",
        "Truncated": (len(supplied_events) > diagnostics_export.MAX_CLIENT_EVENTS
                      or len(all_backend) > diagnostics_export.MAX_CLIENT_EVENTS or boot_truncated),
        "Runtime": _runtime(runtime),
        "Environment": diagnostics_environment.inspect("", False, now=lambda: generated),
        "ClientEvents": [], "BackendEvents": backend, "BootEvents": boot,
        "Tasks": [], "CanvasBindings": [], "TaskLogs": [], "APICalls": [],
        "AssistantTurns": [], "AssistantEvidence": [], "Resources": [],
    }
    _collect_client_coverage(c, _client_coverage(payload.get("clientCoverage")), len(supplied_events))
    for event in client_events:
        if event.get("timestamp"):
            stamp = _parse_rfc3339(event["timestamp"])
            if stamp is None or not window["From"] <= stamp <= window["To"]:
                continue
        c["ClientEvents"].append(event)
    for name in ("tasks", "taskLogs", "upstreamCalls", "canvasBindings", "assistantTurns",
                 "assistantRuntime", "resources", "modelConfig", "updateLog"):
        _unavailable(c, name, "workspace_not_initialized" if name != "modelConfig" else "not_configured")
    _coverage(c, "backendEvents", len(backend), diagnostics_export.MAX_CLIENT_EVENTS)
    if len(all_backend) > diagnostics_export.MAX_CLIENT_EVENTS:
        c["Collectors"]["backendEvents"].update(status="truncated", reason="record_limit",
                                                omittedAtLeast=len(all_backend) - len(backend))
    _coverage(c, "bootLog", len(boot), 0)
    if boot_truncated:
        c["Collectors"]["bootLog"].update(status="truncated", reason="record_limit", omittedAtLeast=1)
    _coverage(c, "environment", 1, 0)
    return diagnostics_export.export_bundle(c, now=lambda: generated, new_id=new_id)["data"]
