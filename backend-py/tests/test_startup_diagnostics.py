"""启动诊断包行为测试：Schema v3 成员、事件合并、脱敏和输入限额。"""
import io
import json
import logging
import zipfile
from datetime import datetime, timedelta, timezone

import pytest

from opendesign_backend.kernel.errors import AppError
from opendesign_backend.domains import startup_diagnostics as startup

NOW = datetime(2026, 1, 8, 12, 0, tzinfo=timezone.utc)


def _build(payload, **kwargs):
    return startup.build_startup_bundle(payload, kwargs.pop("runtime", {}), kwargs.pop("boot_events", []),
                                        now=lambda: NOW, new_id=lambda: "abcdef1234567890", **kwargs)


def _members(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {info.filename: archive.read(info) for info in archive.infolist()}


def _jsonl(members, name):
    return [json.loads(line) for line in members[name].decode().splitlines() if line.strip()]


def test_zip_members_and_schema():
    members = _members(_build({}))
    assert {"manifest.json", "README.txt", "client/events.jsonl", "backend/events.jsonl",
            "context/runtime.json", "context/client-coverage.json"} <= set(members)
    manifest = json.loads(members["manifest.json"])
    assert manifest["schemaVersion"] == 3
    assert manifest["redactionVersion"] == 1
    assert manifest["bundleId"] == "DIAG_ABCDEF12"
    assert manifest["generatedAt"] == "2026-01-08T12:00:00Z"
    assert manifest["counts"]["clientEvents"] == 0
    assert "desktop/boot.jsonl" not in members


def test_client_boot_and_backend_events_are_merged():
    stamp = (NOW - timedelta(seconds=2)).isoformat()
    payload = {"clientEvents": [{"id": "client-1", "timestamp": stamp, "level": "warn",
                                 "code": "workspace_bootstrap_failed", "message": "bootstrap failed"}]}
    boot = [{"id": "boot-1", "timestamp": stamp, "state": "failed", "phase": "migrate",
             "reason": "database_migrate_failed", "durationMs": 20}]
    backend = [{"id": "backend-1", "timestamp": stamp, "name": "startup", "phase": "end",
                "status": "error", "reason": "startup_failed", "durationMs": 10}]
    members = _members(_build(payload, boot_events=boot, backend_events=backend))
    assert _jsonl(members, "client/events.jsonl")[0]["id"] == "client-1"
    assert _jsonl(members, "desktop/boot.jsonl")[0]["reason"] == "database_migrate_failed"
    assert _jsonl(members, "backend/events.jsonl")[0]["id"] == "backend-1"
    manifest = json.loads(members["manifest.json"])
    assert manifest["counts"]["bootEvents"] == 1
    assert manifest["counts"]["backendEvents"] == 1
    findings = json.loads(members["findings.json"])
    assert {item["reason"] for item in findings} >= {"database_migrate_failed", "workspace_bootstrap_failed"}


def test_payload_redaction_and_no_sensitive_logging(caplog):
    secret = "private-value-123"
    payload = json.dumps({"description": "startup token=" + secret,
                          "clientEvents": [{"id": "e1", "timestamp": NOW.isoformat(),
                                            "message": "failed api_key=" + secret,
                                            "route": "/api/test?token=" + secret}]})
    with caplog.at_level(logging.DEBUG):
        data = _build(payload, runtime={"appVersion": "1.0", "browser": "browser password=" + secret})
    assert secret.encode() not in data
    members = _members(data)
    assert "[REDACTED]" in members["client/events.jsonl"].decode()
    assert "token=" not in members["context/runtime.json"].decode()
    assert secret not in caplog.text


def test_boot_and_backend_unknown_sensitive_fields_are_dropped():
    stamp = NOW.isoformat()
    boot = [{"id": "boot-1", "timestamp": stamp, "state": "failed", "phase": "lock",
             "reason": "workspace_locked", "message": "api_key=do-not-export"}]
    backend = [{"id": "b1", "timestamp": stamp, "phase": "end", "status": "error",
                "reason": "denied", "message": "password=do-not-export"}]
    members = _members(_build({}, boot_events=boot, backend_events=backend))
    assert b"do-not-export" not in members["desktop/boot.jsonl"]
    assert b"do-not-export" not in members["backend/events.jsonl"]


def test_client_event_limit_keeps_latest_and_marks_truncated():
    events = [{"id": f"e{i}", "timestamp": NOW.isoformat()} for i in range(501)]
    members = _members(_build({"clientEvents": events}))
    exported = _jsonl(members, "client/events.jsonl")
    assert len(exported) == startup.diagnostics_export.MAX_CLIENT_EVENTS == 500
    assert exported[0]["id"] == "e1" and exported[-1]["id"] == "e500"
    manifest = json.loads(members["manifest.json"])
    assert manifest["truncated"] is True
    assert manifest["collectors"]["clientEvents"]["omittedAtLeast"] == 1


def test_out_of_window_client_events_are_excluded():
    payload = {"clientEvents": [{"id": "old", "timestamp": (NOW - timedelta(days=8)).isoformat()},
                                {"id": "current", "timestamp": NOW.isoformat()}]}
    members = _members(_build(payload))
    assert [event["id"] for event in _jsonl(members, "client/events.jsonl")] == ["current"]


@pytest.mark.parametrize("payload", [
    "{broken", "[]", "null", '{"clientEvents": {}}', '{"clientEvents": [1]}',
    '{"clientEvents": [{"id": 1}]}', '{"runtime": {"capabilities": "bad"}}',
    '{"runtime": {"appVersion": 1}}',
    '{"description": NaN}',
])
def test_invalid_payload_is_rejected(payload):
    with pytest.raises(AppError, match="启动诊断客户端数据无效"):
        _build(payload)


def test_payload_byte_limit_is_rejected():
    with pytest.raises(AppError, match="超过 1 MB"):
        _build({"description": "x" * startup.MAX_CLIENT_PAYLOAD_BYTES})


def test_zip_byte_limit_is_enforced(monkeypatch):
    monkeypatch.setattr(startup.diagnostics_export, "MAX_BUNDLE_BYTES", 100)
    with pytest.raises(AppError, match="诊断包超过大小限制"):
        _build({"clientEvents": [{"id": "e1", "message": "x" * 1000}]})
