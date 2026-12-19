"""B4c-5a 项目素材库写域：资产文件夹 CRUD + 素材链接/移动/分类/版本 + 列表分页过滤。"""
import json
import sqlite3

from ...kernel.json_wire import canonical_json
from ...kernel.errors import AppError
from ..projects import (NotFound, _active, _bump, _bump_cas, _first, _new_id, _now_pair, _owned,
                       _rows, _ts, _tx, normalize_page)
from .reads import asset_folder_json, asset_summary
from ...runtime.dbutil import _db_now

_VALID_CATEGORIES = ("character", "environment", "prop", "material", "other")
_FOLDER_STYLES = ("glass", "stacked", "midnight", "paper", "cinema", "compact")
_FOLDER_THEMES = ("aurora", "obsidian", "ember", "pearl")
_MAX_FOLDER_DEPTH = 8


def _normalize_asset_category(value, kind):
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


def _version_json(row):
    return {"id": row["id"], "assetId": row["asset_id"], "version": row["version"] or 0,
            "status": row["status"], "definitionJson": row["definition_json"] or "",
            "prompt": row["prompt"] or "", "note": row["note"] or "",
            "createdAt": _ts(row["created_at"]), "updatedAt": _ts(row["updated_at"])}


def _folders(conn, project_id):
    return _rows(conn, "SELECT * FROM project_asset_folders WHERE project_id = ? "
                       "ORDER BY parent_id ASC, position ASC, created_at ASC", (project_id,))


def _folder_name_key(name):
    return name.strip().lower()


def _validate_folder_name(value):
    name = (value or "").strip()
    if not name:
        raise AppError(400, "文件夹名称不能为空")
    if len(name) > 60:
        raise AppError(400, "文件夹名称不能超过 60 个字符")
    return name


def _validate_folder_style(value):
    style = (value or "").strip()
    if not style:
        return "glass"
    if style not in _FOLDER_STYLES:
        raise AppError(400, "不支持的文件夹样式")
    return style


def _validate_folder_theme(value):
    theme = (value or "").strip()
    if not theme:
        return "aurora"
    if theme not in _FOLDER_THEMES:
        raise AppError(400, "不支持的文件夹主题")
    return theme


def _subtree_height(folders, folder_id):
    if not folder_id:
        return 1
    max_depth = 1
    queue = [(folder_id, 1)]
    seen = {folder_id}
    while queue:
        current_id, depth = queue.pop(0)
        max_depth = max(max_depth, depth)
        for folder in folders:
            if folder["parent_id"] != current_id or folder["id"] in seen:
                continue
            seen.add(folder["id"])
            queue.append((folder["id"], depth + 1))
    return max_depth


def _validate_folder_parent(folders, folder_id, parent_id):
    by_id = {folder["id"]: folder for folder in folders}
    ancestor_depth = 0
    current_id = parent_id
    seen = set()
    while current_id:
        if current_id == folder_id and folder_id:
            raise AppError(400, "文件夹不能移动到自身或其子目录")
        if current_id in seen:
            raise AppError(400, "文件夹目录关系存在循环")
        seen.add(current_id)
        current = by_id.get(current_id)
        if current is None:
            raise AppError(400, "父文件夹不存在或不属于当前项目")
        ancestor_depth += 1
        current_id = current["parent_id"]
    if ancestor_depth + _subtree_height(folders, folder_id) > _MAX_FOLDER_DEPTH:
        raise AppError(400, "文件夹层级不能超过 8 层")


def _folder_name_exists(folders, parent_id, name, exclude_id):
    for folder in folders:
        if folder["id"] != exclude_id and folder["parent_id"] == parent_id \
                and folder["name"].lower() == name.lower():
            return True
    return False


def _next_folder_position(folders, parent_id):
    position = 0
    for folder in folders:
        if folder["parent_id"] == parent_id and folder["position"] >= position:
            position = folder["position"] + 1
    return position


