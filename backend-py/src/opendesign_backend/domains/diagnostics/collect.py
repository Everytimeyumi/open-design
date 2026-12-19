"""诊断采集管线。

窗口归一→归属校验→SQLite 任务/日志/上游调用（julianday 瞬时比较）→客户端事件→
覆盖度→画布绑定/模型配置/更新日志/启动日志/助手轮次/资源/环境。
supporttrace 录制器与助手运行时证据读取器尚未实现：相应 collector 标记为 unavailable。
"""
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from ...kernel.errors import AppError
from ...kernel.timestamps import format_ts, parse_ts
from ..diagnostics import environment as diagnostics_environment
from .redaction import (
    bounded_int, redact_text, sanitize_identifier, sanitize_operation_id,
    sanitize_client_event, sanitize_task, sanitize_task_log, sanitize_api_call,
    truncate_runes, task_node_ids, MAX_DESCRIPTION,
)

DEFAULT_WINDOW = timedelta(days=7)
MAX_CLIENT_EVENTS = 500
UPDATE_LOG_LIMIT = 256 * 1024
BOOT_LOG_LIMIT = 256 * 1024
MAX_BOOT_LOG_ENTRIES = 200


def _now():
    return datetime.now(timezone.utc)


def _parse_rfc3339(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def normalize_window(from_raw, to_raw, now=None):
    now = now or _now()
    from_dt, to_dt = now - DEFAULT_WINDOW, now
    if (from_raw or "").strip():
        from_dt = _parse_rfc3339(from_raw.strip())
        if from_dt is None:
            raise AppError(400, "诊断开始时间格式无效")
    if (to_raw or "").strip():
        to_dt = _parse_rfc3339(to_raw.strip())
        if to_dt is None:
            raise AppError(400, "诊断结束时间格式无效")
    from_dt = from_dt.astimezone(timezone.utc)
    to_dt = to_dt.astimezone(timezone.utc)
    if to_dt > now:
        to_dt = now
    if to_dt <= from_dt:
        raise AppError(400, "诊断时间范围无效")
    if to_dt - from_dt > DEFAULT_WINDOW:
        raise AppError(400, "诊断时间范围不能超过 7 天")
    return {"From": from_dt, "To": to_dt}


def _coverage(c, name, records, limit, err=None):
    cov = {"status": "complete", "records": records, "limit": limit,
           "from": c["Window"]["From"], "to": c["Window"]["To"], "scope": "window"}
    if err is not None:
        if isinstance(err, AppError) and err.status in (401, 403):
            c["_collectionErr"] = err
        cov["status"], cov["reason"], cov["records"] = "failed", "collection_failed", 0
    elif limit > 0 and records > limit:
        cov["status"], cov["omittedAtLeast"], cov["records"] = "truncated", records - limit, limit
        cov["reason"] = "record_limit"
        c["Truncated"] = True
    if not limit:
        cov.pop("limit", None)
    c["Collectors"][name] = cov


def _unavailable(c, name, reason):
    c["Collectors"][name] = {"status": "unavailable", "scope": "window", "reason": reason,
                             "from": c["Window"]["From"], "to": c["Window"]["To"]}


def _unknown_build(value):
    return (value or "").strip().lower() in ("", "unknown", "undefined", "null")


def _build_version():
    return (os.environ.get("CANVAS_BUILD_VERSION") or "dev").strip() or "dev"


def node_has_media(node):
    """判断节点是否已挂媒体：node 与 metadata 两层，固定键 + URL 前缀判定。"""
    metadata = node.get("metadata") if isinstance(node.get("metadata"), dict) else {}
    for fields in (node, metadata):
        if not isinstance(fields, dict):
            continue
        for key in ("storageKey", "assetId", "resourceId"):
            value = fields.get(key)
            if isinstance(value, str) and value.strip():
                return True
        for key in ("content", "url", "dataUrl"):
            value = fields.get(key)
            value = value.lower().strip() if isinstance(value, str) else ""
            if any(value.startswith(prefix) for prefix in ("http:", "https:", "data:", "blob:", "resource:", "/api/resources/")):
                return True
    return False


def _rows(conn, sql, params):
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _diagnostic_tasks(conn, user_id, window, task_id, project_id):
    if task_id:
        return _rows(conn, "SELECT * FROM tasks WHERE user_id = ? AND id = ?", (user_id, task_id))
    sql = ("SELECT * FROM tasks WHERE user_id = ? AND ((julianday(created_at) >= julianday(?) AND "
           "julianday(created_at) <= julianday(?)) OR (julianday(updated_at) >= julianday(?) AND "
           "julianday(updated_at) <= julianday(?)))")
    params = [user_id, format_ts(window["From"]), format_ts(window["To"]), format_ts(window["From"]), format_ts(window["To"])]
    if project_id:
        sql += " AND project_id = ?"
        params.append(project_id)
    sql += " ORDER BY MAX(julianday(created_at), julianday(updated_at)) DESC, id DESC LIMIT 101"
    return _rows(conn, sql, params)


def _diagnostic_logs(conn, table, user_id, window, task_id, project_id, limit):
    sql = f"SELECT * FROM {table} WHERE user_id = ?"
    params = [user_id]
    if task_id:
        sql += " AND task_id = ?"
        params.append(task_id)
    else:
        sql += " AND julianday(created_at) >= julianday(?) AND julianday(created_at) <= julianday(?)"
        params += [format_ts(window["From"]), format_ts(window["To"])]
        if project_id:
            sql += " AND task_id IN (SELECT id FROM tasks WHERE user_id = ? AND project_id = ?)"
            params += [user_id, project_id]
    sql += f" ORDER BY julianday(created_at) DESC, id DESC LIMIT {limit + 1}"
    return _rows(conn, sql, params)


def _client_event_in_scope(event, window, task_id, canvas_id):
    if event.get("timestamp"):
        stamp = _parse_rfc3339(event["timestamp"])
        if stamp is None or stamp < window["From"] or stamp > window["To"]:
            return False
    if task_id:
        return event.get("taskId") == task_id
    return canvas_id == "" or event.get("canvasId") == canvas_id or event.get("projectId") == canvas_id


def collect(conn, user_id, req, data_dir, *, now=None, new_id=None, read_local_config=None,
            trace_source=None, assistant_evidence=None, update_log_dir=None):
    now = now or _now
    if conn is None or not (user_id or "").strip():
        raise AppError(401, "本地工作区尚未初始化")
    window = normalize_window(req.get("from", ""), req.get("to", ""), now())
    task_id = (req.get("taskId") or "").strip()
    project_id = (req.get("projectId") or "").strip()
    if len(task_id.encode()) > 96 or len(project_id.encode()) > 96:
        raise AppError(400, "诊断上下文无效")
    if task_id:
        task = _rows(conn, "SELECT * FROM tasks WHERE user_id = ? AND id = ?", (user_id, task_id))
        if not task:
            raise AppError(400, "任务不存在或无权访问")
        task = task[0]
        if project_id and task.get("project_id") != project_id:
            raise AppError(400, "任务不属于当前项目")
        if not project_id:
            project_id = task.get("project_id") or ""
    elif project_id:
        canvas = _rows(conn, "SELECT * FROM canvas_projects WHERE user_id = ? AND project_id = ?", (user_id, project_id))
        if not canvas:
            raise AppError(400, "画布不存在或无权访问")

    tasks = _diagnostic_tasks(conn, user_id, window, task_id, project_id)
    task_logs = _diagnostic_logs(conn, "task_logs", user_id, window, task_id, project_id, 2000)
    api_calls = _diagnostic_logs(conn, "api_call_logs", user_id, window, task_id, project_id, 1000)
    client_events = req.get("clientEvents") or []
    truncated = False
    if len(client_events) > MAX_CLIENT_EVENTS:
        client_events = client_events[len(client_events) - MAX_CLIENT_EVENTS:]
        truncated = True

    runtime = req.get("runtime") or {}
    c = {
        "Collectors": {}, "Window": window, "Description": redact_text(req.get("description", ""), MAX_DESCRIPTION),
        "TaskID": task_id, "ProjectID": project_id, "Truncated": truncated,
        "Environment": diagnostics_environment.inspect(data_dir, False, now=now),
        "Runtime": {
            "appVersion": redact_text(runtime.get("appVersion", ""), 120),
            "buildCommit": redact_text(runtime.get("buildCommit", ""), 120),
            "browser": redact_text(runtime.get("browser", ""), 240),
            "os": redact_text(runtime.get("os", ""), 120),
            "timezone": redact_text(runtime.get("timezone", ""), 80),
            **({"capabilities": runtime["capabilities"]} if runtime.get("capabilities") else {}),
        },
        "ClientEvents": [], "Tasks": [], "CanvasBindings": [], "TaskLogs": [], "APICalls": [],
        "BackendEvents": [], "AssistantTurns": [], "AssistantEvidence": [], "Resources": [], "BootEvents": [],
    }
    if _unknown_build(c["Runtime"].get("appVersion", "")):
        c["Runtime"]["appVersion"] = _build_version()
    if _unknown_build(c["Runtime"].get("buildCommit", "")):
        c["Runtime"]["buildCommit"] = "unknown"
    _coverage(c, "tasks", len(tasks), 100)
    _coverage(c, "taskLogs", len(task_logs), 2000)
    _coverage(c, "upstreamCalls", len(api_calls), 1000)
    tasks, task_logs, api_calls = tasks[:100], task_logs[:2000], api_calls[:1000]
    tasks, task_logs, api_calls = tasks[::-1], task_logs[::-1], api_calls[::-1]
    if task_id:
        for name in ("tasks", "taskLogs", "upstreamCalls"):
            c["Collectors"][name]["scope"] = "task_history"
    for event in client_events:
        if _client_event_in_scope(event, window, task_id, project_id):
            c["ClientEvents"].append(sanitize_client_event(event))
    _collect_client_coverage(c, req.get("clientCoverage"), len(req.get("clientEvents") or []))
    for task in tasks:
        c["Tasks"].append(sanitize_task(task))
    _collect_canvas_bindings(conn, user_id, tasks, c, now)
    _coverage(c, "canvasBindings", len(c["CanvasBindings"]), 0)
    canvas_cov = c["Collectors"]["canvasBindings"]
    canvas_cov["scope"] = "current_state"
    for binding in c["CanvasBindings"]:
        if binding.get("canvasStatus") in ("unavailable", "invalid"):
            canvas_cov["status"], canvas_cov["reason"] = "partial", "canvas_snapshot_unavailable"
    for task_log in task_logs:
        c["TaskLogs"].append(sanitize_task_log(task_log))
    for api_call in api_calls:
        c["APICalls"].append(sanitize_api_call(api_call))
    if read_local_config is not None:
        try:
            body = read_local_config()
            _coverage(c, "modelConfig", 0, 0)
            summary = build_model_config_summary(body)
            if summary is None:
                _coverage(c, "modelConfig", 0, 0, ValueError("invalid config"))
            else:
                c["ModelConfig"] = summary
                _coverage(c, "modelConfig", 1, 0)
        except Exception as err:  # noqa: BLE001 - best effort
            _coverage(c, "modelConfig", 0, 0, err)
    else:
        _unavailable(c, "modelConfig", "not_configured")
    c["UpdateLog"] = collect_update_log(update_log_dir or "", window)
    if c["UpdateLog"] and c["UpdateLog"].get("truncated"):
        c["Truncated"] = True
    _collect_update_coverage(c)
    _collect_boot_evidence(c, data_dir, window)
    _collect_assistant_turns(conn, user_id, window, project_id, task_id, c)
    _collect_assistant_evidence(user_id, c, assistant_evidence)
    _collect_trace_evidence(user_id, c, trace_source)
    _collect_resource_evidence(conn, user_id, tasks, c, data_dir, now)
    _coverage(c, "environment", 1, 0)
    if c.get("_collectionErr") is not None:
        raise c["_collectionErr"]
    from .analyze import analyze
    c["Findings"] = analyze(c)
    return c


def _collect_client_coverage(c, input_cov, supplied):
    _coverage(c, "clientEvents", len(c["ClientEvents"]), MAX_CLIENT_EVENTS)
    cov = c["Collectors"]["clientEvents"]
    cov["status"], cov["reason"] = "partial", "client_coverage_unknown"
    if input_cov is not None:
        cov["scope"] = "client_retained_history"
        copy = dict(input_cov)
        copy["launchId"] = sanitize_identifier(input_cov.get("launchId", ""))
        if input_cov.get("status") not in ("available", "unavailable", "partial"):
            copy["status"] = "partial"
        for key in ("sessionCount", "retainedCount", "droppedCount", "expiredCount", "writeErrorCount",
                    "readErrorCount", "maxAgeHours", "maxEvents", "maxBytes"):
            copy[key] = max(input_cov.get(key, 0), 0)
        copy["exportedCount"] = len(c["ClientEvents"])
        c["ClientCoverage"] = copy
        cov["from"], cov["to"] = input_cov.get("oldestAt"), input_cov.get("newestAt")
        cov["status"], cov["reason"] = "complete", ""
        if not input_cov.get("persisted"):
            cov["status"], cov["reason"] = "partial", "memory_only"
        if input_cov.get("status") == "unavailable":
            cov["status"], cov["reason"] = "unavailable", "client_storage_unavailable"
        if input_cov.get("status") not in ("available", "unavailable"):
            cov["status"], cov["reason"] = "partial", "client_collection_partial"
        if input_cov.get("writeErrorCount", 0) > 0 or input_cov.get("readErrorCount", 0) > 0:
            cov["status"], cov["reason"] = "partial", "client_storage_errors"
        omitted = max(input_cov.get("droppedCount", 0), 0) + max(input_cov.get("expiredCount", 0), 0)
        if omitted > 0:
            cov["status"], cov["reason"], cov["omittedAtLeast"] = "truncated", "client_retention", omitted
            c["Truncated"] = True
    if supplied > MAX_CLIENT_EVENTS:
        cov["status"], cov["reason"] = "truncated", "record_limit"
        cov["omittedAtLeast"] = cov.get("omittedAtLeast", 0) + (supplied - MAX_CLIENT_EVENTS)
        c["Truncated"] = True
    c["Collectors"]["clientEvents"] = cov


def _collect_canvas_bindings(conn, user_id, tasks, c, now):
    cache = {}
    for task in tasks:
        project_id = task.get("project_id") or ""
        if not project_id:
            continue
        for output_index, node_id in enumerate(task_node_ids(task.get("input_json") or "")):
            if not node_id:
                continue
            if project_id not in cache:
                rows = _rows(conn, "SELECT * FROM canvas_projects WHERE user_id = ? AND project_id = ?", (user_id, project_id))
                cache[project_id] = rows[0] if rows else None
            project = cache[project_id]
            record = {"taskId": task.get("id", ""), "canvasId": sanitize_identifier(project_id),
                      "sampledAt": now(), "canvasStatus": "available", "source": "server",
                      "nodeId": node_id, "outputIndex": output_index}
            if task.get("client_operation_id"):
                record["clientOperationId"] = sanitize_operation_id(task["client_operation_id"])
            if project is None:
                record["canvasStatus"] = "missing"
            else:
                record["revision"] = project.get("revision", 0)
                try:
                    doc = json.loads(project.get("payload_json") or "")
                    nodes = doc.get("nodes")
                    if not isinstance(nodes, list):
                        raise ValueError
                except (ValueError, TypeError):
                    record["canvasStatus"] = "invalid"
                    c["CanvasBindings"].append(record)
                    continue
                present = media = False
                record["nodePresent"] = False
                for node in nodes:
                    if node.get("id") != node_id:
                        continue
                    present = True
                    metadata = node.get("metadata") or {}
                    record["nodeType"] = sanitize_identifier(node.get("type", ""))
                    record["nodeTaskId"] = sanitize_identifier(metadata.get("taskId", ""))
                    record["nodeClientOperationId"] = sanitize_operation_id(metadata.get("taskClientOperationId", ""))
                    record["nodeStatus"] = sanitize_identifier(metadata.get("status", ""))
                    media = node_has_media(node)
                    record["nodeHasMedia"] = media
                    break
                record["nodePresent"] = present
            c["CanvasBindings"].append(record)


def build_model_config_summary(body):
    if not body:
        return None
    try:
        raw = json.loads(body) if isinstance(body, (str, bytes)) else body
    except (ValueError, TypeError):
        return None
    if not isinstance(raw, dict):
        return None

    def safe(value):
        return truncate_runes((value or "").strip(), 160)

    def host_only(value):
        value = (value or "").strip()
        if not value:
            return ""
        try:
            return urlsplit(value).hostname or ""
        except ValueError:
            return ""

    summary = {"channels": [], "defaults": {
        "imageModel": safe(raw.get("imageModel", "")), "videoModel": safe(raw.get("videoModel", "")),
        "textModel": safe(raw.get("textModel", "")), "audioModel": safe(raw.get("audioModel", "")),
        "assistantModel": safe(raw.get("assistantModel", ""))}}
    summary["defaults"] = {k: v for k, v in summary["defaults"].items() if v}
    for channel in raw.get("channels") or []:
        profiles = {p["model"].strip(): p for p in channel.get("modelProfiles") or [] if (p.get("model") or "").strip()}
        enabled = channel.get("enabled")
        entry = {"id": safe(channel.get("id", "")), "enabled": enabled is None or bool(enabled),
                 "modelCount": len(channel.get("models") or []), "models": []}
        for key, src in (("name", "name"), ("apiFormat", "apiFormat"), ("interfaceType", "interfaceType"), ("scope", "scope")):
            val = safe(channel.get(src, ""))
            if val:
                entry[key] = val
        host = host_only(channel.get("baseUrl", ""))
        if host:
            entry["baseUrlHost"] = host
        for model in channel.get("models") or []:
            model = (model or "").strip()
            if not model:
                continue
            item = {"model": safe(model)}
            profile = profiles.get(model)
            if profile:
                if safe(profile.get("capability", "")):
                    item["capability"] = safe(profile["capability"])
                if safe(profile.get("protocol", "")):
                    item["protocol"] = safe(profile["protocol"])
            entry["models"].append(item)
        summary["channels"].append(entry)
    return summary


_SAFE_UPDATE_MESSAGE = re.compile(
    r"^(update phase=(downloading|verifying|extracting|preparing|restarting)|download complete bytes=[0-9]+ resumedFrom=[0-9]+ elapsed=[0-9.hmsµ]+|install preparation elapsed=[0-9.hmsµ]+|install prepared version=v?[0-9.]+; requesting exit|install failure phase=[a-z]+ completedFiles=[0-9]+ totalFiles=[0-9]+ timeout=(true|false)|download resumed file failed verification, restarting from zero)$")
_SAFE_UPDATE_VERSION = re.compile(r"^v?[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?$")
_UPDATE_DOWNLOAD_START = re.compile(r"^download start size=([0-9]+) resumeFrom=([0-9]+) route=(direct|custom-client|unknown|proxy-error|proxy)(?: |$)")
_UPDATE_ATTEMPT_FAILURE = re.compile(r"^(check|download) attempt=([0-9]+) failed: ")


def _summarize_update_failure(message):
    stage = ""
    match = _UPDATE_ATTEMPT_FAILURE.match(message)
    if match:
        stage = match.group(1) + " attempt=" + match.group(2) + " failed"
    for prefix in ("check failed", "download failed", "install preparation failed", "install quit failed", "install helper stopped"):
        if message.startswith(prefix + ":") or message.startswith(prefix + " route="):
            stage = prefix
            break
    if not stage:
        return ""
    reason = "details-redacted"
    lower = message.lower()
    for marker, code in (("超时", "timeout"), ("deadline exceeded", "timeout"), ("timeout", "timeout"),
                         ("no space left", "disk-full"), ("not enough space", "disk-full"),
                         ("permission denied", "permission-denied"), ("access is denied", "permission-denied"),
                         ("connection reset", "connection-reset"), ("connection refused", "connection-refused"),
                         ("文件损坏", "verification-failed")):
        if marker in lower:
            reason = code
            break
    return stage + ": " + reason


def collect_update_log(dir_path, window):
    if not dir_path:
        return None
    result = {"status": "missing", "lines": 0, "truncated": False, "Text": ""}
    output = []
    for name in ("update.log.1", "update.log"):
        path = Path(dir_path) / name
        if not path.exists():
            continue
        if not path.is_file() or path.is_symlink():
            result["status"] = "unreadable"
            continue
        try:
            size = path.stat().st_size
            with path.open("rb") as fh:
                start = max(0, size - UPDATE_LOG_LIMIT)
                fh.seek(start)
                data = fh.read(UPDATE_LOG_LIMIT)
        except OSError:
            result["status"] = "unreadable"
            continue
        if result["status"] != "unreadable":
            result["status"] = "available"
        lines = data.decode("utf-8", "replace").split("\n")
        if start > 0:
            result["truncated"] = True
            lines = lines[1:]
        for line in lines:
            parts = line.split(" ", 2)
            if len(parts) != 3 or not _SAFE_UPDATE_VERSION.match(parts[1]):
                continue
            stamp = _parse_rfc3339(parts[0])
            if stamp is None or stamp < window["From"] or stamp > window["To"]:
                continue
            message = parts[2]
            if not _SAFE_UPDATE_MESSAGE.match(message):
                match = _UPDATE_DOWNLOAD_START.match(message)
                if match:
                    message = f"download start size={match.group(1)} resumeFrom={match.group(2)} route={match.group(3)}"
                else:
                    message = _summarize_update_failure(message)
            if not message:
                continue
            output.append(stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") + " " + parts[1] + " " + message)
            result["lines"] += 1
    result["Text"] = "".join(line + "\n" for line in output)
    return result


def _collect_update_coverage(c):
    if c.get("UpdateLog") is None:
        _unavailable(c, "updateLog", "not_configured")
        return
    _coverage(c, "updateLog", c["UpdateLog"]["lines"], 0)
    cov = c["Collectors"]["updateLog"]
    if c["UpdateLog"]["status"] == "missing":
        cov["status"], cov["reason"] = "unavailable", "no_update_log"
    elif c["UpdateLog"]["status"] == "unreadable":
        cov["status"], cov["reason"] = "failed", "update_log_unreadable"
    if c["UpdateLog"].get("truncated"):
        cov["status"], cov["reason"], cov["omittedAtLeast"] = "truncated", "byte_limit", 1
    c["Collectors"]["updateLog"] = cov


def _sanitize_boot_log_entry(entry):
    entry_id = sanitize_identifier(entry.get("id", ""))
    if not entry_id:
        return None
    stamp = _parse_rfc3339((entry.get("timestamp") or "").strip())
    if stamp is None:
        return None
    state = (entry.get("state") or "").strip()
    if state not in ("starting", "ready", "failed"):
        return None
    phase = (entry.get("phase") or "").strip()
    if phase not in ("storage", "lock", "database", "migrate", "services", "listen", "ready"):
        return None
    result = {"id": entry_id, "timestamp": format_ts(stamp.astimezone(timezone.utc)), "state": state, "phase": phase}
    for key in ("launchId", "reason", "errorKind"):
        val = sanitize_identifier(entry.get(key, ""))
        if val:
            result[key] = val
    duration = bounded_int(entry.get("durationMs", 0), 0, 86_400_000)
    if duration:
        result["durationMs"] = duration
    return result


def _collect_boot_evidence(c, data_dir, window):
    clean_dir = (data_dir or "").strip()
    if not clean_dir:
        _unavailable(c, "bootLog", "not_configured")
        return
    logs_dir = Path(clean_dir) / "logs"
    status = "missing"
    truncated = False
    entries = []
    for name in ("boot.jsonl.1", "boot.jsonl"):
        path = logs_dir / name
        if not path.exists():
            continue
        if not path.is_file() or path.is_symlink():
            status = "unreadable"
            continue
        try:
            size = path.stat().st_size
            with path.open("rb") as fh:
                start = max(0, size - BOOT_LOG_LIMIT)
                fh.seek(start)
                data = fh.read(BOOT_LOG_LIMIT)
        except OSError:
            status = "unreadable"
            continue
        if status != "unreadable":
            status = "available"
        lines = data.decode("utf-8", "replace").split("\n")
        if start > 0:
            truncated = True
            lines = lines[1:]
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
            except ValueError:
                continue
            sanitized = _sanitize_boot_log_entry(raw)
            if sanitized is None:
                continue
            stamp = _parse_rfc3339(sanitized["timestamp"])
            if stamp is None or stamp < window["From"] or stamp > window["To"]:
                continue
            entries.append(sanitized)
    if len(entries) > MAX_BOOT_LOG_ENTRIES:
        entries = entries[len(entries) - MAX_BOOT_LOG_ENTRIES:]
        truncated = True
    if not entries:
        if status == "not_configured":
            _unavailable(c, "bootLog", "not_configured")
        elif status == "missing":
            _unavailable(c, "bootLog", "no_boot_log")
        elif status == "unreadable":
            c["Collectors"]["bootLog"] = {"status": "failed", "scope": "window", "reason": "boot_log_unreadable",
                                          "from": window["From"], "to": window["To"]}
        return
    c["BootEvents"] = entries
    _coverage(c, "bootLog", len(entries), 0)
    if truncated:
        cov = c["Collectors"]["bootLog"]
        cov["status"], cov["reason"], cov["omittedAtLeast"] = "truncated", "byte_limit", 1
        c["Truncated"] = True


def _collect_assistant_turns(conn, user_id, window, project_id, task_id, c):
    sql = "SELECT * FROM assistant_turns WHERE user_id = ? AND julianday(created_at) >= julianday(?) AND julianday(created_at) <= julianday(?)"
    params = [user_id, format_ts(window["From"]), format_ts(window["To"])]
    if project_id:
        sql += " AND canvas_id = ?"
        params.append(project_id)
    sql += " ORDER BY julianday(created_at) DESC, turn_id DESC LIMIT 101"
    turns = _rows(conn, sql, params)
    _coverage(c, "assistantTurns", len(turns), 100)
    turns = turns[:100][::-1]
    for turn in turns:
        record = {"id": sanitize_identifier(turn.get("turn_id", "")),
                  "sessionId": sanitize_identifier(turn.get("durable_session_id", "")),
                  "canvasId": sanitize_identifier(turn.get("canvas_id", "")),
                  "state": sanitize_identifier(turn.get("state", "")),
                  "revisionBefore": max(turn.get("revision_before") or 0, 0),
                  "createdAt": turn.get("created_at"), "updatedAt": turn.get("updated_at"),
                  "undone": bool(turn.get("undone")), "continuationInvalidated": bool(turn.get("continuation_invalidated"))}
        c["AssistantTurns"].append(record)


def _collect_trace_evidence(user_id, c, trace_source):
    if trace_source is None:
        _unavailable(c, "backendEvents", "collector_not_configured")
        return
    window = c["Window"]
    snapshot, err = trace_source.snapshot(user_id, window["From"], window["To"])
    if isinstance(err, AppError) and err.status in (401, 403):
        c["_collectionErr"] = err
    trace_cov = dict(snapshot.get("coverage") or {})
    if trace_cov.get("status") not in ("complete", "partial", "unavailable", "failed", "truncated"):
        trace_cov["status"] = "partial"
    for key in ("records", "dropped", "writeErrors", "bytes", "retentionHours", "maxBytes"):
        trace_cov[key] = max(trace_cov.get(key, 0), 0)
    c["TraceCoverage"] = trace_cov
    for event in snapshot.get("events") or []:
        stamp = event.get("Timestamp")
        if event.get("UserID") != user_id or stamp is None or stamp < window["From"] or stamp > window["To"]:
            continue
        if c["TaskID"] and event.get("TaskID") != c["TaskID"]:
            continue
        if not c["TaskID"] and c["ProjectID"] and event.get("CanvasID") != c["ProjectID"]:
            continue
        record = {"requestId": sanitize_identifier(event.get("RequestID", "")), "taskId": sanitize_identifier(event.get("TaskID", "")),
                  "canvasId": sanitize_identifier(event.get("CanvasID", "")), "nodeId": sanitize_identifier(event.get("NodeID", "")),
                  "sessionId": sanitize_identifier(event.get("SessionID", "")), "turnId": sanitize_identifier(event.get("TurnID", "")),
                  "operationId": sanitize_operation_id(event.get("OperationID", "")), "reason": sanitize_identifier(event.get("Reason", "")),
                  "id": sanitize_identifier(event.get("ID", "")), "timestamp": stamp, "name": sanitize_identifier(event.get("Name", "")),
                  "phase": sanitize_identifier(event.get("Phase", "")), "launchId": sanitize_identifier(event.get("LaunchID", "")),
                  "traceId": sanitize_identifier(event.get("TraceID", "")), "spanId": sanitize_identifier(event.get("SpanID", "")),
                  "parentSpanId": sanitize_identifier(event.get("ParentSpanID", "")), "durationMs": bounded_int(event.get("DurationMs", 0), 0, 86400000),
                  "status": sanitize_identifier(event.get("Status", ""))}
        c["BackendEvents"].append({k: v for k, v in record.items() if v not in ("", 0) or k in ("id", "timestamp", "name", "phase", "launchId")})
    _coverage(c, "backendEvents", len(c["BackendEvents"]), 5000)
    if len(c["BackendEvents"]) > 5000:
        c["BackendEvents"] = c["BackendEvents"][:5000]
    coverage = c["Collectors"]["backendEvents"]
    coverage["scope"] = "recorder_retained_history"
    if trace_cov.get("from") is not None:
        coverage["from"] = trace_cov["from"]
    if trace_cov.get("to") is not None:
        coverage["to"] = trace_cov["to"]
    if trace_cov.get("status") != "complete" and coverage["status"] != "truncated":
        coverage["status"], coverage["reason"] = "partial", "recorder_history_partial"
    if trace_cov.get("status") in ("failed", "unavailable"):
        coverage["status"] = trace_cov["status"]
    if err is not None:
        coverage["status"], coverage["reason"] = "failed", "recorder_read_failed"
        trace_cov["status"] = "failed"
        if c["BackendEvents"]:
            coverage["status"], coverage["reason"] = "partial", "recorder_read_partial"
            trace_cov["status"] = "partial"
    if trace_cov.get("dropped", 0) > 0:
        coverage["status"], coverage["reason"] = "truncated", "recorder_retention"
        coverage["omittedAtLeast"] = coverage.get("omittedAtLeast", 0) + trace_cov["dropped"]
        c["Truncated"] = True
    if trace_cov.get("status") == "truncated":
        coverage["status"], coverage["reason"] = "truncated", "recorder_history_limit"
        c["Truncated"] = True
    if trace_cov.get("writeErrors", 0) > 0 and coverage["status"] not in ("truncated", "failed"):
        coverage["status"], coverage["reason"] = "partial", "recorder_write_errors"
    if err is not None and not c["BackendEvents"]:
        coverage["status"], coverage["reason"] = "failed", "recorder_read_failed"
    c["Collectors"]["backendEvents"] = coverage


def _collect_assistant_evidence(user_id, c, assistant_evidence):
    if assistant_evidence is None:
        _unavailable(c, "assistantRuntime", "collector_not_configured")
        return
    window = c["Window"]
    snapshot, err = assistant_evidence.diagnostic_assistant_evidence(user_id, window["From"], window["To"], c["AssistantTurns"])
    if err is not None:
        _coverage(c, "assistantRuntime", 0, 0, err)
        return
    allowed = {turn["id"]: turn for turn in c["AssistantTurns"]}
    sessions = {turn["sessionId"] + "|" + turn["canvasId"]: turn for turn in c["AssistantTurns"] if turn.get("sessionId")}
    rejected = 0
    from .analyze import _sanitize_assistant_failure_reason
    for record in snapshot.get("records") or []:
        turn = allowed.get(record.get("turnId", ""))
        if not record.get("turnId") and record.get("reason") == "turn_link_not_recorded":
            turn = sessions.get(record.get("sessionId", "") + "|" + record.get("canvasId", ""))
            if turn is not None:
                turn = {**turn, "id": ""}
        if turn is None or record.get("sessionId") != turn.get("sessionId") or record.get("canvasId") != turn.get("canvasId") \
                or record.get("timestamp") is None or record["timestamp"] < window["From"] or record["timestamp"] > window["To"]:
            rejected += 1
            continue
        if record.get("kind") not in ("model_call", "tool", "recovery"):
            rejected += 1
            continue
        c["AssistantEvidence"].append({"id": sanitize_identifier(record.get("id", "")), "sessionId": turn["sessionId"],
                                       "turnId": turn["id"], "canvasId": turn["canvasId"], "kind": record["kind"],
                                       "name": sanitize_identifier(record.get("name", "")), "status": sanitize_identifier(record.get("status", "")),
                                       "reason": sanitize_identifier(record.get("reason", "")),
                                       "failureReason": _sanitize_assistant_failure_reason(record.get("failureReason", "")),
                                       "operationId": sanitize_operation_id(record.get("operationId", "")),
                                       "requestId": sanitize_identifier(record.get("requestId", "")),
                                       "model": redact_text(record.get("model", ""), 160), "timestamp": record["timestamp"],
                                       "durationMs": bounded_int(record.get("durationMs", 0), 0, 86400000)})
    _coverage(c, "assistantRuntime", len(c["AssistantEvidence"]), 2000)
    coverage = c["Collectors"]["assistantRuntime"]
    if len(c["AssistantEvidence"]) > 2000:
        c["AssistantEvidence"] = c["AssistantEvidence"][:2000]
    snap_cov = snapshot.get("coverage") or {}
    if snap_cov.get("status") != "complete" and coverage["status"] != "truncated":
        coverage["status"], coverage["reason"] = "partial", sanitize_identifier(snap_cov.get("reason", ""))
        if snap_cov.get("status") in ("unavailable", "failed"):
            coverage["status"] = snap_cov["status"]
        if not coverage.get("reason"):
            coverage["reason"] = {"unavailable": "runtime_history_unavailable", "failed": "runtime_history_failed"}.get(coverage["status"], "runtime_history_partial")
    coverage["omittedAtLeast"] = coverage.get("omittedAtLeast", 0) + max(snap_cov.get("omittedAtLeast", 0), 0)
    if rejected > 0:
        if coverage["status"] != "truncated":
            coverage["status"], coverage["reason"] = "partial", "unscoped_records_rejected"
        coverage["omittedAtLeast"] = coverage.get("omittedAtLeast", 0) + rejected
    if snap_cov.get("status") == "truncated":
        coverage["status"], coverage["reason"] = "truncated", sanitize_identifier(snap_cov.get("reason", ""))
        if not coverage.get("reason"):
            coverage["reason"] = "runtime_history_limit"
        c["Truncated"] = True
    c["Collectors"]["assistantRuntime"] = coverage


def _collect_resource_evidence(conn, user_id, tasks, c, data_dir, now):
    task_ids = [t.get("id", "") for t in tasks]
    if not task_ids:
        _coverage(c, "resources", 0, 1000)
        c["Collectors"]["resources"]["scope"] = "materialized_outputs_current_state"
        return
    placeholders = ",".join("?" for _ in task_ids)
    representations = _rows(conn, f"SELECT * FROM asset_representations WHERE task_id IN ({placeholders})", task_ids)
    _coverage(c, "resources", len(representations), 1000)
    cov = c["Collectors"]["resources"]
    cov["scope"] = "materialized_outputs_current_state"
    representations = representations[:1000]
    version_ids = list({r.get("asset_version_id") for r in representations if r.get("asset_version_id")})
    resource_ids = list({r.get("resource_id") for r in representations if r.get("resource_id")})
    asset_ids = {}
    if version_ids:
        ph = ",".join("?" for _ in version_ids)
        for version in _rows(conn, f"SELECT * FROM asset_versions WHERE id IN ({ph})", version_ids):
            asset_ids[version["id"]] = sanitize_identifier(version.get("asset_id", ""))
    by_id = {}
    if resource_ids:
        ph = ",".join("?" for _ in resource_ids)
        for resource in _rows(conn, f"SELECT * FROM resources WHERE id IN ({ph})", resource_ids):
            by_id[resource["id"]] = resource
    resources_root = Path(data_dir) / "resources" if (data_dir or "").strip() else None
    for representation in representations:
        record = {"id": sanitize_identifier(representation.get("id", "")),
                  "resourceId": sanitize_identifier(representation.get("resource_id", "")),
                  "taskId": sanitize_identifier(representation.get("task_id", "")),
                  "assetVersionId": sanitize_identifier(representation.get("asset_version_id", "")),
                  "sampledAt": now(), "storage": "unknown", "fileStatus": "unavailable"}
        if asset_ids.get(representation.get("asset_version_id")):
            record["assetId"] = asset_ids[representation["asset_version_id"]]
        resource = by_id.get(representation.get("resource_id"))
        if resource is None:
            record["fileStatus"] = "metadata_missing"
            c["Resources"].append(record)
            continue
        record["kind"] = sanitize_identifier(resource.get("kind", ""))
        record["status"] = sanitize_identifier(resource.get("status", ""))
        record["playbackStatus"] = sanitize_identifier(resource.get("playback_status", ""))
        record["recordedSize"] = max(resource.get("size") or 0, 0)
        if resource.get("provider") != "local":
            record["storage"], record["fileStatus"] = "remote", "not_checked"
        else:
            record["storage"] = "local"
            key = resource.get("object_key") or ""
            if not key or key.startswith("/") or ".." in Path(key).parts:
                record["fileStatus"] = "invalid_key"
            elif resources_root is not None:
                path = resources_root / key
                try:
                    resolved = path.resolve()
                    root_resolved = resources_root.resolve()
                    try:
                        resolved.relative_to(root_resolved)
                        inside = True
                    except ValueError:
                        inside = False
                    if not inside:
                        record["fileStatus"] = "invalid_key"
                    elif not path.exists():
                        record["fileStatus"] = "missing"
                    elif not path.is_file():
                        record["fileStatus"] = "not_regular"
                    else:
                        record["fileSize"] = path.stat().st_size
                        record["fileStatus"] = "present"
                except OSError:
                    record["fileStatus"] = "unreadable"
        if record["fileStatus"] in ("unavailable", "unreadable"):
            cov["status"], cov["reason"] = "partial", "file_inspection_unavailable"
        c["Resources"].append(record)