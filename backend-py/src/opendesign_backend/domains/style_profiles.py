"""用户风格域：风格档案 CRUD、校验与归一化（按固定字段序序列化）+ 收藏/使用/删除。"""
import json

from ..kernel.json_wire import encode_number, encode_string, canonical_json
from ..kernel.errors import AppError
from ..kernel.timestamps import format_ts, parse_ts
from .projects import _first, _new_id, _rows, validate_style_profile_json
from ..runtime.dbutil import _db_now

MAX_PROFILES = 200


def _marshal_value(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return encode_string(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return encode_number(value)
    if isinstance(value, list):
        return "[" + ",".join(_marshal_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(encode_string(k) + ":" + _marshal_value(value[k])
                              for k in sorted(value.keys())) + "}"
    raise ValueError("unsupported value")


def _marshal_fields(pairs):
    return "{" + ",".join(encode_string(k) + ":" + _marshal_value(v) for k, v in pairs) + "}"


def _marshal_asset(asset):
    parameters = asset["parameters"]
    if parameters is not None:
        parameters = _marshal_fields([("sampler", parameters["sampler"]), ("steps", parameters["steps"]),
                                      ("cfg", parameters["cfg"]), ("size", parameters["size"])])
    pairs = [("id", asset["id"]), ("kind", asset["kind"]), ("provider", asset["provider"]),
             ("title", asset["title"]), ("enabled", asset["enabled"]),
             ("sourceId", asset["sourceId"]), ("sourceUrl", asset["sourceUrl"]),
             ("model", asset["model"]), ("version", asset["version"]),
             ("baseModels", asset["baseModels"]), ("triggerWords", asset["triggerWords"]),
             ("promptFragment", asset["promptFragment"]), ("weight", asset["weight"]),
             ("parameters", parameters), ("referenceUrls", asset["referenceUrls"]),
             ("referenceResourceIds", asset["referenceResourceIds"]), ("status", asset["status"])]
    if asset.get("license"):
        pairs.append(("license", _marshal_fields(list(asset["license"].items()))))
    return _marshal_fields(pairs)


def _marshal_document(document):
    # 风格文档按固定字段序输出（不做键排序），selection 仅在存在时追加。
    pairs = [("schemaVersion", document["schemaVersion"]), ("presetId", document["presetId"]),
             ("title", document["title"]), ("description", document["description"]),
             ("tags", document["tags"]), ("prompt", document["prompt"]),
             ("negativePrompt", document["negativePrompt"]), ("coverUrl", document["coverUrl"]),
             ("sourceProfileId", document["sourceProfileId"])]
    if document.get("selection"):
        pairs.append(("selection", document["selection"]))
    pairs += [("assets", document["assets"]), ("executionPolicy", document["executionPolicy"]),
              ("source", document["source"]), ("revision", document["revision"])]
    parts = []
    for key, value in pairs:
        if key == "assets":
            encoded = "[" + ",".join(_marshal_asset(asset) for asset in value) + "]"
        else:
            encoded = _marshal_value(value)
        parts.append(encode_string(key) + ":" + encoded)
    return "{" + ",".join(parts) + "}"


def _non_empty_strings(values):
    result = []
    for value in values or []:
        if isinstance(value, str) and value.strip():
            result.append(value.strip())
    return result


def _normalize_asset(asset):
    parameters = asset.get("parameters")
    if parameters is not None:
        parameters = {"sampler": parameters.get("sampler") or "",
                      "steps": parameters.get("steps"),
                      "cfg": parameters.get("cfg"),
                      "size": parameters.get("size") or ""}
    license_value = asset.get("license")
    out = {"id": asset.get("id") or "", "kind": asset.get("kind") or "",
           "provider": asset.get("provider") or "", "title": asset.get("title") or "",
           "enabled": asset.get("enabled"), "sourceId": asset.get("sourceId") or "",
           "sourceUrl": asset.get("sourceUrl") or "", "model": asset.get("model") or "",
           "version": asset.get("version") or "", "baseModels": asset.get("baseModels"),
           "triggerWords": asset.get("triggerWords"), "promptFragment": asset.get("promptFragment") or "",
           "weight": asset.get("weight"), "parameters": parameters,
           "referenceUrls": asset.get("referenceUrls"),
           "referenceResourceIds": asset.get("referenceResourceIds"),
           "status": asset.get("status") or ""}
    if isinstance(license_value, dict):
        lic = {}
        if license_value.get("commercial") is not None:
            lic["commercial"] = license_value["commercial"]
        for key in ("note", "source", "capturedAt"):
            if license_value.get(key):
                lic[key] = license_value[key]
        if lic:
            out["license"] = lic
    return out


def _normalize_user_document(value, preset_id, revision):
    validated = validate_style_profile_json(value)
    try:
        document = json.loads(validated)
    except ValueError:
        raise AppError(400, "用户风格配置解析失败")
    title = (document.get("title") or "").strip()
    description = (document.get("description") or "").strip()
    if len(title) > 80:
        raise AppError(400, "风格名称最多 80 个字")
    if len(description) > 500:
        raise AppError(400, "风格简介最多 500 个字")
    tags = document.get("tags") or []
    if len(tags) > 20:
        raise AppError(400, "风格标签最多 20 个")
    cover_url = (document.get("coverUrl") or "").strip()
    negative_prompt = (document.get("negativePrompt") or "").strip()
    if len(cover_url.encode("utf-8")) > 4096 or len(negative_prompt.encode("utf-8")) > 64 * 1024:
        raise AppError(400, "风格封面或负面 Prompt 过大")
    cover_lower = cover_url.lower()
    if cover_lower and not cover_lower.startswith(("http://", "https://", "/", "data:image/")):
        raise AppError(400, "风格封面只支持 http(s)、站内路径或图片 Data URL")
    if (preset_id or "").strip():
        document["presetId"] = preset_id.strip()
    document["sourceProfileId"] = document.get("presetId") or ""
    document["source"] = "user"
    document["executionPolicy"] = document.get("executionPolicy") or ""
    document["revision"] = revision
    document["title"] = title
    document["description"] = description
    document["coverUrl"] = cover_url
    document["negativePrompt"] = negative_prompt
    document["tags"] = _non_empty_strings(tags)
    document["assets"] = [_normalize_asset(asset) for asset in document.get("assets") or []]
    selection = document.get("selection")
    if not selection:
        document.pop("selection", None)
    encoded = _marshal_document(document)
    if len(encoded.encode("utf-8")) > 256 * 1024:
        raise AppError(400, "用户风格配置过大")
    return encoded, document


def _profile_json(row):
    out = {"id": row["id"], "userId": row["user_id"], "name": row["name"] or "",
           "description": row["description"] or "", "coverUrl": row["cover_url"] or "",
           "tagsJson": row["tags_json"] or "", "profileJson": row["profile_json"] or "",
           "favorite": bool(row["favorite"]), "revision": row["revision"] or 0,
           "createdAt": format_ts(parse_ts(row["created_at"])),
           "updatedAt": format_ts(parse_ts(row["updated_at"]))}
    if row.get("last_used_at"):
        out["lastUsedAt"] = format_ts(parse_ts(row["last_used_at"]))
    return out


def list_style_profiles(conn, user_id):
    rows = _rows(conn, "SELECT * FROM style_profiles WHERE user_id = ? "
                       "ORDER BY favorite DESC, updated_at DESC", (user_id,))
    return [_profile_json(row) for row in rows]


def create_style_profile(conn, user_id, profile_json):
    count = conn.execute("SELECT COUNT(*) FROM style_profiles WHERE user_id = ?",
                         (user_id,)).fetchone()[0]
    if count >= MAX_PROFILES:
        raise AppError(400, "我的风格最多保存 200 个")
    normalized, document = _normalize_user_document(profile_json, "", 1)
    now = _db_now()
    profile_id = _new_id()
    normalized, document = _normalize_user_document(normalized, profile_id, 1)
    conn.execute("INSERT INTO style_profiles (id, user_id, name, description, cover_url, tags_json, "
                 "profile_json, favorite, last_used_at, revision, created_at, updated_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 (profile_id, user_id, document["title"], document["description"],
                  document["coverUrl"], canonical_json(document["tags"]), normalized, 0, None, 1,
                  now, now))
    conn.commit()
    return _profile_json(_first(conn, "SELECT * FROM style_profiles WHERE id = ? LIMIT 1",
                                (profile_id,)))


def update_style_profile(conn, user_id, profile_id, profile_json):
    profile = _first(conn, "SELECT * FROM style_profiles WHERE id = ? AND user_id = ? LIMIT 1",
                     (profile_id, user_id))
    normalized, document = _normalize_user_document(profile_json, profile["id"],
                                                    profile["revision"] + 1)
    now = _db_now()
    conn.execute("UPDATE style_profiles SET name = ?, description = ?, cover_url = ?, tags_json = ?, "
                 "profile_json = ?, revision = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                 (document["title"], document["description"], document["coverUrl"],
                  canonical_json(document["tags"]), normalized, profile["revision"] + 1, now,
                  profile_id, user_id))
    conn.commit()
    return _profile_json(_first(conn, "SELECT * FROM style_profiles WHERE id = ? LIMIT 1",
                                (profile_id,)))


def set_style_profile_favorite(conn, user_id, profile_id, favorite):
    cur = conn.execute("UPDATE style_profiles SET favorite = ? WHERE id = ? AND user_id = ?",
                       (1 if favorite else 0, profile_id, user_id))
    conn.commit()
    if cur.rowcount == 0:
        from .projects import NotFound
        raise NotFound()


def touch_style_profile(conn, user_id, profile_id):
    cur = conn.execute("UPDATE style_profiles SET last_used_at = ? WHERE id = ? AND user_id = ?",
                       (_db_now(), profile_id, user_id))
    conn.commit()
    if cur.rowcount == 0:
        from .projects import NotFound
        raise NotFound()


def delete_style_profile(conn, user_id, profile_id):
    cur = conn.execute("DELETE FROM style_profiles WHERE id = ? AND user_id = ?",
                       (profile_id, user_id))
    conn.commit()
    if cur.rowcount == 0:
        from .projects import NotFound
        raise NotFound()