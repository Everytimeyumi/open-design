"""B4d-2 画布文件夹/画板域：文件夹 upsert/墓碑删除（画布迁出+历史）、画板 CAS/幂等/墓碑。"""
import json

from ...kernel.json_wire import canonical_json
from ...kernel.errors import AppError
from ...kernel.timestamps import format_ts, parse_ts
from .projects import (_build_snapshot, _canvas_payload, _canvas_row, _db_ts,
                              _ready_resource_ids, _save_with_snapshot, _should_capture,
                              _utc_now, HISTORY_INTERVAL, HISTORY_LIMIT, CONFLICT_MSG)
from ..library import _structured_batch_quota
from ..projects import _first, _rows
from ...runtime.dbutil import _new_id, _tx

FOLDER_NAME_MAX = 80
DRAWING_ID_MAX = 80
DRAWING_ENGINE = "excalidraw"
DRAWING_CONFLICT_MSG = "画板已有更新，已停止覆盖；请保留本地草稿并加载最新版本"


def _folder_json(row):
    out = {"id": row["id"], "userId": row["user_id"], "name": row["name"] or ""}
    if row.get("cover_resource_id"):
        out["coverResourceId"] = row["cover_resource_id"]
    out["createdAt"] = format_ts(parse_ts(row["created_at"]))
    out["updatedAt"] = format_ts(parse_ts(row["updated_at"]))
    return out


def _owned_ready_resource(conn, user_id, resource_id, label):
    resource_id = (resource_id or "").strip()
    if not resource_id:
        return
    try:
        resource = _first(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                          (resource_id, user_id))
    except Exception:
        raise AppError(400, label + "资源不存在")
    if resource["status"] != "ready":
        raise AppError(400, label + "资源尚未就绪")


def list_canvas_folders(conn, user_id):
    rows = _rows(conn, "SELECT * FROM canvas_library_folders WHERE user_id = ? "
                       "AND deleted_at IS NULL ORDER BY updated_at DESC, created_at DESC", (user_id,))
    return [_folder_json(row) for row in rows]


