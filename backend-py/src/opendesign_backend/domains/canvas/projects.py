"""B4d-1 画布文档域：列表/分页/读取/幂等保存（revision CAS+历史快照）/删除/历史恢复。

payload 读写两侧统一规范化；历史快照 5 分钟间隔 + 内容比对（排除 revision/updatedAt/createdAt/viewport/remoteContentHash）。
"""
import json
from datetime import datetime, timedelta, timezone

from ...kernel.json_wire import canonical_json
from ...kernel.errors import AppError
from ...kernel.timestamps import format_ts, parse_ts
from ..projects import _first, _rows
from ...runtime.dbutil import _db_now, _new_id, _tx

HISTORY_LIMIT = 20
HISTORY_INTERVAL = timedelta(minutes=5)
CONFLICT_MSG = "云端画布已有更新，已停止覆盖；请保留本地草稿并加载最新版本"
CANVAS_WRITE_PER_MINUTE = 999999


def _revision_conflict(current, expected):
    return AppError(409, CONFLICT_MSG, reason="stale_revision",
                    details={"currentRevision": current, "expectedRevision": expected,
                             "modifiedNodeIds": [], "modifiedNodes": []})


def _db_ts(dt):
    off = dt.strftime("%z")
    return f"{dt:%Y-%m-%d %H:%M:%S.%f}{off[:3]}:{off[3:]}"


def _utc_now():
    return datetime.now(timezone.utc)


def _parse_client_time(value, fallback):
    value = (value or "").strip()
    if not value:
        return fallback
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return fallback


def _canvas_row(conn, user_id, canvas_id):
    return _first(conn, "SELECT * FROM canvas_projects WHERE id = ? AND user_id = ? LIMIT 1",
                  (canvas_id, user_id))


def _summary(row):
    out = {"id": row["id"]}
    if row.get("library_folder_id"):
        out["folderId"] = row["library_folder_id"]
    out["title"] = row["title"] or ""
    out["createdAt"] = format_ts(parse_ts(row["created_at"]))
    out["updatedAt"] = format_ts(parse_ts(row["updated_at"]))
    if row.get("revision"):
        out["revision"] = row["revision"]
    return out


def _ensure_graph_arrays(payload):
    for key in ("nodes", "connections"):
        value = payload.get(key)
        if not isinstance(value, list):
            payload[key] = []


def _canvas_payload(row):
    try:
        payload = json.loads(row["payload_json"] or "")
    except ValueError:
        raise AppError(500, "系统处理失败，请稍后重试")
    if not isinstance(payload, dict):
        raise AppError(400, "画布数据格式错误")
    _ensure_graph_arrays(payload)
    payload["id"] = row["id"]
    payload["title"] = row["title"] or ""
    payload["projectId"] = row["project_id"] or ""
    payload["folderId"] = row["library_folder_id"] or ""
    payload["revision"] = row["revision"]
    payload["createdAt"] = format_ts(parse_ts(row["created_at"]))
    payload["updatedAt"] = format_ts(parse_ts(row["updated_at"]))
    return payload


def list_canvas_summaries(conn, user_id):
    rows = _rows(conn, "SELECT id, title, library_folder_id, revision, created_at, updated_at "
                       "FROM canvas_projects WHERE user_id = ? ORDER BY updated_at DESC", (user_id,))
    return [_summary(row) for row in rows]


def _safe_preview_url(value):
    return isinstance(value, str) and len(value) <= 2048 and \
        value.startswith(("https://", "http://", "/api/", "/resources/"))


def _preview_nodes(nodes):
    preview = []
    for node in nodes:
        if not isinstance(node, dict) or node.get("type") not in ("image", "video"):
            continue
        original = node.get("metadata")
        original = original if isinstance(original, dict) else {}
        metadata = {}
        key = original.get("storageKey")
        if isinstance(key, str) and len(key) <= 512:
            metadata["storageKey"] = key
        for field in ("previewContent", "content"):
            value = original.get(field)
            if _safe_preview_url(value):
                metadata[field] = value
        video_preview = original.get("videoPreview")
        if isinstance(video_preview, dict) and _safe_preview_url(video_preview.get("content")):
            metadata["videoPreview"] = {"content": video_preview["content"]}
        if not metadata:
            continue
        item = {"position": {"x": 0, "y": 0}, "metadata": metadata}
        for field in ("id", "type", "title"):
            value = node.get(field)
            if isinstance(value, str):
                item[field] = value[:256]
        for field in ("width", "height"):
            value = node.get(field)
            if isinstance(value, float):
                item[field] = value
        preview.append(item)
    return preview


