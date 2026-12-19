"""B4c-5b 项目角色域：创建/更新/形象替换/声音绑定解绑（不可变版本 + primary CAS）。"""
import json

from ...kernel.json_wire import canonical_json
from ...kernel.errors import AppError, type_label, value_type_name
from ..projects import (NotFound, REVISION_CONFLICT_MSG, _active, _bump, _first, _new_id,
                       _now_pair, _owned, _rows, _ts, _tx)
from .assets import _next_asset_position, _resolve_folder_id
from .reads import asset_summary
from ...runtime.dbutil import _db_now

_REPRESENTATION_ROLES = ("primary", "front", "side", "back", "turnaround_sheet", "expression_sheet")
_VOICE_SAMPLE_MIMES = {
    "audio/mpeg", "audio/mp3", "audio/x-mpeg",
    "audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave", "audio/x-pn-wav",
    "audio/mp4", "audio/x-m4a", "audio/m4a", "audio/aac", "audio/aacp",
    "audio/flac", "audio/x-flac",
    "audio/ogg", "application/ogg", "audio/opus", "audio/webm",
}


def _character_asset(conn, user_id, project_id, asset_id):
    return _first(conn, "SELECT assets.* FROM assets "
                        "JOIN project_asset_links ON project_asset_links.asset_id = assets.id "
                        "WHERE assets.id = ? AND assets.user_id = ? AND assets.category = 'character' "
                        "AND project_asset_links.project_id = ? LIMIT 1",
                  (asset_id, user_id, project_id))


def _character_payload(asset_id, version_id, name, definition_json, created_at, updated_at):
    value = json.loads(definition_json)
    return canonical_json({"id": asset_id, "kind": "entity", "category": "character",
                       "status": "confirmed", "primaryVersionId": version_id, "title": name,
                       "coverUrl": "", "tags": [], "data": {"definition": value},
                       "createdAt": created_at, "updatedAt": updated_at})


def _normalized_definition(value):
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise AppError(400, "角色设定格式无效")
    return canonical_json(value)


def _character_detail(conn, user_id, project_id, asset):
    summary = asset_summary(conn, user_id, project_id, asset)
    if "character" not in summary:
        raise AppError(400, "角色素材缺少角色设定")
    return {"asset": summary, "character": summary["character"]}


def _representations(conn, version_id):
    return _rows(conn, "SELECT * FROM asset_representations WHERE asset_version_id = ? "
                       "ORDER BY role ASC, created_at ASC", (version_id,))


def _voice_binding(conn, version_id):
    rows = _rows(conn, "SELECT * FROM character_voice_bindings WHERE asset_version_id = ? LIMIT 1",
                 (version_id,))
    return rows[0] if rows else None


def _prepare_next_version(conn, asset, name, definition_json, replacement_representations,
                          replacement_voice, drop_voice):
    current = _first(conn, "SELECT * FROM asset_versions WHERE id = ? LIMIT 1",
                     (asset["primary_version_id"],))
    versions = _rows(conn, "SELECT * FROM asset_versions WHERE asset_id = ? ORDER BY version DESC",
                     (asset["id"],))
    next_number = versions[0]["version"] + 1 if versions else 1
    if not (definition_json or "").strip():
        definition_json = current["definition_json"]
    now, rfc = _now_pair()
    next_version = {"id": _new_id(), "asset_id": asset["id"], "version": next_number,
                    "status": "confirmed", "definition_json": definition_json,
                    "prompt": current["prompt"] or "", "note": current["note"] or "",
                    "created_at": now, "updated_at": now}
    if replacement_representations is None:
        operation_id = _new_id()
        representations = [{"id": _new_id(), "task_id": operation_id,
                            "asset_version_id": next_version["id"],
                            "resource_id": row["resource_id"], "media_type": row["media_type"],
                            "role": row["role"], "metadata_json": row["metadata_json"],
                            "created_at": now} for row in _representations(conn, current["id"])]
    else:
        representations = [dict(row, asset_version_id=next_version["id"])
                           for row in replacement_representations]
    voice = replacement_voice
    if voice is None and not drop_voice:
        current_voice = _voice_binding(conn, current["id"])
        if current_voice is not None:
            voice = {"id": _new_id(), "asset_version_id": next_version["id"],
                     "voice_profile_id": current_voice["voice_profile_id"],
                     "instructions": current_voice["instructions"],
                     "created_at": now, "updated_at": now}
    if voice is not None:
        voice = dict(voice, id=_new_id(), asset_version_id=next_version["id"],
                     created_at=now, updated_at=now)
    payload = _character_payload(asset["id"], next_version["id"], name, definition_json,
                                 _ts(asset["created_at"]), rfc)
    next_asset = dict(asset, title=name, kind="entity", category="character", status="confirmed",
                      primary_version_id=next_version["id"], payload_json=payload, updated_at=now)
    return next_asset, next_version, representations, voice


