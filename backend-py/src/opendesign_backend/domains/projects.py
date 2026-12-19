"""项目身份域：目录/内置音色/项目 CRUD/章节/画布关联/core/overview。

项目详情（project_detail）与 unit workspace 属跨域读（tasks/assets），留 B4c-3。
"""
import html as _html
import json
import re
import uuid
from datetime import datetime

from ..kernel.json_wire import canonical_json as _canonical_json
from ..kernel.errors import AppError, type_label, value_type_name as _value_type_name
from ..kernel.timestamps import format_ts, parse_ts
from .library import bind_struct
from ..runtime.dbutil import _db_now, _new_id, _tx

ARCHIVED_MSG = "项目已归档，不能修改短剧生产数据"
REVISION_CONFLICT_MSG = "项目已被其他操作更新，请重新加载后再保存"
CANVAS_CONFLICT_MSG = "画布已被其他操作更新，无法完成项目关联"
PAYLOAD_BAD_MSG = "画布数据格式错误，无法更新项目关系"
ACTIVE_TASKS_MSG = "项目仍有进行中的生成任务，请等待任务完成或取消后再删除"

_WORKFLOW_KEY = "short-drama-production"
_WORKFLOW_VERSION = 2
_WORKFLOW_STEPS = (
    ("story", "剧情与章节"), ("assets", "资产拆分"), ("storyboard", "分镜脚本"),
    ("previz", "黑白动作预演"), ("video", "视频生成"), ("delivery", "交付与打包"),
)
_BUILTIN_VOICES = ("alloy", "ash", "ballad", "coral", "echo", "fable", "nova",
                   "onyx", "sage", "shimmer", "verse", "marin", "cedar")
_TAG_PATTERN = re.compile(r"<[^>]+>")
_INT64_MAX = (1 << 63) - 1


class NotFound(Exception):
    """记录不存在；对外投影成 404 还是 500 由各路由自行决定。"""


# ---- 行读取与序列化 ----

def _rows(conn, sql, params=()):
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _first(conn, sql, params=()):
    rows = _rows(conn, sql, params)
    if not rows:
        raise NotFound()
    return rows[0]


def _ts(raw):
    return format_ts(parse_ts(raw))


def _now_pair():
    dt = datetime.now().astimezone()
    off = dt.strftime("%z")
    return f"{dt:%Y-%m-%d %H:%M:%S.%f}{off[:3]}:{off[3:]}", format_ts(dt)


def project_json(row):
    out = {"id": row["id"], "userId": row["user_id"], "name": row["name"] or "",
           "type": row["type"] or "", "aspectRatio": row["aspect_ratio"] or "",
           "sourceType": row["source_type"] or "", "description": row["description"] or ""}
    if row.get("folder_id"):
        out["folderId"] = row["folder_id"]
    if row.get("cover_resource_id"):
        out["coverResourceId"] = row["cover_resource_id"]
    out["stylePresetId"] = row["style_preset_id"] or ""
    out["styleProfileJson"] = row["style_profile_json"] or ""
    if row.get("default_image_model"):
        out["defaultImageModel"] = row["default_image_model"]
    if row.get("default_video_model"):
        out["defaultVideoModel"] = row["default_video_model"]
    out["status"] = row["status"]
    out["revision"] = row["revision"] or 0
    out["createdAt"] = _ts(row["created_at"])
    out["updatedAt"] = _ts(row["updated_at"])
    return out


def unit_json(row):
    out = {"id": row["id"], "projectId": row["project_id"]}
    if row.get("parent_id"):
        out["parentId"] = row["parent_id"]
    out["kind"] = row["kind"]
    out["title"] = row["title"] or ""
    out["sourceText"] = row.get("source_text") or ""
    out["wordCount"] = row["word_count"] or 0
    out["status"] = row["status"]
    out["position"] = row["position"] or 0
    out["createdAt"] = _ts(row["created_at"])
    out["updatedAt"] = _ts(row["updated_at"])
    return out


def folder_json(row):
    out = {"id": row["id"], "userId": row["user_id"]}
    if row.get("parent_id"):
        out["parentId"] = row["parent_id"]
    out["name"] = row["name"] or ""
    out["createdAt"] = _ts(row["created_at"])
    out["updatedAt"] = _ts(row["updated_at"])
    return out


def canvas_json(row):
    out = {"id": row["id"], "userId": row["user_id"]}
    if row.get("project_id"):
        out["projectId"] = row["project_id"]
    if row.get("library_folder_id"):
        out["libraryFolderId"] = row["library_folder_id"]
    out["title"] = row["title"] or ""
    out["payloadJson"] = row.get("payload_json") or ""
    out["revision"] = row.get("revision") or 0
    out["createdAt"] = _ts(row["created_at"])
    out["updatedAt"] = _ts(row["updated_at"])
    return out


def link_json(row):
    return {"id": row["id"], "projectId": row["project_id"], "canvasId": row["canvas_id"],
            "unitId": row["unit_id"], "role": row["role"] or "", "createdAt": _ts(row["created_at"])}


def _voice_json(row):
    compatible = []
    try:
        parsed = json.loads(row["compatible_models_json"] or "")
        if parsed is None:
            compatible = None
        elif isinstance(parsed, list) and all(isinstance(item, str) for item in parsed):
            compatible = parsed
    except ValueError:
        pass
    out = {"id": row["id"], "name": row["name"] or "", "provider": row["provider"] or "",
           "voiceKey": row["voice_key"] or "", "language": row["language"] or "",
           "timbre": row["timbre"] or ""}
    if row.get("sample_resource_id"):
        out["sampleResourceId"] = row["sample_resource_id"]
    out["compatibleModels"] = compatible
    out["status"] = row["status"]
    return out


# ---- 守卫与修订号 ----

def _owned(conn, user_id, project_id):
    return _first(conn, "SELECT * FROM projects WHERE id = ? AND user_id = ? LIMIT 1",
                  (project_id, user_id))


def _active(conn, user_id, project_id):
    row = _owned(conn, user_id, project_id)
    if row["status"] == "archived":
        raise AppError(400, ARCHIVED_MSG)
    return row


def _bump(conn, project_id, now):
    cur = conn.execute("UPDATE projects SET revision = revision + 1, updated_at = ? WHERE id = ?",
                       (now, project_id))
    if cur.rowcount != 1:
        raise NotFound()


def _bump_cas(conn, project_id, expected, now):
    cur = conn.execute(
        "UPDATE projects SET revision = ?, updated_at = ? WHERE id = ? AND revision = ?",
        (expected + 1, now, project_id, expected))
    if cur.rowcount != 1:
        raise AppError(409, REVISION_CONFLICT_MSG)