def _is_name_conflict(exc):
    message = str(exc).lower()
    return "idx_project_asset_folders_sibling_name" in message or "unique constraint" in message \
        or "duplicate key" in message


def list_asset_folders(conn, user_id, project_id):
    _owned(conn, user_id, project_id)
    return [asset_folder_json(row) for row in _folders(conn, project_id)]


def create_asset_folder(conn, user_id, project_id, req):
    _active(conn, user_id, project_id)
    folders = _folders(conn, project_id)
    name = _validate_folder_name(req["name"])
    parent_id = (req["parentId"] or "").strip()
    _validate_folder_parent(folders, "", parent_id)
    if _folder_name_exists(folders, parent_id, name, ""):
        raise AppError(400, "同级目录下已存在同名文件夹")
    position = _next_folder_position(folders, parent_id)
    style = _validate_folder_style(req["style"])
    theme = _validate_folder_theme(req["theme"])
    now, _ = _now_pair()
    folder = {"id": _new_id(), "project_id": project_id, "parent_id": parent_id, "name": name,
              "name_key": _folder_name_key(name), "style": style, "theme": theme,
              "position": position, "created_at": now, "updated_at": now}
    with _tx(conn):
        _active(conn, user_id, project_id)
        if parent_id:
            _first(conn, "SELECT * FROM project_asset_folders WHERE id = ? AND project_id = ? LIMIT 1",
                   (parent_id, project_id))
        try:
            conn.execute("INSERT INTO project_asset_folders (id, project_id, parent_id, name, name_key, "
                         "style, theme, position, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (folder["id"], project_id, parent_id, name, folder["name_key"], style, theme,
                          position, now, now))
        except sqlite3.IntegrityError as exc:
            if _is_name_conflict(exc):
                raise AppError(400, "同级目录下已存在同名文件夹")
            raise
        _bump(conn, project_id, now)
    return asset_folder_json(folder)


def update_asset_folder(conn, user_id, project_id, folder_id, req):
    project = _active(conn, user_id, project_id)
    folder = dict(_first(conn, "SELECT * FROM project_asset_folders WHERE id = ? AND project_id = ? LIMIT 1",
                         ((folder_id or "").strip(), project_id)))
    folders = _folders(conn, project_id)
    if req["name"] is not None:
        name = _validate_folder_name(req["name"])
        folder["name"] = name
        folder["name_key"] = _folder_name_key(name)
    if req["parentId"] is not None:
        parent_id = (req["parentId"] or "").strip()
        _validate_folder_parent(folders, folder["id"], parent_id)
        if parent_id != folder["parent_id"]:
            folder["parent_id"] = parent_id
            folder["position"] = _next_folder_position(folders, parent_id)
    if req["style"] is not None:
        folder["style"] = _validate_folder_style(req["style"])
    if req["theme"] is not None:
        folder["theme"] = _validate_folder_theme(req["theme"])
    if _folder_name_exists(folders, folder["parent_id"], folder["name"], folder["id"]):
        raise AppError(400, "同级目录下已存在同名文件夹")
    now, _ = _now_pair()
    folder["updated_at"] = now
    with _tx(conn):
        _active(conn, user_id, project_id)
        if folder["parent_id"]:
            _first(conn, "SELECT * FROM project_asset_folders WHERE id = ? AND project_id = ? LIMIT 1",
                   (folder["parent_id"], project_id))
        cur = conn.execute("UPDATE project_asset_folders SET parent_id = ?, name = ?, name_key = ?, "
                           "style = ?, theme = ?, position = ?, updated_at = ? "
                           "WHERE id = ? AND project_id = ?",
                           (folder["parent_id"], folder["name"], folder["name_key"], folder["style"],
                            folder["theme"], folder["position"], now, folder["id"], project_id))
        if cur.rowcount != 1:
            raise NotFound()
        _bump_cas(conn, project_id, project["revision"], now)
    return asset_folder_json(folder)


