"""素材库写路径：分类 CRUD/移动、素材 Upsert、快照、单画布容量上限。"""
import json
import math
import re
import threading
from datetime import datetime, timezone

from ..kernel.json_wire import (compact_json as _compact_json, encode_string as _encode_string,
                          canonical_json as _canonical_json,
                          dump_document as _dump_document,
                          object_entries as _object_entries)
from ..kernel.errors import AppError, type_label, value_type_name as _value_type_name
from ..kernel.timestamps import format_ts, parse_ts
from .assets import _ASSET_SELECT, _client_payloads
from ..runtime.dbutil import _db_now, _new_id, _tx
from .uploads import INTERNAL_MSG, _quota_error, _json_syntax_error

_STORAGE_LOCK = threading.RLock()
MAX_MOVE_BATCH = 200
_ASSIGN_ATTEMPTS = 3
ASSET_ID_MAX = 80
MAX_CANVAS_DOCUMENT_MB = 512
STRUCTURED_DATA_MB = 999_999
ASSET_COUNT = 999_999_999
CANVAS_COUNT = 999_999_999
_CANVAS_LIMIT_KEY = "canvas_document_limit_mb"
_KINDS = {"text", "image", "video", "audio", "model", "entity"}
_INT64_MAX = (1 << 63) - 1
_RFC3339 = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")
_INLINE_PREFIXES = ("data:image/", "data:video/", "data:audio/")
_LOCATOR_FIELDS = {"storageKey", "content", "previewContent", "drawingPreviewStorageKey",
                   "drawingPreviewUrl", "url", "dataUrl", "coverUrl", "imageUrl", "videoUrl",
                   "audioUrl", "referenceUrl", "referenceUrls", "artifactRef", "providerArtifactRef"}
_BARE_ID_FIELDS = {"resourceId", "resourceIds", "sampleResourceId", "referenceResourceId",
                   "referenceResourceIds"}
_ASSET_ROW_SELECT = ("SELECT id, user_id, folder_id, kind, category, status, primary_version_id, "
                     "title, payload_json, created_at, updated_at FROM assets")
_FOLDER_SELECT = "SELECT id, user_id, name, name_key, position, created_at, updated_at FROM asset_folders"


def _db_ts(dt):
    off = dt.strftime("%z")
    return f"{dt:%Y-%m-%d %H:%M:%S.%f}{off[:3]}:{off[3:]}"


def _parse_client_time(value, fallback):
    value = (value or "").strip()
    if value == "" or not _RFC3339.match(value):
        return fallback
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return fallback


def bind_struct(body, fields):
    """按字段类型表解析请求体：未提供的字段取类型零值，类型不符即报错。"""
    text = body.decode("utf-8", errors="replace")
    start = 0
    while start < len(text) and text[start] in " \t\r\n":
        start += 1
    if start >= len(text):
        raise AppError(400, "请求体为空")
    try:
        value, _end = json.JSONDecoder().raw_decode(text, start)
    except json.JSONDecodeError as e:
        raise AppError(400, _json_syntax_error(text, e))
    defaults = {"string": "", "*string": None, "*int64": None, "int": 0, "int64": 0,
                "bool": False, "[]string": None, "raw": None}
    req = {key: defaults[typ] for key, typ in fields.items()}
    if value is None:
        return req
    if not isinstance(value, dict):
        raise AppError(400, f"请求体必须是 JSON 对象，实际是{_value_type_name(value)}")
    entries = _object_entries(text)

    def field_error(item, key, typ):
        return AppError(400, f"字段 {key} 期望{type_label(typ)}，实际是{_value_type_name(item)}")

    for key, item in value.items():
        typ = fields.get(key)
        if typ is None:
            continue
        if typ == "raw":
            req[key] = entries.get(key)
            continue
        if item is None:
            continue
        if typ == "string":
            if not isinstance(item, str):
                raise field_error(item, key, "string")
            req[key] = item
        elif typ == "bool":
            if not isinstance(item, bool):
                raise field_error(item, key, "bool")
            req[key] = item
        elif typ == "*string":
            if not isinstance(item, str):
                raise field_error(item, key, "string")
            req[key] = item
        elif typ in ("*int64", "int", "int64"):
            type_name = "int" if typ == "int" else "int64"
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise field_error(item, key, type_name)
            literal = entries[key].strip()
            if isinstance(item, float) or item > _INT64_MAX or item < -(1 << 63):
                raise AppError(400, f"字段 {key} 需要{type_label(type_name)}，数值 {literal} 超出可接受范围")
            req[key] = item
        elif typ == "[]string":
            if not isinstance(item, list):
                raise field_error(item, key, "[]string")
            items = []
            for index, element in enumerate(item):
                if element is None:
                    items.append("")
                elif isinstance(element, str):
                    items.append(element)
                else:
                    raise AppError(400, f"字段 {key}[{index}] 期望{type_label('string')}，实际是{_value_type_name(element)}")
            req[key] = items
    return req