def _unit_row(conn, project_id, unit_id):
    return _first(conn, "SELECT * FROM project_units WHERE id = ? AND project_id = ? LIMIT 1",
                  (unit_id, project_id))


def _canvas_row(conn, user_id, canvas_id):
    return _first(conn, "SELECT * FROM canvas_projects WHERE id = ? AND user_id = ? LIMIT 1",
                  (canvas_id, user_id))


# ---- 画风配置校验 ----

def _style_unmarshal_error():
    return AppError(400, "项目画风资产配置不是合法 JSON")


def _style_str(doc, key):
    value = doc.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _style_unmarshal_error()
    return value


def _style_str_list(doc, key):
    value = doc.get(key)
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise _style_unmarshal_error()
    return value


def _style_int(doc, key):
    value = doc.get(key)
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int):
        raise _style_unmarshal_error()
    return value


def _style_number_or_none(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _style_unmarshal_error()
    return value


def _non_empty(values):
    return [item.strip() for item in values if item.strip()]


def _validate_style_asset(asset):
    if not isinstance(asset, dict):
        raise _style_unmarshal_error()
    text_fields = ("id", "kind", "provider", "title", "sourceId", "sourceUrl", "model",
                   "version", "promptFragment", "status")
    for key in text_fields:
        _style_str(asset, key)
    enabled = asset.get("enabled")
    if enabled is not None and not isinstance(enabled, bool):
        raise _style_unmarshal_error()
    for key in ("baseModels", "triggerWords", "referenceUrls", "referenceResourceIds"):
        _style_str_list(asset, key)
    _style_number_or_none(asset.get("weight"))
    parameters = asset.get("parameters")
    if parameters is not None:
        if not isinstance(parameters, dict):
            raise _style_unmarshal_error()
        _style_str(parameters, "sampler")
        _style_str(parameters, "size")
        steps = parameters.get("steps")
        if steps is not None and (isinstance(steps, bool) or not isinstance(steps, int)):
            raise _style_unmarshal_error()
        _style_number_or_none(parameters.get("cfg"))
    license_value = asset.get("license")
    if license_value is not None:
        if not isinstance(license_value, dict):
            raise _style_unmarshal_error()
        commercial = license_value.get("commercial")
        if commercial is not None and not isinstance(commercial, bool):
            raise _style_unmarshal_error()
        for key in ("note", "source", "capturedAt"):
            _style_str(license_value, key)


def validate_style_profile_json(value):
    trimmed = (value or "").strip()
    if trimmed == "":
        return ""
    if len(trimmed.encode("utf-8")) > 256 * 1024:
        raise AppError(400, "项目画风资产配置过大")
    try:
        doc = json.loads(trimmed)
    except ValueError:
        raise _style_unmarshal_error() from None
    if doc is None:
        doc = {}
    if not isinstance(doc, dict):
        raise _style_unmarshal_error()
    schema_version = _style_int(doc, "schemaVersion")
    preset_id = _style_str(doc, "presetId")
    title = _style_str(doc, "title")
    prompt = _style_str(doc, "prompt")
    revision = _style_int(doc, "revision")
    for key in ("description", "negativePrompt", "coverUrl", "sourceProfileId",
                "executionPolicy", "source"):
        _style_str(doc, key)
    _style_str_list(doc, "tags")
    selection = doc.get("selection")
    if selection is not None:
        if not isinstance(selection, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in selection.items()):
            raise _style_unmarshal_error()
    assets = doc.get("assets")
    if assets is not None:
        if not isinstance(assets, list):
            raise _style_unmarshal_error()
        for asset in assets:
            _validate_style_asset(asset)
    if schema_version != 1 or not preset_id.strip() or not title.strip() or not prompt.strip() or revision < 1:
        raise AppError(400, "项目画风资产配置缺少必要字段")
    if assets is None:
        raise AppError(400, "项目画风资产配置缺少 assets 数组")
    if len(assets) > 20:
        raise AppError(400, "项目画风执行资产最多绑定 20 个")
    execution_policy = _style_str(doc, "executionPolicy")
    if execution_policy not in ("", "compatible-fallback", "strict-assets"):
        raise AppError(400, "项目画风执行策略不支持")
    if _style_str(doc, "source") not in ("builtin", "user", "external"):
        raise AppError(400, "项目画风来源不支持")
    selection = selection or {}
    if len(selection) > 20:
        raise AppError(400, "项目画风辅助标注最多 20 项")
    for key, item in selection.items():
        if not key.strip() or len(key) > 64 or len(item) > 200:
            raise AppError(400, "项目画风辅助标注格式无效")
    asset_ids = set()
    for asset in assets:
        asset_id = _style_str(asset, "id")
        kind = _style_str(asset, "kind")
        status = _style_str(asset, "status")
        if (not asset_id.strip() or not _style_str(asset, "title").strip()
                or not _style_str(asset, "provider").strip()
                or kind not in ("lora", "template", "reference", "prompt")
                or status not in ("draft", "validated", "unavailable")):
            raise AppError(400, "项目画风执行资产字段不完整")
        if asset_id in asset_ids:
            raise AppError(400, "项目画风执行资产 ID 不能重复")
        asset_ids.add(asset_id)
        weight = asset.get("weight")
        if weight is not None and (weight < 0 or weight > 2):
            raise AppError(400, "LoRA 权重必须在 0 到 2 之间")
        if len(asset.get("baseModels") or []) > 20:
            raise AppError(400, "单个画风资产最多声明 20 个兼容模型")
        if (len(asset.get("triggerWords") or []) > 50 or len(asset.get("referenceUrls") or []) > 20
                or len(asset.get("referenceResourceIds") or []) > 20):
            raise AppError(400, "项目画风执行资产的触发词或参考图数量过多")
        parameters = asset.get("parameters")
        if parameters is not None:
            steps = parameters.get("steps")
            if steps is not None and (steps < 1 or steps > 200):
                raise AppError(400, "画风资产 Steps 必须在 1 到 200 之间")
            cfg = parameters.get("cfg")
            if cfg is not None and (cfg < 0 or cfg > 50):
                raise AppError(400, "画风资产 CFG 必须在 0 到 50 之间")
        if status == "validated":
            if kind == "lora":
                if not _style_str(asset, "sourceId").strip() and not _style_str(asset, "sourceUrl").strip():
                    raise AppError(400, "已验证的 LoRA 必须填写来源资产 ID 或 URL")
            elif kind in ("template", "prompt"):
                if not _style_str(asset, "promptFragment").strip() and not _non_empty(asset.get("triggerWords") or []):
                    raise AppError(400, "已验证的模板或提示词模块必须填写提示词内容")
            elif kind == "reference":
                if not _non_empty(asset.get("referenceUrls") or []) and not _non_empty(asset.get("referenceResourceIds") or []):
                    raise AppError(400, "已验证的参考图组必须绑定参考图")
    return trimmed


def validate_style_profile_preset(preset_id, profile_json):
    if not (profile_json or "").strip():
        return
    try:
        doc = json.loads(profile_json)
    except ValueError:
        raise AppError(400, "项目画风资产配置解析失败") from None
    if doc is None:
        doc = {}
    if not isinstance(doc, dict):
        raise AppError(400, "项目画风资产配置解析失败")
    doc_preset = doc.get("presetId")
    if doc_preset is None:
        doc_preset = ""
    if not isinstance(doc_preset, str):
        raise AppError(400, "项目画风资产配置解析失败")
    if not (preset_id or "").strip() or doc_preset.strip() != preset_id.strip():
        raise AppError(400, "项目画风预设与结构化快照不一致")


def _normalize_model(value):
    model_ref = (value or "").strip()
    if len(model_ref.encode("utf-8")) > 500:
        raise AppError(400, "项目默认模型标识过长")
    return model_ref


def word_count(source_text):
    plain = _TAG_PATTERN.sub("", source_text or "")
    return len(_html.unescape(plain).strip())


# ---- 内置工作流模板与音色 ----

def _ensure_builtin_template(conn):
    found = _rows(conn, "SELECT id FROM workflow_template_versions WHERE template_key = ? AND version = ? LIMIT 1",
                  (_WORKFLOW_KEY, _WORKFLOW_VERSION))
    if found:
        return
    definition = _canonical_json({"scope": ["project", "unit"],
                              "steps": [{"key": key, "name": name} for key, name in _WORKFLOW_STEPS]})
    conn.execute("INSERT INTO workflow_template_versions (id, template_key, name, version, definition_json, created_at) "
                 "VALUES (?, ?, ?, ?, ?, ?)",
                 (_new_id(), _WORKFLOW_KEY, "短剧分镜工作流", _WORKFLOW_VERSION, definition, _db_now()))


def _workflow_template(conn):
    return _first(conn, "SELECT * FROM workflow_template_versions WHERE template_key = ? AND version = ? LIMIT 1",
                  (_WORKFLOW_KEY, _WORKFLOW_VERSION))


def list_voice_profiles(conn, user_id):
    now = _db_now()
    seeds = [(_new_id(), user_id, key[:1].upper() + key[1:], "openai_compatible", key,
              "多语言", "", "", "[]", "active", now, now) for key in _BUILTIN_VOICES]
    with _tx(conn):
        conn.executemany(
            "INSERT OR IGNORE INTO voice_profiles (id, user_id, name, provider, voice_key, language, "
            "timbre, sample_resource_id, compatible_models_json, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", seeds)
    stored = _rows(conn, "SELECT * FROM voice_profiles WHERE user_id = ? AND status = 'active' "
                         "ORDER BY created_at ASC", (user_id,))
    return [_voice_json(row) for row in stored]


# ---- 项目目录 ----

def list_project_folders(conn, user_id):
    rows = _rows(conn, "SELECT * FROM project_folders WHERE user_id = ? ORDER BY created_at ASC", (user_id,))
    return [folder_json(row) for row in rows]


def create_project_folder(conn, user_id, name, parent_id):
    name = (name or "").strip()
    if not name:
        raise AppError(400, "文件夹名称不能为空")
    parent_id = (parent_id or "").strip()
    if parent_id:
        _first(conn, "SELECT * FROM project_folders WHERE id = ? AND user_id = ? LIMIT 1", (parent_id, user_id))
    now = _db_now()
    folder = {"id": _new_id(), "user_id": user_id, "parent_id": parent_id, "name": name,
              "created_at": now, "updated_at": now}
    with _tx(conn):
        if parent_id:
            _first(conn, "SELECT * FROM project_folders WHERE id = ? AND user_id = ? LIMIT 1", (parent_id, user_id))
        conn.execute("INSERT INTO project_folders (id, user_id, parent_id, name, created_at, updated_at) "
                     "VALUES (?, ?, ?, ?, ?, ?)",
                     (folder["id"], user_id, parent_id, name, now, now))
    return folder_json(folder)


# ---- 项目列表 ----

_UNIT_SUMMARY_SELECT = ("SELECT id, project_id, kind, title, word_count, status, position, created_at, updated_at "
                        "FROM project_units WHERE project_id = ? ORDER BY position ASC, created_at ASC")
_CANVAS_SUMMARY_SELECT = ("SELECT id, user_id, project_id, title, revision, created_at, updated_at "
                          "FROM canvas_projects WHERE user_id = ? AND project_id = ? ORDER BY updated_at DESC")


def _summarize(conn, user_id, rows):
    result = []
    for row in rows:
        if not row["id"] or (row["revision"] or 0) < 1:
            raise RuntimeError("项目缺少有效的本地修订版本")
        units = _rows(conn, _UNIT_SUMMARY_SELECT, (row["id"],))
        canvases = _rows(conn, _CANVAS_SUMMARY_SELECT, (user_id, row["id"]))
        asset_count = conn.execute("SELECT COUNT(*) FROM project_asset_links WHERE project_id = ?",
                                   (row["id"],)).fetchone()[0]
        completed = sum(1 for unit in units if unit["status"] == "completed")
        result.append({"project": project_json(row), "canvasCount": len(canvases),
                       "assetCount": asset_count, "unitCount": len(units),
                       "completedUnitCount": completed})
    return result


def list_projects(conn, user_id):
    rows = _rows(conn, "SELECT * FROM projects WHERE user_id = ? ORDER BY updated_at DESC", (user_id,))
    return _summarize(conn, user_id, rows)


def list_projects_page(conn, user_id, page, page_size):
    total = conn.execute("SELECT COUNT(*) FROM projects WHERE user_id = ?", (user_id,)).fetchone()[0]
    rows = _rows(conn, "SELECT * FROM projects WHERE user_id = ? ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                 (user_id, page_size, (page - 1) * page_size))
    return {"projects": _summarize(conn, user_id, rows), "page": page, "pageSize": page_size,
            "total": total, "hasMore": page * page_size < total}


# ---- 项目创建/更新/复制/移动/删除 ----

def create_project(conn, user_id, req):
    _ensure_builtin_template(conn)
    name = (req["name"] or "").strip()
    if not name:
        raise AppError(400, "项目名称不能为空")
    project_type = (req["type"] or "").strip() or "short-drama"
    aspect_ratio = (req["aspectRatio"] or "").strip() or "9:16"
    source_type = (req["sourceType"] or "").strip() or "blank"
    style_profile_json = validate_style_profile_json(req["styleProfileJson"])
    style_preset_id = (req["stylePresetId"] or "").strip()
    validate_style_profile_preset(style_preset_id, style_profile_json)
    default_image_model = _normalize_model(req["defaultImageModel"])
    default_video_model = _normalize_model(req["defaultVideoModel"])
    template = _workflow_template(conn)
    project_id = _new_id()
    now, _ = _now_pair()
    instance_id = _new_id()
    with _tx(conn):
        conn.execute(
            "INSERT INTO projects (id, user_id, name, type, aspect_ratio, source_type, description, "
            "folder_id, cover_resource_id, style_preset_id, style_profile_json, default_image_model, "
            "default_video_model, status, revision, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (project_id, user_id, name, project_type, aspect_ratio, source_type,
             (req["description"] or "").strip(), "", "", style_preset_id, style_profile_json,
             default_image_model, default_video_model, "active", 1, now, now))
        conn.execute(
            "INSERT INTO workflow_instances (id, project_id, unit_id, template_version_id, scope, status, "
            "revision, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (instance_id, project_id, "", template["id"], "project", "active", 1, now, now))
        conn.executemany(
            "INSERT INTO workflow_step_instances (id, workflow_instance_id, step_key, name, position, status, "
            "input_json, output_json, error, started_at, completed_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(_new_id(), instance_id, key, step_name, index,
              "ready" if index == 0 else "pending", "{}", "{}", "", None, None, now, now)
             for index, (key, step_name) in enumerate(_WORKFLOW_STEPS)])
        _bump(conn, project_id, _db_now())
    row = _owned(conn, user_id, project_id)
    return project_json(row)