def canvas_projects_page(conn, user_id, page, page_size, project_id, search, sort):
    if page < 1:
        page = 1
    if page > 1000000:
        raise AppError(400, "页码超出范围")
    if page_size < 1:
        page_size = 40
    if page_size > 50:
        page_size = 50
    where = " WHERE user_id = ?"
    params = [user_id]
    if project_id == "independent":
        where += " AND (project_id = '' OR project_id IS NULL)"
    elif project_id and project_id != "all":
        where += " AND project_id = ?"
        params.append(project_id)
    if (search or "").strip():
        where += " AND LOWER(title) LIKE ?"
        params.append("%" + search.strip().lower() + "%")
    total = conn.execute("SELECT COUNT(*) FROM canvas_projects" + where, params).fetchone()[0]
    order = "updated_at DESC, id ASC"
    if sort == "name":
        order = "title ASC, id ASC"
    elif sort == "nodes":
        order = "COALESCE(json_array_length(payload_json, '$.nodes'), 0) DESC, id ASC"
    rows = _rows(conn, "SELECT * FROM canvas_projects" + where +
                 f" ORDER BY {order} LIMIT ? OFFSET ?", params + [page_size, (page - 1) * page_size])
    projects = []
    for row in rows:
        try:
            document = json.loads(row["payload_json"] or "")
        except ValueError:
            raise AppError(500, "系统处理失败，请稍后重试")
        nodes = document.get("nodes") if isinstance(document, dict) else None
        nodes = nodes if isinstance(nodes, list) else []
        summary = {"id": row["id"]}
        if row["project_id"]:
            summary["projectId"] = row["project_id"]
        if row["library_folder_id"]:
            summary["folderId"] = row["library_folder_id"]
        summary["title"] = row["title"] or ""
        summary["revision"] = row["revision"]
        summary["createdAt"] = format_ts(parse_ts(row["created_at"]))
        summary["updatedAt"] = format_ts(parse_ts(row["updated_at"]))
        summary["nodeCount"] = len(nodes)
        summary["previewNodes"] = _preview_nodes(nodes)
        projects.append(summary)
    return {"projects": projects, "page": page, "pageSize": page_size, "total": total,
            "hasMore": page * page_size < total}


def get_canvas_project(conn, user_id, canvas_id):
    row = _canvas_row(conn, user_id, canvas_id)
    return _canvas_payload(row)


def _require_live_folder(conn, user_id, folder_id):
    if not folder_id:
        return
    count = conn.execute("SELECT COUNT(*) FROM canvas_library_folders "
                         "WHERE id = ? AND user_id = ? AND deleted_at IS NULL",
                         (folder_id, user_id)).fetchone()[0]
    if count != 1:
        raise AppError(400, "画布文件夹不存在")


def _media_references(raw):
    from ..library import _canvas_media_references
    try:
        return _canvas_media_references(raw)
    except (ValueError, TypeError):
        raise AppError(400, "画布媒体数据格式错误")