# ---- 引用收集 ----

def valid_id(value):
    value = (value or "").strip()
    if value == "" or len(value) > 80:
        return ""
    for ch in value:
        if not (ch.isascii() and (ch.isalnum() or ch in "-_")):
            return ""
    return value


def id_from_file_url(value):
    prefix = "/api/resources/"
    value = (value or "").strip()
    index = value.find(prefix)
    if index < 0:
        return ""
    remainder = value[index + len(prefix):]
    if remainder == "":
        return ""
    for i, ch in enumerate(remainder):
        if ch in "/?#":
            return remainder[:i]
    return remainder


def resource_id(value):
    value = (value or "").strip()
    if value.startswith("resource:"):
        return valid_id(value[len("resource:"):])
    return valid_id(id_from_file_url(value))


def _walk_references(value, parent_key, out):
    if isinstance(value, dict):
        for key, child in value.items():
            _walk_references(child, key, out)
    elif isinstance(value, list):
        for child in value:
            _walk_references(child, parent_key, out)
    elif isinstance(value, str):
        if parent_key in _LOCATOR_FIELDS:
            rid = resource_id(value)
            if rid:
                out.add(rid)
        if parent_key in _BARE_ID_FIELDS:
            rid = valid_id(value)
            if rid:
                out.add(rid)


def collect_owned_references(raw):
    raw = (raw or "").strip()
    if raw == "":
        return set()
    value = json.loads(raw)
    out = set()
    if isinstance(value, str):
        rid = resource_id(value)
        if rid:
            out.add(rid)
    else:
        _walk_references(value, "", out)
    return out


def document_referenced_ids(raw, wanted):
    raw = (raw or "").strip()
    if raw == "" or not wanted:
        return set()
    found = set()
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = None
        rid = resource_id(raw)
        if rid:
            found.add(rid)
    if value is not None or not found:
        if isinstance(value, str):
            rid = resource_id(value)
            if rid:
                found.add(rid)
        elif value is not None:
            _walk_references(value, "", found)
    return found & wanted


# ---- 内嵌媒体检测 ----

def _contains_inline_media(value):
    if isinstance(value, str):
        text = value.strip().lower()
        return any(text.startswith(prefix) for prefix in _INLINE_PREFIXES)
    if isinstance(value, list):
        return any(_contains_inline_media(child) for child in value)
    if isinstance(value, dict):
        return any(_contains_inline_media(child) for child in value.values())
    return False


def validate_synced_payload(raw, label, max_mb=4):
    if max_mb > 0 and len(raw) > max_mb << 20:
        raise AppError(400, f"{label}数据超过 {max_mb}MB，请先把媒体文件保存到资源存储")
    lowered = raw.lower()
    hinted = b"\\u" in raw or b"\\U" in raw or any(
        prefix.encode() in lowered for prefix in _INLINE_PREFIXES)
    if not hinted:
        return
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return
    if _contains_inline_media(value):
        raise AppError(400, f"{label}数据包含内嵌媒体，请先上传到资源存储")


# ---- 素材字段解析与文档校验 ----

def _required_string(entries, key):
    if key not in entries:
        raise AppError(400, f"素材缺少 {key} 字段")
    raw = entries[key].strip()
    if raw == "null":
        return ""
    value = json.loads(raw)
    if not isinstance(value, str):
        raise AppError(400, f"素材字段 {key} 必须是字符串")
    return value


def _optional_string(entries, key):
    if key not in entries or entries[key].strip() == "null":
        return ""
    value = json.loads(entries[key])
    if not isinstance(value, str):
        raise AppError(400, f"素材字段 {key} 必须是字符串")
    return value


def _required_number(entries, key):
    if key not in entries:
        raise AppError(400, f"素材缺少 {key} 字段")
    raw = entries[key].strip()
    if raw == "null":
        raise AppError(400, f"素材字段 {key} 必须是数字")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        raise AppError(400, f"素材字段 {key} 必须是数字")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AppError(400, f"素材字段 {key} 必须是数字")
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        raise AppError(400, f"素材字段 {key} 必须是数字")
    if value < 0:
        raise AppError(400, f"素材字段 {key} 必须是非负数字")
    return value