def upsert_canvas_folder(conn, user_id, folder_id, raw):
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        raise AppError(400, "文件夹数据格式错误")
    if not isinstance(payload, dict):
        raise AppError(400, "文件夹数据格式错误")

    def text(key):
        value = payload.get(key)
        return value if isinstance(value, str) else ""

    fid = (folder_id or "").strip()
    if not fid:
        fid = text("id").strip()
    if not fid:
        fid = _new_id()
    if len(fid) > 80:
        raise AppError(400, "文件夹 ID 无效")
    if text("id") and text("id").strip() != fid:
        raise AppError(400, "文件夹 ID 与请求路径不一致")
    name = text("name").strip() or "未命名文件夹"
    if len(name) > FOLDER_NAME_MAX:
        raise AppError(400, "文件夹名称过长")
    cover_id = text("coverResourceId").strip()
    now = _utc_now()
    from .projects import _parse_client_time
    created_at = _parse_client_time(text("createdAt"), now)
    folder = {"id": fid, "user_id": user_id, "name": name, "cover_resource_id": cover_id,
              "created_at": _db_ts(created_at), "updated_at": _db_ts(now)}
    with _tx(conn):
        _owned_ready_resource(conn, user_id, cover_id, "封面")
        existing_rows = _rows(conn, "SELECT * FROM canvas_library_folders WHERE id = ? AND user_id = ? LIMIT 1",
                            (fid, user_id))
        existing = existing_rows[0] if existing_rows else None
        if existing is not None and existing["deleted_at"] is not None:
            raise AppError(409, "文件夹已删除，不能重新导入", reason="failed_precondition")
        if existing is not None:
            folder["created_at"] = existing["created_at"]
            cur = conn.execute("UPDATE canvas_library_folders SET name = ?, cover_resource_id = ?, "
                               "updated_at = ? WHERE id = ? AND user_id = ? AND deleted_at IS NULL",
                               (name, cover_id, folder["updated_at"], fid, user_id))
            if cur.rowcount != 1:
                raise AppError(404, "record not found", reason="not_found")
        else:
            conn.execute("INSERT INTO canvas_library_folders (id, user_id, name, cover_resource_id, "
                         "deleted_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                         (fid, user_id, name, cover_id, None, folder["created_at"], folder["updated_at"]))
    return _folder_json(folder)


def delete_canvas_folder(conn, user_id, folder_id):
    fid = (folder_id or "").strip()
    if not fid:
        raise AppError(400, "文件夹 ID 无效")
    with _tx(conn):
        existing_rows = _rows(conn, "SELECT * FROM canvas_library_folders WHERE id = ? AND user_id = ? LIMIT 1",
                            (fid, user_id))
        if not existing_rows:
            raise AppError(404, "文件夹不存在", reason="not_found")
        existing = existing_rows[0]
        if existing["deleted_at"] is not None:
            return
        now = _utc_now()
        now_db = _db_ts(now)
        projects = _rows(conn, "SELECT * FROM canvas_projects WHERE user_id = ? AND library_folder_id = ? "
                               "ORDER BY id", (user_id, fid))
        cutoff = now - HISTORY_INTERVAL
        for before in projects:
            after = dict(before)
            after["library_folder_id"] = ""
            after["updated_at"] = now_db
            payload = _canvas_payload(after)
            payload.pop("revision", None)
            payload.pop("remoteContentHash", None)
            after["payload_json"] = canonical_json(payload)
            snapshot = None
            resource_ids = []
            if _should_capture(conn, before["id"], before["revision"], cutoff, False):
                snapshot, resource_ids = _build_snapshot(before, after, "automatic")
                if resource_ids:
                    resource_ids = _ready_resource_ids(conn, resource_ids)
            history_limit = HISTORY_LIMIT
            if len((before["payload_json"] or "").encode("utf-8")) > (8 << 20):
                history_limit = max(1, min(HISTORY_LIMIT, (128 << 20) // len(before["payload_json"].encode("utf-8"))))
            _save_with_snapshot(conn, after, snapshot, resource_ids, [], cutoff, history_limit, False)
        cur = conn.execute("UPDATE canvas_library_folders SET cover_resource_id = '', deleted_at = ?, "
                           "updated_at = ? WHERE id = ? AND user_id = ? AND deleted_at IS NULL",
                           (now_db, now_db, fid, user_id))
        if cur.rowcount != 1:
            rows = _rows(conn, "SELECT * FROM canvas_library_folders WHERE id = ? AND user_id = ? LIMIT 1",
                         (fid, user_id))
            if not rows:
                raise AppError(404, "文件夹不存在", reason="not_found")
            if rows[0]["deleted_at"] is not None:
                return
            raise AppError(404, "record not found", reason="not_found")


def _drawing_json(row, include_snapshot):
    doc = {"drawingId": row["drawing_id"], "engine": row["engine"], "revision": row["revision"],
           "shapeCount": row["shape_count"] or 0, "pageCount": row["page_count"] or 0}
    if include_snapshot and (row.get("snapshot_json") or ""):
        doc["snapshot"] = json.loads(row["snapshot_json"])
    if row.get("preview_resource_id"):
        doc["previewResourceId"] = row["preview_resource_id"]
    if row.get("render_resource_id") or row.get("render_page_id") or row.get("render_storage_key"):
        render = {}
        for key, column in (("resourceId", "render_resource_id"), ("pageId", "render_page_id"),
                            ("mimeType", "render_mime_type"), ("background", "render_background"),
                            ("storageKey", "render_storage_key")):
            if row.get(column):
                render[key] = row[column]
        for key, column in (("width", "render_width"), ("height", "render_height")):
            if row.get(column):
                render[key] = row[column]
        doc["render"] = render
    doc["createdAt"] = format_ts(parse_ts(row["created_at"]))
    doc["updatedAt"] = format_ts(parse_ts(row["updated_at"]))
    return doc


def _owned_canvas(conn, user_id, canvas_id):
    cid = (canvas_id or "").strip()
    if not cid:
        raise AppError(400, "画布 ID 无效")
    try:
        return _canvas_row(conn, user_id, cid)
    except Exception:
        raise AppError(404, "画布不存在或无权访问", reason="not_found")


def list_canvas_drawings(conn, user_id, canvas_id):
    _owned_canvas(conn, user_id, canvas_id)
    rows = _rows(conn, "SELECT user_id, canvas_id, drawing_id, engine, revision, shape_count, "
                       "page_count, preview_resource_id, render_resource_id, render_page_id, "
                       "render_width, render_height, render_mime_type, render_background, "
                       "render_storage_key, created_at, updated_at FROM canvas_drawings "
                       "WHERE user_id = ? AND canvas_id = ? AND deleted_at IS NULL "
                       "ORDER BY updated_at DESC, drawing_id", (user_id, canvas_id))
    return [_drawing_json(row, False) for row in rows]


def get_canvas_drawing(conn, user_id, canvas_id, drawing_id):
    _owned_canvas(conn, user_id, canvas_id)
    try:
        row = _first(conn, "SELECT * FROM canvas_drawings WHERE user_id = ? AND canvas_id = ? "
                           "AND drawing_id = ? AND deleted_at IS NULL LIMIT 1",
                     (user_id, canvas_id, (drawing_id or "").strip()))
    except Exception:
        raise AppError(404, "画板不存在", reason="not_found")
    return _drawing_json(row, True)


def _drawing_write_matches(existing, row):
    return all((existing.get(col) or "") == (row.get(col) or "") if isinstance(row.get(col), str)
               else (existing.get(col) or 0) == (row.get(col) or 0)
               for col in ("engine", "snapshot_json", "shape_count", "page_count",
                           "preview_resource_id", "render_resource_id", "render_page_id",
                           "render_width", "render_height", "render_mime_type",
                           "render_background", "render_storage_key"))


def upsert_canvas_drawing(conn, user_id, canvas_id, drawing_id, raw):
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        raise AppError(400, "画板数据格式错误")
    if not isinstance(payload, dict):
        raise AppError(400, "画板数据格式错误")
    for int_key in ("shapeCount", "pageCount"):
        value = payload.get(int_key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise AppError(400, "画板数据格式错误")
    render_check = payload.get("render")
    if isinstance(render_check, dict):
        for int_key in ("width", "height"):
            value = render_check.get(int_key)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise AppError(400, "画板数据格式错误")
    did = (drawing_id or "").strip()
    if not did or len(did) > DRAWING_ID_MAX:
        raise AppError(400, "画板 ID 无效")
    payload_did = payload.get("drawingId")
    if isinstance(payload_did, str) and payload_did and payload_did.strip() != did:
        raise AppError(400, "画板 ID 与请求路径不一致")
    revision = payload.get("revision")
    if revision is None:
        raise AppError(428, "缺少画板版本，请保留本地草稿后重新加载")
    if isinstance(revision, bool) or not isinstance(revision, int) \
            or revision < 0 or revision >= 9007199254740991:
        raise AppError(400, "画板版本无效")
    engine = (payload.get("engine") or "").strip() or DRAWING_ENGINE
    if engine != DRAWING_ENGINE:
        raise AppError(400, "画板引擎无效")
    snapshot = payload.get("snapshot")
    snapshot_raw = "{}" if snapshot is None else canonical_json(snapshot)
    preview_id = (payload.get("previewResourceId") or "").strip()
    render = payload.get("render")
    render_id = ""
    if render is not None:
        if not isinstance(render, dict):
            raise AppError(400, "画板数据格式错误")
        render_id = (render.get("resourceId") or "").strip()
        background = render.get("background") or ""
        if background and background != "white":
            raise AppError(400, "画板成品背景无效")
    page_count = payload.get("pageCount") or 0
    if not isinstance(page_count, int) or page_count <= 0:
        page_count = 1
    if page_count > 1:
        page_count = 1
    now = _utc_now()
    now_db = _db_ts(now)
    row = {"user_id": user_id, "canvas_id": canvas_id, "drawing_id": did, "engine": engine,
           "revision": revision, "snapshot_json": snapshot_raw,
           "shape_count": payload.get("shapeCount") or 0, "page_count": page_count,
           "preview_resource_id": preview_id, "created_at": now_db, "updated_at": now_db,
           "render_resource_id": "", "render_page_id": "", "render_width": 0, "render_height": 0,
           "render_mime_type": "", "render_background": "", "render_storage_key": ""}
    if render is not None:
        row["render_resource_id"] = render_id
        row["render_page_id"] = (render.get("pageId") or "").strip()
        row["render_width"] = render.get("width") or 0
        row["render_height"] = render.get("height") or 0
        row["render_mime_type"] = (render.get("mimeType") or "").strip()
        row["render_background"] = (render.get("background") or "").strip()
        row["render_storage_key"] = (render.get("storageKey") or "").strip()
    with _tx(conn):
        canvas_row = _owned_canvas(conn, user_id, canvas_id)
        row["canvas_id"] = canvas_row["id"]
        _owned_ready_resource(conn, user_id, preview_id, "画板预览")
        if render is not None:
            _owned_ready_resource(conn, user_id, render_id, "画板成品")
        existing_rows = _rows(conn, "SELECT * FROM canvas_drawings WHERE user_id = ? AND canvas_id = ? "
                                    "AND drawing_id = ? LIMIT 1", (user_id, canvas_row["id"], did))
        existing = existing_rows[0] if existing_rows else None
        if existing is not None and existing["deleted_at"] is not None:
            raise AppError(409, "画板已删除，不能重新导入", reason="failed_precondition")
        if existing is not None:
            row["created_at"] = existing["created_at"]
            if render is None:
                for col in ("render_resource_id", "render_page_id", "render_width", "render_height",
                            "render_mime_type", "render_background", "render_storage_key"):
                    row[col] = existing[col]
            if revision + 1 == existing["revision"] and _drawing_write_matches(existing, row):
                return _drawing_json(existing, True)
        if (existing is None and revision != 0) or (existing is not None and revision != existing["revision"]):
            raise AppError(409, DRAWING_CONFLICT_MSG)
        existing_bytes = len((existing["snapshot_json"] or "").encode("utf-8")) if existing is not None else 0
        _structured_batch_quota(conn, user_id, "canvas", 0,
                                len(row["snapshot_json"].encode("utf-8")) - existing_bytes)
        if revision == 0:
            cur = conn.execute("INSERT OR IGNORE INTO canvas_drawings (user_id, canvas_id, drawing_id, "
                               "engine, revision, snapshot_json, shape_count, page_count, "
                               "preview_resource_id, render_resource_id, render_page_id, render_width, "
                               "render_height, render_mime_type, render_background, render_storage_key, "
                               "deleted_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                               (user_id, canvas_row["id"], did, engine, 1, row["snapshot_json"],
                                row["shape_count"], page_count, preview_id, row["render_resource_id"],
                                row["render_page_id"], row["render_width"], row["render_height"],
                                row["render_mime_type"], row["render_background"], row["render_storage_key"],
                                None, row["created_at"], now_db))
            if cur.rowcount != 1:
                raise AppError(409, DRAWING_CONFLICT_MSG)
            row["revision"] = 1
        else:
            cur = conn.execute("UPDATE canvas_drawings SET engine = ?, snapshot_json = ?, shape_count = ?, "
                               "page_count = ?, preview_resource_id = ?, render_resource_id = ?, "
                               "render_page_id = ?, render_width = ?, render_height = ?, render_mime_type = ?, "
                               "render_background = ?, render_storage_key = ?, updated_at = ?, revision = ? "
                               "WHERE user_id = ? AND canvas_id = ? AND drawing_id = ? AND revision = ? "
                               "AND deleted_at IS NULL",
                               (engine, row["snapshot_json"], row["shape_count"], page_count, preview_id,
                                row["render_resource_id"], row["render_page_id"], row["render_width"],
                                row["render_height"], row["render_mime_type"], row["render_background"],
                                row["render_storage_key"], now_db, revision + 1,
                                user_id, canvas_row["id"], did, revision))
            if cur.rowcount != 1:
                raise AppError(409, DRAWING_CONFLICT_MSG)
            row["revision"] = revision + 1
    return _drawing_json(row, True)


def delete_canvas_drawing(conn, user_id, canvas_id, drawing_id):
    did = (drawing_id or "").strip()
    if not did:
        raise AppError(400, "画板 ID 无效")
    with _tx(conn):
        _owned_canvas(conn, user_id, canvas_id)
        now_db = _db_ts(_utc_now())
        cur = conn.execute("UPDATE canvas_drawings SET snapshot_json = '{}', shape_count = 0, "
                           "page_count = 1, preview_resource_id = '', render_resource_id = '', "
                           "render_page_id = '', render_width = 0, render_height = 0, "
                           "render_mime_type = '', render_background = '', render_storage_key = '', "
                           "deleted_at = ?, updated_at = ? "
                           "WHERE user_id = ? AND canvas_id = ? AND drawing_id = ? AND deleted_at IS NULL",
                           (now_db, now_db, user_id, canvas_id, did))
        if cur.rowcount != 1:
            rows = _rows(conn, "SELECT * FROM canvas_drawings WHERE user_id = ? AND canvas_id = ? "
                               "AND drawing_id = ? LIMIT 1", (user_id, canvas_id, did))
            if not rows:
                raise AppError(404, "画板不存在", reason="not_found")
            if rows[0]["deleted_at"] is not None:
                return
            raise AppError(404, "record not found", reason="not_found")