def _save_version_cas(conn, user_id, project_id, expected_primary, asset, version,
                      representations, voice):
    with _tx(conn):
        _active(conn, user_id, project_id)
        conn.execute("INSERT INTO asset_versions (id, asset_id, version, status, definition_json, "
                     "prompt, note, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (version["id"], version["asset_id"], version["version"], version["status"],
                      version["definition_json"], version["prompt"], version["note"],
                      version["created_at"], version["updated_at"]))
        for row in representations:
            conn.execute("INSERT INTO asset_representations (id, task_id, asset_version_id, "
                         "resource_id, media_type, role, metadata_json, created_at) "
                         "VALUES (?,?,?,?,?,?,?,?)",
                         (row["id"], row.get("task_id", ""), row["asset_version_id"],
                          row["resource_id"], row["media_type"], row["role"],
                          row["metadata_json"], row["created_at"]))
        if voice is not None:
            conn.execute("INSERT INTO character_voice_bindings (id, asset_version_id, "
                         "voice_profile_id, instructions, created_at, updated_at) "
                         "VALUES (?,?,?,?,?,?)",
                         (voice["id"], voice["asset_version_id"], voice["voice_profile_id"],
                          voice["instructions"], voice["created_at"], voice["updated_at"]))
        if (expected_primary or "").strip():
            cur = conn.execute("UPDATE assets SET kind = ?, category = ?, status = ?, "
                               "primary_version_id = ?, title = ?, payload_json = ?, updated_at = ? "
                               "WHERE id = ? AND user_id = ? AND primary_version_id = ?",
                               (asset["kind"], asset["category"], asset["status"],
                                asset["primary_version_id"], asset["title"], asset["payload_json"],
                                asset["updated_at"], asset["id"], user_id, expected_primary))
        else:
            cur = conn.execute("UPDATE assets SET kind = ?, category = ?, status = ?, "
                               "primary_version_id = ?, title = ?, payload_json = ?, updated_at = ? "
                               "WHERE id = ? AND user_id = ? AND (primary_version_id IS NULL "
                               "OR primary_version_id = '')",
                               (asset["kind"], asset["category"], asset["status"],
                                asset["primary_version_id"], asset["title"], asset["payload_json"],
                                asset["updated_at"], asset["id"], user_id))
        if cur.rowcount != 1:
            raise AppError(409, REVISION_CONFLICT_MSG)
        _bump(conn, project_id, asset["updated_at"])


def _create_next_version(conn, user_id, project_id, asset, name, definition_json,
                         representations, voice, drop_voice):
    expected_primary = asset["primary_version_id"]
    next_asset, next_version, reps, next_voice = _prepare_next_version(
        conn, asset, name, definition_json, representations, voice, drop_voice)
    _save_version_cas(conn, user_id, project_id, expected_primary, next_asset, next_version,
                      reps, next_voice)
    asset.clear()
    asset.update(next_asset)
    return next_version