def update_project(conn, user_id, project_id, req):
    row = _owned(conn, user_id, project_id)
    item = dict(row)
    for key, column in (("name", "name"), ("type", "type"), ("aspectRatio", "aspect_ratio"),
                        ("sourceType", "source_type")):
        value = (req[key] or "").strip()
        if value:
            item[column] = value
    if req["description"] is not None:
        item["description"] = req["description"].strip()
    if req["coverResourceId"] is not None:
        cover_id = req["coverResourceId"].strip()
        if cover_id:
            try:
                resource = _first(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                                  (cover_id, user_id))
            except NotFound:
                raise AppError(400, "项目主图不存在或不属于当前用户") from None
            if resource["status"] != "ready" or resource["kind"] != "image":
                raise AppError(400, "项目主图必须是已就绪的图片资源")
        item["cover_resource_id"] = cover_id
    if req["stylePresetId"] is not None:
        item["style_preset_id"] = req["stylePresetId"].strip()
    if req["styleProfileJson"] is not None:
        item["style_profile_json"] = validate_style_profile_json(req["styleProfileJson"])
    if req["defaultImageModel"] is not None:
        item["default_image_model"] = _normalize_model(req["defaultImageModel"])
    if req["defaultVideoModel"] is not None:
        item["default_video_model"] = _normalize_model(req["defaultVideoModel"])
    validate_style_profile_preset(item["style_preset_id"] or "", item["style_profile_json"] or "")
    status = (req["status"] or "").strip()
    if status:
        if status not in ("active", "archived"):
            raise AppError(400, "不支持的项目状态")
        item["status"] = status
    expected = item["revision"] or 0
    now, _ = _now_pair()
    with _tx(conn):
        current = _owned(conn, user_id, project_id)
        if (current["revision"] or 0) != expected:
            raise AppError(409, REVISION_CONFLICT_MSG)
        cur = conn.execute(
            "UPDATE projects SET name = ?, type = ?, aspect_ratio = ?, source_type = ?, description = ?, "
            "cover_resource_id = ?, style_preset_id = ?, style_profile_json = ?, default_image_model = ?, "
            "default_video_model = ?, status = ?, revision = ?, updated_at = ? "
            "WHERE id = ? AND user_id = ? AND revision = ?",
            (item["name"], item["type"], item["aspect_ratio"], item["source_type"], item["description"],
             item["cover_resource_id"], item["style_preset_id"], item["style_profile_json"],
             item["default_image_model"], item["default_video_model"], item["status"],
             expected + 1, now, project_id, user_id, expected))
        if cur.rowcount != 1:
            raise AppError(409, REVISION_CONFLICT_MSG)
    item["revision"] = expected + 1
    item["updated_at"] = now
    return project_json(item)