def _required_object(entries, key):
    if key not in entries:
        raise AppError(400, f"素材缺少 {key} 字段")
    raw = entries[key].strip()
    if raw == "null":
        raise AppError(400, f"素材字段 {key} 必须是对象")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise AppError(400, f"素材字段 {key} 必须是对象")
    return value


def _non_empty_string(entries, key):
    value = _required_string(entries, key)
    if value.strip() == "":
        raise AppError(400, f"素材字段 {key} 不能为空")


def _media_locator(entries, primary, label):
    primary_value = _optional_string(entries, primary)
    storage_key = _optional_string(entries, "storageKey")
    if primary_value.strip() == "" and storage_key.strip() == "":
        raise AppError(400, f"{label}素材缺少 {primary} 或 storageKey")


def _validate_document_data(kind, data_entries):
    if kind == "text":
        _required_string(data_entries, "content")
    elif kind == "image":
        _media_locator(data_entries, "dataUrl", "图片")
        for key in ("width", "height", "bytes"):
            _required_number(data_entries, key)
        _non_empty_string(data_entries, "mimeType")
    elif kind == "video":
        _media_locator(data_entries, "url", "视频")
        for key in ("width", "height", "bytes"):
            _required_number(data_entries, key)
        _non_empty_string(data_entries, "mimeType")
    elif kind == "audio":
        _media_locator(data_entries, "url", "音频")
        _required_number(data_entries, "bytes")
        _non_empty_string(data_entries, "mimeType")
    elif kind == "model":
        _media_locator(data_entries, "url", "模型")
        _required_number(data_entries, "bytes")
        _non_empty_string(data_entries, "mimeType")
        _non_empty_string(data_entries, "fileName")
    elif kind == "entity":
        _required_object(data_entries, "definition")
    else:
        raise AppError(400, "不支持的素材类型")


def validate_document(raw):
    entries = _object_entries(raw.decode("utf-8"))
    kind = _required_string(entries, "kind").strip()
    if kind not in _KINDS:
        raise AppError(400, "不支持的素材类型")
    _required_string(entries, "title")
    _required_string(entries, "coverUrl")
    if "tags" not in entries:
        raise AppError(400, "素材缺少 tags 字段")
    tags_raw = entries["tags"].strip()
    if not tags_raw.startswith("["):
        raise AppError(400, "素材 tags 必须是字符串数组")
    tags = json.loads(tags_raw)
    if not isinstance(tags, list) or any(
            tag is not None and not isinstance(tag, str) for tag in tags):
        raise AppError(400, "素材 tags 必须是字符串数组")
    data = _required_object(entries, "data")
    data_entries = _object_entries(entries["data"])
    _validate_document_data(kind, data_entries)
    return data


def normalize_asset_category(value, kind):
    value = (value or "").strip().lower()
    if value == "character":
        return "character"
    if value == "environment":
        return "environment"
    if value in ("prop", "wardrobe", "weapon", "accessory"):
        return "prop"
    if value in ("material", "style"):
        return "material"
    if value == "other":
        return "other"
    kind = (kind or "").strip().lower()
    if kind == "entity":
        return "character"
    if kind in ("image", "video", "audio", "model"):
        return "material"
    return "other"


def asset_from_json(user_id, raw):
    validate_synced_payload(raw, "素材")
    text = raw.decode("utf-8", errors="replace")
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise AppError(400, "素材数据格式错误")
    if not isinstance(payload, dict):
        raise AppError(400, "素材数据格式错误")
    fields = {}
    for key in ("id", "folderId", "kind", "category", "status", "primaryVersionId",
                "title", "createdAt", "updatedAt"):
        value = payload.get(key)
        if value is None:
            fields[key] = ""
        elif isinstance(value, str):
            fields[key] = value
        else:
            raise AppError(400, "素材数据格式错误")
    now = datetime.now().astimezone()
    created_at = _parse_client_time(fields["createdAt"], now)
    updated_at = _parse_client_time(fields["updatedAt"], created_at)
    asset_id = fields["id"].strip()
    if asset_id == "":
        asset_id = _new_id()
    if len(asset_id) > ASSET_ID_MAX:
        raise AppError(400, "素材 ID 不能超过 80 个字符")
    primary_version_id = fields["primaryVersionId"].strip()
    if len(primary_version_id) > 36:
        raise AppError(400, "素材主版本 ID 不能超过 36 个字符")
    validate_document(raw)
    entries = _object_entries(text)
    entries["id"] = _encode_string(asset_id)
    normalized = _dump_document(entries)
    status = fields["status"].strip() or "confirmed"
    return {
        "id": asset_id, "user_id": user_id, "folder_id": fields["folderId"].strip(),
        "kind": fields["kind"].strip(),
        "category": normalize_asset_category(fields["category"], fields["kind"]),
        "status": status, "primary_version_id": primary_version_id,
        "title": fields["title"].strip(), "payload_json": normalized,
        "created_at": created_at, "updated_at": updated_at,
    }


