"""创作对话存储。

文档 JSON 归一化（凭据键拒绝、临时媒体 blob 剥离、id/title/canvasId/messages 校验），
revision CAS 写入（含 expectedRevision+1 同哈希幂等），软删除，导入按 operationId 去重。
"""
import hashlib
import json
import re

from ...kernel.json_wire import canonical_json
from ...kernel.errors import AppError
from ...kernel.timestamps import format_ts, parse_ts
from ...runtime.dbutil import _db_now

MAX_DOCUMENT_BYTES = 4 << 20
MAX_ID_LENGTH = 80
MAX_TITLE_LENGTH = 120
_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:~-]{1,80}$")
_IMPORT_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,160}$")
_CREDENTIAL_KEYS = {
    "apikey", "api_key", "api-key", "x-api-key", "x_api_key", "authorization", "cookie",
    "set-cookie", "set_cookie", "password", "secret", "clientsecret", "client_secret",
    "accesstoken", "access_token", "refreshtoken", "refresh_token", "credential",
    "credentials", "privatekey", "private_key",
}
_MEDIA_URL_KEYS = {"dataurl", "url", "previewurl", "poster", "src", "thumbnail", "thumbnailurl", "imageurl"}
_SKIP = object()


def _err(message, status=400, reason="invalid_argument"):
    return AppError(status, message, reason=reason)


def _norm_key(key):
    return (key or "").strip().lower().replace("_", "")


def _is_credential_key(key):
    return (key or "").strip().lower().replace("-", "_") in _CREDENTIAL_KEYS


def _is_media_url_key(key):
    return _norm_key(key) in _MEDIA_URL_KEYS


def _is_temp_media_blob(value):
    trimmed = (value or "").strip().lower()
    return trimmed.startswith("data:") or trimmed.startswith("blob:")


def _required_id(value, label):
    if not isinstance(value, str):
        raise _err(f"{label}标识无效")
    text = value.strip()
    if not text:
        raise _err(f"缺少{label}标识")
    if len(text) > MAX_ID_LENGTH or not _ID_PATTERN.match(text):
        raise _err(f"{label}标识无效")
    return text


def _optional_title(value):
    if value is None:
        return "新创作"
    if not isinstance(value, str):
        raise _err("对话标题无效")
    title = value.strip()
    if not title:
        return "新创作"
    return title[:MAX_TITLE_LENGTH]


def _normalize_id_list(value, label):
    if not isinstance(value, list):
        raise _err(f"{label}列表无效")
    out, seen = [], set()
    for item in value:
        id_ = _required_id(item, label)
        if id_ in seen:
            continue
        seen.add(id_)
        out.append(id_)
    return out


def _sanitize_attachment(obj):
    storage_key = ""
    for key in ("storageKey", "storage_key"):
        text = obj.get(key)
        if isinstance(text, str) and text.strip():
            storage_key = text.strip()
            break
    out = {}
    for key, item in obj.items():
        if _is_credential_key(key):
            raise _err("对话内容不能包含凭据")
        if isinstance(item, str) and _is_media_url_key(key) and _is_temp_media_blob(item):
            if not storage_key:
                raise _err("附件没有可恢复的存储引用")
            continue
        cleaned = _sanitize_value_at(item, key)
        if cleaned is _SKIP:
            continue
        out[key] = cleaned
    return out


def _sanitize_value_at(value, key):
    if isinstance(value, dict):
        out = {}
        for child_key, item in value.items():
            if _is_credential_key(child_key):
                raise _err("对话内容不能包含凭据")
            cleaned = _sanitize_value_at(item, child_key)
            if cleaned is _SKIP:
                continue
            out[child_key] = cleaned
        return out
    if isinstance(value, list):
        if _norm_key(key) == "attachments":
            out = []
            for item in value:
                if not isinstance(item, dict):
                    raise _err("附件必须是对象")
                out.append(_sanitize_attachment(item))
            return out
        if _norm_key(key) == "resulturls":
            out = []
            for item in value:
                if isinstance(item, str) and _is_temp_media_blob(item):
                    continue
                cleaned = _sanitize_value_at(item, "url")
                if cleaned is _SKIP:
                    continue
                out.append(cleaned)
            return out
        out = []
        for item in value:
            cleaned = _sanitize_value_at(item, "")
            if cleaned is _SKIP:
                continue
            out.append(cleaned)
        return out
    if isinstance(value, str):
        if _is_media_url_key(key) and _is_temp_media_blob(value):
            return _SKIP
        return value
    return value