def duplicate_project(conn, user_id, project_id):
    source = _owned(conn, user_id, project_id)
    now, _ = _now_pair()
    clone = dict(source)
    clone["id"] = _new_id()
    clone["name"] = (source["name"] or "").strip() + " 副本"
    clone["status"] = "active"
    clone["revision"] = 1
    clone["created_at"] = now
    clone["updated_at"] = now
    with _tx(conn):
        units = _rows(conn, "SELECT * FROM project_units WHERE project_id = ?", (project_id,))
        conn.execute(
            "INSERT INTO projects (id, user_id, name, type, aspect_ratio, source_type, description, "
            "folder_id, cover_resource_id, style_preset_id, style_profile_json, default_image_model, "
            "default_video_model, status, revision, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (clone["id"], user_id, clone["name"], clone["type"], clone["aspect_ratio"], clone["source_type"],
             clone["description"], clone["folder_id"], clone["cover_resource_id"], clone["style_preset_id"],
             clone["style_profile_json"], clone["default_image_model"], clone["default_video_model"],
             "active", 1, now, now))
        id_map = {unit["id"]: str(uuid.uuid4()) for unit in units}
        for unit in units:
            conn.execute(
                "INSERT INTO project_units (id, project_id, parent_id, kind, title, source_text, word_count, "
                "status, position, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (id_map[unit["id"]], clone["id"], id_map.get(unit["parent_id"] or "", ""),
                 unit["kind"], unit["title"], unit["source_text"], unit["word_count"], unit["status"],
                 unit["position"], unit["created_at"], unit["updated_at"]))
    return project_json(clone)


