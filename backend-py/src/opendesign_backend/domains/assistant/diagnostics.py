"""助手运行时证据读取器。

只读官方运行时历史里的元数据，绝不打开 Harness/恢复任务/返回转录文本。
读取 agent-requests.jsonl 调度账本 + durable 会话 sqlite 的固定元数据列；
所有权按业务轮次 pin 校验，绝不按时间猜测归属。
"""
import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from ...kernel.timestamps import parse_ts
from ..diagnostics.analyze import _ASSISTANT_FAILURE_CODES

MAX_RECORDS = 2000
_SESSION_PATTERN = re.compile(r"^durable:([a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})$")


def _now():
    return datetime.now(timezone.utc)


class Reader:
    def __init__(self, data_dir):
        self.data_dir = os.path.realpath(os.path.abspath(data_dir or ""))

    def diagnostic_assistant_evidence(self, user_id, from_dt, to_dt, turns):
        out = {"records": [], "coverage": {"status": "complete", "scope": "window", "limit": MAX_RECORDS,
                                           "from": from_dt, "to": to_dt, "records": 0, "omittedAtLeast": 0}}
        cov = out["coverage"]
        if not user_id:
            return out, ValueError("assistant_scope_required")
        root = Path(self.data_dir)
        if not root.is_dir():
            cov["status"], cov["reason"] = "unavailable", "assistant_directory_unavailable"
            return out, None
        allowed = {}
        sessions = {}
        for turn in turns:
            if _SESSION_PATTERN.match(turn.get("sessionId", "")) and turn.get("canvasId"):
                allowed[turn["id"]] = turn
                sessions[turn["sessionId"]] = {"sessionID": turn["sessionId"], "canvasID": turn["canvasId"]}
        for part in range(4):
            name = "agent-requests.jsonl" + (f".{part}" if part else "")
            path = root / name
            if not path.exists():
                continue
            try:
                if not path.is_file():
                    cov["status"] = "partial"
                    continue
                with open(path, "rb") as handle:
                    data = handle.read((1 << 20) + 1)
                if len(data) > 1 << 20:
                    cov["status"] = "partial"
                    data = data[:1 << 20]
                if _read_ledger(data, allowed, from_dt, to_dt, out) is not None:
                    cov["status"] = "partial"
            except OSError:
                cov["status"] = "partial"
        keys = sorted(sessions)
        for index, key in enumerate(keys):
            if index >= 32 or len(out["records"]) >= MAX_RECORDS:
                cov["status"] = "truncated"
                cov["omittedAtLeast"] += 1
                break
            session = sessions[key]
            digest = hashlib.sha256(session["canvasID"].encode()).hexdigest()[:24]
            directory = Path("sessions") / digest / "durable"
            base = session["sessionID"][len("durable:"):]
            manifest_path = root / directory / (base + ".json")
            try:
                with open(manifest_path, "rb") as handle:
                    pin = json.loads(handle.read(64 << 10))
                if pin.get("canvasId") != session["canvasID"] or pin.get("sessionId") != session["sessionID"] or pin.get("version") != "1.0.4":
                    cov["status"] = "partial"
                    continue
            except (OSError, ValueError):
                cov["status"] = "partial"
                continue
            file = str(root / directory / (base + ".sqlite"))
            reason = _read_session(file, session, from_dt, to_dt, out)
            if reason is not None:
                cov["status"], cov["reason"] = "partial", reason
        if len(out["records"]) > MAX_RECORDS:
            cov["omittedAtLeast"] += len(out["records"]) - MAX_RECORDS
            out["records"] = out["records"][:MAX_RECORDS]
            cov["status"] = "truncated"
        out["records"].sort(key=lambda r: r["timestamp"])
        cov["records"] = len(out["records"])
        if not keys and cov["status"] == "complete":
            cov["status"], cov["reason"] = "unavailable", "no_owned_durable_sessions"
        elif cov["status"] == "partial" and not cov.get("reason"):
            cov["reason"] = "runtime_history_partial"
        elif cov["status"] == "truncated" and not cov.get("reason"):
            cov["reason"] = "runtime_history_limit"
        return out, None