def _normalize_messages(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise _err("消息列表无效")
    out, seen = [], set()
    for item in value:
        if not isinstance(item, dict):
            raise _err("消息必须是对象")
        message = dict(item)
        id_ = _required_id(message.get("id"), "消息")
        if id_ in seen:
            raise _err("消息标识重复")
        seen.add(id_)
        message["id"] = id_
        role = message.get("role")
        if not isinstance(role, str) or role.strip() not in ("user", "assistant"):
            raise _err("消息角色无效")
        message["role"] = role.strip()
        if "mode" in message and message["mode"] is not None:
            mode = message["mode"]
            if not isinstance(mode, str) or mode.strip():
                if not isinstance(mode, str) or mode.strip() not in ("text", "image", "video"):
                    raise _err("对话模式无效")
                message["mode"] = mode.strip()
        if "taskIds" in message and message["taskIds"] is not None:
            message["taskIds"] = _normalize_id_list(message["taskIds"], "任务")
        out.append(message)
    return out


def normalize_document(expected_id, raw):
    if not (raw or b"").strip():
        raise _err("缺少对话内容")
    if len(raw) > MAX_DOCUMENT_BYTES * 2:
        raise _err("对话内容过大")
    try:
        payload = json.loads(raw)
    except ValueError:
        raise _err("对话内容不是有效 JSON")
    if not isinstance(payload, dict):
        raise _err("对话内容必须是对象")
    doc = _sanitize_value_at(payload, "")
    if not isinstance(doc, dict):
        raise _err("对话内容必须是对象")
    id_ = _required_id(doc.get("id"), "对话")
    expected_id = (expected_id or "").strip()
    if expected_id and expected_id != id_:
        raise _err("对话标识与路径不一致")
    doc["id"] = id_
    doc["title"] = _optional_title(doc.get("title"))
    if "canvasId" in doc and doc["canvasId"] is not None:
        canvas_id = doc["canvasId"]
        if not isinstance(canvas_id, str) or canvas_id.strip():
            doc["canvasId"] = _required_id(canvas_id, "画布")
    doc["messages"] = _normalize_messages(doc.get("messages"))
    encoded = canonical_json(doc).encode("utf-8")
    if len(encoded) > MAX_DOCUMENT_BYTES:
        raise _err("对话内容过大")
    return id_, encoded


def document_hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _row(conn, user_id, conversation_id):
    row = conn.execute("SELECT * FROM creation_conversations WHERE user_id = ? AND conversation_id = ? LIMIT 1",
                       (user_id, conversation_id)).fetchone()
    if row is None:
        return None
    columns = [d[0] for d in conn.execute("SELECT * FROM creation_conversations LIMIT 0").description]
    return dict(zip(columns, row))


def _record(row):
    if row is None:
        raise _err("创作对话不存在", 404, "not_found")
    record = {"id": row["conversation_id"], "revision": row["revision"],
              "updatedAt": format_ts(parse_ts(row["updated_at"]))}
    if row["deleted"]:
        record["deleted"] = True
    else:
        document = row["document"] or ""
        if not document.strip():
            raise _err("对话记录损坏，已保留现场")
        try:
            record["document"] = json.loads(document)
        except ValueError:
            raise _err("对话记录损坏，已保留现场")
    return record


def list_conversations(conn, user_id):
    rows = conn.execute("SELECT * FROM creation_conversations WHERE user_id = ? AND deleted = 0 "
                        "ORDER BY updated_at DESC", (user_id,)).fetchall()
    columns = [d[0] for d in conn.execute("SELECT * FROM creation_conversations LIMIT 0").description]
    records = [_record(dict(zip(columns, row))) for row in rows]
    deleted = [r[0] for r in conn.execute(
        "SELECT conversation_id FROM creation_conversations WHERE user_id = ? AND deleted = 1",
        (user_id,)).fetchall()]
    conn.commit()
    return {"conversations": records, "deletedIds": deleted}


def get_conversation(conn, user_id, conversation_id):
    conversation_id = _required_id(conversation_id, "对话")
    row = _row(conn, user_id, conversation_id)
    if row is None or row["deleted"]:
        raise _err("创作对话不存在", 404, "not_found")
    record = _record(row)
    conn.commit()
    return record


def _insert(conn, user_id, conversation_id, revision, document, deleted, now,
            import_operation_id=None, import_hash=None):
    cur = conn.execute(
        "INSERT OR IGNORE INTO creation_conversations "
        "(user_id,conversation_id,revision,document,deleted,import_operation_id,import_hash,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (user_id, conversation_id, revision, document, 1 if deleted else 0,
         import_operation_id, import_hash, now, now))
    return cur.rowcount == 1


def _cas(conn, user_id, conversation_id, expected_revision, next_row):
    cur = conn.execute(
        "UPDATE creation_conversations SET revision = ?, document = ?, deleted = ?, "
        "import_operation_id = ?, import_hash = ?, updated_at = ? "
        "WHERE user_id = ? AND conversation_id = ? AND revision = ?",
        (next_row["revision"], next_row["document"], 1 if next_row["deleted"] else 0,
         next_row.get("import_operation_id"), next_row.get("import_hash"), next_row["updated_at"],
         user_id, conversation_id, expected_revision))
    return cur.rowcount == 1