def move_project_to_folder(conn, user_id, project_id, folder_id):
    _owned(conn, user_id, project_id)
    folder_id = (folder_id or "").strip()
    now, _ = _now_pair()
    with _tx(conn):
        current = _owned(conn, user_id, project_id)
        if folder_id:
            _first(conn, "SELECT * FROM project_folders WHERE id = ? AND user_id = ? LIMIT 1",
                   (folder_id, user_id))
        cur = conn.execute(
            "UPDATE projects SET folder_id = ?, revision = ?, updated_at = ? "
            "WHERE id = ? AND user_id = ? AND revision = ?",
            (folder_id, (current["revision"] or 0) + 1, now, project_id, user_id, current["revision"]))
        if cur.rowcount != 1:
            raise AppError(409, REVISION_CONFLICT_MSG)


def _rewrite_canvas_payload(payload_json, project_id, updated_at, assign):
    text = (payload_json or "").strip()
    if text == "":
        payload = {}
    else:
        try:
            payload = json.loads(text, parse_int=float, parse_float=float)
        except ValueError:
            raise AppError(400, PAYLOAD_BAD_MSG) from None
        if payload is None:
            # 载荷是 JSON null：属未预期的内部故障，按 500 类抛出而不是当参数错误回 400。
            raise RuntimeError("assignment to entry in nil map")
        if not isinstance(payload, dict):
            raise AppError(400, PAYLOAD_BAD_MSG)
    if assign:
        payload["projectId"] = project_id
    else:
        payload.pop("projectId", None)
    payload["updatedAt"] = updated_at
    return _canonical_json(payload)


def _active_task_count(conn, user_id, scope_ids):
    if not scope_ids:
        return 0
    marks = ",".join("?" for _ in scope_ids)
    return conn.execute(
        f"SELECT COUNT(*) FROM tasks WHERE user_id = ? AND project_id IN ({marks}) "
        "AND status IN ('queued', 'running')", (user_id, *scope_ids)).fetchone()[0]


def delete_project(conn, user_id, project_id):
    _owned(conn, user_id, project_id)
    canvases = _rows(conn, "SELECT id, title, payload_json, revision FROM canvas_projects "
                           "WHERE user_id = ? AND project_id = ?", (user_id, project_id))
    now, rfc = _now_pair()
    scope_ids = [project_id]
    updates = []
    for canvas in canvases:
        payload = _rewrite_canvas_payload(canvas["payload_json"], "", rfc, False)
        updates.append((canvas["id"], payload, canvas["revision"]))
        scope_ids.append(canvas["id"])
    if _active_task_count(conn, user_id, scope_ids) > 0:
        raise AppError(400, ACTIVE_TASKS_MSG)
    with _tx(conn):
        canvas_ids = [row[0] for row in conn.execute(
            "SELECT id FROM canvas_projects WHERE user_id = ? AND project_id = ?",
            (user_id, project_id)).fetchall()]
        if _active_task_count(conn, user_id, [project_id, *canvas_ids]) > 0:
            raise AppError(400, ACTIVE_TASKS_MSG)
        conn.execute("DELETE FROM canvas_unit_links WHERE project_id = ?", (project_id,))
        for canvas_id, payload, revision in updates:
            cur = conn.execute(
                "UPDATE canvas_projects SET project_id = '', payload_json = ?, updated_at = ?, revision = ? "
                "WHERE id = ? AND user_id = ? AND project_id = ? AND revision = ?",
                (payload, now, (revision or 0) + 1, canvas_id, user_id, project_id, revision))
            if cur.rowcount != 1:
                raise NotFound()
        remaining = conn.execute("SELECT COUNT(*) FROM canvas_projects WHERE user_id = ? AND project_id = ?",
                                 (user_id, project_id)).fetchone()[0]
        if remaining != 0:
            raise RuntimeError(f"项目删除时仍有 {remaining} 个画布关联未处理")
        _delete_project_children(conn, project_id)
        conn.execute("DELETE FROM projects WHERE id = ? AND user_id = ?", (project_id, user_id))


def _delete_project_children(conn, project_id):
    conn.execute("DELETE FROM production_task_links WHERE project_id = ?", (project_id,))
    conn.execute("DELETE FROM shot_artifacts WHERE project_id = ?", (project_id,))
    conn.execute("DELETE FROM shot_revisions WHERE shot_id IN (SELECT id FROM shots WHERE project_id = ?)",
                 (project_id,))
    conn.execute("DELETE FROM shot_asset_references WHERE shot_id IN (SELECT id FROM shots WHERE project_id = ?)",
                 (project_id,))
    conn.execute("DELETE FROM shots WHERE project_id = ?", (project_id,))
    conn.execute("DELETE FROM workflow_step_tasks WHERE workflow_step_id IN "
                 "(SELECT id FROM workflow_step_instances WHERE workflow_instance_id IN "
                 "(SELECT id FROM workflow_instances WHERE project_id = ?))", (project_id,))
    conn.execute("DELETE FROM workflow_step_instances WHERE workflow_instance_id IN "
                 "(SELECT id FROM workflow_instances WHERE project_id = ?)", (project_id,))
    conn.execute("DELETE FROM workflow_instances WHERE project_id = ?", (project_id,))
    conn.execute("DELETE FROM project_asset_links WHERE project_id = ?", (project_id,))
    conn.execute("DELETE FROM project_asset_folders WHERE project_id = ?", (project_id,))
    conn.execute("DELETE FROM project_asset_candidates WHERE project_id = ?", (project_id,))
    conn.execute("DELETE FROM project_units WHERE project_id = ?", (project_id,))


# ---- 章节 ----

def _new_unit(project_id, req, position, now):
    kind = (req["kind"] or "").strip() or "chapter"
    if kind not in ("chapter", "episode"):
        raise AppError(400, "不支持的项目单元类型")
    title = (req["title"] or "").strip()
    if not title:
        raise AppError(400, "章节标题不能为空")
    if position < 0:
        position = 0
    source_text = req["sourceText"] or ""
    return {"id": _new_id(), "project_id": project_id, "parent_id": "", "kind": kind, "title": title,
            "source_text": source_text, "word_count": word_count(source_text), "status": "draft",
            "position": position, "created_at": now, "updated_at": now}


def _insert_unit(conn, unit):
    conn.execute(
        "INSERT INTO project_units (id, project_id, parent_id, kind, title, source_text, word_count, "
        "status, position, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (unit["id"], unit["project_id"], unit["parent_id"], unit["kind"], unit["title"],
         unit["source_text"], unit["word_count"], unit["status"], unit["position"],
         unit["created_at"], unit["updated_at"]))


def create_project_unit(conn, user_id, project_id, req):
    _active(conn, user_id, project_id)
    now, _ = _now_pair()
    unit = _new_unit(project_id, req, req["position"], now)
    with _tx(conn):
        _active(conn, user_id, project_id)
        _insert_unit(conn, unit)
        _bump(conn, project_id, _db_now())
    return unit_json(unit)


