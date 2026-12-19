"""诊断导出 ZIP 成员/脱敏/截断/HTML 转义/分析回读测试。

原始 ZIP 压缩字节随压缩实现而变、无法逐字节比对，这里按规范化成员内容比对（成员集合+逐成员 JSON）。
"""
import io
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from opendesign_backend.domains.diagnostics import export as ex
from opendesign_backend.domains.diagnostics import collect as col
from opendesign_backend.domains.diagnostics import analyze as an
from opendesign_backend.kernel.errors import AppError


def _collection(**over):
    window = {"From": datetime(2026, 1, 1, tzinfo=timezone.utc), "To": datetime(2026, 1, 8, tzinfo=timezone.utc)}
    c = {
        "Window": window, "Collectors": {"tasks": {"status": "complete", "records": 0, "scope": "window"}},
        "Truncated": False, "Runtime": {"appVersion": "1.0.0"}, "Environment": {"checks": []},
        "ClientEvents": [], "Tasks": [], "CanvasBindings": [], "TaskLogs": [], "APICalls": [],
        "BackendEvents": [], "AssistantTurns": [], "AssistantEvidence": [], "Resources": [], "BootEvents": [],
        "TaskID": "", "ProjectID": "", "Description": "",
    }
    c.update(over)
    return c


def _members(data):
    archive = zipfile.ZipFile(io.BytesIO(data))
    return {info.filename: archive.read(info) for info in archive.infolist()}


def test_zip_member_set_and_order():
    bundle = ex.export_bundle(_collection(), now=lambda: datetime(2026, 1, 8, tzinfo=timezone.utc), new_id=lambda: "abcdef1234567890")
    members = _members(bundle["data"])
    required = {"manifest.json", "README.txt", "client/events.jsonl", "backend/events.jsonl",
                "context/client-coverage.json", "backend/event-coverage.json", "backend/assistant-turns.jsonl",
                "backend/assistant-runtime.jsonl", "backend/resources.jsonl", "findings.json", "backend/tasks.jsonl",
                "backend/canvas-bindings.jsonl", "backend/task-logs.jsonl", "backend/upstream-calls.jsonl",
                "context/runtime.json", "context/environment.json"}
    assert required <= set(members)
    assert bundle["bundleId"] == "DIAG_ABCDEF12"
    assert bundle["fileName"].startswith("opendesign-diagnostics-20260108-000000-DIAG_ABCDEF12")
    assert bundle["fileName"].endswith(".zip")
    manifest = json.loads(members["manifest.json"])
    assert manifest["schemaVersion"] == 3
    assert manifest["redactionVersion"] == 1
    assert manifest["bundleId"] == "DIAG_ABCDEF12"
    readme = members["README.txt"].decode()
    assert "openDesign 用户诊断包" in readme
    assert "DIAG_ABCDEF12" in readme


def test_export_headers():
    bundle = ex.export_bundle(_collection(), new_id=lambda: "abcdef1234567890")
    headers = ex.export_headers(bundle)
    assert headers["X-Diagnostic-Bundle-ID"] == "DIAG_ABCDEF12"
    assert headers["X-Diagnostic-Schema-Version"] == "3"
    assert headers["Cache-Control"] == "private, no-store"
    assert "attachment" in headers["Content-Disposition"]


def test_redaction_negative_in_client_events():
    event = {"id": "e1", "message": "failed api_key=supersecret123 here", "timestamp": "2026-01-02T00:00:00Z"}
    c = _collection(ClientEvents=[col.sanitize_client_event(event)])
    members = _members(ex.export_bundle(c)["data"])
    body = members["client/events.jsonl"].decode()
    assert "supersecret123" not in body
    assert "[REDACTED]" in body


def test_html_escaping_in_json_members():
    task = {"id": "t1", "status": "failed", "error": "a<b>&c", "created_at": "2026-01-02T00:00:00Z",
            "updated_at": "2026-01-02T00:00:00Z"}
    c = _collection(Tasks=[col.sanitize_task(task)])
    members = _members(ex.export_bundle(c)["data"])
    body = members["backend/tasks.jsonl"].decode()
    assert "a\\u003cb\\u003e\\u0026c" in body
    assert "a<b>" not in body


def test_byte_limit_trims_oldest_quarter():
    import secrets
    logs = [{"id": f"l{i}", "task_id": "t1", "message": secrets.token_hex(100), "created_at": "2026-01-02T00:00:00Z"} for i in range(40)]
    c = _collection(TaskLogs=[col.sanitize_task_log(l) for l in logs])
    c["Collectors"]["taskLogs"] = {"status": "complete", "records": 40, "scope": "window"}
    data = ex.build_bounded_zip("openDesign", "DIAG_TEST0000", {"schemaVersion": 3, "bundleId": "DIAG_TEST0000",
                                "generatedAt": datetime(2026, 1, 8, tzinfo=timezone.utc), "redactionVersion": 1,
                                "timeRange": {"from": c["Window"]["From"], "to": c["Window"]["To"]}, "counts": {}}, c, limit=6000)
    members = _members(data)
    remaining = [json.loads(line) for line in members["backend/task-logs.jsonl"].decode().splitlines() if line.strip()]
    assert len(remaining) < 40
    assert c["Collectors"]["taskLogs"]["status"] == "truncated"
    assert c["Collectors"]["taskLogs"]["reason"] == "bundle_byte_limit"
    assert c["Truncated"] is True
    assert remaining[-1]["id"] == "l39"