def create_project_character(conn, user_id, project_id, req):
    _active(conn, user_id, project_id)
    name = (req["name"] or "").strip()
    if not name:
        raise AppError(400, "角色名称不能为空")
    definition = _normalized_definition(req["definition"])
    now, rfc = _now_pair()
    asset_id = _new_id()
    version_id = _new_id()
    payload = _character_payload(asset_id, version_id, name, definition, rfc, rfc)
    asset = {"id": asset_id, "user_id": user_id, "folder_id": "", "kind": "entity",
             "category": "character", "status": "confirmed", "primary_version_id": version_id,
             "title": name, "payload_json": payload, "created_at": now, "updated_at": now}
    folder_id = _resolve_folder_id(conn, project_id, None)
    position = _next_asset_position(conn, project_id, folder_id)
    link_id = _new_id()
    with _tx(conn):
        _active(conn, user_id, project_id)
        conn.execute("INSERT INTO assets (id, user_id, folder_id, kind, category, status, "
                     "primary_version_id, title, payload_json, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (asset_id, user_id, "", "entity", "character", "confirmed", version_id,
                      name, payload, now, now))
        conn.execute("INSERT INTO asset_versions (id, asset_id, version, status, definition_json, "
                     "prompt, note, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (version_id, asset_id, 1, "confirmed", definition, "", "", now, now))
        conn.execute("INSERT INTO project_asset_links (id, project_id, asset_id, folder_id, "
                     "position, created_at) VALUES (?,?,?,?,?,?)",
                     (link_id, project_id, asset_id, folder_id, position, now))
        _bump(conn, project_id, now)
    return _character_detail(conn, user_id, project_id, asset)


def get_project_character(conn, user_id, project_id, asset_id):
    _owned(conn, user_id, project_id)
    asset = _character_asset(conn, user_id, project_id, (asset_id or "").strip())
    return _character_detail(conn, user_id, project_id, asset)


def update_project_character(conn, user_id, project_id, asset_id, req):
    _active(conn, user_id, project_id)
    asset = dict(_character_asset(conn, user_id, project_id, (asset_id or "").strip()))
    name = (req["name"] or "").strip()
    if not name:
        raise AppError(400, "角色名称不能为空")
    definition = _normalized_definition(req["definition"])
    _create_next_version(conn, user_id, project_id, asset, name, definition, None, None, False)
    return get_project_character(conn, user_id, project_id, asset["id"])


def replace_character_representations(conn, user_id, project_id, asset_id, req):
    _active(conn, user_id, project_id)
    asset = dict(_character_asset(conn, user_id, project_id, (asset_id or "").strip()))
    inputs = req["representations"] or []
    if len(inputs) == 0 or len(inputs) > 8:
        raise AppError(400, "角色形象数量必须在 1 到 8 之间")
    roles = set()
    representations = []
    operation_id = _new_id()
    for item in inputs:
        role = (item["role"] or "").strip()
        if role not in _REPRESENTATION_ROLES:
            raise AppError(400, "不支持的角色形象视角")
        if role in roles:
            raise AppError(400, "同一角色形象视角不能重复")
        roles.add(role)
        resource_id = (item["resourceId"] or "").strip()
        try:
            resource = _first(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                              (resource_id, user_id))
        except NotFound:
            raise AppError(400, "角色形象资源不可用")
        if resource["kind"] != "image" or resource["status"] != "ready":
            raise AppError(400, "角色形象资源不可用")
        now, _ = _now_pair()
        representations.append({"id": _new_id(), "task_id": operation_id, "asset_version_id": "",
                                "resource_id": resource_id, "media_type": "image", "role": role,
                                "metadata_json": canonical_json(item["metadata"]), "created_at": now})
    _create_next_version(conn, user_id, project_id, asset, asset["title"], "",
                         representations, None, False)
    return get_project_character(conn, user_id, project_id, asset["id"])


def _supported_voice_sample_mime(value):
    mime = (value or "").split(";", 1)[0].strip().lower()
    return mime in _VOICE_SAMPLE_MIMES


def bind_character_voice(conn, user_id, project_id, asset_id, req):
    _active(conn, user_id, project_id)
    asset = dict(_character_asset(conn, user_id, project_id, (asset_id or "").strip()))
    sample_resource_id = (req["sampleResourceId"] or "").strip()
    if sample_resource_id:
        try:
            resource = _first(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                              (sample_resource_id, user_id))
        except NotFound:
            raise AppError(400, "请选择已上传完成的支持格式音频：MP3、WAV、M4A/AAC、FLAC、OGG/Opus 或 WebM")
        if resource["kind"] != "audio" or resource["status"] != "ready" \
                or not _supported_voice_sample_mime(resource["mime_type"]):
            raise AppError(400, "请选择已上传完成的支持格式音频：MP3、WAV、M4A/AAC、FLAC、OGG/Opus 或 WebM")
        profiles = _rows(conn, "SELECT * FROM voice_profiles WHERE user_id = ? AND "
                               "sample_resource_id = ? AND status = 'active' LIMIT 1",
                         (user_id, sample_resource_id))
        if profiles:
            profile = profiles[0]
        else:
            voice_name = (req["voiceName"] or "").strip()
            if not voice_name:
                voice_name = "上传声音 · " + sample_resource_id[:8]
            now, _ = _now_pair()
            profile = {"id": _new_id(), "user_id": user_id, "name": voice_name,
                       "provider": "user_upload", "voice_key": "sample:" + sample_resource_id,
                       "language": "按样本使用", "timbre": "用户上传样本",
                       "sample_resource_id": sample_resource_id, "compatible_models_json": "[]",
                       "status": "active", "created_at": now, "updated_at": now}
            conn.execute("INSERT INTO voice_profiles (id, user_id, name, provider, voice_key, "
                         "language, timbre, sample_resource_id, compatible_models_json, status, "
                         "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (profile["id"], user_id, profile["name"], profile["provider"],
                          profile["voice_key"], profile["language"], profile["timbre"],
                          sample_resource_id, "[]", "active", now, now))
            conn.commit()
    else:
        try:
            profile = _first(conn, "SELECT * FROM voice_profiles WHERE id = ? AND user_id = ? LIMIT 1",
                             ((req["voiceProfileId"] or "").strip(), user_id))
        except NotFound:
            raise AppError(400, "选择的声音素材不可用")
        if profile["status"] != "active":
            raise AppError(400, "选择的声音素材不可用")
    now, _ = _now_pair()
    binding = {"id": _new_id(), "voice_profile_id": profile["id"],
               "instructions": (req["instructions"] or "").strip(),
               "created_at": now, "updated_at": now}
    _create_next_version(conn, user_id, project_id, asset, asset["title"], "", None, binding, False)
    return get_project_character(conn, user_id, project_id, asset["id"])