def _validate_media_assets(conn, user_id, raw, existing):
    from ..library import _canvas_media_references, document_referenced_ids
    references = _media_references(raw)
    if not references:
        return
    if existing is not None and (existing["payload_json"] or ""):
        try:
            existing_refs = _canvas_media_references(existing["payload_json"])
        except (ValueError, TypeError):
            existing_refs = []
        if existing_refs:
            def baseline_key(ref):
                if ref["asset_id"]:
                    return (ref["asset_id"], ref["resource_id"])
                return (ref["asset_id"], ref["resource_id"], ref["from_history"])

            baseline = {}
            existing_resources = {}
            for ref in existing_refs:
                if not ref["resource_id"]:
                    continue
                existing_resources[ref["resource_id"]] = existing_resources.get(ref["resource_id"], 0) + 1
                if ref["asset_id"] or ref["from_history"]:
                    key = baseline_key(ref)
                    baseline[key] = baseline.get(key, 0) + 1
            filtered = []
            for ref in references:
                key = baseline_key(ref)
                if baseline.get(key, 0) > 0:
                    baseline[key] -= 1
                    continue
                if ref["from_history"] and not ref["asset_id"] \
                        and existing_resources.get(ref["resource_id"], 0) > 0:
                    existing_resources[ref["resource_id"]] -= 1
                    continue
                filtered.append(ref)
            references = filtered
            if not references:
                return
    asset_ids = set()
    resource_ids = set()
    for ref in references:
        if not ref["asset_id"]:
            if not ref["from_history"]:
                raise AppError(400, "画布媒体尚未进入素材库，请等待同步完成后重试")
            resource_ids.add(ref["resource_id"])
            continue
        asset_ids.add(ref["asset_id"])
        resource_ids.add(ref["resource_id"])
    asset_resources = {}
    if asset_ids:
        ph = ",".join("?" * len(asset_ids))
        for asset in _rows(conn, f"SELECT * FROM assets WHERE user_id = ? AND id IN ({ph})",
                           [user_id] + sorted(asset_ids)):
            asset_resources[asset["id"]] = document_referenced_ids(asset["payload_json"], resource_ids)
    ready = set()
    if resource_ids:
        ph = ",".join("?" * len(resource_ids))
        for row in conn.execute(f"SELECT id FROM resources WHERE user_id = ? AND id IN ({ph}) "
                                "AND status = 'ready'", [user_id] + sorted(resource_ids)).fetchall():
            ready.add(row[0])
    for ref in references:
        if ref["resource_id"] not in ready:
            raise AppError(400, "画布媒体对应的资源不存在或尚未就绪，请重新上传")
        if ref["from_history"] and not ref["asset_id"]:
            continue
        if ref["asset_id"] not in asset_resources:
            raise AppError(400, "画布媒体尚未进入素材库，请等待同步完成后重试")
        if ref["resource_id"] not in asset_resources[ref["asset_id"]]:
            raise AppError(400, "画布媒体与素材库记录不一致，请重新同步")


def _content_fields(payload):
    return {k: v for k, v in payload.items()
            if k not in ("revision", "updatedAt", "createdAt", "viewport", "remoteContentHash")}


def _should_capture(conn, canvas_id, before_revision, cutoff, force):
    if force:
        return True
    rows = _rows(conn, "SELECT id, revision, created_at FROM canvas_snapshots "
                       "WHERE canvas_id = ? ORDER BY revision DESC LIMIT 1", (canvas_id,))
    if not rows:
        return True
    last = rows[0]
    last_created = parse_ts(last["created_at"])
    return last["revision"] != before_revision and not last_created > cutoff


def _build_snapshot(before, after_updated_at, reason):
    try:
        previous_payload = json.loads(before["payload_json"] or "")
    except ValueError:
        raise AppError(500, "系统处理失败，请稍后重试")
    if not isinstance(previous_payload, dict):
        raise AppError(400, "画布数据格式错误")
    _ensure_graph_arrays(previous_payload)
    previous_payload["id"] = before["id"]
    previous_payload["title"] = before["title"] or ""
    previous_payload["projectId"] = before["project_id"] or ""
    previous_payload["folderId"] = before["library_folder_id"] or ""
    previous_payload["revision"] = before["revision"]
    previous_payload["createdAt"] = format_ts(parse_ts(before["created_at"]))
    previous_payload["updatedAt"] = format_ts(parse_ts(before["updated_at"]))
    raw = canonical_json(previous_payload)
    after_payload = json.loads(after_updated_at["payload_json"])
    if reason != "before_restore" and \
            canonical_json(_content_fields(previous_payload)) == canonical_json(_content_fields(after_payload)):
        return None, []
    nodes = previous_payload.get("nodes") or []
    connections = previous_payload.get("connections") or []
    from ..library import collect_owned_references
    resources = collect_owned_references(raw)
    snapshot = {"id": _new_id(), "canvas_id": before["id"], "user_id": before["user_id"],
                "revision": before["revision"], "title": before["title"] or "",
                "node_count": len(nodes), "connection_count": len(connections),
                "payload_json": raw, "payload_bytes": len(raw.encode("utf-8")),
                "reason": reason,
                "content_updated_at": before["updated_at"], "created_at": after_updated_at["updated_at"]}
    return snapshot, sorted(resources)


