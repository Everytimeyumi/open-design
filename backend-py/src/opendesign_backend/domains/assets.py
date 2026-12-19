"""素材库只读投影：素材列表/详情与画布用户数据摘要。"""
import json
from datetime import datetime, timedelta, timezone

from ..kernel.errors import AppError
from ..kernel.timestamps import format_ts, parse_ts
from .resources import parse_positive_query_int

_PAGE_FILTER_KEYS = ("pageSize", "kind", "category", "folderId", "uncategorized", "status",
                     "q", "favorite", "recent", "project", "generated", "personal")
_ASSET_SELECT = ("SELECT id, folder_id, kind, category, status, primary_version_id, title, "
                 "payload_json, created_at, updated_at FROM assets")
_RECENT_DURATION = timedelta(days=30)

_GENERATED_SQL = """(COALESCE(kind, '') IN ('image','video','audio') AND CASE WHEN json_valid(payload_json) THEN (
		COALESCE(CAST(json_extract(payload_json, '$.source') AS TEXT), '') = '生成任务'
		OR COALESCE(json_type(payload_json, '$.metadata.generationEffectKey'), '') = 'text'
	) ELSE 0 END)"""
_PERSONAL_SQL = "(NOT " + _GENERATED_SQL + """
		OR TRIM(COALESCE(folder_id, '')) <> ''
		OR CASE WHEN json_valid(payload_json) THEN (
			COALESCE(CAST(json_extract(payload_json, '$.metadata.savedToLibrary') AS TEXT), '') IN ('1', 'true')
			OR COALESCE(CAST(json_extract(payload_json, '$.metadata.source') AS TEXT), '') = 'canvas-manual'
			OR TRIM(COALESCE(CAST(json_extract(payload_json, '$.folderId') AS TEXT), '')) <> ''
			OR COALESCE(CAST(json_extract(payload_json, '$.metadata.favorite') AS TEXT), '') IN ('1', 'true')
		) ELSE 0 END)"""
_PROJECT_LABEL_SQL = """CASE
		WHEN TRIM(COALESCE(CAST(json_extract(payload_json, '$.metadata.projectName') AS TEXT), '')) != ''
			THEN TRIM(CAST(json_extract(payload_json, '$.metadata.projectName') AS TEXT))
		WHEN COALESCE(json_array_length(payload_json, '$.metadata.projectIds'), 0) > 0
			THEN '已关联项目'
		ELSE '未关联项目'
	END"""


def _query_flag(query, key):
    value = (query.get(key) or "").strip()
    return value == "1" or value.lower() == "true"


_EMPTY_PAYLOAD = object()


def _upgrade_materialized_asset_payload(payload, row):
    if "data" in payload or not any(key in payload for key in ("resourceId", "storageKey", "content")):
        return
    kind = payload.get("kind") or row[2]
    resource_id = payload.get("resourceId")
    if not isinstance(resource_id, str):
        storage_key = payload.get("storageKey")
        resource_id = storage_key[len("resource:"):] if isinstance(storage_key, str) and storage_key.startswith("resource:") else ""
    content = payload.get("content")
    if not isinstance(content, str) or not content.strip():
        content = "/api/resources/" + resource_id + "/file" if resource_id else ""
    storage_key = payload.get("storageKey")
    if not isinstance(storage_key, str):
        storage_key = "resource:" + resource_id if resource_id else ""
    mime_type = payload.get("mimeType")
    mime_type = mime_type if isinstance(mime_type, str) and mime_type else "application/octet-stream"
    size = payload.get("bytes")
    size = size if isinstance(size, (int, float)) and not isinstance(size, bool) and size >= 0 else 0
    if kind == "image":
        payload["data"] = {
            "dataUrl": content,
            "storageKey": storage_key,
            "width": payload.get("width") or 1,
            "height": payload.get("height") or 1,
            "bytes": size,
            "mimeType": mime_type,
        }
    elif kind == "video":
        payload["data"] = {
            "url": content,
            "storageKey": storage_key,
            "width": payload.get("width") or 0,
            "height": payload.get("height") or 0,
            "bytes": size,
            "mimeType": mime_type,
        }
    elif kind == "audio":
        payload["data"] = {
            "url": content,
            "storageKey": storage_key,
            "bytes": size,
            "mimeType": mime_type,
        }


def _client_asset_payload(row):
    raw = (row[7] or "").strip()
    if raw == "":
        return _EMPTY_PAYLOAD
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    if not isinstance(payload, dict):
        return payload
    payload.setdefault("id", row[0])
    payload.setdefault("kind", row[2])
    payload.setdefault("title", row[6])
    _upgrade_materialized_asset_payload(payload, row)
    if "coverUrl" not in payload:
        payload["coverUrl"] = _derive_cover_url(payload)
    if "tags" not in payload:
        payload["tags"] = []
    if "createdAt" not in payload:
        payload["createdAt"] = _client_asset_time(row[8])
    if "updatedAt" not in payload:
        payload["updatedAt"] = _client_asset_time(row[9])
    data = payload.get("data")
    if isinstance(data, dict) and payload.get("kind") in ("image", "video"):
        for key in ("width", "height"):
            value = data.get(key)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
                data[key] = 1
    return payload