def _read_ledger(data, allowed, from_dt, to_dt, out):
    cov = out["coverage"]
    for line in data.split(b"\n"):
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            return "dispatch_record_invalid"
        stamp = parse_ts(row.get("At", ""))
        if stamp is None:
            cov["status"] = "partial"
            continue
        if stamp < from_dt or stamp > to_dt:
            continue
        turn = allowed.get(row.get("TurnID", ""))
        if turn is None or row.get("SessionID") != turn.get("sessionId") or row.get("CanvasID") != turn.get("canvasId") or not row.get("ID"):
            cov["status"] = "partial"
            continue
        out["records"].append({"id": "dispatch:" + row["ID"], "sessionId": turn["sessionId"], "turnId": turn["id"],
                               "canvasId": turn["canvasId"], "kind": "model_call", "name": "model.dispatch",
                               "status": "dispatched", "requestId": row.get("RequestID", ""), "model": row.get("Model", ""),
                               "timestamp": stamp, "durationMs": 0})
        if len(out["records"]) > MAX_RECORDS:
            cov["status"] = "truncated"
            return None
    return None


def _read_session(file, session, from_dt, to_dt, out):
    try:
        info = os.lstat(file)
        import stat as _stat
        if not _stat.S_ISREG(info.st_mode):
            return "runtime_file_unavailable"
    except OSError:
        return "runtime_file_unavailable"
    resolved = os.path.realpath(file)
    if resolved != os.path.abspath(file):
        return "runtime_file_linked"
    try:
        db = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True, timeout=0.25)
    except sqlite3.Error:
        return "runtime_database_unavailable"
    try:
        db.execute("PRAGMA query_only = 1")
        row = db.execute("SELECT version FROM durable_schema WHERE singleton = 1").fetchone()
        if row is None or row[0] != 1:
            return "runtime_schema_unsupported"
        codes = list(_ASSISTANT_FAILURE_CODES)
        placeholders = ",".join("?" for _ in codes)
        args = codes + [int(from_dt.timestamp() * 1000), int(to_dt.timestamp() * 1000)]
        sql = (
            "SELECT e.id, m.key, COALESCE(json_extract(m.value,'$.role'),''), COALESCE(json_extract(m.value,'$.timestamp'),0), "
            "COALESCE(json_extract(m.value,'$.model'),''), COALESCE(json_extract(m.value,'$.stopReason'),''), "
            "COALESCE(json_extract(m.value,'$.durationMs'),0), COALESCE(json_extract(m.value,'$.toolName'),''), "
            "COALESCE(json_extract(m.value,'$.toolCallId'),''), COALESCE(json_extract(m.value,'$.isError'),0), "
            "CASE WHEN (json_extract(m.value,'$.stopReason') = 'error' OR "
            "(json_extract(m.value,'$.role') = 'toolResult' AND json_extract(m.value,'$.isError') = 1)) "
            "AND json_extract(m.value,'$.errorMessage') IN (" + placeholders + ") THEN json_extract(m.value,'$.errorMessage') ELSE '' END "
            "FROM entries e, json_each(e.record,'$.model') m "
            "WHERE json_extract(m.value,'$.role') IN ('assistant','toolResult') "
            "AND json_extract(m.value,'$.timestamp') BETWEEN ? AND ? "
            "ORDER BY e.commit_seq, m.key LIMIT 2001")
        try:
            rows = db.execute(sql, args).fetchall()
        except sqlite3.Error:
            return "runtime_metadata_unavailable"
        base = session["sessionID"][len("durable:"):]
        for entry_id, index, role, stamp, model, stop, duration, tool, tool_id, is_error, failure_reason in rows:
            stamp_dt = datetime.fromtimestamp(stamp / 1000, timezone.utc)
            record = {"id": f"durable:{base}:entry:{entry_id}:{index}", "sessionId": session["sessionID"],
                      "canvasId": session["canvasID"], "kind": "model_call", "name": "model.response", "status": stop,
                      "reason": "turn_link_not_recorded", "failureReason": failure_reason, "model": model,
                      "timestamp": stamp_dt, "durationMs": duration}
            if role == "toolResult":
                record["kind"] = "tool"
                record["name"] = tool
                record["operationId"] = tool_id
                record["status"] = "failed" if is_error else "completed"
            out["records"].append(record)
            if len(out["records"]) > MAX_RECORDS:
                out["coverage"]["status"] = "truncated"
                break
        if out["coverage"]["status"] == "complete":
            out["coverage"]["status"] = "partial"
        return None
    finally:
        db.close()