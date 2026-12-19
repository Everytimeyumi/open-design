"""B4c-5d 项目资产候选：创建（身份去重/角色守卫/幂等写入）+ 分页 + 确认（角色合并/新建/已有）."""
import json

from ...kernel.json_wire import canonical_json
from ...kernel.errors import AppError, type_label, value_type_name
from .. import chapter_apply, operations
from ..projects import (NotFound, _active, _bump, _first, _new_id, _now_pair, _owned, _rows,
                       _tx, normalize_page)
from .assets import _next_asset_position, _resolve_folder_id, _VALID_CATEGORIES
from .characters import (_character_asset, _character_payload, _prepare_next_version,
                                 _save_version_cas)
from .reads import asset_summary, candidate_json
from ...runtime.dbutil import _db_now


def _name_key(value):
    return "".join(ch.lower() for ch in (value or "").strip() if ch.isalnum())


def _fmt_sprint(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    return str(value)


def _aliases(details):
    if not isinstance(details, dict):
        return []
    values = details.get("aliases")
    if not isinstance(values, list):
        return []
    keys = []
    for value in values:
        key = _name_key(_fmt_sprint(value))
        if key:
            keys.append(key)
    return keys


def _add_keys(known, category, keys):
    for key in keys:
        if key:
            known.add(category + ":" + key)


def _identity_exists(known, category, keys):
    return any(category + ":" + key in known for key in keys)


def _known_identity_keys(conn, user_id, project_id):
    known = set()
    for candidate in _rows(conn, "SELECT * FROM project_asset_candidates WHERE project_id = ? "
                                 "ORDER BY created_at ASC", (project_id,)):
        keys = [candidate["name_key"]]
        if (candidate["details_json"] or "").strip():
            try:
                details = json.loads(candidate["details_json"])
            except ValueError:
                details = None
            if isinstance(details, dict):
                keys += _aliases(details)
        _add_keys(known, candidate["category"], keys)
    for asset in _rows(conn, "SELECT assets.* FROM assets "
                             "JOIN project_asset_links ON project_asset_links.asset_id = assets.id "
                             "WHERE assets.user_id = ? AND project_asset_links.project_id = ? "
                             "ORDER BY assets.updated_at DESC", (user_id, project_id)):
        keys = [_name_key(asset["title"])]
        if asset["category"] == "character":
            try:
                payload = json.loads(asset["payload_json"] or "")
            except ValueError:
                payload = None
            data = payload.get("data") if isinstance(payload, dict) else None
            definition = data.get("definition") if isinstance(data, dict) else None
            keys += _aliases(definition)
        _add_keys(known, asset["category"], keys)
    return known


def _validate_character_details(details):
    details = details if isinstance(details, dict) else {}

    def text(key):
        value = details.get(key)
        return value.strip() if isinstance(value, str) else ""

    descriptive = sum(1 for key in ("appearance", "clothing", "physique", "personality",
                                    "consistencyPrompt", "multiViewPrompt") if text(key))
    if not text("role") or descriptive < 3 or not text("voiceLanguage") \
            or not text("voiceAge") or not text("voiceTimbre"):
        raise AppError(400, "角色候选必须包含剧情定位、稳定设定和声音画像")


def _insert_candidates_tx(conn, user_id, project_id, pending):
    _active(conn, user_id, project_id)
    inserted = []
    for candidate in pending:
        cur = conn.execute("INSERT OR IGNORE INTO project_asset_candidates "
                           "(id, project_id, unit_id, shot_id, name, name_key, category, status, "
                           "source, details_json, resolved_asset_id, created_at, updated_at) "
                           "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (candidate["id"], project_id, candidate["unit_id"], candidate["shot_id"],
                            candidate["name"], candidate["name_key"], candidate["category"],
                            "pending_confirmation", candidate["source"], candidate["details_json"],
                            "", candidate["created_at"], candidate["updated_at"]))
        if cur.rowcount == 1:
            inserted.append(candidate)
    if inserted:
        _bump(conn, project_id, _db_now())
    return inserted