def delete_asset_folder(conn, user_id, project_id, folder_id):
    _active(conn, user_id, project_id)
    folder_id = (folder_id or "").strip()
    with _tx(conn):
        _active(conn, user_id, project_id)
        child_count = conn.execute("SELECT COUNT(*) FROM project_asset_folders "
                                   "WHERE project_id = ? AND parent_id = ?", (project_id, folder_id)).fetchone()[0]
        asset_count = conn.execute("SELECT COUNT(*) FROM project_asset_links "
                                   "WHERE project_id = ? AND folder_id = ?", (project_id, folder_id)).fetchone()[0]
        if child_count > 0 or asset_count > 0:
            raise AppError(400, "文件夹非空，请先移动其中的素材和子文件夹")
        cur = conn.execute("DELETE FROM project_asset_folders WHERE id = ? AND project_id = ?",
                           (folder_id, project_id))
        if cur.rowcount != 1:
            raise NotFound()
        _bump(conn, project_id, _db_now())


def _resolve_folder_id(conn, project_id, requested):
    if requested is None or not requested.strip():
        return ""
    folder_id = requested.strip()
    try:
        _first(conn, "SELECT * FROM project_asset_folders WHERE id = ? AND project_id = ? LIMIT 1",
               (folder_id, project_id))
    except Exception:
        raise AppError(400, "目标文件夹不存在或不属于当前素材库")
    return folder_id


def _asset_row(conn, user_id, asset_id):
    return _first(conn, "SELECT * FROM assets WHERE id = ? AND user_id = ? LIMIT 1", (asset_id, user_id))


def _linked(conn, project_id, asset_id):
    return conn.execute("SELECT COUNT(*) FROM project_asset_links WHERE project_id = ? AND asset_id = ?",
                        (project_id, asset_id)).fetchone()[0] > 0


def _next_asset_position(conn, project_id, folder_id):
    row = conn.execute("SELECT COALESCE(MAX(position), -1) FROM project_asset_links "
                       "WHERE project_id = ? AND folder_id = ?", (project_id, folder_id)).fetchone()
    return row[0] + 1


def _project_asset_rows(conn, user_id, project_id):
    return _rows(conn, "SELECT assets.* FROM assets "
                       "JOIN project_asset_links ON project_asset_links.asset_id = assets.id "
                       "WHERE assets.user_id = ? AND project_asset_links.project_id = ? "
                       "ORDER BY assets.updated_at DESC", (user_id, project_id))


def filter_project_assets(conn, user_id, project_id, category, media_type, status, usage):
    _owned(conn, user_id, project_id)
    result = []
    for asset in _project_asset_rows(conn, user_id, project_id):
        summary = asset_summary(conn, user_id, project_id, asset)
        if category and summary["category"] != category:
            continue
        if media_type and summary["mediaType"] != media_type:
            continue
        if status and summary["status"] != status:
            continue
        if usage and usage not in summary["usages"]:
            continue
        result.append(summary)
    return result


