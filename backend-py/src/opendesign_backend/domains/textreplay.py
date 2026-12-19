"""文本回放域：前端自管文本增量的追加、读取与完成，按游标续读。

增量落在 task_text_delta 表，任务状态仍在 tasks 表。
"""
import json
import secrets
from datetime import datetime, timedelta, timezone

from ..kernel.errors import AppError
from .uploads import INTERNAL_MSG

MAX_EVENT_BYTES = 64 << 10
MAX_TASK_BYTES = 2 << 20
MAX_USER_BYTES = 64 << 20
MAX_TASK_EVENTS = 4096
DELTA_PAGE_LIMIT = 1000
DRAFT_RETENTION = timedelta(days=7)
SUCCESS_RETENTION = timedelta(hours=24)
TERMINAL = ("succeeded", "failed", "cancelled")


def _now():
    return datetime.now(timezone.utc)


def _utc_millis(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _rows(conn, sql, params=()):
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _one(conn, sql, params=()):
    rows = _rows(conn, sql, params)
    return rows[0] if rows else None


def _capability_from_task_type(task_type):
    value = (task_type or "").lower()
    for capability in ("video", "image", "audio", "text"):
        if capability in value:
            return capability
    if "storyboard" in value or "agent" in value:
        return "text"
    return ""


def _text_task(task_type):
    return _capability_from_task_type(task_type) == "text"


def _terminal_status(status):
    return status in TERMINAL


def task_for_user(conn, user_id, task_id):
    row = _one(conn, "SELECT * FROM tasks WHERE id = ? AND user_id = ?", (task_id, user_id))
    if row is None:
        raise AppError(500, INTERNAL_MSG, reason="internal")
    return row


def task_text_deltas(conn, user_id, task_id, after, limit=DELTA_PAGE_LIMIT):
    if limit <= 0 or limit > 1000:
        limit = 1000
    return _rows(conn,
                 "SELECT * FROM task_text_delta WHERE user_id = ? AND task_id = ? AND sequence > ? ORDER BY sequence ASC LIMIT ?",
                 (user_id, task_id, after, limit))


def _to_rfc3339(value):
    if not value:
        return value
    try:
        dt = datetime.fromisoformat(str(value).replace(" ", "T"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return _utc_millis(dt.astimezone(timezone.utc))
    except (ValueError, TypeError):
        return value


def _marshal_delta(row):
    return {"id": row["id"], "userId": row["user_id"], "taskId": row["task_id"],
            "sequence": row["sequence"], "content": row["content"], "byteCount": row["byte_count"],
            "createdAt": _to_rfc3339(row["created_at"]), "expiresAt": _to_rfc3339(row["expires_at"])}


def _task_result_text(raw):
    try:
        return json.loads(raw).get("text", "")
    except (ValueError, TypeError, AttributeError):
        return ""


def marshal_result(result):
    out = {"deltas": [_marshal_delta(d) for d in result["deltas"]]}
    if result.get("textDraft"):
        out["textDraft"] = result["textDraft"]
    if result.get("finalText"):
        out["finalText"] = result["finalText"]
    out["complete"] = result["complete"]
    out["status"] = result["status"]
    if result.get("stage"):
        out["stage"] = result["stage"]
    out["progress"] = result["progress"]
    if result.get("error"):
        out["error"] = result["error"]
    return out


def read(conn, user_id, task_id, after):
    task = task_for_user(conn, user_id, task_id)
    deltas = task_text_deltas(conn, user_id, task_id, after, DELTA_PAGE_LIMIT)
    result = {"deltas": deltas, "textDraft": task.get("text_draft") or "",
              "complete": _terminal_status(task["status"]), "status": task["status"],
              "stage": task.get("stage") or "", "progress": task.get("progress") or 0,
              "error": task.get("error") or "", "finalText": ""}
    if task["status"] == "succeeded":
        result["finalText"] = _task_result_text(task.get("result_json") or "")
    return result


def append(conn, user_id, task_id, content):
    task = task_for_user(conn, user_id, task_id)
    if not _text_task(task.get("type")):
        raise AppError(400, "只有文本生成任务支持增量回放", reason="invalid_argument")
    if (content or "").strip() == "":
        raise AppError(400, "文本增量不能为空", reason="invalid_argument")
    incoming = len(content.encode("utf-8"))
    if incoming > MAX_EVENT_BYTES:
        raise AppError(400, "单条文本增量不能超过 64KB", reason="invalid_argument")
    if task["status"] in TERMINAL:
        raise AppError(400, "已结束任务不能继续写入文本增量", reason="invalid_argument")
    usage = _one(conn,
                 "SELECT count(*) AS count, COALESCE(sum(byte_count), 0) AS bytes, COALESCE(max(sequence), 0) AS max FROM task_text_delta WHERE task_id = ?",
                 (task_id,))
    user_bytes = _one(conn, "SELECT COALESCE(sum(byte_count), 0) AS b FROM task_text_delta WHERE user_id = ?", (user_id,))["b"]
    if usage["count"] + 1 > MAX_TASK_EVENTS or usage["bytes"] + incoming > MAX_TASK_BYTES or user_bytes + incoming > MAX_USER_BYTES:
        raise AppError(400, "文本回放增量已达到配额，请等待任务归并后继续", reason="invalid_argument")
    now = _now()
    delta = {"id": secrets.token_hex(16), "user_id": user_id, "task_id": task_id, "sequence": usage["max"] + 1,
             "content": content, "byte_count": incoming, "created_at": _utc_millis(now),
             "expires_at": _utc_millis(now + DRAFT_RETENTION)}
    conn.execute(
        "INSERT INTO task_text_delta (id, user_id, task_id, sequence, content, byte_count, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (delta["id"], user_id, task_id, delta["sequence"], content, incoming, delta["created_at"], delta["expires_at"]))
    conn.commit()
    return delta


def complete(conn, user_id, task_id, text):
    from .task.reads import raw_task_json
    if (text or "").strip() == "":
        raise AppError(400, "文本内容不能为空", reason="invalid_argument")
    if len(text.encode("utf-8")) > MAX_TASK_BYTES:
        raise AppError(400, "文本内容过大", reason="invalid_argument")
    # 任务查不到时按参数错误回 400，并沿用底层「记录不存在」的原文。
    if _one(conn, "SELECT id FROM tasks WHERE id = ? AND user_id = ?", (task_id, user_id)) is None:
        raise AppError(400, "record not found", reason="invalid_argument")
    # 结果 JSON 走规范化序列化：紧凑、键排序、HTML 转义。
    from ..kernel.json_wire import canonical_json
    result_json = canonical_json({"mode": "text", "text": text})
    now = _utc_millis(_now())
    cur = conn.execute(
        "UPDATE tasks SET status = 'succeeded', stage = '已完成', progress = 100, result_json = ?, text_draft = '', error = '', completed_at = ?, lease_owner = '', lease_expires_at = NULL, updated_at = ? WHERE id = ? AND user_id = ? AND status = 'text_replay'",
        (result_json, now, now, task_id, user_id))
    conn.commit()
    if cur.rowcount != 1:
        raise AppError(400, "该文本任务已结束或不属于你，无法完成", reason="invalid_argument")
    _finalize(conn, task_id, "succeeded")
    row = _one(conn, "SELECT * FROM tasks WHERE id = ? AND user_id = ?", (task_id, user_id))
    return raw_task_json(row)


def _finalize(conn, task_id, status):
    keep_draft = status in ("failed", "cancelled")
    retention = DRAFT_RETENTION if keep_draft else SUCCESS_RETENTION
    expires_at = _utc_millis(_now() + retention)
    task = _one(conn, "SELECT id, text_draft FROM tasks WHERE id = ?", (task_id,))
    if task is None:
        return
    if keep_draft and not (task["text_draft"] or ""):
        rows = _rows(conn, "SELECT content FROM task_text_delta WHERE task_id = ? ORDER BY sequence ASC", (task_id,))
        draft = "".join(r["content"] for r in rows)
        conn.execute("UPDATE tasks SET text_draft = ? WHERE id = ?", (draft, task_id))
    conn.execute("UPDATE task_text_delta SET expires_at = ? WHERE task_id = ?", (expires_at, task_id))
    conn.commit()


def parse_cursor(query_after, header_last_event_id):
    cursor = 0
    for raw in (query_after, header_last_event_id):
        if raw is None or raw == "":
            continue
        try:
            value = int(raw)
        except (ValueError, TypeError):
            raise AppError(400, "after 或 Last-Event-ID 必须是非负整数", reason="invalid_argument")
        if value < 0:
            raise AppError(400, "after 或 Last-Event-ID 必须是非负整数", reason="invalid_argument")
        if value > cursor:
            cursor = value
    return cursor


def _sse_frame(event, event_id, data):
    prefix = f"id: {event_id}\n" if event_id > 0 else ""
    return f"{prefix}event: {event}\ndata: {data}\n\n"


def stream_text_events(db_path, user_id, task_id, after):
    import sqlite3
    import time
    from ..kernel.json_wire import canonical_json, canonical_ordered
    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        replay = read(conn, user_id, task_id, after)
        yield ": connected\n\n"
        yield _sse_frame("progress", 0, canonical_json({"status": replay["status"], "stage": replay["stage"], "progress": replay["progress"]}))
        last_status, last_stage, last_progress = replay["status"], replay["stage"], replay["progress"]
        while True:
            for delta in replay["deltas"]:
                yield _sse_frame("delta", delta["sequence"], canonical_json({"sequence": delta["sequence"], "content": delta["content"]}))
                after = delta["sequence"]
            if replay["complete"]:
                yield _sse_frame("terminal", 0, canonical_ordered(marshal_result(replay)))
                return
            time.sleep(0.75)
            replay = read(conn, user_id, task_id, after)
            if (replay["status"], replay["stage"], replay["progress"]) != (last_status, last_stage, last_progress):
                yield _sse_frame("progress", 0, canonical_json({"status": replay["status"], "stage": replay["stage"], "progress": replay["progress"]}))
                last_status, last_stage, last_progress = replay["status"], replay["stage"], replay["progress"]
    finally:
        conn.close()