# ---- 画布引用守卫 ----

def _canvas_string_field(obj, key):
    value = obj.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("bad canvas field")
    return value


def _canvas_media_references(raw):
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("bad canvas payload")
    references = []

    def media_kind(kind):
        return kind.strip().lower() in ("image", "video", "audio")

    nodes = payload.get("nodes")
    if nodes is not None:
        if not isinstance(nodes, list):
            raise ValueError("bad nodes")
        for node in nodes:
            if node is None:
                node = {}
            if not isinstance(node, dict):
                raise ValueError("bad node")
            node_type = _canvas_string_field(node, "type")
            if not media_kind(node_type):
                continue
            meta = node.get("metadata")
            if meta is None:
                meta = {}
            if not isinstance(meta, dict):
                raise ValueError("bad metadata")
            rid = resource_id(_canvas_string_field(meta, "storageKey")) or \
                resource_id(_canvas_string_field(meta, "content"))
            if rid:
                references.append({"asset_id": _canvas_string_field(meta, "assetId").strip(),
                                   "resource_id": rid, "from_history": False})
            if node_type.strip().lower() == "image":
                history = meta.get("imageHistory")
                if history is None:
                    history = []
                if not isinstance(history, list):
                    raise ValueError("bad imageHistory")
                for hist in history:
                    if hist is None:
                        hist = {}
                    if not isinstance(hist, dict):
                        raise ValueError("bad history entry")
                    hist_rid = resource_id(_canvas_string_field(hist, "storageKey")) or \
                        resource_id(_canvas_string_field(hist, "content"))
                    if hist_rid:
                        references.append({
                            "asset_id": _canvas_string_field(hist, "assetId").strip(),
                            "resource_id": hist_rid, "from_history": True})
    timeline = payload.get("timeline")
    if timeline is None:
        timeline = {}
    if not isinstance(timeline, dict):
        raise ValueError("bad timeline")
    clips = timeline.get("clips")
    if clips is None:
        clips = []
    if not isinstance(clips, list):
        raise ValueError("bad clips")
    for clip in clips:
        if clip is None:
            clip = {}
        if not isinstance(clip, dict):
            raise ValueError("bad clip")
        media = clip.get("directMedia")
        if media is None:
            continue
        if not isinstance(media, dict):
            raise ValueError("bad directMedia")
        if not media_kind(_canvas_string_field(media, "kind")):
            continue
        rid = ""
        for key in ("storageKey", "url", "dataUrl", "content"):
            rid = resource_id(_canvas_string_field(media, key))
            if rid:
                break
        if rid:
            references.append({"asset_id": _canvas_string_field(media, "assetId").strip(),
                               "resource_id": rid, "from_history": False})
    return references


def _guard_canvas_references(conn, user_id, item):
    rows = conn.execute(
        "SELECT payload_json FROM canvas_projects WHERE user_id = ? ORDER BY updated_at desc",
        (user_id,)).fetchall()
    for (payload_json,) in rows:
        try:
            references = _canvas_media_references(payload_json or "")
        except (ValueError, json.JSONDecodeError):
            raise AppError(400, "已有画布媒体数据无法解析，已停止修改素材")
        for reference in references:
            if reference["from_history"] and reference["asset_id"] == "":
                continue
            if reference["asset_id"] != item["id"]:
                continue
            if not document_referenced_ids(item["payload_json"], {reference["resource_id"]}):
                raise AppError(400, "素材仍被画布引用，不能替换为其他资源")


