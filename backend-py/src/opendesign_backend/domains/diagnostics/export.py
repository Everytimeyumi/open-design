"""诊断包导出。

export 返回原始 application/zip（不走响应信封）。JSON 成员的序列化规则固定：
2 空格缩进、转义 <>&、按声明顺序输出字段、map 键排序、空值字段省略。
ZIP 压缩字节随压缩实现而变、无法逐字节复现，比对时只比规范化后的成员内容。
"""
import io
import zipfile
from datetime import datetime, timezone

from ...kernel.json_wire import encode_string, encode_number
from ...kernel.timestamps import format_ts
from .analyze import analyze

SCHEMA_VERSION = 3
REDACTION_VERSION = 1
MAX_BUNDLE_BYTES = 10 << 20
MAX_CLIENT_EVENTS = 500


def marshal_indent(value, level=0):
    pad = "  " * level
    inner = "  " * (level + 1)
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return encode_string(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return encode_number(value)
    if isinstance(value, datetime):
        return encode_string(format_ts(value))
    if isinstance(value, list):
        if not value:
            return "[]"
        items = [inner + marshal_indent(item, level + 1) for item in value]
        return "[\n" + ",\n".join(items) + "\n" + pad + "]"
    if isinstance(value, dict):
        if not value:
            return "{}"
        items = [inner + encode_string(key) + ": " + marshal_indent(value[key], level + 1) for key in value]
        return "{\n" + ",\n".join(items) + "\n" + pad + "}"
    raise ValueError("json: unsupported type")


def _jsonl(records):
    return "".join(encode_record(r) + "\n" for r in records)


def encode_record(record):
    from ...kernel.json_wire import canonical_ordered
    return canonical_ordered(record)


def _sorted_map(mapping):
    return {key: mapping[key] for key in sorted(mapping)}


def _rfc3339(dt):
    if isinstance(dt, str):
        return dt
    return format_ts(dt).split(".")[0] if dt else ""


def build_zip(brand_name, bundle_id, manifest, c):
    buffer = io.BytesIO()
    archive = zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED)

    def write(name, data):
        archive.writestr(name, data)

    def write_json(name, value):
        write(name, marshal_indent(value) + "\n")

    def write_jsonl(name, records):
        write(name, _jsonl(records))

    write_json("manifest.json", manifest)
    window = c["Window"]
    readme = (f"{brand_name} 用户诊断包\n\n诊断编号：{bundle_id}\n"
              f"时间范围：{_rfc3339(window['From'])} 至 {_rfc3339(window['To'])}\n\n\n"
              f"该文件由用户主动导出，仅包含有限时间范围内的脱敏诊断摘要。\n")
    write("README.txt", readme)
    write_jsonl("client/events.jsonl", c.get("ClientEvents") or [])
    write_jsonl("backend/events.jsonl", c.get("BackendEvents") or [])
    write_json("context/client-coverage.json", c.get("ClientCoverage"))
    write_json("backend/event-coverage.json", c.get("TraceCoverage"))
    write_jsonl("backend/assistant-turns.jsonl", c.get("AssistantTurns") or [])
    write_jsonl("backend/assistant-runtime.jsonl", c.get("AssistantEvidence") or [])
    write_jsonl("backend/resources.jsonl", c.get("Resources") or [])
    write_json("findings.json", c.get("Findings") or [])
    write_jsonl("backend/tasks.jsonl", c.get("Tasks") or [])
    write_jsonl("backend/canvas-bindings.jsonl", c.get("CanvasBindings") or [])
    write_jsonl("backend/task-logs.jsonl", c.get("TaskLogs") or [])
    write_jsonl("backend/upstream-calls.jsonl", c.get("APICalls") or [])
    write_json("context/runtime.json", c.get("Runtime") or {})
    write_json("context/environment.json", c.get("Environment") or {})
    if c.get("ModelConfig") is not None:
        write_json("context/model-config.json", c["ModelConfig"])
    if c.get("UpdateLog") is not None:
        summary = {k: v for k, v in c["UpdateLog"].items() if k != "Text"}
        write("desktop/update-log.json", marshal_indent(summary))
        write("desktop/update.log", c["UpdateLog"].get("Text", ""))
    if c.get("BootEvents"):
        write_jsonl("desktop/boot.jsonl", c["BootEvents"])
    archive.close()
    return buffer.getvalue()


def _counts(c):
    return {
        "bootEvents": len(c.get("BootEvents") or []),
        "backendEvents": len(c.get("BackendEvents") or []),
        "assistantTurns": len(c.get("AssistantTurns") or []),
        "assistantEvidence": len(c.get("AssistantEvidence") or []),
        "resources": len(c.get("Resources") or []),
        "canvasBindings": len(c.get("CanvasBindings") or []),
        "clientEvents": len(c.get("ClientEvents") or []),
        "tasks": len(c.get("Tasks") or []),
        "taskLogs": len(c.get("TaskLogs") or []),
        "upstreamCalls": len(c.get("APICalls") or []),
    }