def _derive_cover_url(payload):
    data = payload.get("data")
    if not isinstance(data, dict):
        return ""
    for key in ("dataUrl", "url"):
        value = data.get(key)
        if isinstance(value, str) and value.strip() != "":
            return value
    storage_key = data.get("storageKey")
    if isinstance(storage_key, str) and storage_key.strip().startswith("resource:"):
        resource_id = storage_key.strip()[len("resource:"):].strip()
        if resource_id:
            return "/api/resources/" + resource_id + "/file"
    return ""


def _client_asset_time(raw):
    dt = parse_ts(raw)
    if dt is None or dt.year == 1:
        dt = datetime.now(timezone.utc)
    return format_ts(dt.astimezone(timezone.utc))


def _client_payloads(rows):
    items = []
    for row in rows:
        payload = _client_asset_payload(row)
        if payload is not _EMPTY_PAYLOAD:
            items.append(payload)
    return items


def _summary(row):
    item = {"id": row[0] or ""}
    for key, value in (("folderId", row[1]), ("kind", row[2]), ("category", row[3]), ("status", row[4])):
        if value:
            item[key] = value
    item["title"] = row[6] or ""
    item["createdAt"] = format_ts(parse_ts(row[7]))
    item["updatedAt"] = format_ts(parse_ts(row[8]))
    return item


def asset_summaries(conn, user_id):
    rows = conn.execute(
        "SELECT id, folder_id, kind, category, status, primary_version_id, title, created_at, updated_at "
        "FROM assets WHERE user_id = ? ORDER BY updated_at desc", (user_id,)).fetchall()
    return [_summary(row) for row in rows]


def asset_detail(conn, user_id, asset_id):
    row = conn.execute(
        _ASSET_SELECT + " WHERE id = ? AND user_id = ? ORDER BY id LIMIT 1",
        (asset_id, user_id)).fetchone()
    if row is None:
        raise AppError(404, "record not found")
    payload = _client_asset_payload(row)
    return None if payload is _EMPTY_PAYLOAD else payload


def assets_batch(conn, user_id, ids):
    if ids is None:
        ids = []
    if not isinstance(ids, list):
        raise AppError(400, "字段 ids 期望字符串数组")
    if len(ids) > 100:
        raise AppError(400, "每次最多读取 100 个素材")
    unique = []
    seen = set()
    for asset_id in ids:
        if not isinstance(asset_id, str):
            raise AppError(400, "字段 ids 期望字符串数组")
        asset_id = asset_id.strip()
        if asset_id == "" or len(asset_id) > 80:
            raise AppError(400, "素材 ID 无效")
        if asset_id not in seen:
            seen.add(asset_id)
            unique.append(asset_id)
    if not unique:
        return []
    marks = ",".join("?" for _ in unique)
    rows = conn.execute(
        _ASSET_SELECT + f" WHERE user_id = ? AND id IN ({marks})",
        [user_id, *unique]).fetchall()
    return _client_payloads(rows)


def _filtered_where(user_id, filt, include_search):
    clauses = ["user_id = ?", "kind <> ?"]
    args = [user_id, "entity"]
    kind = (filt.get("kind") or "").strip()
    if kind:
        clauses.append("kind = ?")
        args.append(kind)
    category = (filt.get("category") or "").strip()
    if category:
        clauses.append("category = ?")
        args.append(category)
    if filt.get("uncategorized"):
        clauses.append("folder_id = ''")
    elif filt.get("folder_id") is not None:
        clauses.append("folder_id = ?")
        args.append(filt["folder_id"].strip())
    status = (filt.get("status") or "").strip()
    if status == "active":
        clauses.append("status <> ?")
        args.append("archived")
    elif status:
        clauses.append("status = ?")
        args.append(status)
    if include_search:
        value = (filt.get("q") or "").strip().lower()
        if value:
            pattern = "%" + value + "%"
            clauses.append(_search_sql())
            args.extend([pattern] * 10)
    if filt.get("favorite"):
        clauses.append("json_extract(payload_json, '$.metadata.favorite') IN (1, 'true', '1')")
    if filt.get("recent"):
        threshold = datetime.now(timezone.utc) - _RECENT_DURATION
        clauses.append("updated_at >= ?")
        args.append(threshold.strftime("%Y-%m-%d %H:%M:%S.%f") + "+00:00")
    project = (filt.get("project") or "").strip()
    if project:
        clauses.append(_PROJECT_LABEL_SQL + " = ?")
        args.append(project)
    if filt.get("generated"):
        clauses.append(_GENERATED_SQL)
    if filt.get("personal"):
        clauses.append(_PERSONAL_SQL)
    return " AND ".join(clauses), args