def unbind_character_voice(conn, user_id, project_id, asset_id):
    _active(conn, user_id, project_id)
    asset = dict(_character_asset(conn, user_id, project_id, (asset_id or "").strip()))
    _create_next_version(conn, user_id, project_id, asset, asset["title"], "", None, None, True)
    return get_project_character(conn, user_id, project_id, asset["id"])

def bind_character_request(body):
    from ..library import bind_struct
    req = bind_struct(body, {"name": "string", "definition": "raw"})
    definition = req["definition"]
    if definition is not None:
        try:
            value = json.loads(definition)
        except ValueError:
            raise AppError(400, "请求体不是有效的 JSON")
        if value is not None and not isinstance(value, dict):
            raise AppError(400, f"字段 definition 期望是 JSON 对象，实际是{value_type_name(value)}")
        req["definition"] = value
    return req


def bind_representations_request(body):
    from ..library import bind_struct
    req = bind_struct(body, {"representations": "raw"})
    raw = req["representations"]
    if raw is None:
        return {"representations": None}
    value = json.loads(raw)
    if not isinstance(value, list):
        raise AppError(400, f"字段 representations 期望是 JSON 对象数组，实际是{value_type_name(value)}")
    items = []
    for index, element in enumerate(value):
        if element is None:
            items.append({"role": "", "resourceId": "", "metadata": None})
            continue
        if not isinstance(element, dict):
            raise AppError(400, f"字段 representations[{index}] 必须是 JSON 对象，实际是{value_type_name(element)}")
        item = {"role": "", "resourceId": "", "metadata": None}
        for key, field in (("role", "role"), ("resourceId", "resourceId")):
            field_value = element.get(key)
            if field_value is None:
                continue
            if not isinstance(field_value, str):
                raise AppError(400, f"字段 representations[{index}].{field} 期望{type_label('string')}，实际是{value_type_name(field_value)}")
            item[field] = field_value
        if "metadata" in element:
            item["metadata"] = element["metadata"]
        items.append(item)
    return {"representations": items}