def create_project_asset_candidates(conn, user_id, project_id, req):
    _active(conn, user_id, project_id)
    source_task_id = (req["sourceTaskId"] or "").strip()
    inputs = req["candidates"] or []
    if len(inputs) > 100 or (len(inputs) == 0 and not source_task_id):
        raise AppError(400, "资产候选数量必须在 1 到 100 之间")
    source = (req["source"] or "").strip()
    known = _known_identity_keys(conn, user_id, project_id)
    now, _ = _now_pair()
    pending = []
    for item in inputs:
        name = (item["name"] or "").strip()
        name_key = _name_key(name)
        category = (item["category"] or "").strip()
        if not name or not name_key or category not in _VALID_CATEGORIES:
            raise AppError(400, "资产候选名称或分类无效")
        if category == "character" and source != "chapter_character_extract":
            raise AppError(400, "角色候选只能从剧情章节的角色提取流程创建")
        if category == "character" and not (item["unitId"] or "").strip():
            raise AppError(400, "角色候选必须关联剧情章节")
        if item["unitId"]:
            _first(conn, "SELECT * FROM project_units WHERE id = ? AND project_id = ? LIMIT 1",
                   (item["unitId"], project_id))
        if item["shotId"]:
            _first(conn, "SELECT * FROM shots WHERE id = ? AND project_id = ? LIMIT 1",
                   (item["shotId"], project_id))
        details = item["details"]
        details_json = "{}" if details is None else canonical_json(details)
        if category == "character":
            _validate_character_details(details)
        identity_keys = [name_key] + _aliases(details)
        if _identity_exists(known, category, identity_keys):
            continue
        pending.append({"id": _new_id(), "project_id": project_id,
                        "unit_id": (item["unitId"] or "").strip(),
                        "shot_id": (item["shotId"] or "").strip(),
                        "name": name, "name_key": name_key, "category": category,
                        "status": "pending_confirmation", "source": source,
                        "details_json": details_json, "resolved_asset_id": "",
                        "created_at": now, "updated_at": now})
        _add_keys(known, category, identity_keys)
    apply_unit_id = ""
    for item in inputs:
        if (item["unitId"] or "").strip():
            apply_unit_id = item["unitId"].strip()
            break
    apply_source = chapter_apply.resolve_source(
        conn, user_id, project_id, apply_unit_id, source_task_id, "characters",
        chapter_apply.characters_payload(req))
    if apply_source is not None:
        for item in inputs:
            unit_id = (item["unitId"] or "").strip()
            if unit_id and unit_id != apply_source["unit_id"]:
                raise AppError(403, "不能把其他章节的生成结果写入本章", reason="forbidden")
        created_rows = []

        def fn(tx_conn):
            created = _insert_candidates_tx(tx_conn, user_id, project_id, pending)
            created_rows.extend(created)
            return chapter_apply.marshal_receipt(
                apply_source["task_id"], project_id, apply_source["unit_id"], "characters",
                candidates=[candidate_json(row) for row in created])

        try:
            result, replayed = operations.run(conn, user_id, apply_source["op_id"],
                                              apply_source["op"], apply_source["payload_hash"], fn)
        except Exception as exc:
            raise chapter_apply.map_chapter_apply_error(exc)
        if replayed:
            stored = chapter_apply.parse_receipt(result)
            return stored.get("candidates") or []
        return [candidate_json(row) for row in created_rows]
    with _tx(conn):
        inserted = _insert_candidates_tx(conn, user_id, project_id, pending)
    return [candidate_json(row) for row in inserted]


def candidates_page(conn, user_id, project_id, page, page_size, unit_id, status, category, query_text):
    _owned(conn, user_id, project_id)
    page, page_size = normalize_page(page, page_size, 200)
    where = " WHERE project_id = ?"
    params = [project_id]
    if (unit_id or "").strip():
        where += " AND unit_id = ?"
        params.append(unit_id.strip())
    if (status or "").strip():
        where += " AND status = ?"
        params.append(status.strip())
    if (category or "").strip():
        where += " AND category = ?"
        params.append(category.strip())
    if (query_text or "").strip():
        where += " AND LOWER(name) LIKE ?"
        params.append("%" + query_text.strip().lower() + "%")
    total = conn.execute("SELECT COUNT(*) FROM project_asset_candidates" + where, params).fetchone()[0]
    rows = _rows(conn, "SELECT * FROM project_asset_candidates" + where +
                 " ORDER BY created_at DESC LIMIT ? OFFSET ?",
                 params + [page_size, (page - 1) * page_size])
    return {"candidates": [candidate_json(row) for row in rows], "page": page,
            "pageSize": page_size, "total": total, "hasMore": page * page_size < total}