def project_assets_page(conn, user_id, project_id, page, page_size, category, media_type, status,
                        folder_id, query_text):
    _owned(conn, user_id, project_id)
    page, page_size = normalize_page(page, page_size, 80)
    where = " WHERE assets.user_id = ? AND project_asset_links.project_id = ?"
    params = [user_id, project_id]
    if (category or "").strip():
        where += " AND assets.category = ?"
        params.append(category.strip())
    if (media_type or "").strip():
        where += " AND assets.kind = ?"
        params.append(media_type.strip())
    if (status or "").strip():
        where += " AND assets.status = ?"
        params.append(status.strip())
    if folder_id is not None:
        where += " AND project_asset_links.folder_id = ?"
        params.append(folder_id.strip())
    if (query_text or "").strip():
        where += " AND LOWER(assets.title) LIKE ?"
        params.append("%" + query_text.strip().lower() + "%")
    base = " FROM assets JOIN project_asset_links ON project_asset_links.asset_id = assets.id" + where
    total = conn.execute("SELECT COUNT(*)" + base, params).fetchone()[0]
    assets = _rows(conn, "SELECT assets.*" + base + " ORDER BY assets.updated_at DESC LIMIT ? OFFSET ?",
                   params + [page_size, (page - 1) * page_size])
    summaries = [asset_summary(conn, user_id, project_id, asset) for asset in assets]
    category_counts = {row[0]: row[1] for row in conn.execute(
        "SELECT assets.category AS key, COUNT(*) FROM assets "
        "JOIN project_asset_links pal ON pal.asset_id = assets.id WHERE pal.project_id = ? "
        "GROUP BY assets.category", (project_id,)).fetchall()}
    folder_counts = {row[0]: row[1] for row in conn.execute(
        "SELECT folder_id AS key, COUNT(*) FROM project_asset_links WHERE project_id = ? "
        "GROUP BY folder_id", (project_id,)).fetchall()}
    return {"assets": summaries, "categoryCounts": category_counts, "folderCounts": folder_counts,
            "page": page, "pageSize": page_size, "total": total,
            "hasMore": page * page_size < total}


def _asset_from_uploaded_resource(conn, user_id, resource_id, title, source):
    resource = _first(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                      (resource_id, user_id))
    if not resource["kind"]:
        raise AppError(400, "资源缺少媒体类型，无法导入")
    payload = canonical_json({"data": {
        "storageKey": "resource:" + resource["id"], "mimeType": resource["mime_type"] or "",
        "kind": resource["kind"], "size": resource["size"] or 0, "width": resource["width"] or 0,
        "height": resource["height"] or 0, "durationMs": resource["duration_ms"] or 0,
        "status": resource["status"], "mediaType": resource["kind"], "source": source}})
    title = (title or "").strip()
    if not title:
        title = "未命名" + resource["kind"]
        if (resource["width"] or 0) > 0 and (resource["height"] or 0) > 0:
            title += f" {resource['width']}x{resource['height']}"
    return {"id": resource["id"], "user_id": user_id, "folder_id": "", "kind": resource["kind"],
            "category": _normalize_asset_category("", resource["kind"]), "status": "confirmed",
            "primary_version_id": "", "title": title, "payload_json": payload,
            "created_at": resource["created_at"], "updated_at": resource["updated_at"]}