def get_project_unit(conn, user_id, project_id, unit_id):
    _owned(conn, user_id, project_id)
    return unit_json(_unit_row(conn, project_id, (unit_id or "").strip()))


def import_project_units(conn, user_id, project_id, units_req):
    _active(conn, user_id, project_id)
    if not units_req or len(units_req) > 2500:
        raise AppError(400, "一次导入的章节数量必须在 1 到 2500 之间")
    existing = _rows(conn, "SELECT * FROM project_units WHERE project_id = ? ORDER BY position ASC, created_at ASC",
                     (project_id,))
    now, _ = _now_pair()
    units = [_new_unit(project_id, req, len(existing) + index, now)
             for index, req in enumerate(units_req)]
    with _tx(conn):
        _active(conn, user_id, project_id)
        for unit in units:
            _insert_unit(conn, unit)
        _bump(conn, project_id, _db_now())
    return [unit_json(unit) for unit in units]


def reorder_project_units(conn, user_id, project_id, unit_ids):
    _active(conn, user_id, project_id)
    units = _rows(conn, "SELECT * FROM project_units WHERE project_id = ? ORDER BY position ASC, created_at ASC",
                  (project_id,))
    if len(unit_ids or []) != len(units):
        raise AppError(400, "章节排序列表不完整")
    existing = {unit["id"] for unit in units}
    seen = set()
    normalized = []
    for raw_id in unit_ids or []:
        unit_id = (raw_id or "").strip()
        if unit_id not in existing:
            raise AppError(400, "章节排序包含无效章节")
        if unit_id in seen:
            raise AppError(400, "章节排序包含重复章节")
        seen.add(unit_id)
        normalized.append(unit_id)
    now, _ = _now_pair()
    with _tx(conn):
        _active(conn, user_id, project_id)
        for position, unit_id in enumerate(normalized):
            cur = conn.execute("UPDATE project_units SET position = ?, updated_at = ? "
                               "WHERE id = ? AND project_id = ?", (position, now, unit_id, project_id))
            if cur.rowcount != 1:
                raise NotFound()
        _bump(conn, project_id, now)


def _invalidate_unit_workflow(conn, project_id, unit_id, from_step_key, now):
    instances = _rows(conn, "SELECT * FROM workflow_instances WHERE project_id = ? AND (unit_id = ? OR scope = 'project')",
                      (project_id, unit_id))
    for instance in instances:
        steps = _rows(conn, "SELECT * FROM workflow_step_instances WHERE workflow_instance_id = ? ORDER BY position ASC",
                      (instance["id"],))
        from_position = -1
        for step in steps:
            if step["step_key"] == from_step_key:
                from_position = step["position"]
                break
        if from_position < 0:
            continue
        for step in steps:
            if step["position"] < from_position:
                continue
            status = "running" if step["position"] == from_position else "pending"
            conn.execute("UPDATE workflow_step_instances SET status = ?, error = '', completed_at = NULL, "
                         "updated_at = ? WHERE id = ? AND workflow_instance_id = ?",
                         (status, now, step["id"], instance["id"]))
        conn.execute("UPDATE workflow_instances SET status = 'active', revision = revision + 1, updated_at = ? "
                     "WHERE id = ?", (now, instance["id"]))


def update_project_unit(conn, user_id, project_id, unit_id, req):
    project = _active(conn, user_id, project_id)
    unit = _unit_row(conn, project_id, unit_id)
    source_text = req["sourceText"] or ""
    source_changed = (unit["source_text"] or "") != source_text
    title = (req["title"] or "").strip()
    if title:
        unit["title"] = title
    unit["source_text"] = source_text
    unit["word_count"] = word_count(source_text)
    status = (req["status"] or "").strip()
    if status:
        if status not in ("draft", "ready", "completed"):
            raise AppError(400, "不支持的章节状态")
        unit["status"] = status
    now, _ = _now_pair()
    unit["updated_at"] = now
    with _tx(conn):
        _active(conn, user_id, project_id)
        cur = conn.execute(
            "UPDATE project_units SET parent_id = ?, title = ?, source_text = ?, word_count = ?, status = ?, "
            "position = ?, updated_at = ? WHERE id = ? AND project_id = ?",
            (unit["parent_id"], unit["title"], unit["source_text"], unit["word_count"], unit["status"],
             unit["position"], now, unit["id"], project_id))
        if cur.rowcount != 1:
            raise NotFound()
        if source_changed:
            conn.execute("UPDATE shot_artifacts SET status = 'stale', selected = 0, updated_at = ? "
                         "WHERE project_id = ? AND unit_id = ? AND status NOT IN ('failed', 'stale')",
                         (now, project_id, unit["id"]))
            _invalidate_unit_workflow(conn, project_id, unit["id"], "story", now)
        _bump_cas(conn, project_id, project["revision"] or 0, now)
    return unit_json(unit)


def delete_project_unit(conn, user_id, project_id, unit_id):
    _active(conn, user_id, project_id)
    _unit_row(conn, project_id, unit_id)
    with _tx(conn):
        _active(conn, user_id, project_id)
        conn.execute("DELETE FROM canvas_unit_links WHERE project_id = ? AND unit_id = ?", (project_id, unit_id))
        conn.execute("DELETE FROM production_task_links WHERE project_id = ? AND unit_id = ?", (project_id, unit_id))
        conn.execute("DELETE FROM shot_artifacts WHERE project_id = ? AND unit_id = ?", (project_id, unit_id))
        conn.execute("DELETE FROM shot_revisions WHERE shot_id IN "
                     "(SELECT id FROM shots WHERE project_id = ? AND unit_id = ?)", (project_id, unit_id))
        conn.execute("DELETE FROM shot_asset_references WHERE shot_id IN "
                     "(SELECT id FROM shots WHERE project_id = ? AND unit_id = ?)", (project_id, unit_id))
        conn.execute("DELETE FROM shots WHERE project_id = ? AND unit_id = ?", (project_id, unit_id))
        conn.execute("DELETE FROM workflow_step_tasks WHERE workflow_step_id IN "
                     "(SELECT id FROM workflow_step_instances WHERE workflow_instance_id IN "
                     "(SELECT id FROM workflow_instances WHERE project_id = ? AND unit_id = ?))",
                     (project_id, unit_id))
        conn.execute("DELETE FROM workflow_step_instances WHERE workflow_instance_id IN "
                     "(SELECT id FROM workflow_instances WHERE project_id = ? AND unit_id = ?)",
                     (project_id, unit_id))
        conn.execute("DELETE FROM workflow_instances WHERE project_id = ? AND unit_id = ?", (project_id, unit_id))
        conn.execute("DELETE FROM project_asset_candidates WHERE project_id = ? AND unit_id = ?",
                     (project_id, unit_id))
        cur = conn.execute("DELETE FROM project_units WHERE id = ? AND project_id = ?", (unit_id, project_id))
        if cur.rowcount != 1:
            raise NotFound()
        _bump(conn, project_id, _db_now())