def _empty_definition_value(value):
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list):
        return len(value) == 0
    return False


def _merge_character_definition(current_json, candidate_json_str, current_name, candidate_name):
    try:
        current = json.loads(current_json or "")
    except ValueError:
        raise ValueError("invalid current definition")
    if not isinstance(current, dict):
        raise ValueError("invalid current definition")
    try:
        candidate = json.loads(candidate_json_str or "")
    except ValueError:
        raise AppError(400, "角色候选设定格式无效")
    if not isinstance(candidate, dict):
        raise AppError(400, "角色候选设定格式无效")
    for key, value in candidate.items():
        if key == "aliases" or not _empty_definition_value(current.get(key)):
            continue
        current[key] = value
    aliases = []
    seen = set()

    def append_alias(value):
        value = (value or "").strip()
        key = value.lower()
        if not value or key in seen or value.lower() == (current_name or "").strip().lower():
            return
        seen.add(key)
        aliases.append(value)

    for value in (current.get("aliases"), candidate.get("aliases")):
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    append_alias(item)
    append_alias(candidate_name)
    current["aliases"] = aliases
    return canonical_json(current)


def confirm_project_asset_candidate(conn, user_id, project_id, candidate_id, req):
    _active(conn, user_id, project_id)
    candidate = dict(_first(conn, "SELECT * FROM project_asset_candidates "
                                  "WHERE id = ? AND project_id = ? LIMIT 1",
                            (candidate_id, project_id)))
    if candidate["status"] != "pending_confirmation":
        raise AppError(400, "资产候选已处理")
    now, rfc = _now_pair()
    asset_id = (req["assetId"] or "").strip()
    if asset_id and candidate["category"] == "character":
        asset = dict(_character_asset(conn, user_id, project_id, asset_id))
        current = _first(conn, "SELECT * FROM asset_versions WHERE id = ? LIMIT 1",
                         (asset["primary_version_id"],))
        definition = _merge_character_definition(current["definition_json"],
                                                 candidate["details_json"], asset["title"],
                                                 candidate["name"])
        expected_primary = asset["primary_version_id"]
        next_asset, next_version, representations, voice = _prepare_next_version(
            conn, asset, asset["title"], definition, None, None, False)
        candidate["status"] = "confirmed"
        candidate["resolved_asset_id"] = asset["id"]
        candidate["updated_at"] = now
        with _tx(conn):
            _active(conn, user_id, project_id)
            _save_version_cas(conn, user_id, project_id, expected_primary, next_asset,
                              next_version, representations, voice)
            cur = conn.execute("UPDATE project_asset_candidates SET status = ?, "
                               "resolved_asset_id = ?, updated_at = ? "
                               "WHERE id = ? AND project_id = ? AND status = 'pending_confirmation'",
                               ("confirmed", candidate["resolved_asset_id"], now,
                                candidate["id"], project_id))
            if cur.rowcount != 1:
                raise AppError(500, "系统处理失败，请稍后重试")
            _bump(conn, project_id, now)
        return asset_summary(conn, user_id, project_id, next_asset)
    create_asset = not asset_id
    if create_asset:
        asset_id = _new_id()
        version_id = _new_id()
        kind = "text"
        if candidate["category"] == "character":
            kind = "entity"
            payload = _character_payload(asset_id, version_id, candidate["name"],
                                         candidate["details_json"], rfc, rfc)
        else:
            payload = canonical_json({"id": asset_id, "kind": kind, "category": candidate["category"],
                                  "status": "confirmed", "primaryVersionId": version_id,
                                  "title": candidate["name"], "tags": [],
                                  "data": {"content": ""}, "createdAt": rfc, "updatedAt": rfc})
        asset = {"id": asset_id, "user_id": user_id, "folder_id": "", "kind": kind,
                 "category": candidate["category"], "status": "confirmed",
                 "primary_version_id": version_id, "title": candidate["name"],
                 "payload_json": payload, "created_at": now, "updated_at": now}
        version = {"id": version_id, "asset_id": asset_id, "version": 1, "status": "confirmed",
                   "definition_json": candidate["details_json"], "prompt": "", "note": "",
                   "created_at": now, "updated_at": now}
    else:
        asset = dict(_first(conn, "SELECT * FROM assets WHERE id = ? AND user_id = ? LIMIT 1",
                            (asset_id, user_id)))
        version = None
    candidate["status"] = "confirmed"
    candidate["resolved_asset_id"] = asset_id
    candidate["updated_at"] = now
    folder_id = _resolve_folder_id(conn, project_id, None)
    position = _next_asset_position(conn, project_id, folder_id)
    link_id = _new_id()
    with _tx(conn):
        _active(conn, user_id, project_id)
        if create_asset:
            conn.execute("INSERT INTO assets (id, user_id, folder_id, kind, category, status, "
                         "primary_version_id, title, payload_json, created_at, updated_at) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (asset["id"], user_id, "", asset["kind"], asset["category"], "confirmed",
                          asset["primary_version_id"], asset["title"], asset["payload_json"],
                          now, now))
            conn.execute("INSERT INTO asset_versions (id, asset_id, version, status, "
                         "definition_json, prompt, note, created_at, updated_at) "
                         "VALUES (?,?,?,?,?,?,?,?,?)",
                         (version["id"], asset_id, 1, "confirmed", version["definition_json"],
                          "", "", now, now))
        else:
            _first(conn, "SELECT * FROM assets WHERE id = ? AND user_id = ? LIMIT 1",
                   (asset["id"], user_id))
        existing_link = _rows(conn, "SELECT * FROM project_asset_links "
                                    "WHERE project_id = ? AND asset_id = ? LIMIT 1",
                            (project_id, asset_id))
        if not existing_link:
            conn.execute("INSERT INTO project_asset_links (id, project_id, asset_id, folder_id, "
                         "position, created_at) VALUES (?,?,?,?,?,?)",
                         (link_id, project_id, asset_id, folder_id, position, now))
        cur = conn.execute("UPDATE project_asset_candidates SET status = ?, resolved_asset_id = ?, "
                           "updated_at = ? WHERE id = ? AND project_id = ? "
                           "AND status = 'pending_confirmation'",
                           ("confirmed", asset_id, now, candidate["id"], project_id))
        if cur.rowcount != 1:
            raise AppError(500, "系统处理失败，请稍后重试")
        _bump(conn, project_id, now)
    return asset_summary(conn, user_id, project_id, asset)