def test_byte_limit_exhaustion_raises():
    c = _collection()
    c["Collectors"] = {}
    with pytest.raises(AppError, match="诊断包超过大小限制"):
        ex.build_bounded_zip("openDesign", "DIAG_TEST0000", {"schemaVersion": 3, "bundleId": "DIAG_TEST0000",
                             "generatedAt": datetime(2026, 1, 8, tzinfo=timezone.utc), "redactionVersion": 1,
                             "timeRange": {"from": c["Window"]["From"], "to": c["Window"]["To"]}, "counts": {}}, c, limit=10)


def test_analyze_bundle_roundtrip_failed_task():
    task = {"id": "t1", "status": "failed", "created_at": "2026-01-02T00:00:00Z", "updated_at": "2026-01-02T00:00:00Z"}
    c = _collection(Tasks=[col.sanitize_task(task)])
    c["Findings"] = an.analyze(c)
    data = ex.export_bundle(c)["data"]
    findings = an.analyze_bundle(data)
    reasons = {f["reason"] for f in findings}
    assert "failed_task_cause_unknown" in reasons


def test_analyze_bundle_rejects_bad_schema():
    c = _collection()
    data = ex.export_bundle(c)["data"]
    archive = zipfile.ZipFile(io.BytesIO(data))
    manifest = json.loads(archive.read("manifest.json"))
    manifest["schemaVersion"] = 2
    buf = io.BytesIO()
    out = zipfile.ZipFile(buf, "w")
    for info in archive.infolist():
        payload = json.dumps(manifest).encode() if info.filename == "manifest.json" else archive.read(info)
        out.writestr(info.filename, payload)
    out.close()
    with pytest.raises(ValueError, match="schema 3 manifest required"):
        an.analyze_bundle(buf.getvalue())


def _db(tmp_path):
    from opendesign_backend.runtime import schema
    from opendesign_backend.api.app import DDL_PATH
    return schema.open_workspace_db(Path(tmp_path) / "open_ai_canvas.db", DDL_PATH)


def test_collect_ownership_errors(tmp_path):
    conn = _db(tmp_path)
    now = datetime(2026, 1, 8, tzinfo=timezone.utc)
    req = {"from": "2026-01-01T00:00:00Z", "to": "2026-01-08T00:00:00Z", "taskId": "missing"}
    with pytest.raises(AppError, match="任务不存在或无权访问"):
        col.collect(conn, "user1", req, str(tmp_path), now=lambda: now)
    with pytest.raises(AppError, match="诊断上下文无效"):
        col.collect(conn, "user1", {"taskId": "x" * 97}, str(tmp_path), now=lambda: now)
    with pytest.raises(AppError, match="本地工作区尚未初始化"):
        col.collect(conn, "", {}, str(tmp_path), now=lambda: now)


def test_collect_marks_unavailable_subsystems(tmp_path):
    conn = _db(tmp_path)
    now = datetime(2026, 1, 8, tzinfo=timezone.utc)
    req = {"from": "2026-01-01T00:00:00Z", "to": "2026-01-08T00:00:00Z"}
    c = col.collect(conn, "user1", req, str(tmp_path), now=lambda: now)
    assert c["Collectors"]["backendEvents"]["status"] == "unavailable"
    assert c["Collectors"]["backendEvents"]["reason"] == "collector_not_configured"
    assert c["Collectors"]["assistantRuntime"]["status"] == "unavailable"
    assert c["Collectors"]["environment"]["status"] == "complete"
    assert "Findings" in c


def test_collect_model_config_summary_redacts_keys(tmp_path):
    conn = _db(tmp_path)
    now = datetime(2026, 1, 8, tzinfo=timezone.utc)
    config = json.dumps({"channels": [{"id": "opendesign", "name": "openDesign", "baseUrl": "https://api.example.com/v1?token=secret",
                                       "apiKey": "supersecret", "models": ["m1"], "modelProfiles": [{"model": "m1", "capability": "image", "protocol": "openai-image"}]}],
                         "imageModel": "opendesign::m1"})
    c = col.collect(conn, "user1", {"from": "2026-01-01T00:00:00Z", "to": "2026-01-08T00:00:00Z"}, str(tmp_path),
                    now=lambda: now, read_local_config=lambda: config)
    summary = c["ModelConfig"]
    assert summary["channels"][0]["baseUrlHost"] == "api.example.com"
    body = json.dumps(summary)
    assert "supersecret" not in body
    assert "token=secret" not in body
    assert summary["channels"][0]["models"][0]["protocol"] == "openai-image"