# ---- 画布关联 ----

def link_canvas_unit(conn, user_id, project_id, req):
    _active(conn, user_id, project_id)
    canvas_id = (req["canvasId"] or "").strip()
    unit_id = (req["unitId"] or "").strip()
    if not canvas_id or not unit_id:
        raise AppError(400, "画布和章节不能为空")
    canvas = _canvas_row(conn, user_id, canvas_id)
    _unit_row(conn, project_id, unit_id)
    role = (req["role"] or "").strip() or "storyboard"
    now, rfc = _now_pair()
    payload = _rewrite_canvas_payload(canvas["payload_json"], project_id, rfc, True)
    canvas_revision = canvas["revision"] or 0
    link = {"id": _new_id(), "project_id": project_id, "canvas_id": canvas_id, "unit_id": unit_id,
            "role": role, "created_at": now}
    with _tx(conn):
        _active(conn, user_id, project_id)
        current = _canvas_row(conn, user_id, canvas_id)
        if (current["revision"] or 0) != canvas_revision:
            raise AppError(409, CANVAS_CONFLICT_MSG)
        _unit_row(conn, project_id, unit_id)
        old_project_id = (current["project_id"] or "").strip()
        if old_project_id and old_project_id != project_id:
            conn.execute("DELETE FROM canvas_unit_links WHERE project_id = ? AND canvas_id = ?",
                         (old_project_id, canvas_id))
            old_rows = _rows(conn, "SELECT * FROM projects WHERE id = ? AND user_id = ? LIMIT 1",
                             (old_project_id, user_id))
            if old_rows and old_rows[0]["status"] != "archived":
                _bump(conn, old_project_id, now)
        cur = conn.execute(
            "UPDATE canvas_projects SET project_id = ?, payload_json = ?, updated_at = ?, revision = ? "
            "WHERE id = ? AND user_id = ? AND revision = ?",
            (project_id, payload, now, canvas_revision + 1, canvas_id, user_id, canvas_revision))
        if cur.rowcount != 1:
            raise AppError(409, CANVAS_CONFLICT_MSG)
        cur = conn.execute("UPDATE canvas_unit_links SET role = ? WHERE project_id = ? AND canvas_id = ? AND unit_id = ?",
                           (role, project_id, canvas_id, unit_id))
        if cur.rowcount > 0:
            link = _first(conn, "SELECT * FROM canvas_unit_links WHERE project_id = ? AND canvas_id = ? AND unit_id = ? LIMIT 1",
                          (project_id, canvas_id, unit_id))
        else:
            conn.execute("INSERT INTO canvas_unit_links (id, project_id, canvas_id, unit_id, role, created_at) "
                         "VALUES (?, ?, ?, ?, ?, ?)",
                         (link["id"], project_id, canvas_id, unit_id, role, now))
        _bump(conn, project_id, now)
    return link_json(link)


def unlink_canvas_unit(conn, user_id, project_id, canvas_id, unit_id):
    _active(conn, user_id, project_id)
    canvas = _canvas_row(conn, user_id, (canvas_id or "").strip())
    if (canvas["project_id"] or "") != project_id:
        raise AppError(400, "画布不属于当前项目")
    unit_id = (unit_id or "").strip()
    _first(conn, "SELECT * FROM canvas_unit_links WHERE project_id = ? AND canvas_id = ? AND unit_id = ? LIMIT 1",
           (project_id, canvas["id"], unit_id))
    with _tx(conn):
        _active(conn, user_id, project_id)
        cur = conn.execute("DELETE FROM canvas_unit_links WHERE project_id = ? AND canvas_id = ? AND unit_id = ?",
                           (project_id, canvas["id"], unit_id))
        if cur.rowcount != 1:
            raise NotFound()
        _bump(conn, project_id, _db_now())


def unlink_canvas_project(conn, user_id, project_id, canvas_id):
    _active(conn, user_id, project_id)
    canvas = _canvas_row(conn, user_id, (canvas_id or "").strip())
    if (canvas["project_id"] or "") != project_id:
        raise AppError(400, "画布不属于当前项目")
    now, rfc = _now_pair()
    payload = _rewrite_canvas_payload(canvas["payload_json"], "", rfc, False)
    revision = canvas["revision"] or 0
    with _tx(conn):
        _active(conn, user_id, project_id)
        conn.execute("DELETE FROM canvas_unit_links WHERE project_id = ? AND canvas_id = ?",
                     (project_id, canvas["id"]))
        cur = conn.execute(
            "UPDATE canvas_projects SET project_id = '', payload_json = ?, updated_at = ?, revision = ? "
            "WHERE id = ? AND user_id = ? AND project_id = ? AND revision = ?",
            (payload, now, revision + 1, canvas["id"], user_id, project_id, revision))
        if cur.rowcount != 1:
            raise AppError(409, CANVAS_CONFLICT_MSG)
        _bump(conn, project_id, now)


# ---- 工作台读 ----

def project_core(conn, user_id, project_id):
    return {"project": project_json(_owned(conn, user_id, project_id))}


def project_unit_summaries(conn, user_id, project_id):
    _owned(conn, user_id, project_id)
    units = _rows(conn, _UNIT_SUMMARY_SELECT, (project_id,))
    counts = {row[0]: row[1] for row in conn.execute(
        "SELECT unit_id, COUNT(DISTINCT canvas_id) FROM canvas_unit_links WHERE project_id = ? GROUP BY unit_id",
        (project_id,)).fetchall()}
    return {"units": [unit_json(unit) for unit in units], "canvasCounts": counts}