def bind_candidates_request(body):
    from ..library import bind_struct
    req = bind_struct(body, {"candidates": "raw", "source": "string", "sourceTaskId": "string"})
    raw = req["candidates"]
    if raw is None:
        req["candidates"] = None
        return req
    value = json.loads(raw)
    if not isinstance(value, list):
        raise AppError(400, f"字段 candidates 期望是 JSON 对象数组，实际是{value_type_name(value)}")
    items = []
    for index, element in enumerate(value):
        if element is None:
            items.append({"unitId": "", "shotId": "", "name": "", "category": "", "details": None})
            continue
        if not isinstance(element, dict):
            raise AppError(400, f"字段 candidates[{index}] 必须是 JSON 对象，实际是{value_type_name(element)}")
        item = {"unitId": "", "shotId": "", "name": "", "category": "", "details": None}
        for key in ("unitId", "shotId", "name", "category"):
            field_value = element.get(key)
            if field_value is None:
                continue
            if not isinstance(field_value, str):
                raise AppError(400, f"字段 candidates[{index}].{key} 期望{type_label('string')}，实际是{value_type_name(field_value)}")
            item[key] = field_value
        if "details" in element and element["details"] is not None:
            if not isinstance(element["details"], dict):
                raise AppError(400, f"字段 candidates[{index}].details 必须是 JSON 对象，"
                                    f"实际是{value_type_name(element['details'])}")
            item["details"] = element["details"]
        items.append(item)
    req["candidates"] = items
    return req