def _search_sql():
    return """(LOWER(COALESCE(title, '')) LIKE ? OR CASE WHEN json_valid(payload_json) THEN (
		LOWER(COALESCE(CAST(json_extract(payload_json, '$.title') AS TEXT), '')) LIKE ?
		OR LOWER(COALESCE(CAST(json_extract(payload_json, '$.source') AS TEXT), '')) LIKE ?
		OR LOWER(COALESCE(CAST(json_extract(payload_json, '$.note') AS TEXT), '')) LIKE ?
		OR LOWER(COALESCE(CAST(json_extract(payload_json, '$.category') AS TEXT), '')) LIKE ?
		OR LOWER(COALESCE(CAST(json_extract(payload_json, '$.data.content') AS TEXT), '')) LIKE ?
		OR LOWER(COALESCE(CAST(json_extract(payload_json, '$.data.mimeType') AS TEXT), '')) LIKE ?
		OR LOWER(COALESCE(CAST(json_extract(payload_json, '$.metadata.projectName') AS TEXT), '')) LIKE ?
		OR LOWER(COALESCE(CAST(json_extract(payload_json, '$.metadata.prompt') AS TEXT), '')) LIKE ?
		OR EXISTS (
			SELECT 1 FROM json_each(
				CASE WHEN json_type(assets.payload_json, '$.tags') = 'array' THEN json_extract(assets.payload_json, '$.tags') ELSE '[]' END
			) WHERE LOWER(COALESCE(CAST(value AS TEXT), '')) LIKE ?
		)
	) ELSE 0 END)"""


def _facet_map(rows):
    return {row[0]: row[1] for row in rows}


def assets_page(conn, user_id, query):
    try:
        page = parse_positive_query_int(query.get("page"), 1)
    except AppError as e:
        raise AppError(400, "page: " + e.message)
    try:
        page_size = parse_positive_query_int(query.get("pageSize"), 40)
    except AppError as e:
        raise AppError(400, "pageSize: " + e.message)
    if page < 1:
        page = 1
    if page_size < 1:
        page_size = 40
    if page_size > 120:
        page_size = 120
    folder_id = query["folderId"] if "folderId" in query else None
    filt = {
        "kind": query.get("kind"), "category": query.get("category"), "folder_id": folder_id,
        "uncategorized": _query_flag(query, "uncategorized"), "status": query.get("status"),
        "q": query.get("q"), "favorite": _query_flag(query, "favorite"),
        "recent": _query_flag(query, "recent"), "project": query.get("project"),
        "generated": _query_flag(query, "generated"), "personal": _query_flag(query, "personal"),
    }
    where, args = _filtered_where(user_id, filt, True)
    total = conn.execute(f"SELECT COUNT(*) FROM assets WHERE {where}", args).fetchone()[0]
    rows = conn.execute(
        _ASSET_SELECT + f" WHERE {where} ORDER BY updated_at desc, id desc LIMIT ? OFFSET ?",
        [*args, page_size, (page - 1) * page_size]).fetchall()
    facet_filt = {"status": filt["status"], "personal": filt["personal"]}
    facet_where, facet_args = _filtered_where(user_id, facet_filt, False)

    def facets(column):
        return _facet_map(conn.execute(
            f"SELECT {column} AS key, COUNT(*) AS count FROM assets WHERE {facet_where} GROUP BY {column}",
            facet_args).fetchall())

    active_where, active_args = _filtered_where(
        user_id, {"status": "active", "personal": filt["personal"]}, False)
    favorite_where, favorite_args = _filtered_where(
        user_id, {"status": "active", "favorite": True, "personal": filt["personal"]}, False)
    recent_where, recent_args = _filtered_where(
        user_id, {"status": "active", "recent": True, "personal": filt["personal"]}, False)
    favorite_total = conn.execute(
        f"SELECT COUNT(*) FROM assets WHERE {favorite_where}", favorite_args).fetchone()[0]
    recent_total = conn.execute(
        f"SELECT COUNT(*) FROM assets WHERE {recent_where}", recent_args).fetchone()[0]
    project_counts = _facet_map(conn.execute(
        f"SELECT {_PROJECT_LABEL_SQL} AS key, COUNT(*) AS count FROM assets WHERE {active_where} "
        f"GROUP BY {_PROJECT_LABEL_SQL}", active_args).fetchall())
    generated_where, generated_args = _filtered_where(
        user_id, {"status": "active", "generated": True}, False)
    generated_total = conn.execute(
        f"SELECT COUNT(*) FROM assets WHERE {generated_where}", generated_args).fetchone()[0]
    generated_kind_counts = _facet_map(conn.execute(
        f"SELECT kind AS key, COUNT(*) AS count FROM assets WHERE {generated_where} GROUP BY kind",
        generated_args).fetchall())
    return {
        "assets": _client_payloads(rows),
        "kindCounts": facets("kind"), "categoryCounts": facets("category"),
        "folderCounts": facets("folder_id"),
        "favoriteTotal": favorite_total, "recentTotal": recent_total,
        "projectCounts": project_counts, "generatedTotal": generated_total,
        "generatedKindCounts": generated_kind_counts,
        "page": page, "pageSize": page_size, "total": total,
        "hasMore": page * page_size < total,
    }


def is_paged_request(query):
    return "page" in query or any(key in query for key in _PAGE_FILTER_KEYS)