_OVERVIEW_METRICS_SQL = """
SELECT
    (SELECT COUNT(*) FROM project_units WHERE project_id = ?) AS unit_count,
    (SELECT COUNT(*) FROM project_units WHERE project_id = ? AND status = ?) AS completed_unit_count,
    (SELECT COALESCE(SUM(word_count), 0) FROM project_units WHERE project_id = ?) AS total_word_count,
    (SELECT COUNT(*) FROM project_units WHERE project_id = ? AND word_count = 0) AS units_without_text,
    (SELECT COUNT(*) FROM project_units pu WHERE pu.project_id = ? AND pu.status <> ? AND NOT EXISTS (SELECT 1 FROM shots s WHERE s.project_id = pu.project_id AND s.unit_id = pu.id)) AS units_without_shots,
    (SELECT COUNT(*) FROM canvas_projects WHERE project_id = ?) AS canvas_count,
    (SELECT COUNT(*) FROM project_asset_links WHERE project_id = ?) AS asset_count,
    (SELECT COUNT(*) FROM shots WHERE project_id = ?) AS shot_count,
    (SELECT COUNT(*) FROM project_asset_candidates WHERE project_id = ? AND status = 'pending_confirmation') AS pending_candidate_count,
    (SELECT COUNT(DISTINCT shot_id) FROM shot_artifacts WHERE project_id = ? AND type = 'storyboard' AND selected = ? AND status = 'ready') AS ready_storyboard_count,
    (SELECT COUNT(DISTINCT shot_id) FROM shot_artifacts WHERE project_id = ? AND type = 'action_board' AND selected = ? AND status = 'ready') AS ready_previz_count,
    (SELECT COUNT(DISTINCT shot_id) FROM shot_artifacts WHERE project_id = ? AND type = 'video' AND selected = ? AND status = 'ready') AS ready_video_count,
    (SELECT COUNT(*) FROM tasks WHERE project_id = ? AND type = ? AND status = ?) AS timeline_render_succeeded_count,
    (SELECT COUNT(*) FROM shot_artifacts WHERE project_id = ? AND status = 'stale') AS stale_artifact_count
"""

_OVERVIEW_UNITS_SQL = """
SELECT pu.id, pu.project_id, pu.parent_id, pu.kind, pu.title, pu.word_count, pu.status, pu.position, pu.created_at, pu.updated_at,
    (SELECT COUNT(*) FROM shots s WHERE s.project_id = pu.project_id AND s.unit_id = pu.id) AS shot_count,
    (SELECT COUNT(*) FROM project_asset_candidates pac WHERE pac.project_id = pu.project_id AND pac.unit_id = pu.id) AS candidate_count,
    (SELECT COUNT(DISTINCT cul.canvas_id) FROM canvas_unit_links cul WHERE cul.project_id = pu.project_id AND cul.unit_id = pu.id) AS canvas_count
FROM project_units pu
WHERE pu.project_id = ?
ORDER BY pu.position ASC, pu.created_at ASC
LIMIT ?
"""


def project_overview(conn, user_id, project_id):
    _owned(conn, user_id, project_id)
    row = _rows(conn, _OVERVIEW_METRICS_SQL,
                (project_id, project_id, "completed", project_id, project_id, project_id, "draft",
                 project_id, project_id, project_id, project_id, project_id, True, project_id, True,
                 project_id, True, project_id, "timeline_render", "succeeded", project_id))[0]
    metrics = {"unitCount": row["unit_count"], "completedUnitCount": row["completed_unit_count"],
               "totalWordCount": row["total_word_count"], "unitsWithoutText": row["units_without_text"],
               "unitsWithoutShots": row["units_without_shots"], "canvasCount": row["canvas_count"],
               "assetCount": row["asset_count"], "shotCount": row["shot_count"],
               "pendingCandidateCount": row["pending_candidate_count"],
               "readyStoryboardCount": row["ready_storyboard_count"], "readyPrevizCount": row["ready_previz_count"],
               "readyVideoCount": row["ready_video_count"], "renderSucceededCount": row["timeline_render_succeeded_count"],
               "staleArtifactCount": row["stale_artifact_count"]}
    units = [{"unit": unit_json(unit), "shotCount": unit["shot_count"],
              "candidateCount": unit["candidate_count"], "canvasCount": unit["canvas_count"]}
             for unit in _rows(conn, _OVERVIEW_UNITS_SQL, (project_id, 8))]
    return {"metrics": metrics, "units": units}


def normalize_page(page, page_size, maximum):
    if page < 1:
        page = 1
    if page_size < 1:
        page_size = 40
    if page_size > maximum:
        page_size = maximum
    return page, page_size


def project_canvases_page(conn, user_id, project_id, page, page_size):
    _owned(conn, user_id, project_id)
    page, page_size = normalize_page(page, page_size, 100)
    total = conn.execute("SELECT COUNT(*) FROM canvas_projects WHERE user_id = ? AND project_id = ?",
                         (user_id, project_id)).fetchone()[0]
    canvases = _rows(conn, "SELECT id, user_id, project_id, title, created_at, updated_at FROM canvas_projects "
                           "WHERE user_id = ? AND project_id = ? ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                     (user_id, project_id, page_size, (page - 1) * page_size))
    ids = [canvas["id"] for canvas in canvases]
    links = []
    if ids:
        marks = ",".join("?" for _ in ids)
        links = _rows(conn, f"SELECT * FROM canvas_unit_links WHERE project_id = ? AND canvas_id IN ({marks}) "
                            "ORDER BY created_at ASC", (project_id, *ids))
    return {"canvases": [canvas_json(canvas) for canvas in canvases],
            "canvasUnitLinks": [link_json(link) for link in links],
            "page": page, "pageSize": page_size, "total": total, "hasMore": page * page_size < total}


# ---- 导入请求绑定（嵌套对象数组） ----

def bind_import_units(body):
    req = bind_struct(body, {"units": "raw"})
    raw = req["units"]
    if raw is None:
        return None
    value = json.loads(raw)
    if not isinstance(value, list):
        raise AppError(400, f"字段 units 期望是 JSON 对象数组，实际是{_value_type_name(value)}")
    units = []
    for index, element in enumerate(value):
        if element is None:
            units.append({"kind": "", "title": "", "sourceText": "", "position": 0})
            continue
        if not isinstance(element, dict):
            raise AppError(400, f"字段 units[{index}] 必须是 JSON 对象，实际是{_value_type_name(element)}")
        unit = {"kind": "", "title": "", "sourceText": "", "position": 0}
        for key, item in element.items():
            if key not in unit or item is None:
                continue
            if key == "position":
                if isinstance(item, bool) or not isinstance(item, (int, float)):
                    raise AppError(400, f"字段 units[{index}].position 期望{type_label('int')}，实际是{_value_type_name(item)}")
                if isinstance(item, float) or item > _INT64_MAX or item < -(1 << 63):
                    raise AppError(400, f"字段 units[{index}].position 需要{type_label('int')}，数值 {item} 超出可接受范围")
                unit[key] = item
            else:
                if not isinstance(item, str):
                    raise AppError(400, f"字段 units[{index}].{key} 期望{type_label('string')}，实际是{_value_type_name(item)}")
                unit[key] = item
        units.append(unit)
    return units