def _validate_owned_resources(conn, user_id, payload_json):
    try:
        ids = collect_owned_references(payload_json)
    except (json.JSONDecodeError, ValueError):
        raise AppError(400, "素材数据无法解析")
    if not ids:
        return
    wanted = sorted(ids)
    marks = ",".join("?" for _ in wanted)
    rows = conn.execute(
        f"SELECT id, status FROM resources WHERE user_id = ? AND id IN ({marks})",
        [user_id, *wanted]).fetchall()
    owned = {row[0]: row[1] for row in rows}
    for rid in wanted:
        if rid not in owned:
            raise AppError(400, "素材引用的资源不存在或不属于当前用户")
        if owned[rid] != "ready":
            raise AppError(400, "素材引用的资源尚未就绪")


def _require_owned_folder(conn, user_id, folder_id):
    if folder_id == "":
        return
    row = conn.execute(
        _FOLDER_SELECT + " WHERE id = ? AND user_id = ? ORDER BY id LIMIT 1",
        (folder_id, user_id)).fetchone()
    if row is None:
        raise AppError(400, "素材分类不存在")


def _asset_for_user(conn, user_id, asset_id):
    return conn.execute(
        _ASSET_ROW_SELECT + " WHERE id = ? AND user_id = ? ORDER BY id LIMIT 1",
        (asset_id, user_id)).fetchone()


def _structured_usage(conn, user_id):
    has_drawings = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'canvas_drawings'").fetchone()
    canvas_bytes = ("(SELECT COALESCE(SUM(length(CAST(COALESCE(payload_json, '') AS BLOB))), 0) "
                    "FROM canvas_projects WHERE user_id = ?)")
    args = [user_id, user_id, user_id, user_id]
    if has_drawings:
        canvas_bytes += (" + (SELECT COALESCE(SUM(length(CAST(COALESCE(snapshot_json, '') AS BLOB))), 0) "
                         "FROM canvas_drawings WHERE user_id = ? AND deleted_at IS NULL)")
        args.append(user_id)
    args.extend([user_id] * 7)
    row = conn.execute(f"""
        SELECT
            (SELECT COUNT(*) FROM assets WHERE user_id = ?) AS asset_count,
            (SELECT COALESCE(SUM(length(CAST(COALESCE(payload_json, '') AS BLOB))), 0) FROM assets WHERE user_id = ?) AS asset_bytes,
            (SELECT COUNT(*) FROM canvas_projects WHERE user_id = ?) AS canvas_count,
            {canvas_bytes} AS canvas_bytes,
            (SELECT COUNT(*) FROM tasks WHERE user_id = ?) AS task_count,
            (SELECT COALESCE(SUM(length(CAST(COALESCE(prompt, '') AS BLOB)) + length(CAST(COALESCE(input_json, '') AS BLOB)) + length(CAST(COALESCE(workflow_source_cipher, '') AS BLOB)) + length(CAST(COALESCE(result_json, '') AS BLOB)) + length(CAST(COALESCE(text_draft, '') AS BLOB)) + length(CAST(COALESCE(error, '') AS BLOB))), 0) FROM tasks WHERE user_id = ?)
            + (SELECT COALESCE(SUM(length(CAST(COALESCE(message, '') AS BLOB)) + length(CAST(COALESCE(payload, '') AS BLOB))), 0) FROM task_logs WHERE user_id = ?)
            + (SELECT COALESCE(SUM(length(CAST(COALESCE(url, '') AS BLOB)) + length(CAST(COALESCE(payload, '') AS BLOB))), 0) FROM results WHERE user_id = ?)
            + (SELECT COALESCE(SUM(byte_count), 0) FROM task_text_delta WHERE user_id = ?)
            + (SELECT COALESCE(SUM(length(CAST(COALESCE(path, '') AS BLOB)) + length(CAST(COALESCE(model, '') AS BLOB)) + length(CAST(COALESCE(provider_request_id, '') AS BLOB)) + length(CAST(COALESCE(error_code, '') AS BLOB)) + length(CAST(COALESCE(error, '') AS BLOB)) + length(CAST(COALESCE(upstream_url, '') AS BLOB)) + length(CAST(COALESCE(request_body, '') AS BLOB)) + length(CAST(COALESCE(response_body, '') AS BLOB))), 0) FROM api_call_logs WHERE user_id = ?) AS task_bytes,
            (SELECT COUNT(*) FROM api_call_logs WHERE user_id = ?) AS api_call_count
    """, args).fetchone()
    return {"asset_count": row[0], "asset_bytes": row[1], "canvas_count": row[2],
            "canvas_bytes": row[3], "task_count": row[4], "task_bytes": row[5],
            "api_call_count": row[6]}