def _trim_count(length):
    return max(1, length // 4)


def build_bounded_zip(brand, bundle_id, manifest, c, limit=MAX_BUNDLE_BYTES):
    while True:
        if c.get("ClientCoverage") is not None:
            c["ClientCoverage"]["exportedCount"] = len(c.get("ClientEvents") or [])
        manifest["counts"] = _counts(c)
        manifest["collectors"] = _sorted_map(c.get("Collectors") or {})
        manifest["truncated"] = c.get("Truncated", False)
        c["Findings"] = analyze(c)
        data = build_zip(brand, bundle_id, manifest, c)
        if len(data) <= limit:
            return data
        name = removed = None
        for key, cov_name in (("TaskLogs", "taskLogs"), ("ClientEvents", "clientEvents"),
                              ("BackendEvents", "backendEvents"), ("APICalls", "upstreamCalls"),
                              ("AssistantEvidence", "assistantRuntime"), ("BootEvents", "bootLog")):
            if c.get(key):
                removed = _trim_count(len(c[key]))
                c[key] = c[key][removed:]
                name = cov_name
                break
        if name is None:
            if c.get("UpdateLog") and c["UpdateLog"].get("Text"):
                removed = c["UpdateLog"].get("lines", 0)
                c["UpdateLog"]["Text"], c["UpdateLog"]["lines"], c["UpdateLog"]["truncated"] = "", 0, True
                name = "updateLog"
            elif c.get("ModelConfig") is not None:
                c["ModelConfig"] = None
                removed, name = 1, "modelConfig"
            else:
                from ...kernel.errors import AppError
                raise AppError(400, "诊断包超过大小限制，请缩短时间范围后重试")
        coverage = dict((c.get("Collectors") or {}).get(name) or {})
        coverage["status"], coverage["reason"] = "truncated", "bundle_byte_limit"
        coverage["records"] = max(0, coverage.get("records", 0) - removed)
        coverage["omittedAtLeast"] = coverage.get("omittedAtLeast", 0) + removed
        c.setdefault("Collectors", {})[name] = coverage
        c["Truncated"] = True


def preview(c):
    update_bytes = 0
    if c.get("UpdateLog") is not None:
        update_bytes = len(c["UpdateLog"].get("Text", "")) + 256
    estimated = (2048 + update_bytes + len(c.get("CanvasBindings") or []) * 600
                 + len(c.get("ClientEvents") or []) * 420 + len(c.get("Tasks") or []) * 620
                 + len(c.get("TaskLogs") or []) * 700 + len(c.get("APICalls") or []) * 520
                 + len(c.get("BackendEvents") or []) * 400 + len(c.get("AssistantTurns") or []) * 300
                 + len(c.get("AssistantEvidence") or []) * 400 + len(c.get("Resources") or []) * 320)
    result = {
        "assistantTurnCount": len(c.get("AssistantTurns") or []),
        "assistantEvidenceCount": len(c.get("AssistantEvidence") or []),
        "backendEventCount": len(c.get("BackendEvents") or []),
        "resourcesCount": len(c.get("Resources") or []),
        "collectors": _sorted_map(c.get("Collectors") or {}),
        "canvasBindingCount": len(c.get("CanvasBindings") or []),
        "clientEventLimit": MAX_CLIENT_EVENTS,
        "taskCount": len(c.get("Tasks") or []),
        "taskLogCount": len(c.get("TaskLogs") or []),
        "apiCallCount": len(c.get("APICalls") or []),
        "estimatedBytes": estimated,
        "willTruncate": c.get("Truncated", False),
    }
    if c.get("UpdateLog") is not None:
        result["updateLog"] = {k: v for k, v in c["UpdateLog"].items() if k != "Text"}
    return result


def export_bundle(c, *, brand_name="openDesign", brand_slug="opendesign", now=None, new_id=None):
    from ...kernel.errors import AppError
    now = now or (lambda: datetime.now(timezone.utc))
    new_id = new_id or (lambda: __import__("secrets").token_hex(16))
    bundle_id = "DIAG_" + new_id()[:8].upper()
    runtime = c.get("Runtime") or {}
    manifest = {
        "collectors": _sorted_map(c.get("Collectors") or {}),
        "schemaVersion": SCHEMA_VERSION,
        "bundleId": bundle_id,
        "generatedAt": now(),
        "appVersion": runtime.get("appVersion", ""),
        "buildCommit": runtime.get("buildCommit", ""),
        "timeRange": {"from": c["Window"]["From"], "to": c["Window"]["To"]},
        "taskId": c.get("TaskID", ""),
        "projectId": c.get("ProjectID", ""),
        "description": c.get("Description", ""),
        "redactionVersion": REDACTION_VERSION,
        "truncated": c.get("Truncated", False),
        "counts": _counts(c),
    }
    manifest = {k: v for k, v in manifest.items() if not (k in ("appVersion", "buildCommit", "taskId", "projectId", "description", "truncated") and not v)}
    data = build_bounded_zip(brand_name, bundle_id, manifest, c, MAX_BUNDLE_BYTES)
    if len(data) > MAX_BUNDLE_BYTES:
        raise AppError(400, "诊断包超过 10 MB，请缩短时间范围后重试")
    file_name = f"{brand_slug}-diagnostics-{now().strftime('%Y%m%d-%H%M%S')}-{bundle_id}.zip"
    return {"bundleId": bundle_id, "fileName": file_name, "data": data}


def export_headers(bundle):
    return {
        "Cache-Control": "private, no-store",
        "Content-Disposition": f'attachment; filename="{bundle["fileName"]}"',
        "X-Diagnostic-Bundle-ID": bundle["bundleId"],
        "X-Diagnostic-Schema-Version": str(SCHEMA_VERSION),
    }