def put_conversation(conn, user_id, conversation_id, expected_revision, raw):
    conversation_id = (conversation_id or "").strip()
    if expected_revision < 0:
        raise _err("对话版本无效")
    doc_id, encoded = normalize_document(conversation_id, raw)
    now = _db_now()
    existing = _row(conn, user_id, doc_id)
    if existing is None:
        if expected_revision != 0:
            raise _err("对话已更新，当前草稿未覆盖已保存内容", 409, "conflict")
        if not _insert(conn, user_id, doc_id, 1, encoded.decode("utf-8"), False, now):
            raise _err("对话已更新，当前草稿未覆盖已保存内容", 409, "conflict")
        conn.commit()
        return _record(_row(conn, user_id, doc_id))
    if existing["deleted"]:
        raise _err("对话已删除，无法再写入", 409, "conversation_deleted")
    if existing["revision"] != expected_revision:
        if (existing["revision"] == expected_revision + 1
                and document_hash((existing["document"] or "").encode("utf-8")) == document_hash(encoded)):
            return _record(existing)
        raise _err("对话已更新，当前草稿未覆盖已保存内容", 409, "conflict")
    next_row = dict(existing, revision=existing["revision"] + 1, document=encoded.decode("utf-8"),
                    updated_at=now)
    if not _cas(conn, user_id, doc_id, expected_revision, next_row):
        raise _err("对话已更新，当前草稿未覆盖已保存内容", 409, "conflict")
    conn.commit()
    return _record(next_row)


def delete_conversation(conn, user_id, conversation_id, expected_revision):
    conversation_id = _required_id(conversation_id, "对话")
    if expected_revision < 0:
        raise _err("对话版本无效")
    now = _db_now()
    existing = _row(conn, user_id, conversation_id)
    if existing is None:
        if expected_revision != 0:
            raise _err("创作对话不存在", 404, "not_found")
        if not _insert(conn, user_id, conversation_id, 1, "{}", True, now):
            current = _row(conn, user_id, conversation_id)
            if current is None or not current["deleted"]:
                raise _err("对话已更新，当前草稿未覆盖已保存内容", 409, "conflict")
            record = _record(current)
            record.pop("document", None)
            return record
        conn.commit()
        record = _record(_row(conn, user_id, conversation_id))
        record.pop("document", None)
        return record
    if existing["deleted"]:
        record = _record(existing)
        record.pop("document", None)
        return record
    if existing["revision"] != expected_revision:
        raise _err("对话已更新，当前草稿未覆盖已保存内容", 409, "conflict")
    next_row = dict(existing, deleted=True, revision=existing["revision"] + 1, updated_at=now)
    if not _cas(conn, user_id, conversation_id, existing["revision"], next_row):
        raise _err("对话已更新，当前草稿未覆盖已保存内容", 409, "conflict")
    conn.commit()
    record = _record(next_row)
    record.pop("document", None)
    return record


def import_conversation(conn, user_id, operation_id, client_hash, raw):
    operation_id = (operation_id or "").strip()
    client_hash = (client_hash or "").strip().lower()
    if not operation_id:
        raise _err("缺少导入操作标识")
    if not _IMPORT_PATTERN.match(operation_id):
        raise _err("导入操作标识无效")
    doc_id, encoded = normalize_document("", raw)
    hash_ = document_hash(encoded)
    if client_hash and client_hash != hash_:
        raise _err("对话已更新，当前草稿未覆盖已保存内容", 409, "conflict")
    by_op = conn.execute("SELECT * FROM creation_conversations WHERE user_id = ? AND import_operation_id = ? LIMIT 1",
                         (user_id, operation_id)).fetchone()
    columns = [d[0] for d in conn.execute("SELECT * FROM creation_conversations LIMIT 0").description]
    if by_op is not None:
        by_op = dict(zip(columns, by_op))
        if by_op["import_hash"] != hash_:
            raise _err("对话已更新，当前草稿未覆盖已保存内容", 409, "conflict")
        record = _record(by_op)
        result = {"imported": False, "id": record["id"], "conversation": record}
        if by_op["deleted"]:
            record.pop("document", None)
            result["deleted"] = True
        return result
    existing = _row(conn, user_id, doc_id)
    if existing is not None:
        record = _record(existing)
        result = {"imported": False, "id": record["id"], "conversation": record}
        if existing["deleted"]:
            record.pop("document", None)
            result["deleted"] = True
        return result
    now = _db_now()
    if not _insert(conn, user_id, doc_id, 1, encoded.decode("utf-8"), False, now,
                   import_operation_id=operation_id, import_hash=hash_):
        current = _row(conn, user_id, doc_id)
        if current is None:
            raise _err("对话已更新，当前草稿未覆盖已保存内容", 409, "conflict")
        record = _record(current)
        result = {"imported": False, "id": record["id"], "conversation": record}
        if current["deleted"]:
            record.pop("document", None)
            result["deleted"] = True
        return result
    conn.commit()
    record = _record(_row(conn, user_id, doc_id))
    return {"imported": True, "id": record["id"], "conversation": record}