def link_project_asset(conn, user_id, project_id, req):
    _active(conn, user_id, project_id)
    asset_id = (req["assetId"] or "").strip()
    source = (req["source"] or "").strip()
    if source != "canvas":
        source = "uploaded"
    try:
        asset = dict(_asset_row(conn, user_id, asset_id))
    except Exception:
        asset = None
    if asset is None:
        asset = _asset_from_uploaded_resource(conn, user_id, asset_id, req["title"], source)
    category = (req["category"] or "").strip()
    if not category:
        category = asset["category"]
    if category not in _VALID_CATEGORIES:
        raise AppError(400, "不支持的资产业务分类")
    folder_id = _resolve_folder_id(conn, project_id, req["folderId"])
    if _linked(conn, project_id, asset["id"]):
        return asset_summary(conn, user_id, project_id, asset)
    now, _ = _now_pair()
    asset["category"] = category
    if not asset["status"]:
        asset["status"] = "confirmed"
    versions = _rows(conn, "SELECT * FROM asset_versions WHERE asset_id = ? ORDER BY version DESC",
                     (asset["id"],))
    initial_version = None
    if not versions:
        initial_version = {"id": _new_id(), "asset_id": asset["id"], "version": 1,
                           "status": asset["status"], "definition_json": "{}", "prompt": "", "note": "",
                           "created_at": now, "updated_at": now}
        asset["primary_version_id"] = initial_version["id"]
    asset["updated_at"] = now
    position = _next_asset_position(conn, project_id, folder_id)
    link_id = _new_id()
    created = False
    with _tx(conn):
        _active(conn, user_id, project_id)
        if folder_id.strip():
            _first(conn, "SELECT * FROM project_asset_folders WHERE id = ? AND project_id = ? LIMIT 1",
                   (folder_id, project_id))
        conn.execute("INSERT OR IGNORE INTO assets (id, user_id, folder_id, kind, category, status, "
                     "primary_version_id, title, payload_json, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (asset["id"], user_id, "", asset["kind"], asset["category"], asset["status"],
                      asset["primary_version_id"], asset["title"], asset["payload_json"],
                      asset["created_at"], asset["updated_at"]))
        cur = conn.execute("INSERT OR IGNORE INTO project_asset_links (id, project_id, asset_id, "
                           "folder_id, position, created_at) VALUES (?,?,?,?,?,?)",
                           (link_id, project_id, asset["id"], folder_id, position, now))
        if cur.rowcount != 0:
            created = True
            if initial_version is not None:
                conn.execute("INSERT INTO asset_versions (id, asset_id, version, status, definition_json, "
                             "prompt, note, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                             (initial_version["id"], asset["id"], 1, initial_version["status"], "{}",
                              "", "", now, now))
            cur = conn.execute("UPDATE assets SET category = ?, status = ?, primary_version_id = ?, "
                               "updated_at = ? WHERE id = ? AND user_id = ?",
                               (asset["category"], asset["status"], asset["primary_version_id"],
                                asset["updated_at"], asset["id"], user_id))
            if cur.rowcount != 1:
                from ..projects import NotFound
                raise NotFound()
            bump_now = _db_now()
            conn.execute("UPDATE projects SET revision = revision + 1, updated_at = ? WHERE id = ?",
                         (bump_now, project_id))
    if not created:
        current = _asset_row(conn, user_id, asset["id"])
        return asset_summary(conn, user_id, project_id, current)
    return asset_summary(conn, user_id, project_id, asset)


def _canvas_references_character(payload_json, asset_id):
    payload = json.loads(payload_json or "")
    nodes = payload.get("nodes") if isinstance(payload, dict) else None
    if not isinstance(nodes, list):
        return False
    for node in nodes:
        metadata = node.get("metadata") if isinstance(node, dict) else None
        if isinstance(metadata, dict) and metadata.get("workflowKind") == "character" \
                and metadata.get("characterAssetId") == asset_id:
            return True
    return False


def unlink_project_asset(conn, user_id, project_id, asset_id):
    _active(conn, user_id, project_id)
    asset = _asset_row(conn, user_id, asset_id)
    if asset["category"] == "character":
        canvases = _rows(conn, "SELECT id, title, payload_json, revision FROM canvas_projects "
                               "WHERE user_id = ? AND project_id = ?", (user_id, project_id))
        for canvas in canvases:
            try:
                referenced = _canvas_references_character(canvas["payload_json"], asset_id)
            except ValueError:
                raise AppError(400, "画布数据格式错误，无法确认角色引用")
            if referenced:
                raise AppError(400, "角色仍被项目画布引用，请先删除对应角色卡节点")
    with _tx(conn):
        _active(conn, user_id, project_id)
        references = conn.execute(
            "SELECT COUNT(*) FROM shot_asset_references "
            "JOIN shots ON shots.id = shot_asset_references.shot_id "
            "JOIN asset_versions ON asset_versions.id = shot_asset_references.asset_version_id "
            "WHERE shots.project_id = ? AND asset_versions.asset_id = ?",
            (project_id, asset_id)).fetchone()[0]
        if references > 0:
            raise AppError(400, "素材仍被项目镜头引用，请先解除镜头用途")
        cur = conn.execute("DELETE FROM project_asset_links WHERE project_id = ? AND asset_id = ?",
                           (project_id, asset_id))
        if cur.rowcount != 1:
            raise NotFound()
        _bump(conn, project_id, _db_now())