def _structured_batch_quota(conn, user_id, kind, created_count, delta_bytes):
    # 本地 profile 的结构化上限恒取常量 STRUCTURED_DATA_MB：文档限额只把上限往上调，
    # 而 canvas_document_limit_mb ≤512，故实际生效值始终是那个常量。
    limit_mb = STRUCTURED_DATA_MB
    usage = _structured_usage(conn, user_id)
    if usage["asset_bytes"] + usage["canvas_bytes"] + delta_bytes > limit_mb * 1024 * 1024:
        raise _quota_error(f"账号画布和素材数据已达到 {limit_mb}MB 上限，请先删除不需要的内容")
    if created_count <= 0:
        return
    if kind == "asset" and usage["asset_count"] + created_count > ASSET_COUNT:
        raise _quota_error(f"账号素材数量已达到 {ASSET_COUNT} 个上限")
    if kind == "canvas" and usage["canvas_count"] + created_count > CANVAS_COUNT:
        raise _quota_error(f"账号画布数量已达到 {CANVAS_COUNT} 个上限")


def _persist_prepared_asset(conn, user_id, item):
    _require_owned_folder(conn, user_id, item["folder_id"])
    _validate_owned_resources(conn, user_id, item["payload_json"])
    existing = _asset_for_user(conn, user_id, item["id"])
    if existing is not None and existing[8] != item["payload_json"]:
        _guard_canvas_references(conn, user_id, item)
    cursor = conn.execute(
        "UPDATE assets SET folder_id = ?, kind = ?, category = ?, status = ?, "
        "primary_version_id = ?, title = ?, payload_json = ?, updated_at = ? "
        "WHERE id = ? AND user_id = ?",
        (item["folder_id"], item["kind"], item["category"], item["status"],
         item["primary_version_id"], item["title"], item["payload_json"],
         _db_ts(item["updated_at"]), item["id"], user_id))
    if cursor.rowcount == 0:
        conn.execute(
            "INSERT INTO assets (id, user_id, folder_id, kind, category, status, "
            "primary_version_id, title, payload_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (item["id"], user_id, item["folder_id"], item["kind"], item["category"],
             item["status"], item["primary_version_id"], item["title"], item["payload_json"],
             _db_ts(item["created_at"]), _db_ts(item["updated_at"])))


def _summary_from_item(item):
    summary = {"id": item["id"]}
    for key, column in (("folderId", "folder_id"), ("kind", "kind"),
                        ("category", "category"), ("status", "status")):
        if item[column]:
            summary[key] = item[column]
    summary["title"] = item["title"]
    summary["createdAt"] = format_ts(item["created_at"])
    summary["updatedAt"] = format_ts(item["updated_at"])
    return summary


def upsert_user_asset(conn, user_id, raw):
    item = asset_from_json(user_id, raw)
    if item["id"].strip() == "":
        raise AppError(400, "素材 ID 无效")
    with _STORAGE_LOCK:
        _require_owned_folder(conn, user_id, item["folder_id"])
        existing = _asset_for_user(conn, user_id, item["id"])
        creating = existing is None
        if existing is not None and existing[8] != item["payload_json"]:
            _guard_canvas_references(conn, user_id, item)
        _validate_owned_resources(conn, user_id, item["payload_json"])
        existing_bytes = len((existing[8] or "").encode("utf-8")) if existing is not None else 0
        delta = len(item["payload_json"].encode("utf-8")) - existing_bytes
        _structured_batch_quota(conn, user_id, "asset", 1 if creating else 0, delta)
        with _tx(conn):
            _persist_prepared_asset(conn, user_id, item)
    return _summary_from_item(item)


# ---- 素材分类 ----

def _folder_json(row):
    return {"id": row[0], "userId": row[1], "name": row[2], "position": row[4],
            "createdAt": format_ts(parse_ts(row[5])), "updatedAt": format_ts(parse_ts(row[6]))}


def _normalize_folder_name(value):
    name = (value or "").strip()
    if name == "":
        raise AppError(400, "请输入素材分类名称")
    if len(name) > 40:
        raise AppError(400, "素材分类名称不能超过 40 个字符")
    return name, name.lower()


def _folder_name_exists(conn, user_id, name_key, exclude_id):
    if exclude_id:
        row = conn.execute(
            "SELECT 1 FROM asset_folders WHERE user_id = ? AND name_key = ? AND id <> ? LIMIT 1",
            (user_id, name_key, exclude_id)).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM asset_folders WHERE user_id = ? AND name_key = ? LIMIT 1",
            (user_id, name_key)).fetchone()
    return row is not None