def _ready_resource_ids(conn, ids):
    if not ids:
        return []
    ph = ",".join("?" * len(ids))
    return [row[0] for row in conn.execute(
        f"SELECT id FROM resources WHERE id IN ({ph}) AND status = 'ready' ORDER BY id",
        ids).fetchall()]


def _save_with_snapshot(conn, project, snapshot, resource_ids, restored_ids, cutoff, limit, force):
    _require_live_folder(conn, project["user_id"], project["library_folder_id"])
    expected = project["revision"]
    if expected < 0:
        raise AppError(409, CONFLICT_MSG)
    if expected == 0:
        cur = conn.execute("INSERT OR IGNORE INTO canvas_projects "
                           "(id, user_id, project_id, library_folder_id, title, payload_json, "
                           "revision, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                           (project["id"], project["user_id"], project["project_id"],
                            project["library_folder_id"], project["title"], project["payload_json"],
                            1, project["created_at"], project["updated_at"]))
        if cur.rowcount != 1:
            raise AppError(409, CONFLICT_MSG)
        project["revision"] = 1
    else:
        cur = conn.execute("UPDATE canvas_projects SET project_id = ?, library_folder_id = ?, "
                           "title = ?, payload_json = ?, updated_at = ?, revision = ? "
                           "WHERE id = ? AND user_id = ? AND revision = ?",
                           (project["project_id"], project["library_folder_id"], project["title"],
                            project["payload_json"], project["updated_at"], expected + 1,
                            project["id"], project["user_id"], expected))
        if cur.rowcount != 1:
            current = conn.execute("SELECT revision FROM canvas_projects WHERE id = ? AND user_id = ?",
                                   (project["id"], project["user_id"])).fetchone()
            raise _revision_conflict(current[0] if current else 0, expected)
        project["revision"] = expected + 1
    if snapshot is None:
        return
    capture = _should_capture(conn, project["id"], snapshot["revision"], cutoff, force)
    required = sorted(set(restored_ids) | (set(resource_ids) if capture else set()))
    if required:
        ready = _ready_resource_ids(conn, required)
        if len(ready) != len(required):
            raise AppError(409, "画布引用的素材已变化，当前内容未被覆盖，请保留草稿并重新加载")
    if not capture:
        return
    conn.execute("INSERT INTO canvas_snapshots (id, canvas_id, user_id, revision, title, "
                 "node_count, connection_count, payload_bytes, payload_json, reason, "
                 "content_updated_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 (snapshot["id"], snapshot["canvas_id"], snapshot["user_id"], snapshot["revision"],
                  snapshot["title"], snapshot["node_count"], snapshot["connection_count"],
                  snapshot["payload_bytes"], snapshot["payload_json"], snapshot["reason"],
                  snapshot["content_updated_at"], snapshot["created_at"]))
    for rid in resource_ids:
        conn.execute("INSERT INTO canvas_snapshot_resources (snapshot_id, resource_id) VALUES (?,?)",
                     (snapshot["id"], rid))
    expired = [row[0] for row in conn.execute(
        "SELECT id FROM canvas_snapshots WHERE canvas_id = ? ORDER BY revision DESC "
        "LIMIT 100 OFFSET ?", (project["id"], limit)).fetchall()]
    if expired:
        ph = ",".join("?" * len(expired))
        conn.execute(f"DELETE FROM canvas_snapshot_resources WHERE snapshot_id IN ({ph})", expired)
        conn.execute(f"DELETE FROM canvas_snapshots WHERE id IN ({ph})", expired)