def update_project_asset(conn, user_id, project_id, asset_id, req):
    project = _active(conn, user_id, project_id)
    asset = dict(_asset_row(conn, user_id, (asset_id or "").strip()))
    if not _linked(conn, project_id, asset["id"]):
        raise AppError(400, "素材尚未加入当前项目")
    if req["category"] is not None and req["folderId"] is not None:
        raise AppError(400, "一次只能修改素材分类或所在文件夹")
    if req["category"] is not None:
        category = (req["category"] or "").strip()
        if category not in _VALID_CATEGORIES:
            raise AppError(400, "不支持的资产业务分类")
        asset["category"] = category
        now, _ = _now_pair()
        asset["updated_at"] = now
        with _tx(conn):
            _active(conn, user_id, project_id)
            if not _linked(conn, project_id, asset["id"]):
                from ..projects import NotFound
                raise NotFound()
            cur = conn.execute("UPDATE assets SET category = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                               (category, now, asset["id"], user_id))
            if cur.rowcount != 1:
                from ..projects import NotFound
                raise NotFound()
            _bump_cas(conn, project_id, project["revision"], now)
    elif req["folderId"] is not None:
        folder_id = _resolve_folder_id(conn, project_id, req["folderId"])
        position = _next_asset_position(conn, project_id, folder_id)
        with _tx(conn):
            _active(conn, user_id, project_id)
            if folder_id:
                _first(conn, "SELECT * FROM project_asset_folders WHERE id = ? AND project_id = ? LIMIT 1",
                       (folder_id, project_id))
            cur = conn.execute("UPDATE project_asset_links SET folder_id = ?, position = ? "
                               "WHERE project_id = ? AND asset_id = ?",
                               (folder_id, position, project_id, asset["id"]))
            if cur.rowcount != 1:
                from ..projects import NotFound
                raise NotFound()
            _bump(conn, project_id, _db_now())
    else:
        raise AppError(400, "没有可更新的素材字段")
    return asset_summary(conn, user_id, project_id, asset)


def create_project_asset_version(conn, user_id, project_id, asset_id, req):
    _active(conn, user_id, project_id)
    asset = dict(_asset_row(conn, user_id, asset_id))
    definition = (req["definitionJson"] or "").strip()
    if not definition:
        definition = "{}"
    try:
        json.loads(definition)
    except ValueError:
        raise AppError(400, "资产版本设定必须是有效 JSON")
    now, _ = _now_pair()
    version = {"id": _new_id(), "asset_id": asset_id, "version": 0, "status": "draft",
               "definition_json": definition, "prompt": (req["prompt"] or "").strip(),
               "note": (req["note"] or "").strip(), "created_at": now, "updated_at": now}
    asset["updated_at"] = now
    with _tx(conn):
        _active(conn, user_id, project_id)
        if not _linked(conn, project_id, asset["id"]):
            raise AppError(400, "素材尚未加入当前项目")
        max_version = conn.execute("SELECT COALESCE(MAX(version), 0) FROM asset_versions WHERE asset_id = ?",
                                   (asset["id"],)).fetchone()[0]
        version["version"] = max_version + 1
        conn.execute("INSERT INTO asset_versions (id, asset_id, version, status, definition_json, "
                     "prompt, note, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (version["id"], asset_id, version["version"], "draft", definition,
                      version["prompt"], version["note"], now, now))
        cur = conn.execute("UPDATE assets SET primary_version_id = ?, status = ?, updated_at = ? "
                           "WHERE id = ? AND user_id = ?",
                           (version["id"], "draft", now, asset["id"], user_id))
        if cur.rowcount != 1:
            raise AppError(400, "素材尚未加入当前项目")
        _bump(conn, project_id, now)
    return _version_json(version)