def asset_folders(conn, user_id):
    rows = conn.execute(
        _FOLDER_SELECT + " WHERE user_id = ? ORDER BY position asc, created_at asc",
        (user_id,)).fetchall()
    return [_folder_json(row) for row in rows]


def create_asset_folder(conn, user_id, name_raw):
    name, name_key = _normalize_folder_name(name_raw)
    with _STORAGE_LOCK, _tx(conn):
        if _folder_name_exists(conn, user_id, name_key, ""):
            raise AppError(400, "已存在同名素材分类")
        position = conn.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 FROM asset_folders WHERE user_id = ?",
            (user_id,)).fetchone()[0]
        now = _db_now()
        folder_id = _new_id()
        try:
            conn.execute(
                "INSERT INTO asset_folders (id, user_id, name, name_key, position, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (folder_id, user_id, name, name_key, position, now, now))
        except Exception as e:
            message = str(e).lower()
            if ("idx_asset_folders_user_name" in message or "unique constraint" in message
                    or "duplicate key" in message):
                raise AppError(400, "已存在同名素材分类")
            raise
        row = conn.execute(_FOLDER_SELECT + " WHERE id = ?", (folder_id,)).fetchone()
    return _folder_json(row)


def update_asset_folder(conn, user_id, folder_id, name_raw):
    name, name_key = _normalize_folder_name(name_raw)
    folder_id = (folder_id or "").strip()
    with _STORAGE_LOCK, _tx(conn):
        row = conn.execute(
            _FOLDER_SELECT + " WHERE id = ? AND user_id = ? ORDER BY id LIMIT 1",
            (folder_id, user_id)).fetchone()
        if row is None:
            raise AppError(400, "素材分类不存在")
        if _folder_name_exists(conn, user_id, name_key, row[0]):
            raise AppError(400, "已存在同名素材分类")
        now = _db_now()
        cursor = conn.execute(
            "UPDATE asset_folders SET name = ?, name_key = ?, updated_at = ? "
            "WHERE id = ? AND user_id = ?", (name, name_key, now, row[0], user_id))
        if cursor.rowcount != 1:
            raise AppError(400, "素材分类不存在")
        row = conn.execute(_FOLDER_SELECT + " WHERE id = ?", (folder_id,)).fetchone()
    return _folder_json(row)


def _payload_with_folder(payload_json, folder_id, updated_at):
    payload = json.loads(payload_json)
    if not isinstance(payload, dict):
        raise RuntimeError(INTERNAL_MSG)
    if folder_id == "":
        payload.pop("folderId", None)
    else:
        payload["folderId"] = folder_id
    payload["updatedAt"] = format_ts(updated_at)
    return _canonical_json(payload)


def _assign_asset_folder(conn, user_id, row, folder_id, now):
    current = row
    for _attempt in range(_ASSIGN_ATTEMPTS):
        payload_json = _payload_with_folder(current[8], folder_id, now)
        cursor = conn.execute(
            "UPDATE assets SET folder_id = ?, payload_json = ?, updated_at = ? "
            "WHERE id = ? AND user_id = ? AND payload_json = ?",
            (folder_id, payload_json, _db_ts(now), current[0], user_id, current[8]))
        if cursor.rowcount == 1:
            return
        fresh = _asset_for_user(conn, user_id, current[0])
        if fresh is None:
            raise AppError(400, "部分素材不存在或不属于当前用户")
        current = fresh
        now = datetime.now(timezone.utc)
    raise AppError(409, "素材已被其他操作更新，请重试")


def delete_asset_folder(conn, user_id, folder_id):
    folder_id = (folder_id or "").strip()
    with _STORAGE_LOCK, _tx(conn):
        row = conn.execute(
            _FOLDER_SELECT + " WHERE id = ? AND user_id = ? ORDER BY id LIMIT 1",
            (folder_id, user_id)).fetchone()
        if row is None:
            raise AppError(400, "素材分类不存在")
        assets = conn.execute(
            _ASSET_ROW_SELECT + " WHERE user_id = ? AND folder_id = ?",
            (user_id, folder_id)).fetchall()
        now = datetime.now(timezone.utc)
        for asset in assets:
            _assign_asset_folder(conn, user_id, asset, "", now)
        cursor = conn.execute(
            "DELETE FROM asset_folders WHERE id = ? AND user_id = ?", (folder_id, user_id))
        if cursor.rowcount != 1:
            raise AppError(400, "素材分类不存在")


def move_user_assets(conn, user_id, asset_ids, folder_id_raw):
    seen = set()
    ids = []
    for value in asset_ids or []:
        value = (value or "").strip()
        if value == "" or value in seen:
            continue
        seen.add(value)
        ids.append(value)
    if not ids:
        raise AppError(400, "请选择要移动的素材")
    if len(ids) > MAX_MOVE_BATCH:
        raise AppError(400, "一次最多移动 200 个素材")
    folder_id = (folder_id_raw or "").strip()
    with _STORAGE_LOCK, _tx(conn):
        if folder_id != "":
            row = conn.execute(
                _FOLDER_SELECT + " WHERE id = ? AND user_id = ? ORDER BY id LIMIT 1",
                (folder_id, user_id)).fetchone()
            if row is None:
                raise AppError(400, "目标素材分类不存在")
        marks = ",".join("?" for _ in ids)
        assets = conn.execute(
            _ASSET_ROW_SELECT + f" WHERE user_id = ? AND id IN ({marks})",
            [user_id, *ids]).fetchall()
        if len(assets) != len(ids):
            raise AppError(400, "部分素材不存在或不属于当前用户")
        now = datetime.now(timezone.utc)
        for asset in assets:
            _assign_asset_folder(conn, user_id, asset, folder_id, now)


# ---- 快照（用户数据快照 + 画布载荷） ----

def _canvas_project_payload(row):
    raw = row[5] or ""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        raise RuntimeError(INTERNAL_MSG)
    if parsed is None:
        raise AppError(400, "画布数据格式错误")
    if not isinstance(parsed, dict):
        raise RuntimeError(INTERNAL_MSG)
    entries = _object_entries(raw)
    for key in ("nodes", "connections"):
        value = entries.get(key)
        if value is None:
            entries[key] = "[]"
            continue
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError:
            decoded = None
        if not isinstance(decoded, list):
            entries[key] = "[]"
    overlay = {
        "id": _encode_string(row[0] or ""),
        "title": _encode_string(row[4] or ""),
        "projectId": _encode_string(row[2] or ""),
        "folderId": _encode_string(row[3] or ""),
        "revision": str(row[6] or 0),
        "createdAt": _encode_string(format_ts(parse_ts(row[7]))),
        "updatedAt": _encode_string(format_ts(parse_ts(row[8]))),
    }
    entries.update(overlay)
    return json.loads(_dump_document(entries))


def user_data_snapshot(conn, user_id):
    rows = conn.execute(
        _ASSET_SELECT + " WHERE user_id = ? ORDER BY updated_at desc", (user_id,)).fetchall()
    projects = []
    for row in conn.execute(
            "SELECT id, user_id, project_id, library_folder_id, title, payload_json, revision, "
            "created_at, updated_at FROM canvas_projects WHERE user_id = ? ORDER BY updated_at desc",
            (user_id,)).fetchall():
        if (row[5] or "").strip() == "":
            continue
        projects.append(_canvas_project_payload(row))
    return {"assets": _client_payloads(rows), "projects": projects}


# ---- 单画布容量上限 ----

def update_canvas_document_limit(conn, user_id, body):
    invalid = AppError(400, "请填写有效的单画布容量上限")
    if len(body) > 4 << 10:
        raise invalid
    try:
        req = bind_struct(body, {"canvasDocumentMB": "*int64"})
    except AppError:
        raise invalid
    limit_mb = req["canvasDocumentMB"]
    if limit_mb is None:
        raise invalid
    if limit_mb < 0 or limit_mb > MAX_CANVAS_DOCUMENT_MB:
        raise AppError(400, "单画布容量上限必须是 0-512 MB 的整数（0 表示不限制）")
    actor = (user_id or "").strip() or "owner"
    now = _db_now()
    with _tx(conn):
        existing = conn.execute(
            "SELECT created_at FROM system_settings WHERE key = ?", (_CANVAS_LIMIT_KEY,)).fetchone()
        created_at = existing[0] if existing is not None else now
        conn.execute(
            "INSERT INTO system_settings (key, value_json, updated_by, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
            "value_json = excluded.value_json, updated_by = excluded.updated_by, "
            "updated_at = excluded.updated_at",
            (_CANVAS_LIMIT_KEY, str(limit_mb), actor, created_at, now))
    return limit_mb