def upsert_canvas_project(conn, user_id, raw, reason="automatic"):
    from ..library import _structured_batch_quota, collect_owned_references, validate_synced_payload
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    try:
        version_doc = json.loads(raw)
    except ValueError:
        raise AppError(400, "画布版本格式错误")
    revision = version_doc.get("revision") if isinstance(version_doc, dict) else None
    if revision is None:
        raise AppError(428, "缺少画布版本，请保留本地草稿后重新加载画布")
    if isinstance(revision, bool) or not isinstance(revision, int) \
            or revision < 0 or revision >= 9007199254740991:
        raise AppError(400, "画布版本无效")
    validate_synced_payload(raw, "画布", 64)
    try:
        doc = json.loads(raw)
    except ValueError:
        raise AppError(400, "画布数据格式错误")
    if not isinstance(doc, dict):
        raise AppError(400, "画布数据格式错误")

    def text(key):
        value = doc.get(key)
        return value if isinstance(value, str) else ""

    now = _utc_now()
    created_at = _parse_client_time(text("createdAt"), now)
    updated_at_client = _parse_client_time(text("updatedAt"), created_at)
    canvas_id = text("id").strip() or _new_id()
    project = {"id": canvas_id, "user_id": user_id, "project_id": text("projectId").strip(),
               "library_folder_id": text("folderId").strip(), "title": text("title").strip(),
               "payload_json": raw.decode("utf-8"), "revision": revision,
               "created_at": _db_ts(created_at), "updated_at": _db_ts(updated_at_client)}
    existing = None
    try:
        existing = _canvas_row(conn, user_id, canvas_id)
    except Exception:
        existing = None
    _validate_media_assets(conn, user_id, raw, existing)
    _require_live_folder(conn, user_id, project["library_folder_id"])
    existing_bytes = 0
    project["updated_at"] = _db_ts(now)
    if existing is not None:
        existing_bytes = len((existing["payload_json"] or "").encode("utf-8"))
        project["created_at"] = existing["created_at"]
    if (existing is None and revision != 0) or (existing is not None and revision != existing["revision"]):
        raise _revision_conflict(existing["revision"] if existing is not None else 0, revision)
    payload = json.loads(raw)
    payload.pop("revision", None)
    payload.pop("remoteContentHash", None)
    _ensure_graph_arrays(payload)
    payload["viewport"] = {"x": 0, "y": 0, "k": 1}
    if existing is not None:
        try:
            previous = json.loads(existing["payload_json"] or "")
        except ValueError:
            previous = None
        if isinstance(previous, dict) and previous.get("viewport") is not None:
            payload["viewport"] = previous["viewport"]
    payload["createdAt"] = format_ts(parse_ts(project["created_at"]))
    payload["updatedAt"] = format_ts(parse_ts(project["updated_at"]))
    cleaned = canonical_json(payload)
    project["payload_json"] = cleaned
    _structured_batch_quota(conn, user_id, "canvas", 1 if existing is None else 0,
                            len(cleaned.encode("utf-8")) - existing_bytes)
    cutoff = now - HISTORY_INTERVAL
    force = reason == "before_restore"
    snapshot = None
    resource_ids = []
    if existing is not None:
        if _should_capture(conn, canvas_id, existing["revision"], cutoff, force):
            snapshot, resource_ids = _build_snapshot(existing, project, reason)
            if not force and resource_ids:
                resource_ids = _ready_resource_ids(conn, resource_ids)
    restored_ids = []
    if force:
        restored_ids = sorted(collect_owned_references(project["payload_json"]))
    history_limit = HISTORY_LIMIT
    if existing is not None and len((existing["payload_json"] or "").encode("utf-8")) > (8 << 20):
        history_limit = max(1, min(HISTORY_LIMIT, (128 << 20) // len(existing["payload_json"].encode("utf-8"))))
    with _tx(conn):
        _save_with_snapshot(conn, project, snapshot, resource_ids, restored_ids, cutoff,
                            history_limit, force)
    return {"id": project["id"], "title": project["title"],
            "createdAt": format_ts(parse_ts(project["created_at"])),
            "updatedAt": format_ts(parse_ts(project["updated_at"])),
            "revision": project["revision"]}


def delete_canvas_project(conn, user_id, canvas_id):
    with _tx(conn):
        conn.execute("UPDATE canvas_projects SET revision = revision WHERE user_id = ? AND id = ?",
                     (user_id, canvas_id))
        snapshot_ids = [row[0] for row in conn.execute(
            "SELECT id FROM canvas_snapshots WHERE user_id = ? AND canvas_id = ?",
            (user_id, canvas_id)).fetchall()]
        if snapshot_ids:
            ph = ",".join("?" * len(snapshot_ids))
            conn.execute(f"DELETE FROM canvas_snapshot_resources WHERE snapshot_id IN ({ph})", snapshot_ids)
            conn.execute(f"DELETE FROM canvas_snapshots WHERE id IN ({ph})", snapshot_ids)
        conn.execute("DELETE FROM canvas_unit_links WHERE canvas_id = ?", (canvas_id,))
        has_drawings = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                    "AND name='canvas_drawings'").fetchone()
        if has_drawings:
            conn.execute("UPDATE canvas_drawings SET deleted_at = ? "
                         "WHERE user_id = ? AND canvas_id = ? AND deleted_at IS NULL",
                         (_db_ts(_utc_now()), user_id, canvas_id))
        conn.execute("DELETE FROM canvas_projects WHERE id = ? AND user_id = ?", (canvas_id, user_id))


def _scoped_history_project(conn, user_id, canvas_id):
    try:
        return _first(conn, "SELECT id, user_id, project_id, library_folder_id, title, revision, "
                            "created_at, updated_at FROM canvas_projects "
                            "WHERE id = ? AND user_id = ? LIMIT 1",
                      ((canvas_id or "").strip(), user_id))
    except Exception:
        raise AppError(404, "画布不存在或无权访问", reason="not_found")


def _snapshot_json(row):
    return {"id": row["id"], "canvasId": row["canvas_id"], "revision": row["revision"],
            "title": row["title"] or "", "nodeCount": row["node_count"] or 0,
            "connectionCount": row["connection_count"] or 0,
            "payloadBytes": row["payload_bytes"] or 0, "reason": row["reason"] or "",
            "contentUpdatedAt": format_ts(parse_ts(row["content_updated_at"])),
            "createdAt": format_ts(parse_ts(row["created_at"]))}


def canvas_history(conn, user_id, canvas_id):
    project = _scoped_history_project(conn, user_id, canvas_id)
    rows = _rows(conn, "SELECT id, canvas_id, user_id, revision, title, node_count, "
                       "connection_count, payload_bytes, reason, content_updated_at, created_at "
                       "FROM canvas_snapshots WHERE user_id = ? AND canvas_id = ? "
                       "ORDER BY revision DESC LIMIT ?", (project["user_id"], project["id"], HISTORY_LIMIT))
    return {"snapshots": [_snapshot_json(row) for row in rows], "currentRevision": project["revision"]}


def _history_snapshot(conn, user_id, canvas_id, snapshot_id):
    project = _scoped_history_project(conn, user_id, canvas_id)
    try:
        item = _first(conn, "SELECT * FROM canvas_snapshots WHERE id = ? AND user_id = ? "
                            "AND canvas_id = ? LIMIT 1",
                      (snapshot_id, project["user_id"], project["id"]))
    except Exception:
        raise AppError(404, "历史版本不存在或已过期，请刷新历史列表", reason="not_found")
    try:
        payload = json.loads(item["payload_json"] or "")
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        _ensure_graph_arrays(payload)
        item["payload_json"] = canonical_json(payload)
    return item


def canvas_history_snapshot(conn, user_id, canvas_id, snapshot_id):
    item = _history_snapshot(conn, user_id, canvas_id, snapshot_id)
    return {"snapshot": _snapshot_json(item), "project": json.loads(item["payload_json"])}


def restore_canvas_history(conn, user_id, canvas_id, snapshot_id, revision):
    if revision is None:
        raise AppError(428, "请先刷新画布版本再恢复")
    current = _scoped_history_project(conn, user_id, canvas_id)
    if current["revision"] != revision:
        raise _revision_conflict(current["revision"], revision)
    item = _history_snapshot(conn, user_id, canvas_id, snapshot_id)
    payload = json.loads(item["payload_json"])
    payload["id"] = current["id"]
    payload["revision"] = revision
    payload["createdAt"] = format_ts(parse_ts(current["created_at"]))
    payload["projectId"] = current["project_id"] or ""
    raw = canonical_json(payload)
    return upsert_canvas_project(conn, user_id, raw, reason="before_restore")